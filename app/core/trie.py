"""
Trie (prefix tree) for O(L) exact lookup and O(L + R) prefix search, where
L = query length and R = number of results.

Used by YouCera-LMS to index:
  * video titles / channel names  -> instant "Feeding" autocomplete
  * every distinct word in a transcript -> near-instant in-video search with
    prefix completion ("neural" also matches "networks" typed as "netw...").

Each terminal node stores the ids of documents that contain the word, so a
search returns ranked document references without scanning any transcripts.
"""

from __future__ import annotations

from typing import Dict, Iterable, List, Tuple


class _TrieNode:
    """A single character node in the trie. Uses a dict for child transitions
    (sparse — saves memory vs. a fixed 26-letter array for unicode text)."""

    __slots__ = ("children", "doc_ids", "is_terminal")

    def __init__(self) -> None:
        self.children: Dict[str, _TrieNode] = {}
        self.is_terminal: bool = False
        # Documents (video ids) whose indexed text contains this word.
        self.doc_ids: List[str] = []


class Trie:
    """Prefix tree with per-node posting lists of document ids."""

    def __init__(self) -> None:
        self.root = _TrieNode()
        self._size = 0  # number of distinct words stored

    # ------------------------------------------------------------------ CRUD
    def insert(self, word: str, doc_id: str) -> None:
        """Insert `word` associated with `doc_id`. Case-insensitive.
        Time: O(L). Idempotent per (word, doc_id) pair."""
        word = word.lower().strip()
        if not word:
            return
        node = self.root
        for ch in word:
            node = node.children.setdefault(ch, _TrieNode())
        if not node.is_terminal:
            node.is_terminal = True
            self._size += 1
        if doc_id not in node.doc_ids:
            node.doc_ids.append(doc_id)

    def insert_document(self, doc_id: str, text_tokens: Iterable[str]) -> None:
        """Index every token of a document once (deduped set — a word repeated
        500 times is stored against the node only once)."""
        for token in set(text_tokens):
            self.insert(token, doc_id)

    def remove_document(self, doc_id: str, text_tokens: Iterable[str]) -> None:
        """Remove a document's postings from all its indexed words."""
        for token in set(text_tokens):
            node = self._walk(token.lower())
            if node and node.is_terminal and doc_id in node.doc_ids:
                node.doc_ids.remove(doc_id)
                if not node.doc_ids:
                    node.is_terminal = False
                    self._size -= 1

    # ------------------------------------------------------------- Searching
    def _walk(self, prefix: str) -> "_TrieNode | None":
        node = self.root
        for ch in prefix.lower():
            node = node.children.get(ch)
            if node is None:
                return None
        return node

    def has_word(self, word: str) -> bool:
        node = self._walk(word)
        return bool(node and node.is_terminal)

    def search(self, prefix: str, limit: int = 10) -> List[Tuple[str, List[str]]]:
        """Return up to `limit` (word, doc_ids) pairs whose spelling starts
        with `prefix`, shortest words first (DFS collects them; we sort by
        length so exact/prefix-close matches rank higher)."""
        base = self._walk(prefix)
        if base is None:
            return []
        results: List[Tuple[int, str, List[str]]] = []
        stack = [(prefix.lower(), base)]
        while stack:
            path, node = stack.pop()
            if node.is_terminal:
                results.append((len(path), path, list(node.doc_ids)))
            # Push children alphabetically reversed so DFS pops 'a' first.
            for ch in sorted(node.children.keys(), reverse=True):
                stack.append((path + ch, node.children[ch]))
        results.sort(key=lambda t: (t[0], t[1]))
        return [(w, d) for _, w, d in results[:limit]]

    def completions(self, prefix: str, limit: int = 8) -> List[str]:
        """Autocomplete helper — just the words for a prefix."""
        return [w for w, _ in self.search(prefix, limit)]

    @property
    def size(self) -> int:
        return self._size

    def __contains__(self, word: str) -> bool:
        return self.has_word(word)
