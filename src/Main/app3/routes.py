
import os
import sys
import sqlite3
import json
import traceback
import asyncio
from pathlib import Path
from fastapi import APIRouter, Body, Form, Request, status, UploadFile, File
from fastapi.responses import FileResponse, RedirectResponse, JSONResponse, StreamingResponse
from fastapi.templating import Jinja2Templates

router = APIRouter()

templates = Jinja2Templates(directory=str(Path(__file__).resolve().parent / "templates"))

# Ensure Pipeline_src/ is on sys.path so 'execute' and 'connections' can be imported
PIPELINE_DIR = str(Path(__file__).resolve().parents[3] / "Pipeline_src")
if PIPELINE_DIR not in sys.path:
    sys.path.insert(0, PIPELINE_DIR)

BASE_ROOT = Path(__file__).resolve().parents[3]
DB_PATH = os.getenv("SQLITE_DB_PATH", str(BASE_ROOT / "database.db"))
PDF_DIR = BASE_ROOT / "data" / "pdfs"
UPLOAD_DIR = BASE_ROOT / "data" / "uploads"
SAVED_DIR = BASE_ROOT / "data" / "saved"
METADATA_DIR = BASE_ROOT / "data" / "metadata"
METADATA_PATH = METADATA_DIR / "VLM_papers.json"

# Ensure upload and saved directories exist
UPLOAD_DIR.mkdir(parents=True, exist_ok=True)
SAVED_DIR.mkdir(parents=True, exist_ok=True)

BYPASS_AUTH = os.getenv("BYPASS_AUTH", "false").lower() == "true"


def _is_authenticated(request: Request) -> bool:
    return BYPASS_AUTH or bool(request.session.get("is_verified"))


def get_db_connection():
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    return conn


def ensure_app3_tables():
    conn = get_db_connection()
    try:
        cursor = conn.cursor()
        cursor.execute(
            """
            CREATE TABLE IF NOT EXISTS uploaded_papers (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                paper_id TEXT NOT NULL UNIQUE,
                title TEXT NOT NULL,
                authors TEXT,
                year INTEGER,
                venue TEXT,
                abstract TEXT,
                local_pdf TEXT NOT NULL
            )
            """
        )
        cursor.execute(
            """
            CREATE TABLE IF NOT EXISTS saved_papers (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                paper_id TEXT NOT NULL UNIQUE,
                title TEXT NOT NULL,
                authors TEXT,
                year INTEGER,
                venue TEXT,
                abstract TEXT,
                collection TEXT,
                local_pdf TEXT
            )
            """
        )
        conn.commit()
    finally:
        conn.close()


ensure_app3_tables()


def _safe_pdf_stem(paper_id: str) -> str:
    cleaned = "".join(ch for ch in str(paper_id) if ch.isalnum() or ch in ("-", "_", "."))
    cleaned = cleaned.strip(".")
    return cleaned or "paper"


def _paper_collection(paper: dict) -> str:
    source = str(paper.get("source") or "").lower()
    fields = paper.get("fields_of_study") or []
    title_lower = str(paper.get("title") or "").lower()
    field_text = " ".join(str(field).lower() for field in fields if field)

    if source == "uploaded":
        return "uploaded"
    if any(token in field_text for token in ("nlp", "language", "cs.cl")) or "transformer" in title_lower:
        return "nlp"
    if any(token in field_text for token in ("vision", "image", "cs.cv", "eess.iv")) or "vision" in title_lower:
        return "cv"
    return "ml"


def _load_metadata_papers():
    papers = []
    seen_ids = set()

    if not METADATA_DIR.exists():
        return papers

    metadata_files = sorted(
        [path for path in METADATA_DIR.glob("*.json") if path.is_file()],
        key=lambda path: path.stat().st_mtime,
        reverse=True,
    )

    for path in metadata_files:
        try:
            with open(path, "r", encoding="utf-8") as handle:
                payload = json.load(handle)
        except Exception as exc:
            print(f"Error reading metadata file {path}: {exc}")
            continue

        if isinstance(payload, dict):
            payload = payload.get("papers", [])

        if not isinstance(payload, list):
            continue

        for paper in payload:
            if not isinstance(paper, dict):
                continue

            raw_id = paper.get("paper_id") or paper.get("id")
            paper_id = str(raw_id).strip() if raw_id is not None else ""
            if not paper_id or paper_id in seen_ids:
                continue

            raw_authors = paper.get("authors")
            if isinstance(raw_authors, list):
                authors = ", ".join(str(a) for a in raw_authors if a)
            else:
                authors = str(raw_authors or "")

            seen_ids.add(paper_id)
            papers.append({
                "id": paper_id,
                "title": str(paper.get("title") or "Untitled"),
                "authors": authors,
                "year": paper.get("year") or 2026,
                "venue": str(paper.get("venue") or "Research"),
                "abstract": str(paper.get("abstract") or ""),
                "collection": _paper_collection(paper),
                "favorite": False,
                "uploaded": str(paper.get("source") or "").lower() == "uploaded",
                "readingProgress": 0.0,
                "pages": 15,
                "readTime": 25,
            })

    return papers


