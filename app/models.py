"""
Domain models + the in-memory catalog for YouCera-LMS.

Data-structure notes
--------------------
* Catalog lookups are hash-map based: O(1) by video id, plus secondary
  indexes (channel -> videos, playlist -> ordered videos).
* A Trie indexes titles/channels/transcript words for prefix search.
* "Most recent feeds" is a bounded deque (O(1) push/pop at both ends).
* Lesson segmentation uses dynamic programming (see `segment_lessons`).
"""

from __future__ import annotations

import json
import re
import time
from collections import deque
from dataclasses import asdict, dataclass, field
from enum import Enum
from pathlib import Path
from typing import Dict, List, Optional

from app.core.trie import Trie

# ---------------------------------------------------------------------------
# YouTube helpers
# ---------------------------------------------------------------------------
_VIDEO_ID_RE = re.compile(
    r"(?:youtube(?:-nocookie)?\.com/(?:watch\?(?:.*&)?v=|embed/|shorts/|live/)"
    r"|youtu\.be/)([A-Za-z0-9_-]{11})"
)


def extract_video_id(url_or_id: str) -> Optional[str]:
    """Accept a bare 11-char id or any watch/shorts/embed/live/youtu.be URL."""
    s = url_or_id.strip()
    if re.fullmatch(r"[A-Za-z0-9_-]{11}", s):
        return s
    m = _VIDEO_ID_RE.search(s)
    return m.group(1) if m else None


_WORD_RE = re.compile(r"[A-Za-z][A-Za-z'’-]+")


def tokenize(text: str) -> List[str]:
    """Lowercased word tokens used for trie indexing / DP scoring."""
    return [w.lower() for w in _WORD_RE.findall(text)]


# ---------------------------------------------------------------------------
# Models
# ---------------------------------------------------------------------------
class FeedStatus(str, Enum):
    PENDING = "pending"        # queued, worker not started
    FETCHING = "fetching"      # metadata / captions in flight
    READY = "ready"            # transcript ingested, lessons built
    NO_CAPTIONS = "no_captions"  # video exists but has no caption track
    FAILED = "failed"          # bad URL / private / network error


@dataclass(slots=True)
class CaptionSegment:
    """One timed caption line — the atomic unit of the Transcription view."""
    start: float
    duration: float
    text: str

    @property
    def end(self) -> float:
        return self.start + self.duration


@dataclass(slots=True)
class Lesson:
    """Coursera-style module: a contiguous time range of the video."""
    index: int
    title: str
    start: float
    end: float
    summary: str = ""          # first ~2 sentences of the chunk
    segment_from: int = 0      # inclusive caption index
    segment_to: int = 0        # exclusive caption index


@dataclass(slots=True)
class VideoFeed:
    """A 'fed' YouTube lecture. This is the central record of the platform."""
    video_id: str
    url: str
    title: str = "Untitled"
    channel: str = ""
    description: str = ""
    duration: float = 0.0
    thumbnail: str = ""
    language: str = "en"
    status: FeedStatus = FeedStatus.PENDING
    error: str = ""
    fed_at: float = field(default_factory=time.time)
    segments: List[CaptionSegment] = field(default_factory=list)
    lessons: List[Lesson] = field(default_factory=list)
    tags: List[str] = field(default_factory=list)

    def to_public_dict(self) -> dict:
        """Card-friendly projection (no transcript payload)."""
        d = asdict(self)
        d["status"] = self.status.value
        d.pop("segments")
        d["lesson_count"] = len(self.lessons)
        d["segment_count"] = len(self.segments)
        d["word_count"] = sum(len(tokenize(s.text)) for s in self.segments)
        return d

    def to_full_dict(self) -> dict:
        d = asdict(self)
        d["status"] = self.status.value
        return d


# ---------------------------------------------------------------------------
# Lesson segmentation — dynamic programming
# ---------------------------------------------------------------------------
_STOPWORDS = set(
    "the a an and or but if then so that this those these i you he she it we they"
    " of in on at to for with from by as is are was were be been being do does did"
    " have has had will would can could should may might not no yes just about".split()
)


