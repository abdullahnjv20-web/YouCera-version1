"""
Transcript service.

Pipeline for one video:
  1. LRU cache check (O(1)) — skip the network entirely on re-fetch.
  2. youtube-transcript-api (fast, returns timed segments).
  3. Fallback: yt-dlp subtitle extraction (handles some videos the quick API
     cannot reach), converting VTT -> CaptionSegment.
  4. Binary merge cleanup: drop duplicate/overlapping caption lines using a
     two-pointer sweep over time-sorted segments — O(n) after the O(n log n)
     sort that YouTube already gives us (segments arrive sorted, so in
     practice this is linear).
"""

from __future__ import annotations

import asyncio
import html
import re
from typing import List, Optional, Tuple

from app.core.lru import LRUCache
from app.models import CaptionSegment

# Memoize up to 64 fetched transcripts; each entry is the segment list.
TRANSCRIPT_CACHE = LRUCache(capacity=64)


class TranscriptError(Exception):
    """Raised when no caption track exists or fetching failed."""


def _dedupe_merge(segments: List[CaptionSegment]) -> List[CaptionSegment]:
    """Two-pointer sweep removing exact-duplicate and fully-overlapped lines
    (auto-captions often repeat text across adjacent cues)."""
    if not segments:
        return []
    segments.sort(key=lambda s: (s.start, -(s.duration)))  # O(n log n) safety
    out: List[CaptionSegment] = [segments[0]]
    for cur in segments[1:]:                                # single forward pass
        prev = out[-1]
        if cur.text == prev.text and cur.start < prev.start + prev.duration:
            continue                                        # duplicate cue
        if cur.start < prev.start:
            continue                                        # overlapping older cue
        out.append(cur)
    return out


def _parse_vtt(text: str) -> List[CaptionSegment]:
    """Minimal WebVTT parser: timestamp line + following cue text."""
    ts = re.compile(r"(\d+):(\d{2}):(\d{2})[.,](\d{3})")
    segs: List[CaptionSegment] = []
    blocks = re.split(r"\n\n+", text)
    for block in blocks:
        lines = [l.strip() for l in block.splitlines() if l.strip()]
        stamp_line = next((l for l in lines if "-->" in l), None)
        if not stamp_line:
            continue
        m = ts.findall(stamp_line)
        if len(m) < 1:
            continue

        def secs(t: Tuple[str, str, str, str]) -> float:
            h, mi, s, ms = map(int, t)
            return h * 3600 + mi * 60 + s + ms / 1000.0

        start = secs(m[0])
        end = secs(m[1]) if len(m) > 1 else start + 2.0
        body = " ".join(l for l in lines if "-->" not in l and not l.isdigit())
        body = html.unescape(re.sub(r"<[^>]+>", "", body)).strip()
        if body:
            segs.append(CaptionSegment(start=start, duration=max(0.2, end - start), text=body))
    return segs


def _fetch_youtube_api(video_id: str) -> List[CaptionSegment]:
    from youtube_transcript_api import YouTubeTranscriptApi

    data = YouTubeTranscriptApi().fetch(video_id, languages=["en", "en-US", "en-GB"])
    raw = getattr(data, "raw", None)
    if raw is not None:  # v1.x returns a TranscriptList with .snippets per snippet
        segs = []
        for snip in raw:
            segs.append(CaptionSegment(
                start=float(snip["start"]),
                duration=float(snip.get("duration", 2.0)),
                text=html.unescape(snip["text"]).strip(),
            ))
        return segs
    return [CaptionSegment(start=float(s["start"]), duration=float(s.get("duration", 2.0)),
                           text=html.unescape(s["text"]).strip()) for s in data]


def _fetch_ytdlp(video_id: str) -> List[CaptionSegment]:
    import yt_dlp

    opts = {"skip_download": True, "writesubtitles": True, "writeautomaticsub": True,
            "subtitleslangs": ["en.*", "en"], "quiet": True, "no_warnings": True}
    with yt_dlp.YoutubeDL(opts) as ydl:
        info = ydl.extract_info(f"https://www.youtube.com/watch?v={video_id}", download=False)
        subs = info.get("subtitles") or {}
        auto = info.get("automatic_captions") or {}
        track = None
        for pool in (subs, auto):
            for lang, formats in pool.items():
                if lang.startswith("en"):
                    track = next((f for f in formats if f.get("ext") in ("vtt", "srv3")), formats[0])
                    break
            if track:
                break
        if not track:
            raise TranscriptError("No English caption track found via yt-dlp.")
        import urllib.request
        with urllib.request.urlopen(track["url"], timeout=30) as r:
            payload = r.read().decode("utf-8", errors="replace")
    return _parse_vtt(payload)


async def get_transcript(video_id: str) -> List[CaptionSegment]:
    """Return cleaned, time-sorted caption segments. Cached by video id."""
    cached = TRANSCRIPT_CACHE.get(video_id)
    if cached is not None:
        return cached

    segs: Optional[List[CaptionSegment]] = None
    err: Optional[Exception] = None
    try:
        segs = await asyncio.to_thread(_fetch_youtube_api, video_id)
    except Exception as e:  # noqa: BLE001 — fall through to yt-dlp
        err = e
    if not segs:
        try:
            segs = await asyncio.to_thread(_fetch_ytdlp, video_id)
        except Exception as e2:  # noqa: BLE001
            if err is None:
                err = e2

    if not segs:
        msg = str(err) if err else "No captions available."
        if "disabled" in msg.lower() or "no subtitles" in msg.lower() or "available" in msg.lower():
            raise TranscriptError(msg)
        raise TranscriptError(msg)

    cleaned = _dedupe_merge([s for s in segs if s.text])
    TRANSCRIPT_CACHE.put(video_id, cleaned)
    return cleaned


def cache_stats() -> dict:
    return TRANSCRIPT_CACHE.stats()