@router.get("/")
def home(request: Request):
    if not _is_authenticated(request):
        return RedirectResponse(url="/app2/login", status_code=status.HTTP_303_SEE_OTHER)
    return templates.TemplateResponse("home3.html", {"request": request})


@router.get("/css/styles.css")
@router.get("/css/style.css")
def get_css():
    return FileResponse(str(Path(__file__).resolve().parent / "css" / "style.css"))


@router.get("/app.js")
def get_js():
    response = FileResponse(str(Path(__file__).resolve().parent / "js" / "app.js"))
    # Prevent browsers/proxies from caching a stale copy of this file across
    # deploys — this was the root cause of the "Connection error: ... is not
    # valid JSON" bug (browser kept serving an old app.js that still expected
    # a JSON response instead of the new streamed plain-text response).
    response.headers["Cache-Control"] = "no-cache, no-store, must-revalidate"
    response.headers["Pragma"] = "no-cache"
    response.headers["Expires"] = "0"
    return response


@router.get("/api/papers")
def get_papers():
    papers = _load_metadata_papers()
    paper_by_id = {str(p["id"]): p for p in papers}

    # 2. Load uploaded papers and saved favorites
    conn = get_db_connection()
    try:
        cursor = conn.cursor()
        cursor.execute("SELECT paper_id, title, authors, year, venue, abstract, local_pdf FROM uploaded_papers")
        for row in cursor.fetchall():
            pid = str(row["paper_id"])
            if pid in paper_by_id:
                continue
            item = {
                "id": pid,
                "title": row["title"],
                "authors": row["authors"] or "Local User",
                "year": row["year"] or 2026,
                "venue": row["venue"] or "Local PDF",
                "abstract": row["abstract"] or "Uploaded paper workspace.",
                "collection": "uploaded",
                "favorite": False,
                "uploaded": True,
                "readingProgress": 0.0,
                "pages": 10,
                "readTime": 15
            }
            papers.append(item)
            paper_by_id[pid] = item

        cursor.execute("SELECT paper_id, title, authors, year, venue, abstract, collection, local_pdf FROM saved_papers")
        for row in cursor.fetchall():
            pid = str(row["paper_id"])
            if pid in paper_by_id:
                paper_by_id[pid]["favorite"] = True
            else:
                item = {
                    "id": pid,
                    "title": row["title"],
                    "authors": row["authors"] or "",
                    "year": row["year"] or 2026,
                    "venue": row["venue"] or "Saved",
                    "abstract": row["abstract"] or "",
                    "collection": row["collection"] or "ml",
                    "favorite": True,
                    "uploaded": False,
                    "readingProgress": 0.0,
                    "pages": 15,
                    "readTime": 25,
                }
                papers.append(item)
                paper_by_id[pid] = item
    finally:
        conn.close()

    return JSONResponse(
        content=papers,
        headers={
            "Cache-Control": "no-cache, no-store, must-revalidate",
            "Pragma": "no-cache",
            "Expires": "0",
        },
    )


