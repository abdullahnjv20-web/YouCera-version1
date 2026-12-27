"""
Feeding pipeline: turn a YouTube URL into a full course record.

Flow:  validate URL -> create VideoFeed(pending) -> enqueue on the heap-based
PriorityQueue -> background worker fetches metadata + transcript, runs the DP
lesson segmenter, indexes words in the Trie, marks the feed READY.

The API returns immediately; the UI polls /api/videos/{id} until ready.
"""

from __future__ import annotations

import asyncio
import logging
from typing import Optional

from app.core.pqueue import PriorityQueue
from app.models import Catalog, FeedStatus, VideoFeed, extract_video_id, segment_lessons
from app.services.transcripts import TranscriptError, get_transcript

log = logging.getLogger("youcera.feed")


def _fetch_metadata(video_id: str) -> dict:
    """Title/channel/duration via yt-dlp's lightweight info extractor."""
    import yt_dlp

    opts = {"quiet": True, "no_warnings": True, "skip_download": True}
    with yt_dlp.YoutubeDL(opts) as ydl:
        info = ydl.extract_info(f"https://www.youtube.com/watch?v={video_id}", download=False)
    return {
        "title": info.get("title") or "Untitled",
        "channel": info.get("uploader") or info.get("channel") or "Unknown channel",
        "description": (info.get("description") or "")[:1500],
        "duration": float(info.get("duration") or 0),
    }


class FeedProcessor:
    """Owns the job queue and one worker coroutine draining it."""

    def __init__(self, catalog: Catalog) -> None:
        self.catalog = catalog
        self.queue = PriorityQueue()
        self._worker: Optional[asyncio.Task] = None

    async def start(self) -> None:
        if self._worker is None:
            self._worker = asyncio.create_task(self._run(), name="feed-worker")

    async def stop(self) -> None:
        if self._worker:
            self._worker.cancel()
            try:
                await self._worker
            except asyncio.CancelledError:
                pass
            self._worker = None

    # ------------------------------------------------------------------ submit
    async def submit(self, url_or_id: str) -> tuple[VideoFeed, Optional[str]]:
        """Validate + enqueue. Returns (feed, error). Duplicate feeds re-queue."""
        video_id = extract_video_id(url_or_id)
        if not video_id:
            return None, "That doesn't look like a YouTube URL or video id."

        existing = self.catalog.get(video_id)
        if existing and existing.status in (FeedStatus.READY, FeedStatus.FETCHING):
            return existing, None  # already ingested — idempotent feeding

        feed = existing or VideoFeed(video_id=video_id, url=url_or_id.strip())
        feed.status = FeedStatus.PENDING
        feed.error = ""
        if not existing:
            self.catalog.add(feed)
        priority = 1 if existing else 3  # re-feeds jump the line
        await self.queue.put({"video_id": video_id}, priority=priority)
        return feed, None

    # ------------------------------------------------------------------- drain
    async def _run(self) -> None:
        while True:
            job = await self.queue.get()          # blocks when idle (event-driven)
            try:
                await self.process(job["payload"]["video_id"])
            except Exception:                      # noqa: BLE001 — never kill worker
                log.exception("feed job failed for %s", job["payload"]["video_id"])

    async def process(self, video_id: str) -> None:
        feed = self.catalog.get(video_id)
        if not feed:
            return
        feed.status = FeedStatus.FETCHING
        try:
            meta = await asyncio.to_thread(_fetch_metadata, video_id)
            feed.title = meta["title"]
            feed.channel = meta["channel"]
            feed.description = meta["description"]
            feed.duration = meta["duration"] or feed.duration
            feed.thumbnail = f"https://i.ytimg.com/vi/{video_id}/hqdefault.jpg"

            try:
                segments = await get_transcript(video_id)
            except TranscriptError as te:
                feed.status = FeedStatus.NO_CAPTIONS
                feed.error = str(te)[:300]
                self.catalog._save()
                return

            feed.segments = segments
            feed.lessons = segment_lessons(segments)
            self.catalog.index_transcript(video_id)   # Trie word index
            feed.status = FeedStatus.READY
            log.info("fed %s (%d segments, %d lessons)", video_id,
                     len(segments), len(feed.lessons))
        except Exception as e:                        # noqa: BLE001
            feed.status = FeedStatus.FAILED
            feed.error = str(e)[:300]
            log.warning("failed to feed %s: %s", video_id, e)
        finally:
            # Re-index title now that metadata arrived.
            self.catalog.title_trie.insert_document(
                video_id, feed.title.lower().split() + feed.channel.lower().split())
            self.catalog._save()
