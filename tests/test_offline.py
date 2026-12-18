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


class AdapterFixtureTests(unittest.TestCase):
    """Each adapter is exercised with a mocked transport payload (no network)."""

    def test_bilibili(self):
        from unittest.mock import patch
        payload = {"code": 0, "data": {"list": [{
            "bvid": "BV1test", "title": "t", "desc": "d",
            "owner": {"name": "up"}, "pubdate": 1766000000,
            "stat": {"view": 100, "like": 5, "reply": 2, "share": 1, "favorite": 3},
        }]}}
        with patch.object(hot, "http_json", return_value=payload):
            items, backend = hot.hot_bilibili(5, "US", 5)
        self.assertEqual(backend, "bilibili_popular_api")
        self.assertEqual(items[0]["url"], "https://www.bilibili.com/video/BV1test/")
        self.assertEqual(items[0]["metrics"]["likes"], 5)

    def test_douyin(self):
        from unittest.mock import patch
        payload = {"data": {"word_list": [
            {"word": "w1", "hot_value": 123, "sentence_id": "s1", "position": 1},
        ]}}
        with patch.object(hot, "http_json", return_value=payload):
            items, _ = hot.hot_douyin(5, "US", 5)
        self.assertEqual(items[0]["title"], "w1")
        self.assertEqual(items[0]["heat"], 123)

    def test_weibo_skips_ads(self):
        from unittest.mock import patch
        payload = {"data": {"band_list": [
            {"word": "ad", "is_ad": 1},
            {"word": "w1", "raw_hot": 99, "realpos": 2},
        ]}}
        with patch.object(hot, "http_json", return_value=payload):
            items, _ = hot.hot_weibo(5, "US", 5)
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0]["title"], "w1")

    def test_zhihu(self):
        from unittest.mock import patch
        payload = {"data": [{"target": {
            "id": "1", "title": "q", "url": "https://api.zhihu.com/questions/1",
            "answer_count": 5, "follower_count": 6,
        }, "detail_text": "100 万热度"}]}
        with patch.object(hot, "http_json", return_value=payload):
            items, _ = hot.hot_zhihu(5, "US", 5)
        self.assertEqual(items[0]["url"], "https://www.zhihu.com/question/1")
        self.assertEqual(items[0]["heat"], 1000000)

    def test_xiaohongshu_js_state(self):
        from unittest.mock import patch
        html_text = ('<script>window.__INITIAL_STATE__={"trends":{"keywords":['
                     '{"query":"k","queryId":"qid","searchUv":5,"noteCount":2}]},'
                     '"x":undefined}</script>')
        with patch.object(hot, "http_text", return_value=html_text):
            items, _ = hot.hot_xiaohongshu(5, "US", 5)
        self.assertEqual(items[0]["title"], "k")
        self.assertEqual(items[0]["metrics"]["search_users"], 5)

    def test_kuaishou(self):
        from unittest.mock import patch
        body = json.dumps({"data": {"visionHotRank": {"items": [
            {"rank": 1, "name": "k1", "hotValue": "1195万", "photoIds": ["p1"]},
        ]}}}).encode()
        with patch.object(hot, "http_request", return_value=(200, body, {})):
            items, _ = hot.hot_kuaishou(5, "US", 5)
        self.assertEqual(items[0]["title"], "k1")
        self.assertEqual(items[0]["heat"], 11950000)
        self.assertEqual(items[0]["url"], "https://www.kuaishou.com/short-video/p1")

    def test_wechat(self):
        from unittest.mock import patch
        html_text = '<a href="https://mp.weixin.qq.com/s?x=1&amp;y=2">Title</a>'
        with patch.object(hot, "http_text", return_value=html_text):
            items, _ = hot.hot_wechat(5, "US", 5)
        self.assertEqual(items[0]["title"], "Title")
        self.assertEqual(items[0]["url"], "https://mp.weixin.qq.com/s?x=1&y=2")

    def test_x_fxtwitter(self):
        from unittest.mock import patch
        payload = {"trends": [{"name": "Topic", "context": "Trending", "tweet_volume": 1000}]}
        with patch.object(hot, "http_json", return_value=payload):
            items, backend = hot.hot_x(5, "US", 5)
        self.assertEqual(backend, "fxtwitter_v2_trends")
        self.assertEqual(items[0]["title"], "Topic")

    def test_x_getdaytrends_fallback(self):
        from unittest.mock import patch
        html_text = ('<th scope="row" class="pos">1</th><td class="main">'
                     '<a href="/trend/%23LOST10/">#LOST10</a>'
                     '<div class="desc"><span>18.9K tweets</span></div></td>')
        with patch.object(hot, "http_json", return_value={"trends": []}), \
             patch.object(hot, "http_text", side_effect=[hot.FetchError("403"), html_text]):
            items, backend = hot.hot_x(5, "US", 5)
        self.assertEqual(backend, "getdaytrends_html")
        self.assertEqual(items[0]["title"], "#LOST10")

    def test_tiktok(self):
        from unittest.mock import patch
        payload = {"code": 0, "data": [{
            "video_id": "1", "title": "tt", "play_count": 10,
            "author": {"unique_id": "u", "nickname": "n"},
        }]}
        with patch.object(hot, "http_json", return_value=payload):
            items, _ = hot.hot_tiktok(5, "US", 5)
        self.assertEqual(items[0]["url"], "https://www.tiktok.com/@u/video/1")

    def test_youtube_official(self):
        from unittest.mock import patch
        payload = {"items": [{
            "id": "vid", "snippet": {"title": "yt", "channelTitle": "ch",
                                     "publishedAt": "2026-12-18T00:00:00Z"},
            "statistics": {"viewCount": "100", "likeCount": "5", "commentCount": "1"},
        }]}
        with patch.dict(os.environ, {"YOUTUBE_API_KEY": "k"}), \
             patch.object(hot, "http_json", return_value=payload):
            items, backend = hot.hot_youtube(5, "US", 5)
        self.assertEqual(backend, "youtube_data_api_v3")
        self.assertEqual(items[0]["url"], "https://www.youtube.com/watch?v=vid")

    def test_reddit_public_json(self):
        from unittest.mock import patch
        payload = {"data": {"children": [{"data": {
            "title": "rd", "permalink": "/r/x/comments/1/", "score": 10,
        }}]}}
        env = {k: v for k, v in os.environ.items()
               if k not in {"REDDIT_CLIENT_ID", "REDDIT_CLIENT_SECRET"}}
        with patch.dict(os.environ, env, clear=True), \
             patch.object(hot, "http_json", return_value=payload):
            items, backend = hot.hot_reddit(5, "US", 5)
        self.assertEqual(backend, "reddit_public_hot_json")
        self.assertEqual(items[0]["title"], "rd")

    def test_threads_token_required(self):
        old = os.environ.pop("THREADS_ACCESS_TOKEN", None)
        try:
            with self.assertRaises(hot.FetchError):
                hot.hot_threads(5, "US", 5)
        finally:
            if old is not None:
                os.environ["THREADS_ACCESS_TOKEN"] = old

    def test_threads_with_token(self):
        from unittest.mock import patch
        payload = {"trends": [{"title": "topic", "description": "desc"}]}
        with patch.dict(os.environ, {"THREADS_ACCESS_TOKEN": "tok"}), \
             patch.object(hot, "http_json", return_value=payload):
            items, backend = hot.hot_threads(5, "US", 5)
        self.assertEqual(backend, "threads_official_trending")
        self.assertEqual(items[0]["title"], "topic")


if __name__ == "__main__":
    unittest.main(verbosity=2)
