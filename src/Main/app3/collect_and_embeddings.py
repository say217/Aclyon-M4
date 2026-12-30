
"""
Research Paper RAG Pipeline
----------------------------
1. Collect papers (arXiv + Semantic Scholar) -> saved as PDFs in data/pdfs
   and metadata in data/metadata (old collected PDFs/metadata are wiped first).
2. Embed PDF text chunks using Pinecone Inference API (no local BGE model or
   HuggingFace dependency) and store them in the Pinecone index (default:
   "research-db", clearing old vectors first so each run starts clean).

Env vars required:
    PINECONE_API_KEY
Optional env vars:
    PINECONE_INDEX_NAME / PINECONE_INDEX  (default: research-db)
    PINECONE_EMBED_MODEL                  (default: multilingual-e5-large)
    PINECONE_INDEX_DIMENSION              (default: 1024)
"""

import json
import os
import shutil
import time
from pathlib import Path

import arxiv
import fitz  # PyMuPDF
import requests
from langchain_text_splitters import RecursiveCharacterTextSplitter
from pinecone import Pinecone, ServerlessSpec
from tqdm import tqdm

# ---------------- Configuration ----------------
BASE_DIR = Path(__file__).resolve().parents[3]

try:
    from dotenv import load_dotenv
    load_dotenv(BASE_DIR / ".env")
except ImportError:
    pass

PINECONE_API_KEY = os.environ.get("PINECONE_API_KEY", "")

INDEX_NAME = os.environ.get(
    "PINECONE_INDEX_NAME",
    os.environ.get("PINECONE_INDEX", "research-db"),
)
EMBED_MODEL = os.environ.get("PINECONE_EMBED_MODEL", "multilingual-e5-large")
EMBED_DIM = int(os.environ.get("PINECONE_INDEX_DIMENSION", "1024"))
CHUNK_SIZE = 1000
CHUNK_OVERLAP = 200
UPSERT_BATCH_SIZE = 100
EMBED_BATCH_SIZE = 32          # Pinecone multilingual-e5-large max batch size is 96

DATA_DIR = BASE_DIR / "data"
PDF_DIR = DATA_DIR / "pdfs"
META_DIR = DATA_DIR / "metadata"


def _topic_slug(topic):
    slug = "".join(ch.lower() if ch.isalnum() else "_" for ch in topic).strip("_")
    while "__" in slug:
        slug = slug.replace("__", "_")
    return slug or "topic"


def _paper_preview(paper):
    authors = paper.get("authors", [])
    authors_str = ", ".join(authors) if isinstance(authors, list) else str(authors or "")
    return {
        "paper_id": str(paper.get("paper_id", "")),
        "title": str(paper.get("title", "Untitled")),
        "authors": authors_str,
        "year": paper.get("year"),
        "venue": paper.get("venue"),
        "source": paper.get("source"),
        "paper_url": paper.get("paper_url"),
        "pdf_url": paper.get("pdf_url"),
        "local_pdf": paper.get("local_pdf"),
    }


def _is_fatal_embedding_error(error_message):
    lowered = error_message.lower()
    return any(
        fragment in lowered
        for fragment in [
            "dimension",
            "embedding",
            "pinecone",
        ]
    )


def _get_pinecone_config():
    api_key = os.environ.get("PINECONE_API_KEY", PINECONE_API_KEY)
    index_name = os.environ.get(
        "PINECONE_INDEX_NAME",
        os.environ.get("PINECONE_INDEX", INDEX_NAME),
    )
    embed_model = os.environ.get("PINECONE_EMBED_MODEL", EMBED_MODEL)
    embed_dim = int(os.environ.get("PINECONE_INDEX_DIMENSION", str(EMBED_DIM)))
    return api_key, index_name, embed_model, embed_dim


def _get_pinecone_client() -> Pinecone:
    api_key, _, _, _ = _get_pinecone_config()
    if not api_key:
        raise ValueError("PINECONE_API_KEY environment variable not found.")
    return Pinecone(api_key=api_key)


def _extract_embedding_values(item) -> list[float]:
    values = item.values if hasattr(item, "values") else item["values"]
    return [float(v) for v in values]


def _embed_batch_with_retry(pc: Pinecone, batch: list[str], model: str, input_type: str = "passage") -> list[list[float]]:
    last_error = None
    for attempt in range(3):
        try:
            response = pc.inference.embed(
                model=model,
                inputs=batch,
                parameters={"input_type": input_type, "truncate": "END"},
            )
            return [_extract_embedding_values(item) for item in response.data]
        except Exception as exc:
            last_error = exc
            message = str(exc).lower()
            if attempt < 2 and any(
                token in message
                for token in ["rate limit", "too many requests", "429", "503", "temporarily unavailable", "timeout"]
            ):
                time.sleep(2 * (attempt + 1))
                continue
            raise
    raise last_error


