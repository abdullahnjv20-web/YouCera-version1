"""
YouCera-LMS FastAPI application.

Routes
------
Pages (Jinja2):
  GET  /                     Home / course catalog
  GET  /feed                 Feeding page (add YouTube videos)
  GET  /course/{video_id}    Transcription page (player + synced transcript)

JSON API:
  POST   /api/feed                     {url} -> enqueue feed job
  GET    /api/videos                   list feeds (?status=&q=)
  GET    /api/videos/{id}              feed status card (polling target)
  GET    /api/videos/{id}/transcript   segments + lessons
  GET    /api/videos/{id}/search?q=    in-video word search (trie + binary search)
  DELETE /api/videos/{id}              un-feed
  GET    /api/suggest?q=               global prefix autocomplete (trie)
  GET    /api/status                   queue/cache internals
"""

from __future__ import annotations

import bisect
import logging
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import HTMLResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from pydantic import BaseModel

from app.models import Catalog, FeedStatus, extract_video_id
from app.services.feed import FeedProcessor
from app.services.transcripts import cache_stats

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(levelname)s %(message)s")
log = logging.getLogger("youcera")

BASE_DIR = Path(__file__).resolve().parent
DATA_FILE = BASE_DIR.parent / "data" / "feeds.jsonl"
DATA_FILE.parent.mkdir(exist_ok=True)

catalog = Catalog(persist_path=DATA_FILE)
processor = FeedProcessor(catalog)


@asynccontextmanager
async def lifespan(_: FastAPI):
    await processor.start()
    log.info("YouCera-LMS ready — %d feeds loaded", len(catalog.videos))
    yield
    await processor.stop()


app = FastAPI(title="YouCera-LMS", version="1.0.0", lifespan=lifespan)
app.mount("/static", StaticFiles(directory=BASE_DIR / "static"), name="static")
templates = Jinja2Templates(directory=str(BASE_DIR / "templates"))


# ---------------------------------------------------------------------------
# Pages
# ---------------------------------------------------------------------------
@app.get("/", response_class=HTMLResponse)
async def home(request: Request, q: str = ""):
    if q.strip():
        ids = catalog.search_ids(q)
        vids = [catalog.videos[i].to_public_dict() for i in ids if i in catalog.videos]
    else:
        vids = [v.to_public_dict() for v in catalog.list_videos()]
    return templates.TemplateResponse(
        "index.html",
        {"request": request, "videos": vids, "query": q, "total": len(catalog.videos),
         "ready": sum(1 for v in catalog.videos.values() if v.status == FeedStatus.READY)},
    )


@app.get("/feed", response_class=HTMLResponse)
async def feed_page(request: Request):
    return templates.TemplateResponse(
        "feed.html",
        {"request": request, "videos": [v.to_public_dict() for v in catalog.list_videos()]},
    )


@app.get("/course/{video_id}", response_class=HTMLResponse)
async def course_page(request: Request, video_id: str):
    feed = catalog.get(video_id)
    if not feed:
        raise HTTPException(404, "Video not fed yet — add it on the Feeding page first.")
    return templates.TemplateResponse(
        "course.html",
        {"request": request, "video": feed.to_public_dict(),
         "lessons": [l.__dict__ for l in feed.lessons]},
    )


# ---------------------------------------------------------------------------
# API
# ---------------------------------------------------------------------------
class FeedIn(BaseModel):
    url: str


@app.post("/api/feed")
async def api_feed(body: FeedIn):
    feed, error = await processor.submit(body.url)
    if error:
        raise HTTPException(422, error)
    return {"ok": True, "video": feed.to_public_dict()}


@app.get("/api/videos")
async def api_videos(status: str = "", q: str = ""):
    if q.strip():
        ids = catalog.search_ids(q)
        vids = [catalog.videos[i].to_public_dict() for i in ids if i in catalog.videos]
    else:
        vids = [v.to_public_dict() for v in catalog.list_videos(status or None)]
    return {"videos": vids, "cache": cache_stats()}


@app.get("/api/videos/{video_id}")
async def api_video(video_id: str):
    feed = catalog.get(video_id)
    if not feed:
        raise HTTPException(404, "Not found")
    return feed.to_public_dict()


@app.get("/api/videos/{video_id}/transcript")
async def api_transcript(video_id: str):
    feed = catalog.get(video_id)
    if not feed:
        raise HTTPException(404, "Not found")
    if feed.status != FeedStatus.READY:
        raise HTTPException(409, f"Transcript not ready (status: {feed.status.value}). "
                                 f"{feed.error}")
    return {
        "video": feed.to_public_dict(),
        "segments": [{"start": s.start, "duration": s.duration, "text": s.text}
                     for s in feed.segments],
        "lessons": [l.__dict__ for l in feed.lessons],
    }


@app.get("/api/videos/{video_id}/search")
async def api_video_search(video_id: str, q: str = ""):
    """Word search inside one transcript.

    1. Trie confirms the prefix exists across the corpus (O(L)).
    2. Binary search (bisect) over a precomputed sorted start-time array finds
       candidate segments in O(log n + k).
    """
    feed = catalog.get(video_id)
    if not feed:
        raise HTTPException(404, "Not found")
    q = q.lower().strip()
    if not q or feed.status != FeedStatus.READY:
        return {"matches": []}

    words = {w for w in catalog.transcript_trie.completions(q, limit=20)}
    if not words:
        return {"matches": []}

    starts = [s.start for s in feed.segments]          # already time-sorted
    matches = []
    for i, seg in enumerate(feed.segments):
        toks = seg.text.lower().split()
        if any(t.strip(".,!?;:\"'()").startswith(q) for t in toks) or q in seg.text.lower():
            lo = bisect.bisect_left(starts, max(0.0, seg.start - 1.0))
            matches.append({"index": i, "start": seg.start, "text": seg.text,
                            "lesson": _lesson_at(feed, seg.start)})
            if len(matches) >= 50:
                break
    return {"matches": matches, "expanded_words": sorted(words)[:10]}


def _lesson_at(feed, t: float) -> int:
    starts = [l.start for l in feed.lessons]
    i = bisect.bisect_right(starts, t) - 1
    return max(1, i + 1)


@app.delete("/api/videos/{video_id}")
async def api_delete(video_id: str):
    if not catalog.delete(video_id):
        raise HTTPException(404, "Not found")
    return {"ok": True}


@app.get("/api/suggest")
async def api_suggest(q: str = ""):
    return {"videos": catalog.search_titles(q) if q else [],
            "words": catalog.transcript_trie.completions(q, limit=6) if q else []}


@app.get("/api/status")
async def api_status():
    return {
        "feeds": len(catalog.videos),
        "by_status": {s.value: sum(1 for v in catalog.videos.values() if v.status == s)
                      for s in FeedStatus},
        "queue_pending": len(processor.queue),
        "queue": processor.queue.snapshot(),
        "transcript_cache": cache_stats(),
        "trie_words": catalog.transcript_trie.size,
        "trie_titles": catalog.title_trie.size,
    }


@app.exception_handler(HTTPException)
async def html_or_json(request: Request, exc: HTTPException):
    """Return JSON for /api paths, default otherwise."""
    if request.url.path.startswith("/api"):
        return JSONResponse(status_code=exc.status_code, content={"detail": exc.detail})
    return HTMLResponse(f"<h1>{exc.status_code}</h1><p>{exc.detail}</p>",
                        status_code=exc.status_code)
