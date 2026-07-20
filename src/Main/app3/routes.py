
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

DB_PATH = os.getenv("SQLITE_DB_PATH", str(Path(__file__).resolve().parents[3] / "database.db"))
PDF_DIR = Path(__file__).resolve().parents[3] / "data" / "pdfs"
UPLOAD_DIR = Path(__file__).resolve().parents[3] / "data" / "uploads"
METADATA_DIR = Path(__file__).resolve().parents[3] / "data" / "metadata"
METADATA_PATH = METADATA_DIR / "VLM_papers.json"

# Ensure upload directory exists
UPLOAD_DIR.mkdir(parents=True, exist_ok=True)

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
        conn.commit()
    finally:
        conn.close()


ensure_app3_tables()


def _paper_collection(paper: dict) -> str:
    source = str(paper.get("source", "")).lower()
    fields = paper.get("fields_of_study", []) or []
    title = str(paper.get("title", ""))
    title_lower = title.lower()
    field_text = " ".join(str(field).lower() for field in fields)

    if source == "uploaded":
        return "uploaded"
    if "nlp" in field_text or "language" in field_text or "transformer" in title_lower:
        return "nlp"
    if "vision" in field_text or "image" in field_text or "vision" in title_lower:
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

            paper_id = paper.get("paper_id") or paper.get("id")
            if not paper_id or paper_id in seen_ids:
                continue

            seen_ids.add(paper_id)
            papers.append({
                "id": paper_id,
                "title": paper.get("title", "Untitled"),
                "authors": ", ".join(paper.get("authors", [])) if isinstance(paper.get("authors"), list) else paper.get("authors", ""),
                "year": paper.get("year", 2026),
                "venue": paper.get("venue", "Research"),
                "abstract": paper.get("abstract", ""),
                "collection": _paper_collection(paper),
                "favorite": False,
                "uploaded": paper.get("source") == "uploaded",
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

    # 2. Load uploaded papers
    conn = get_db_connection()
    try:
        cursor = conn.cursor()
        cursor.execute("SELECT paper_id, title, authors, year, venue, abstract, local_pdf FROM uploaded_papers")
        rows = cursor.fetchall()
        for row in rows:
            papers.append({
                "id": row["paper_id"],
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
            })
    finally:
        conn.close()

    return papers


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
        if row:
            pdf_path = Path(__file__).resolve().parents[3] / row["local_pdf"]
    finally:
        conn.close()

    if not pdf_path or not pdf_path.exists():
        pdf_path = PDF_DIR / f"{paper_id}.pdf"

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

@router.post("/api/citation-check")
async def citation_check(request: Request, payload: dict = Body(...)):
    if not _is_authenticated(request):
        return JSONResponse(status_code=401, content={"error": "Not authenticated"})

    paper_id = payload.get("paper_id")
    title = payload.get("paper_title")
    abstract = payload.get("paper_abstract", "")
    authors = payload.get("paper_authors", "")
    year = payload.get("paper_year", "")

    if not paper_id and not title:
        return JSONResponse(status_code=400, content={"error": "paper_id or paper_title is required"})

    text = f"Title: {title}\nAuthors: {authors}\nYear: {year}\nAbstract: {abstract}"

    try:
        from .citation_checker import check
        report = check(text=text)
        
        # Format response to match frontend expectations
        report["paper"] = {"title": title, "authors": authors, "year": year}
        report["summary"] = {
            "total": report.get("total", 0),
            "verified": report.get("verified", 0),
            "mismatch": report.get("mismatch", 0),
            "not_found": report.get("not_found", 0),
            "unverifiable": report.get("unverifiable", 0)
        }
        
        return JSONResponse(content=report)
    except Exception as e:
        traceback.print_exc()
        return JSONResponse(status_code=500, content={"error": str(e)})
