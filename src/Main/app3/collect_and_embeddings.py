
"""
Research Paper RAG Pipeline
----------------------------
1. Collect papers (arXiv + Semantic Scholar) -> saved as PDFs in data/pdfs
   and metadata in data/metadata (old local data is wiped first).
2. Embed chunks with SentenceTransformer BGE embeddings and upsert into
    Pinecone (old vectors in the index are wiped first, so each run starts
    from a clean slate).

Env vars required:
    PINECONE_API_KEY
"""

import json
import os
import shutil
import time
from pathlib import Path

import arxiv
import fitz  # PyMuPDF
import requests
from sentence_transformers import SentenceTransformer
from langchain_text_splitters import RecursiveCharacterTextSplitter
from pinecone import Pinecone, ServerlessSpec
from tqdm import tqdm

# ---------------- Configuration ----------------
PINECONE_API_KEY = os.environ.get("PINECONE_API_KEY", "")

BASE_DIR = Path(__file__).resolve().parents[3]
MODEL_CACHE_DIR = BASE_DIR / ".model"

INDEX_NAME = "research-papers"
EMBED_MODEL = "BAAI/bge-base-en-v1.5"      # 768-dim embedding model used by retrieval
EMBED_DIM = 768
CHUNK_SIZE = 1000
CHUNK_OVERLAP = 200
UPSERT_BATCH_SIZE = 100
EMBED_BATCH_SIZE = 8           # texts per embedding batch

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


def _embed_batch_with_retry(model, batch):
    last_error = None
    for attempt in range(3):
        try:
            embeddings = model.encode(batch, normalize_embeddings=True)
            return embeddings.tolist()
        except Exception as exc:
            last_error = exc
            message = str(exc)
            if attempt < 2 and any(token in message.lower() for token in ["rate limit", "too many requests", "temporarily unavailable"]):
                time.sleep(2 * (attempt + 1))
                continue
            raise
    raise last_error


# ---------------- Step 0: wipe old local data ----------------
def clean_data_folder():
    if DATA_DIR.exists():
        print("Cleaning old local data...")
        shutil.rmtree(DATA_DIR)
    PDF_DIR.mkdir(parents=True, exist_ok=True)
    META_DIR.mkdir(parents=True, exist_ok=True)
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


# ---------------- Step 3: Pinecone index, wiped before use ----------------
def get_clean_index():
    if not PINECONE_API_KEY:
        raise ValueError("PINECONE_API_KEY environment variable not found.")

    pc = Pinecone(api_key=PINECONE_API_KEY)
    existing = [idx["name"] for idx in pc.list_indexes()]

    if INDEX_NAME in existing:
        print(f"Recreating index: {INDEX_NAME}")
        pc.delete_index(INDEX_NAME)
        while INDEX_NAME in [idx["name"] for idx in pc.list_indexes()]:
            time.sleep(2)

    print(f"Creating index: {INDEX_NAME}")
    pc.create_index(
        name=INDEX_NAME,
        dimension=EMBED_DIM,
        metric="cosine",
        spec=ServerlessSpec(cloud="aws", region="us-east-1"),
    )
    while not pc.describe_index(INDEX_NAME).status["ready"]:
        time.sleep(5)
    print("Index created.")

    index = pc.Index(INDEX_NAME)

    # Wipe old vectors so this run starts clean
    try:
        stats = index.describe_index_stats()
        if stats.get("total_vector_count", 0) > 0:
            print("Clearing old vectors from index...")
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


# ---------------- Step 5: embed (BGE) + upsert (Pinecone) ----------------
def embed_and_store(metadata_file=None):
    model = SentenceTransformer(EMBED_MODEL, cache_folder=str(MODEL_CACHE_DIR))
    index = get_clean_index()
    papers = load_metadata(metadata_file)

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
        authors_str = ", ".join(authors) if isinstance(authors, list) else str(authors)

        for start in range(0, len(chunks), EMBED_BATCH_SIZE):
            if embedding_error:
                break

            batch = chunks[start:start + EMBED_BATCH_SIZE]
            try:
                embeddings = _embed_batch_with_retry(model, batch)
            except Exception as e:
                error_message = str(e)
                if _is_fatal_embedding_error(error_message):
                    embedding_error = f"Embedding failed: {error_message}"
                else:
                    embedding_error = f"Embedding failed: {error_message}"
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
                            "chunk_id": chunk_id,
                            "pdf_path": pdf_path,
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
    print(f"Total Chunks: {total_chunks}")
    print("=" * 40)

    return {
        "metadata_file": str(Path(metadata_file)) if metadata_file else None,
        "embedded_papers": embedded_papers,
        "skipped_papers": skipped_papers,
        "total_chunks": total_chunks,
        "warning": embedding_error,
    }


def run_research_pipeline(topic, max_results=30):
    collected = collect_all_papers(topic, max_results=max_results)
    embedded = embed_and_store(collected["metadata_file"])

    preview_papers = [_paper_preview(p) for p in collected["papers"][:10]]
    return {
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
        "message": "Research topic processed successfully.",
    }


# ---------------- Main ----------------
if __name__ == "__main__":
    topic = input("Enter research topic: ").strip()
    result = run_research_pipeline(topic, max_results=30)
    print(json.dumps(result["counts"], indent=2))