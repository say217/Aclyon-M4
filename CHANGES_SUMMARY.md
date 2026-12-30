# Changes Summary

A short overview of the updates made in this session.

## 1. Removed Citation Checker
- Deleted `src/Main/app3/citation_checker.py`.
- Removed the `/api/citation-check` route from `src/Main/app3/routes.py`.
- Removed the citation checker button, modal, and JS handler from `src/Main/app3/templates/home3.html` and `src/Main/app3/js/app.js`.
- Kept the separate "Generate Citations" quick-action chip unchanged.

## 2. Fixed Collected Papers Sync to Dashboard Sidebar
- `src/Main/app3/collect_and_embeddings.py`: loaded `.env`, preserved `data/uploads/` (and `data/saved/`) during cleanup, and handled embedding errors gracefully by returning a `warning` instead of crashing with HTTP 500.
- `src/Main/app3/routes.py`: added `no-store` cache headers on `GET /app3/api/papers`, handled `null` metadata fields safely, and added arXiv category mapping (`cs.cv`, `eess.iv`, `cs.cl`).
- `src/Main/app3/js/app.js`: fetched papers with `cache: 'no-store'`, reset filters after collection, auto-selected the first paper when old ones were replaced, escaped HTML in card titles/authors, and added window-focus refresh.

## 3. Switched Embeddings to Pinecone Inference (`research-db`)
- Replaced local `SentenceTransformer` / `BAAI/bge-base-en-v1.5` and HuggingFace Inference API calls in `src/Main/app3/collect_and_embeddings.py` and `Pipeline_src/connections.py` with **Pinecone Inference API** (`multilingual-e5-large`, 1024-dim, batch size 32).
- Standardized the default Pinecone index to **`research-db`** (reusing it when dimensions match, rebuilding only on dimension mismatch, and adding timeouts).
- Fixed a startup hang bug in `Pipeline_src/connections.py` where Pinecone SDK `9.1.0` returns an `IndexStatus` struct instead of a `dict`.
- Added source `url` to upserted vector metadata.

## 4. Updated Groq Chat Model
- Replaced deprecated/inaccessible `llama-3.3-70b-versatile` in `Pipeline_src/connections.py` with **`openai/gpt-oss-120b`** (default, configurable via `GROQ_MODEL`) and raised `max_completion_tokens` from `900` to `2048`.

## 5. Added Markdown Rendering for Agent Output
- Upgraded `renderMarkdown()` and wired up `renderMath()` (KaTeX) in `src/Main/app3/js/app.js` for headings, dividers, lists, tables, blockquotes, fenced/inline code, links, and citation badges.
- Added matching dark-theme styles scoped to `.agent-answer` in `src/Main/app3/css/style.css` without changing the rest of the dashboard design.

## 6. Fixed Popup Modal & Sidebar Toggle
- Moved `#researchPopover` out of `<aside class="sidebar">` to the top level of `<body>` in `src/Main/app3/templates/home3.html`, centered it with `position: fixed`, and enabled the blurred dimmed backdrop (`backdrop-filter: blur(8px)`).
- Moved `#sidebarCollapseBtn` into the top-left of `#viewerToolbar` so the sidebar can be collapsed and re-expanded anytime, with a rotating chevron and synced `aria-label`/`title`.

## 7. Upgraded PDF Viewer
- Integrated **PDF.js** (`pdfjs-dist@3.11.174`, with automatic iframe fallback) inside a styled dark frame (`.pdf-frame`) with a loading spinner and subtle viewer backdrop.
- Fixed **Zoom In / Out** (`50%`–`250%`, click `100%` to reset, `Ctrl`/`Cmd` + wheel).
- Set **white PDF theme as default** (optional moon button toggles dark reading mode).
- Added a **Hand tool** (`#handToolBtn`) for click-and-drag panning in any direction.
- Updated bottom info bar page number and reading progress bar dynamically on scroll.

## 8. Added Save to Favorites & `data/saved/`
- Created `data/saved/` and added a `saved_papers` SQLite table in `src/Main/app3/routes.py`.
- Added `POST /app3/api/papers/save` (copies the PDF into `data/saved/<paper_id>.pdf` and saves metadata) and `DELETE /app3/api/papers/save/{paper_id}` (removes from `saved_papers` and deletes only the copy in `data/saved/`).
- Updated `GET /app3/api/papers` and `GET /app3/pdfs/{paper_id}.pdf` so saved papers persist in **Favorites** even after new collections replace `data/pdfs/` and `data/metadata/`.
- Wired the toolbar bookmark button (`#bookmarkBtn`) in `src/Main/app3/js/app.js` with active styling in `src/Main/app3/css/style.css`.