# ---------------- Step 0: wipe old local collected data ----------------
def _clear_directory(directory: Path):
    if directory.exists():
        for entry in directory.iterdir():
            try:
                if entry.is_dir():
                    shutil.rmtree(entry)
                else:
                    entry.unlink()
            except Exception as exc:
                print(f"[WARNING] Could not remove {entry}: {exc}")
    directory.mkdir(parents=True, exist_ok=True)


def clean_data_folder():
    print("Cleaning old local data...")
    # Keep data/uploads intact so user-uploaded PDFs are not deleted.
    _clear_directory(PDF_DIR)
    _clear_directory(META_DIR)
    print("Data folder cleaned.\n")


# ---------------- Step 1: collect from arXiv ----------------
def collect_arxiv(topic, max_results=30):
    papers = []
    try:
        search = arxiv.Search(
            query=topic, max_results=max_results, sort_by=arxiv.SortCriterion.Relevance
        )
        client = arxiv.Client()

        for paper in tqdm(client.results(search), total=max_results, desc="arXiv"):
            arxiv_id = paper.entry_id.split("/")[-1]
            metadata = {
                "source": "arxiv",
                "paper_id": arxiv_id,
                "title": paper.title,
                "abstract": paper.summary,
                "year": paper.published.year,
                "authors": [a.name for a in paper.authors],
                "citation_count": None,
                "reference_count": None,
                "venue": "arXiv",
                "fields_of_study": paper.categories,
                "paper_url": paper.entry_id,
                "pdf_url": paper.pdf_url,
            }
            try:
                pdf_path = PDF_DIR / f"{arxiv_id}.pdf"
                resp = requests.get(paper.pdf_url, timeout=60)
                if resp.status_code == 200:
                    pdf_path.write_bytes(resp.content)
                    metadata["local_pdf"] = str(pdf_path)
            except Exception as exc:
                print(f"[WARNING] Failed to download arXiv PDF {arxiv_id}: {exc}")
            papers.append(metadata)
    except Exception as exc:
        print(f"[WARNING] arXiv collection failed: {exc}")

    return papers


# ---------------- Step 2: collect from Semantic Scholar ----------------
def collect_semantic_scholar(topic, max_results=30):
    papers = []
    url = "https://api.semanticscholar.org/graph/v1/paper/search"
    params = {
        "query": topic,
        "limit": max_results,
        "fields": ",".join(
            [
                "paperId", "title", "abstract", "year", "citationCount",
                "referenceCount", "authors", "fieldsOfStudy",
                "openAccessPdf", "url", "venue",
            ]
        ),
    }

    try:
        resp = requests.get(url, params=params, timeout=60)
        resp.raise_for_status()
        results = resp.json()
    except Exception as e:
        print(f"\n[WARNING] Semantic Scholar failed: {e}")
        print("Continuing with arXiv papers only...\n")
        return papers

    for paper in tqdm(results.get("data", []), desc="SemanticScholar"):
        pdf_url = None
        if paper.get("openAccessPdf"):
            pdf_url = paper["openAccessPdf"].get("url")

        metadata = {
            "source": "semantic_scholar",
            "paper_id": paper.get("paperId"),
            "title": paper.get("title"),
            "abstract": paper.get("abstract"),
            "year": paper.get("year"),
            "authors": [a.get("name") for a in paper.get("authors", [])],
            "citation_count": paper.get("citationCount"),
            "reference_count": paper.get("referenceCount"),
            "venue": paper.get("venue"),
            "fields_of_study": paper.get("fieldsOfStudy"),
            "paper_url": paper.get("url"),
            "pdf_url": pdf_url,
        }

        if pdf_url and metadata["paper_id"]:
            try:
                pdf_path = PDF_DIR / f"{metadata['paper_id']}.pdf"
                r = requests.get(pdf_url, timeout=60)
                if r.status_code == 200:
                    pdf_path.write_bytes(r.content)
                    metadata["local_pdf"] = str(pdf_path)
            except Exception as exc:
                print(f"[WARNING] Failed to download Semantic Scholar PDF {metadata['paper_id']}: {exc}")

        papers.append(metadata)

    return papers