def segment_lessons(segments: List[CaptionSegment], target_seconds: float = 300.0,
                    max_lessons: int = 8) -> List[Lesson]:
    """Split a caption stream into Coursera-like modules using DP.

    Cost model per chunk [i, j):
        duration_penalty = |chunk_len - target| * 1.0   (keep modules ~5 min)
        topic_bonus      = unique non-stopword density  (reward coherent chunks)
    We minimize total cost with f[j] = min over i { f[i] + cost(i, j) },
    which is O(n^2) in the number of caption segments — fine for lecture
    lengths (n up to a few thousand) and vastly better than brute-force
    enumeration of all 2^n partitions.
    """
    n = len(segments)
    if n == 0:
        return []

    # Prefix sums for O(1) chunk-duration queries.
    starts = [s.start for s in segments]
    ends = [s.start + s.duration for s in segments]

    def chunk_cost(i: int, j: int) -> float:
        length = ends[j - 1] - starts[i]
        if length <= 0:
            return float("inf")
        text = " ".join(segments[k].text for k in range(i, j))
        words = tokenize(text)
        if not words:
            return float("inf")
        meaningful = [w for w in words if w not in _STOPWORDS]
        density = len(set(meaningful)) / max(1, len(words))  # 0..1 coherence
        penalty = abs(length - target_seconds) / target_seconds
        return penalty + (1.0 - density)

    INF = float("inf")
    f = [INF] * (n + 1)
    parent = [0] * (n + 1)
    f[0] = 0.0
    for j in range(1, n + 1):
        # Only consider starts that keep chunks within 3x target duration.
        lo = j - 1
        while lo > 0 and (ends[j - 1] - starts[lo - 1]) <= target_seconds * 3:
            lo -= 1
        for i in range(max(0, lo), j):
            c = f[i] + chunk_cost(i, j)
            if c < f[j]:
                f[j] = c
                parent[j] = i

    # Walk parents backwards to recover boundaries.
    bounds: List[List[int]] = []
    j = n
    while j > 0:
        i = parent[j]
        bounds.append([i, j])
        j = i
    bounds.reverse()

    # If DP produced too many tiny lessons, greedily merge adjacent pairs
    # (smallest combined boundary first) until we respect max_lessons.
    while len(bounds) > max_lessons:
        best = min(range(len(bounds) - 1),
                   key=lambda k: (ends[bounds[k][1] - 1] - starts[bounds[k][0]])
                               + (ends[bounds[k + 1][1] - 1] - starts[bounds[k + 1][0]]))
        bounds[best][1] = bounds[best + 1][1]
        del bounds[best + 1]

    lessons: List[Lesson] = []
    for idx, (i, j) in enumerate(bounds, start=1):
        chunk_text = " ".join(segments[k].text for k in range(i, j)).strip()
        summary = _first_sentences(chunk_text, 2)
        lessons.append(Lesson(
            index=idx,
            title=_title_from(summary, idx),
            start=starts[i],
            end=ends[j - 1],
            summary=summary,
            segment_from=i,
            segment_to=j,
        ))
    return lessons


def _first_sentences(text: str, count: int) -> str:
    parts = re.split(r"(?<=[.?!])\s+", text)
    out = " ".join(parts[:count]).strip()
    return (out[:280] + "…") if len(out) > 280 else (out or text[:160])


def _title_from(summary: str, idx: int) -> str:
    words = [w for w in re.split(r"\s+", summary) if w.isalpha() or w.endswith(".")][:6]
    guess = " ".join(w.strip(".").capitalize() for w in words if w.lower() not in _STOPWORDS)
    return (guess[:60] or f"Module {idx}") if guess else f"Module {idx}"


