"""
Min-heap priority queue (binary heap over a dynamic array) — O(log n) push and
pop. Used by YouCera-LMS as the job scheduler for background "Feeding" tasks
(fetch metadata -> download captions -> chunk into lessons). Jobs with a lower
priority number run first; ties break FIFO via a monotonically increasing seq.

A worker coroutine blocks on asyncio.Event until a job arrives, so an empty
queue costs zero CPU (no busy polling).
"""

from __future__ import annotations

import asyncio
import heapq
import itertools
from typing import Any, Dict, List, Optional


class PriorityQueue:
    """Async-friendly min-priority task queue backed by `heapq`."""

    def __init__(self) -> None:
        self._heap: List = []
        self._counter = itertools.count()          # FIFO tiebreaker + id
        self._not_empty = asyncio.Event()
        self._jobs: Dict[int, Dict[str, Any]] = {}  # job_id -> job record

    async def put(self, payload: Dict[str, Any], priority: int = 5) -> int:
        """Enqueue a job; returns its integer job id."""
        job_id = next(self._counter)
        job = {"id": job_id, "priority": priority, "payload": payload}
        self._jobs[job_id] = job
        heapq.heappush(self._heap, (priority, job_id))
        self._not_empty.set()
        return job_id

    async def get(self) -> Dict[str, Any]:
        """Wait until a job is available, then pop the highest-priority one."""
        while not self._heap:
            self._not_empty.clear()
            await self._not_empty.wait()
        _, job_id = heapq.heappop(self._heap)
        if not self._heap:
            self._not_empty.clear()
        return self._jobs.pop(job_id)

    def snapshot(self) -> List[Dict[str, Any]]:
        """Pending jobs in priority order (for the /api/status dashboard)."""
        return [self._jobs[jid] for _, jid in sorted(self._heap)]

    def __len__(self) -> int:
        return len(self._heap)
