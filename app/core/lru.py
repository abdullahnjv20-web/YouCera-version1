"""
LRU (Least Recently Used) cache with O(1) get/put, built from a doubly-linked
list + hash map — the classic pairing:

  * Hash map  -> O(1) node lookup by key
  * DLL       -> O(1) recency reorder (move-to-front) and eviction (pop tail)

Used by YouCera-LMS to memoize expensive transcript fetches from YouTube so
repeated visits to the Transcription page never hit the network again.
"""

from __future__ import annotations

from typing import Any, Optional


class _DLLNode:
    """Doubly-linked list node holding one cache entry."""

    __slots__ = ("key", "value", "prev", "next")

    def __init__(self, key: str = "", value: Any = None) -> None:
        self.key = key
        self.value = value
        self.prev: Optional["_DLLNode"] = None
        self.next: Optional["_DLLNode"] = None


class LRUCache:
    """Fixed-capacity LRU cache. Evicts the least-recently-used entry when full.

    >>> c = LRUCache(2)
    >>> c.put("a", 1); c.put("b", 2)
    >>> c.get("a")            # 'a' becomes most-recent; 'b' is now LRU
    1
    >>> c.put("c", 3)         # evicts 'b'
    >>> c.get("b") is None
    True
    """

    def __init__(self, capacity: int) -> None:
        if capacity <= 0:
            raise ValueError("LRUCache capacity must be > 0")
        self.capacity = capacity
        self.map: dict[str, _DLLNode] = {}
        # Sentinel head/tail avoid all edge-case null checks in the DLL.
        self.head = _DLLNode()  # head.next == most recently used
        self.tail = _DLLNode()  # tail.prev == least recently used
        self.head.next = self.tail
        self.tail.prev = self.head
        self.hits = 0
        self.misses = 0

    # ------------------------------------------------------------- internals
    def _remove(self, node: _DLLNode) -> None:
        node.prev.next = node.next
        node.next.prev = node.prev

    def _add_front(self, node: _DLLNode) -> None:
        node.prev = self.head
        node.next = self.head.next
        self.head.next.prev = node
        self.head.next = node

    # -------------------------------------------------------------- public API
    def get(self, key: str) -> Optional[Any]:
        node = self.map.get(key)
        if node is None:
            self.misses += 1
            return None
        self.hits += 1
        self._remove(node)          # mark as most-recently-used
        self._add_front(node)
        return node.value

    def put(self, key: str, value: Any) -> None:
        node = self.map.get(key)
        if node:
            node.value = value
            self._remove(node)
            self._add_front(node)
            return
        if len(self.map) >= self.capacity:
            lru = self.tail.prev               # evict least recently used
            self._remove(lru)
            del self.map[lru.key]
        node = _DLLNode(key, value)
        self.map[key] = node
        self._add_front(node)

    def __contains__(self, key: str) -> bool:
        return key in self.map

    def __len__(self) -> int:
        return len(self.map)

    def stats(self) -> dict:
        total = self.hits + self.misses
        return {
            "capacity": self.capacity,
            "size": len(self.map),
            "hits": self.hits,
            "misses": self.misses,
            "hit_rate": round(self.hits / total, 3) if total else 0.0,
        }