# ---------------------------------------------------------------------------
# Catalog
# ---------------------------------------------------------------------------
class Catalog:
    """In-memory course catalog with hash indexes, a trie search index and a
    bounded recency deque. Persists to JSONL on every mutation (cheap because
    feeds are modest; keeps data across restarts)."""

    def __init__(self, persist_path=None) -> None:
        self.videos: Dict[str, VideoFeed] = {}                 # primary index
        self.by_channel: Dict[str, set] = {}                   # channel -> ids
        self.recent: deque = deque(maxlen=50)                  # newest feed ids
        self.title_trie = Trie()                               # title/channel index
        self.transcript_trie = Trie()                          # word -> video ids
        self.persist_path = Path(persist_path) if persist_path else None
        if self.persist_path and self.persist_path.exists():
            self._load(self.persist_path)

    # -------------------------------------------------------------- mutations
    def add(self, feed: VideoFeed) -> VideoFeed:
        self.videos[feed.video_id] = feed
        self.by_channel.setdefault(feed.channel or "Unknown", set()).add(feed.video_id)
        self.recent.appendleft(feed.video_id)
        self.title_trie.insert_document(feed.video_id, tokenize(f"{feed.title} {feed.channel}"))
        self._save()
        return feed

    def index_transcript(self, video_id: str) -> int:
        feed = self.videos.get(video_id)
        if not feed:
            return 0
        words = [w for s in feed.segments for w in tokenize(s.text)]
        self.transcript_trie.insert_document(video_id, words)
        return len(words)

    def get(self, video_id: str) -> Optional[VideoFeed]:
        return self.videos.get(video_id)

    def delete(self, video_id: str) -> bool:
        feed = self.videos.pop(video_id, None)
        if not feed:
            return False
        self.title_trie.remove_document(video_id, tokenize(f"{feed.title} {feed.channel}"))
        ids = self.by_channel.get(feed.channel or "Unknown")
        if ids:
            ids.discard(video_id)
        while video_id in self.recent:
            self.recent.remove(video_id)
        self._save()
        return True

    # --------------------------------------------------------------- searching
    def search_ids(self, query: str, limit: int = 20) -> List[str]:
        """Multi-word prefix search across titles/channels. Each query token is
        resolved through the trie (O(L)); documents are ranked by how many of
        the tokens they match (intersection via hash sets)."""
        tokens = tokenize(query)
        if not tokens:
            return []
        postings = []
        for tok in tokens:
            ids = set()
            for _, doc_ids in self.title_trie.search(tok, limit=limit):
                ids.update(doc_ids)
            postings.append(ids)

        def sort_key(vid: str):
            score = sum(vid in p for p in postings)
            fed = self.videos[vid].fed_at if vid in self.videos else 0.0
            return (-score, -fed)

        return sorted(set().union(*postings), key=sort_key)[:limit]

    def search_titles(self, prefix: str, limit: int = 8) -> List[dict]:
        hits = []
        seen = set()
        for _, doc_ids in self.title_trie.search(prefix, limit=limit):
            for vid in doc_ids:
                if vid not in seen and vid in self.videos:
                    seen.add(vid)
                    hits.append(self.videos[vid].to_public_dict())
        return hits[:limit]

    def list_videos(self, status: Optional[str] = None) -> List[VideoFeed]:
        order = list(self.recent) + [v for v in self.videos if v not in set(self.recent)]
        out = [self.videos[v] for v in order if v in self.videos]
        if status:
            out = [f for f in out if f.status.value == status]
        return out

    # ------------------------------------------------------------ persistence
    def _save(self) -> None:
        if not self.persist_path:
            return
        rows = [json.dumps(v.to_full_dict(), default=str) for v in self.videos.values()]
        tmp = self.persist_path.with_suffix(".tmp")
        tmp.write_text("\n".join(rows), encoding="utf-8")
        tmp.replace(self.persist_path)  # atomic rename

    def _load(self, path: Path) -> None:
        for line in path.read_text(encoding="utf-8").splitlines():
            if not line.strip():
                continue
            d = json.loads(line)
            d["status"] = FeedStatus(d.get("status", "pending"))
            segs = [CaptionSegment(**s) for s in d.pop("segments", [])]
            lessons = [Lesson(**l) for l in d.pop("lessons", [])]
            feed = VideoFeed(**d)
            feed.segments = segs
            feed.lessons = lessons
            self.add_quiet(feed)
            if feed.status == FeedStatus.READY:
                self.index_transcript(feed.video_id)

    def add_quiet(self, feed: VideoFeed) -> None:
        """Add without rewriting the persistence file (used during load)."""
        self.videos[feed.video_id] = feed
        self.by_channel.setdefault(feed.channel or "Unknown", set()).add(feed.video_id)
        self.recent.appendleft(feed.video_id)
        self.title_trie.insert_document(feed.video_id, tokenize(f"{feed.title} {feed.channel}"))