def collect_all_papers(topic, max_results=30):
    topic = (topic or "").strip()
    if not topic:
        raise ValueError("A research topic is required.")

    clean_data_folder()
    print(f"\nSearching: {topic}\n")

    arxiv_papers = collect_arxiv(topic, max_results=max_results)
    semantic_papers = collect_semantic_scholar(topic, max_results=max_results)
    all_papers = arxiv_papers + semantic_papers

    output_file = META_DIR / f"{_topic_slug(topic)}_papers.json"
    with open(output_file, "w", encoding="utf-8") as f:
        json.dump(all_papers, f, indent=2, ensure_ascii=False)

    print("\n" + "=" * 40)
    print("Collection Finished")
    print("=" * 40)
    print(f"arXiv Papers:            {len(arxiv_papers)}")
    print(f"Semantic Scholar Papers: {len(semantic_papers)}")
    print(f"Total Papers:            {len(all_papers)}")
    print(f"Metadata Saved:          {output_file}")

    return {
        "topic": topic,
        "metadata_file": str(output_file),
        "arxiv_count": len(arxiv_papers),
        "semantic_count": len(semantic_papers),
        "total_count": len(all_papers),
        "papers": all_papers,
    }


# ---------------- Step 3: Pinecone index, cleared before use ----------------
def _index_ready(pc: Pinecone, index_name: str) -> bool:
    desc = pc.describe_index(index_name)
    idx_status = desc.get("status") if isinstance(desc, dict) else getattr(desc, "status", None)
    if isinstance(idx_status, dict):
        return bool(idx_status.get("ready", False))
    return bool(getattr(idx_status, "ready", False))


def _index_dimension(pc: Pinecone, index_name: str):
    desc = pc.describe_index(index_name)
    dim = desc.get("dimension") if isinstance(desc, dict) else getattr(desc, "dimension", None)
    return int(dim) if dim is not None else None


def get_clean_index(pc: Pinecone = None):
    if pc is None:
        pc = _get_pinecone_client()

    _, index_name, _, embed_dim = _get_pinecone_config()
    existing = [idx["name"] for idx in pc.list_indexes()]

    if index_name in existing:
        try:
            current_dim = _index_dimension(pc, index_name)
        except Exception as exc:
            print(f"[WARNING] Could not inspect index '{index_name}': {exc}")
            current_dim = None

        if current_dim is not None and current_dim != embed_dim:
            print(f"Rebuilding index '{index_name}' from {current_dim} to {embed_dim} dimensions...")
            pc.delete_index(index_name)
            while index_name in [idx["name"] for idx in pc.list_indexes()]:
                time.sleep(2)
            existing = [idx["name"] for idx in pc.list_indexes()]

    if index_name not in existing:
        print(f"Creating index: {index_name} (dim={embed_dim})")
        pc.create_index(
            name=index_name,
            dimension=embed_dim,
            metric="cosine",
            spec=ServerlessSpec(cloud="aws", region="us-east-1"),
        )
        deadline = time.time() + 180
        while not _index_ready(pc, index_name):
            if time.time() > deadline:
                raise TimeoutError(f"Timed out waiting for Pinecone index '{index_name}' to become ready")
            time.sleep(3)
        print("Index created.")

    index = pc.Index(index_name)

    # Wipe old vectors so this run starts clean
    try:
        stats = index.describe_index_stats()
        if stats.get("total_vector_count", 0) > 0:
            print(f"Clearing old vectors from '{index_name}'...")
            index.delete(delete_all=True)
            print("Old vectors cleared.")
    except Exception as e:
        print(f"[WARNING] Could not clear index (may already be empty): {e}")

    return index


# ---------------- Step 4: extract + chunk PDFs ----------------
def extract_pdf_text(pdf_path):
    text = ""
    try:
        with fitz.open(pdf_path) as doc:
            for page in doc:
                text += page.get_text() + "\n"
    except Exception as e:
        print(f"Failed to read {pdf_path}: {e}")
    return text


splitter = RecursiveCharacterTextSplitter(
    chunk_size=CHUNK_SIZE, chunk_overlap=CHUNK_OVERLAP
)


def load_metadata(metadata_file=None):
    if metadata_file is None:
        json_files = list(META_DIR.glob("*.json"))
        if not json_files:
            raise FileNotFoundError("No metadata JSON found in data/metadata/")
        metadata_file = json_files[0]
    metadata_file = Path(metadata_file)
    if not metadata_file.exists():
        raise FileNotFoundError(f"Metadata file not found: {metadata_file}")
    print(f"Loading metadata from: {metadata_file}")
    with open(metadata_file, "r", encoding="utf-8") as f:
        return json.load(f)


