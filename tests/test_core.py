"""Unit tests for YouCera-LMS core data structures, models and API.

Run:  python -m pytest tests/ -v        (or)   python tests/test_core.py
"""

import os
import sys
import unittest

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from app.core.lru import LRUCache
from app.core.trie import Trie
from app.models import (CaptionSegment, Catalog, VideoFeed, extract_video_id,
                        segment_lessons)


class TestTrie(unittest.TestCase):
    def test_insert_and_exact(self):
        t = Trie()
        t.insert("Neural", "v1")
        t.insert("networks", "v1")
        self.assertTrue(t.has_word("neural"))       # case-insensitive
        self.assertIn("neural", t)
        self.assertFalse(t.has_word("neur"))         # prefix is not a word

    def test_prefix_search_ranking(self):
        t = Trie()
        for w in ["deep", "deer", "default", "desert"]:
            t.insert(w, "v1")
        words = [w for w, _ in t.search("dee")]
        self.assertEqual(words[0], "deep")           # shortest first
        self.assertIn("deer", words)
        self.assertNotIn("default", words)

    def test_doc_postings_and_removal(self):
        t = Trie()
        t.insert_document("a", ["hello", "world"])
        t.insert_document("b", ["hello"])
        self.assertEqual(sorted(t.search("hel")[0][1]), ["a", "b"])
        t.remove_document("a", ["hello", "world"])
        self.assertEqual(t.search("hel")[0][1], ["b"])
        self.assertEqual(t.size, 1)


class TestLRU(unittest.TestCase):
    def test_eviction_order(self):
        c = LRUCache(2)
        c.put("a", 1); c.put("b", 2)
        self.assertEqual(c.get("a"), 1)   # a becomes MRU -> b is LRU
        c.put("c", 3)
        self.assertIsNone(c.get("b"))
        self.assertEqual(c.get("a"), 1)
        self.assertEqual(c.get("c"), 3)

    def test_update_does_not_grow(self):
        c = LRUCache(2)
        c.put("x", 1); c.put("x", 2)
        self.assertEqual(len(c), 1)
        self.assertEqual(c.get("x"), 2)

    def test_invalid_capacity(self):
        with self.assertRaises(ValueError):
            LRUCache(0)

    def test_stats(self):
        c = LRUCache(1)
        c.put("k", 1); c.get("k"); c.get("miss")
        s = c.stats()
        self.assertEqual((s["hits"], s["misses"]), (1, 1))


class TestVideoIdExtraction(unittest.TestCase):
    def test_formats(self):
        vid = "dQw4w9WgXcQ"
        for url in [vid,
                    f"https://www.youtube.com/watch?v={vid}",
                    f"https://youtube.com/watch?app=desktop&v={vid}",
                    f"https://youtu.be/{vid}?si=abc",
                    f"https://www.youtube.com/embed/{vid}",
                    f"https://www.youtube.com/shorts/{vid}",
                    f"https://www.youtube.com/live/{vid}"]:
            self.assertEqual(extract_video_id(url), vid, url)

    def test_invalid(self):
        self.assertIsNone(extract_video_id("https://vimeo.com/12345"))
        self.assertIsNone(extract_video_id("not a url"))


class TestSegmentation(unittest.TestCase):
    def _segs(self, n, step=4.0):
        vocab = "gradient descent loss backpropagation weights activation layer training".split()
        return [CaptionSegment(start=i * step, duration=step,
                               text=f"{vocab[i % 8]} {vocab[(i+3) % 8]} here we learn more each line number {i}")
                for i in range(n)]

    def test_empty(self):
        self.assertEqual(segment_lessons([]), [])

    def test_covers_full_timeline(self):
        segs = self._segs(300)                      # ~20 min lecture
        lessons = segment_lessons(segs, target_seconds=300, max_lessons=6)
        self.assertTrue(1 <= len(lessons) <= 6)
        self.assertAlmostEqual(lessons[0].start, segs[0].start)
        self.assertGreaterEqual(lessons[-1].end, segs[-1].start)
        # contiguous & ordered partitions of caption indices
        self.assertEqual(lessons[0].segment_from, 0)
        for prev, nxt in zip(lessons, lessons[1:]):
            self.assertEqual(prev.segment_to, nxt.segment_from)
        self.assertEqual(lessons[-1].segment_to, len(segs))


class TestCatalog(unittest.TestCase):
    def test_add_get_delete_search(self):
        cat = Catalog()
        f = VideoFeed(video_id="abc123def45", url="u", title="Deep Learning Intro",
                      channel="Andrej")
        cat.add(f)
        self.assertIs(cat.get("abc123def45"), f)
        hits = cat.search_ids("deep")
        self.assertEqual(hits, ["abc123def45"])
        self.assertEqual(cat.search_ids("nonexistent"), [])
        self.assertTrue(cat.delete("abc123def45"))
        self.assertIsNone(cat.get("abc123def45"))
        self.assertEqual(cat.search_ids("deep"), [])

    def test_persistence_roundtrip(self):
        import tempfile
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, "feeds.jsonl")
            c1 = Catalog(p)
            feed = VideoFeed(video_id="vid1", url="u", title="Quantum Basics",
                             channel="QCh", segments=[CaptionSegment(0, 2, "hello world")])
            c1.add(feed)
            c2 = Catalog(p)
            self.assertIsNotNone(c2.get("vid1"))
            self.assertEqual(c2.get("vid1").title, "Quantum Basics")
            self.assertEqual(len(c2.get("vid1").segments), 1)


if __name__ == "__main__":
    unittest.main(verbosity=2)