@router.post("/api/papers/save")
async def save_paper(request: Request, payload: dict = Body(...)):
    import shutil

    paper_id = str(payload.get("paper_id") or payload.get("id") or "").strip()
    if not paper_id:
        return JSONResponse(status_code=400, content={"error": "paper_id is required"})

    title = str(payload.get("title") or "Untitled").strip()
    authors = payload.get("authors") or ""
    if isinstance(authors, list):
        authors = ", ".join(str(a) for a in authors if a)
    authors = str(authors)
    year = payload.get("year") or 2026
    venue = str(payload.get("venue") or "Research")
    abstract = str(payload.get("abstract") or "")
    collection = str(payload.get("collection") or "ml")

    SAVED_DIR.mkdir(parents=True, exist_ok=True)
    safe_stem = _safe_pdf_stem(paper_id)
    dest_path = SAVED_DIR / f"{safe_stem}.pdf"
    local_pdf_rel = None
    pdf_copied = False

    # Locate source PDF: uploaded -> collected pdfs -> already saved
    source_path = None
    conn = get_db_connection()
    try:
        cursor = conn.cursor()
        cursor.execute("SELECT local_pdf FROM uploaded_papers WHERE paper_id = ?", (paper_id,))
        row = cursor.fetchone()
        if row and row["local_pdf"]:
            candidate = BASE_ROOT / row["local_pdf"]
            if candidate.exists():
                source_path = candidate

        if source_path is None:
            candidate = PDF_DIR / f"{safe_stem}.pdf"
            if candidate.exists():
                source_path = candidate

        if source_path is None and dest_path.exists():
            source_path = dest_path

        if source_path is not None:
            if source_path.resolve() != dest_path.resolve():
                shutil.copy2(source_path, dest_path)
            local_pdf_rel = str(dest_path.relative_to(BASE_ROOT))
            pdf_copied = True

        cursor.execute(
            """
            INSERT OR REPLACE INTO saved_papers
                (paper_id, title, authors, year, venue, abstract, collection, local_pdf)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (paper_id, title, authors, year, venue, abstract, collection, local_pdf_rel),
        )
        conn.commit()
    except Exception as e:
        return JSONResponse(status_code=500, content={"error": f"Failed to save paper: {e}"})
    finally:
        conn.close()

    return JSONResponse(content={
        "saved": True,
        "paper_id": paper_id,
        "local_pdf": local_pdf_rel,
        "pdf_copied": pdf_copied,
    })


@router.delete("/api/papers/save/{paper_id}")
async def unsave_paper(paper_id: str):
    paper_id = str(paper_id).strip()
    if not paper_id:
        return JSONResponse(status_code=400, content={"error": "paper_id is required"})

    conn = get_db_connection()
    try:
        cursor = conn.cursor()
        cursor.execute("SELECT local_pdf FROM saved_papers WHERE paper_id = ?", (paper_id,))
        row = cursor.fetchone()
        cursor.execute("DELETE FROM saved_papers WHERE paper_id = ?", (paper_id,))
        conn.commit()
    except Exception as e:
        return JSONResponse(status_code=500, content={"error": f"Failed to remove saved paper: {e}"})
    finally:
        conn.close()

    # Delete the copied PDF inside data/saved/ only
    saved_path = None
    if row and row["local_pdf"]:
        saved_path = BASE_ROOT / row["local_pdf"]
    else:
        saved_path = SAVED_DIR / f"{_safe_pdf_stem(paper_id)}.pdf"

    if saved_path and saved_path.exists():
        try:
            if saved_path.resolve().parent == SAVED_DIR.resolve():
                saved_path.unlink()
        except Exception as exc:
            print(f"[WARN] Could not remove saved PDF {saved_path}: {exc}")

    return JSONResponse(content={"saved": False, "paper_id": paper_id})


@router.post("/api/upload")
async def upload_pdf(file: UploadFile = File(...)):
    if not file.filename.endswith(".pdf"):
        return JSONResponse(status_code=400, content={"error": "Only PDF files are allowed"})

    filename = file.filename
    paper_id = Path(filename).stem
    dest_path = UPLOAD_DIR / filename

    try:
        with open(dest_path, "wb") as buffer:
            content = await file.read()
            buffer.write(content)
    except Exception as e:
        return JSONResponse(status_code=500, content={"error": f"Failed to save file: {e}"})

    conn = get_db_connection()
    try:
        cursor = conn.cursor()
        title = paper_id.replace("_", " ").replace("-", " ")
        cursor.execute(
            """
            INSERT OR REPLACE INTO uploaded_papers (paper_id, title, authors, year, venue, abstract, local_pdf)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (
                paper_id,
                title,
                "Local User",
                2026,
                "Local Upload",
                "Uploaded paper workspace.",
                str(dest_path.relative_to(Path(__file__).resolve().parents[3])),
            )
        )
        conn.commit()
    except Exception as e:
        return JSONResponse(status_code=500, content={"error": f"Database error: {e}"})
    finally:
        conn.close()

    return {
        "id": paper_id,
        "title": title,
        "authors": "Local User",
        "year": 2026,
        "venue": "Local Upload",
        "abstract": "Uploaded paper workspace.",
        "collection": "uploaded",
        "favorite": False,
        "uploaded": True,
        "readingProgress": 0.0,
        "pages": 10,
        "readTime": 15
    }


@router.get("/pdfs/{paper_id}.pdf")
def serve_pdf(paper_id: str):
    conn = get_db_connection()
    pdf_path = None
    try:
        cursor = conn.cursor()
        cursor.execute("SELECT local_pdf FROM uploaded_papers WHERE paper_id = ?", (paper_id,))
        row = cursor.fetchone()
        if row and row["local_pdf"]:
            pdf_path = BASE_ROOT / row["local_pdf"]

        if not pdf_path or not pdf_path.exists():
            cursor.execute("SELECT local_pdf FROM saved_papers WHERE paper_id = ?", (paper_id,))
            row = cursor.fetchone()
            if row and row["local_pdf"]:
                pdf_path = BASE_ROOT / row["local_pdf"]
    finally:
        conn.close()

    safe_stem = _safe_pdf_stem(paper_id)
    if not pdf_path or not pdf_path.exists():
        candidate = SAVED_DIR / f"{safe_stem}.pdf"
        if candidate.exists():
            pdf_path = candidate

    if not pdf_path or not pdf_path.exists():
        pdf_path = PDF_DIR / f"{safe_stem}.pdf"

    if pdf_path.exists():
        return FileResponse(str(pdf_path), media_type="application/pdf")
    else:
        return JSONResponse(status_code=404, content={"error": "PDF file not found"})