# ---------------- Step 5: embed (Pinecone Inference) + upsert (research-db) ----------------
def embed_and_store(metadata_file=None):
    _, index_name, embed_model, _ = _get_pinecone_config()
    pc = _get_pinecone_client()
    index = get_clean_index(pc)
    papers = load_metadata(metadata_file)

    print(f"Embedding with Pinecone Inference model '{embed_model}' -> index '{index_name}'")

    vectors = []
    total_chunks = 0
    embedded_papers = 0
    skipped_papers = 0
    embedding_error = None

    for paper in tqdm(papers, desc="Processing Papers"):
        if embedding_error:
            break

        pdf_path = paper.get("local_pdf")
        if not pdf_path or not Path(pdf_path).exists():
            skipped_papers += 1
            continue

        text = extract_pdf_text(pdf_path)
        if len(text.strip()) < 100:
            skipped_papers += 1
            continue

        chunks = splitter.split_text(text)
        if not chunks:
            skipped_papers += 1
            continue

        embedded_papers += 1

        authors = paper.get("authors", [])
        authors_str = ", ".join(str(a) for a in authors if a) if isinstance(authors, list) else str(authors or "")
        paper_url = str(paper.get("paper_url") or paper.get("url") or "")

        for start in range(0, len(chunks), EMBED_BATCH_SIZE):
            if embedding_error:
                break

            batch = chunks[start:start + EMBED_BATCH_SIZE]
            try:
                embeddings = _embed_batch_with_retry(pc, batch, model=embed_model, input_type="passage")
            except Exception as e:
                embedding_error = f"Pinecone embedding failed: {e}"
                print(f"[WARNING] {embedding_error}")
                break

            for offset, (chunk, embedding) in enumerate(zip(batch, embeddings)):
                chunk_id = start + offset
                vector_id = f"{paper.get('paper_id', 'unknown')}_chunk_{chunk_id}"
                vectors.append(
                    {
                        "id": vector_id,
                        "values": embedding,
                        "metadata": {
                            "paper_id": str(paper.get("paper_id", "")),
                            "title": str(paper.get("title", "")),
                            "source": str(paper.get("source", "")),
                            "year": int(paper.get("year") or 0),
                            "authors": authors_str,
                            "url": paper_url,
                            "chunk_id": chunk_id,
                            "pdf_path": str(pdf_path),
                            "text": chunk[:5000],
                        },
                    }
                )
                total_chunks += 1

            if len(vectors) >= UPSERT_BATCH_SIZE:
                try:
                    index.upsert(vectors=vectors)
                except Exception as exc:
                    embedding_error = f"Pinecone upsert failed: {exc}"
                    print(f"[WARNING] {embedding_error}")
                    break
                vectors = []

        if embedding_error:
            break

    if vectors:
        try:
            index.upsert(vectors=vectors)
        except Exception as exc:
            embedding_error = f"Pinecone upsert failed: {exc}"
            print(f"[WARNING] {embedding_error}")

    print("\n" + "=" * 40)
    print("Embedding Complete")
    print(f"Index:        {index_name}")
    print(f"Embed Model:  {embed_model}")
    print(f"Total Chunks: {total_chunks}")
    print("=" * 40)

    return {
        "metadata_file": str(Path(metadata_file)) if metadata_file else None,
        "index_name": index_name,
        "embed_model": embed_model,
        "embedded_papers": embedded_papers,
        "skipped_papers": skipped_papers,
        "total_chunks": total_chunks,
        "warning": embedding_error,
    }


def run_research_pipeline(topic, max_results=30):
    collected = collect_all_papers(topic, max_results=max_results)

    warning = None
    try:
        embedded = embed_and_store(collected["metadata_file"])
        warning = embedded.get("warning")
    except Exception as exc:
        warning = f"Papers saved to data folder, but embedding failed: {exc}"
        print(f"[WARNING] {warning}")
        embedded = {
            "embedded_papers": 0,
            "skipped_papers": collected["total_count"],
            "total_chunks": 0,
            "warning": warning,
        }

    preview_papers = [_paper_preview(p) for p in collected["papers"][:10]]
    result = {
        "topic": collected["topic"],
        "metadata_file": collected["metadata_file"],
        "counts": {
            "arxiv": collected["arxiv_count"],
            "semantic_scholar": collected["semantic_count"],
            "collected": collected["total_count"],
            "embedded_papers": embedded["embedded_papers"],
            "skipped_papers": embedded["skipped_papers"],
            "chunks": embedded["total_chunks"],
        },
        "papers": preview_papers,
        "message": (
            "Papers collected and saved, with an embedding warning."
            if warning
            else "Research topic processed successfully."
        ),
    }
    if warning:
        result["warning"] = warning
    return result


# ---------------- Main ----------------
if __name__ == "__main__":
    topic = input("Enter research topic: ").strip()
    result = run_research_pipeline(topic, max_results=30)
    print(json.dumps(result["counts"], indent=2))

    