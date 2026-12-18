#!/usr/bin/env python3
"""Offline tests for social-hot (no network calls)."""

import json
import os
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "scripts"))

import hot  # noqa: E402


class HelperTests(unittest.TestCase):
    def test_to_int_units(self):
        self.assertEqual(hot.to_int("434 万热度"), 4340000)
        self.assertEqual(hot.to_int("1195万"), 11950000)
        self.assertEqual(hot.to_int("1.2亿"), 120000000)
        self.assertEqual(hot.to_int("12,345"), 12345)
        self.assertEqual(hot.to_int(11834301), 11834301)
        self.assertIsNone(hot.to_int(None))
        self.assertIsNone(hot.to_int(""))

    def test_clean(self):
        self.assertEqual(hot.clean("<b>Hello</b>&amp; world"), "Hello & world")
        self.assertIsNone(hot.clean("   "))

    def test_unix_to_iso(self):
        self.assertTrue(hot.unix_to_iso(1766000000).startswith("2025-"))
        self.assertTrue(hot.unix_to_iso(1766000000000).startswith("2025-"))
        self.assertIsNone(hot.unix_to_iso(None))

    def test_extract_json_with_js_literals(self):
        text = 'prefix window.__INITIAL_STATE__={"a":undefined,"b":new Set([]),"c":new Map(),"d":"x"} tail'
        obj = hot.extract_json_after(text, "window.__INITIAL_STATE__=")
        self.assertEqual(obj, {"a": None, "b": [], "c": {}, "d": "x"})

    def test_extract_json_plain(self):
        text = 'var ytInitialData = {"x": {"y": 1}};'
        self.assertEqual(hot.extract_json_after(text, "ytInitialData"), {"x": {"y": 1}})


class AdapterParseTests(unittest.TestCase):
    def test_parse_youtube_html(self):
        yt = {
            "contents": {
                "twoColumnBrowseResultsRenderer": {
                    "tabs": [{
                        "tabRenderer": {
                            "content": {
                                "sectionListRenderer": {
                                    "contents": [{
                                        "itemSectionRenderer": {
                                            "contents": [{
                                                "shelfRenderer": {
                                                    "content": {
                                                        "expandedShelfContentsRenderer": {
                                                            "items": [{
                                                                "videoRenderer": {
                                                                    "videoId": "abc123",
                                                                    "title": {"runs": [{"text": "Trending video"}]},
                                                                    "ownerText": {"runs": [{"text": "Channel A"}]},
                                                                    "viewCountText": {"simpleText": "1.2M views"},
                                                                    "publishedTimeText": {"simpleText": "2 days ago"},
                                                                }
                                                            }]
                                                        }
                                                    }
                                                }
                                            }]
                                        }
                                    }]
                                }
                            }
                        }
                    }]
                }
            }
        }
        html_text = "<html><script>var ytInitialData = " + json.dumps(yt) + ";</script></html>"
        items = hot._parse_youtube_html(html_text, 5)
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0]["title"], "Trending video")
        self.assertEqual(items[0]["url"], "https://www.youtube.com/watch?v=abc123")
        self.assertEqual(items[0]["author"], "Channel A")

    def test_reddit_items(self):
        children = [{
            "data": {
                "title": "Post title",
                "permalink": "/r/test/comments/1/",
                "author": "someone",
                "score": 1234,
                "num_comments": 56,
                "upvote_ratio": 0.95,
                "created_utc": 1766000000,
                "selftext": "body",
            }
        }]
        items = hot._reddit_items(children, 5)
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0]["title"], "Post title")
        self.assertEqual(items[0]["heat"], 1234)
        self.assertEqual(items[0]["url"], "https://www.reddit.com/r/test/comments/1/")


class AggregationTests(unittest.TestCase):
    def test_fetch_hot_unknown_platform(self):
        with self.assertRaises(ValueError):
            hot.fetch_hot("myspace")

    def test_fetch_all_handles_failures(self):
        original = dict(hot.ADAPTERS)

        def ok(limit, region, timeout):
            return [hot.item(1, "topic", "https://example.com", heat=10)], "mock_ok"

        def boom(limit, region, timeout):
            raise hot.FetchError("mock failure")

        try:
            hot.ADAPTERS.clear()
            hot.ADAPTERS["bilibili"] = ok
            hot.ADAPTERS["threads"] = boom
            data = hot.fetch_all(limit=3, platforms=["bilibili", "threads"])
            self.assertEqual(data["summary"], {"total": 2, "ok": 1, "failed": 1})
            self.assertEqual(data["platforms"][0]["status"], "ok")
            self.assertEqual(data["platforms"][1]["status"], "failed")
            md = hot.render_all_md(data)
            self.assertIn("成功 1/2", md)
            self.assertIn("mock failure", md)
        finally:
            hot.ADAPTERS.clear()
            hot.ADAPTERS.update(original)

    def test_doctor_threads_readiness(self):
        old = os.environ.pop("THREADS_ACCESS_TOKEN", None)
        try:
            data = hot.doctor_payload()
            row = next(r for r in data["platforms"] if r["platform"] == "threads")
            self.assertFalse(row["ready"])
            os.environ["THREADS_ACCESS_TOKEN"] = "dummy"
            data = hot.doctor_payload()
            row = next(r for r in data["platforms"] if r["platform"] == "threads")
            self.assertTrue(row["ready"])
        finally:
            if old is None:
                os.environ.pop("THREADS_ACCESS_TOKEN", None)
            else:
                os.environ["THREADS_ACCESS_TOKEN"] = old


if __name__ == "__main__":
    unittest.main(verbosity=2)