@router.post("/api/research/collect")
async def collect_research_topics(request: Request, payload: dict = Body(...)):
    if not _is_authenticated(request):
        return JSONResponse(status_code=401, content={"error": "Not authenticated"})

    topic = (payload.get("topic") or payload.get("question") or "").strip()
    if not topic:
        return JSONResponse(status_code=400, content={"error": "A research topic is required"})

    raw_max_results = payload.get("max_results", 10)
    try:
        max_results = int(raw_max_results)
    except (TypeError, ValueError):
        max_results = 10
    max_results = max(1, min(max_results, 25))

    try:
        from .collect_and_embeddings import run_research_pipeline

        result = await asyncio.to_thread(run_research_pipeline, topic, max_results)
        return JSONResponse(content=result)
    except ValueError as e:
        return JSONResponse(status_code=400, content={"error": str(e)})
    except Exception as e:
        traceback.print_exc()
        return JSONResponse(status_code=500, content={"error": f"Research pipeline error: {str(e)}"})


def _full_question(payload: dict) -> str:
    question = payload.get("question", "").strip()
    paper_title = payload.get("paper_title", "")
    paper_authors = payload.get("paper_authors", "")
    paper_year = payload.get("paper_year", "")
    paper_abstract = payload.get("paper_abstract", "")

    if not paper_title:
        return question

    return (
        f"[The user is currently viewing this paper: "
        f"\"{paper_title}\" by {paper_authors} ({paper_year}). "
        f"Abstract: {paper_abstract[:300]}]\n\n"
        f"{question}"
    )


@router.post("/api/chat")
async def chat(request: Request, payload: dict = Body(...)):
    """Compatibility endpoint for cached clients that expect JSON."""
    if not _is_authenticated(request):
        return JSONResponse(status_code=401, content={"error": "Not authenticated"})

    if not payload.get("question", "").strip():
        return JSONResponse(status_code=400, content={"error": "No question provided"})

    pipeline = request.app.state.pipeline
    pipeline_error = request.app.state.pipeline_error
    if pipeline is None:
        return JSONResponse(status_code=503, content={"error": f"Pipeline agent not available: {pipeline_error or 'unknown error'}"})

    try:
        result = pipeline.invoke({
            "question": _full_question(payload),
            "route": "search",
            "documents": [],
            "ranked_documents": [],
            "answer": "",
        })
        return JSONResponse(content={"answer": result.get("answer", "No response generated.")})
    except Exception as e:
        traceback.print_exc()
        return JSONResponse(status_code=500, content={"error": f"Agent error: {str(e)}"})


@router.post("/api/chat/stream")
async def chat_stream(request: Request, payload: dict = Body(...)):
    """Stream plain-text answer chunks to the current frontend."""
    if not _is_authenticated(request):
        return JSONResponse(status_code=401, content={"error": "Not authenticated"})

    if not payload.get("question", "").strip():
        return JSONResponse(status_code=400, content={"error": "No question provided"})

    full_question = _full_question(payload)
    pipeline = request.app.state.pipeline
    pipeline_error = request.app.state.pipeline_error
    if pipeline is None:
        return JSONResponse(status_code=503, content={"error": f"Pipeline agent not available: {pipeline_error or 'unknown error'}"})

    import importlib

    _execute_module = importlib.import_module("execute")
    _connections = importlib.import_module("connections")

    def _stream_tokens():
        try:
            state = {
                "question": full_question,
                "route": "search",
                "documents": [],
                "ranked_documents": [],
                "answer": "",
            }
            state = _execute_module.route_node(state)

            if state["route"] == "catalog":
                state = _execute_module.catalog_node(state)
                yield state.get("answer", "No response generated.")
                return

            state = _execute_module.retrieve_node(state)
            state = _execute_module.rank_node(state)
            yield from _connections.generate_answer_stream(full_question, state["ranked_documents"])
        except Exception as e:
            traceback.print_exc()
            yield f"\n\n[Agent error: {str(e)}]"

    return StreamingResponse(
        _stream_tokens(),
        media_type="text/plain",
        headers={"Cache-Control": "no-cache, no-store, must-revalidate", "X-Accel-Buffering": "no"},
    )
