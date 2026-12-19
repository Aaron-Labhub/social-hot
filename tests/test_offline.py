#!/usr/bin/env python3
"""Offline tests for social-hot (no network calls)."""

import contextlib
import io
import json
import os
import shutil
import sys
import tempfile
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

    def test_x_non_dict_payload_falls_back(self):
        from unittest.mock import patch
        html_text = '<a href="https://x.com/search?q=foo">#foo</a>'
        with patch.object(hot, "http_json", return_value=[]), \
             patch.object(hot, "http_text", return_value=html_text):
            items, backend = hot.hot_x(5, "US", 5)
        self.assertEqual(backend, "trends24_html")
        self.assertEqual(items[0]["title"], "#foo")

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


class ClusteringTests(unittest.TestCase):
    def test_topic_tokens_chinese_and_english(self):
        tokens = hot.topic_tokens("#iPhone18# 发布：苹果新品发布会")
        self.assertIn("iphone18", tokens)
        self.assertIn("苹果", tokens)
        self.assertNotIn("发布", tokens)
        self.assertNotIn("官方", hot.topic_tokens("官方 视频"))
        self.assertNotIn("the", hot.topic_tokens("The News"))

    def test_similar_chinese_titles(self):
        a = hot.topic_tokens("苹果 iPhone 18 新机发布")
        b = hot.topic_tokens("iPhone 18 苹果新机上手评测")
        self.assertTrue(hot.is_similar_topics(a, b))

    def test_unrelated_titles_not_similar(self):
        a = hot.topic_tokens("A股三大指数集体高开")
        b = hot.topic_tokens("某地发布寒潮蓝色预警")
        self.assertFalse(hot.is_similar_topics(a, b))

    def test_single_strong_token_rule(self):
        self.assertTrue(hot.is_similar_topics(
            hot.topic_tokens("OpenAI"), hot.topic_tokens("OpenAI 发布新模型")))
        self.assertFalse(hot.is_similar_topics(
            hot.topic_tokens("Apple stock surges"), hot.topic_tokens("Apple pie recipe")))

    def test_cluster_topics_cross_platform(self):
        results = [
            {"platform": "weibo", "name": "微博", "status": "ok", "items": [
                {"rank": 1, "title": "苹果 iPhone 18 新机发布", "url": "u1", "heat_label": "热度 1"},
                {"rank": 2, "title": "完全无关的天气话题", "url": "u2", "heat_label": None},
            ]},
            {"platform": "bilibili", "name": "B站", "status": "ok", "items": [
                {"rank": 3, "title": "iPhone 18 苹果新机上手评测", "url": "u3", "heat_label": "播放 9"},
            ]},
            {"platform": "zhihu", "name": "知乎", "status": "failed", "items": []},
        ]
        clusters = hot.cluster_topics(results)
        self.assertEqual(len(clusters), 1)
        cluster = clusters[0]
        self.assertEqual(cluster["platform_count"], 2)
        self.assertEqual(cluster["platforms"], ["bilibili", "weibo"])
        self.assertEqual(cluster["members"][0]["url"], "u3")

    def test_render_all_md_includes_cross_platform(self):
        data = {
            "generated_at": "2026-12-19T10:00:00+08:00",
            "limit": 5,
            "summary": {"total": 2, "ok": 2, "failed": 0},
            "platforms": [
                {"platform": "weibo", "name": "微博", "status": "ok", "count": 1,
                 "backend": "mock", "retrieved_at": "t", "items": [
                     hot.item(1, "苹果 iPhone 18 新机发布", "https://a.example/1", heat_label="热度 1")]},
                {"platform": "bilibili", "name": "B站", "status": "ok", "count": 1,
                 "backend": "mock", "retrieved_at": "t", "items": [
                     hot.item(2, "iPhone 18 苹果新机上手评测", "https://b.example/2", heat_label="播放 9")]},
            ],
        }
        data["cross_platform"] = hot.cluster_topics(data["platforms"])
        md = hot.render_all_md(data)
        self.assertIn("跨平台热议话题（1 组", md)
        self.assertIn("2 平台：B站 #2、微博 #1", md)

    def test_fetch_all_without_cluster(self):
        original = dict(hot.ADAPTERS)

        def ok(limit, region, timeout):
            return [hot.item(1, "topic", "https://example.com", heat=10)], "mock_ok"

        try:
            hot.ADAPTERS.clear()
            hot.ADAPTERS["bilibili"] = ok
            hot.ADAPTERS["weibo"] = ok
            data = hot.fetch_all(limit=3, platforms=["bilibili", "weibo"], cluster=False)
            self.assertIsNone(data["cross_platform"])
            data = hot.fetch_all(limit=3, platforms=["bilibili", "weibo"], cluster=True)
            self.assertEqual(len(data["cross_platform"]), 1)
            self.assertEqual(data["cross_platform"][0]["platforms"], ["bilibili", "weibo"])
        finally:
            hot.ADAPTERS.clear()
            hot.ADAPTERS.update(original)

    def test_fetch_all_empty_platforms(self):
        data = hot.fetch_all(platforms=[])
        self.assertEqual(data["summary"], {"total": 0, "ok": 0, "failed": 0})
        self.assertEqual(data["cross_platform"], [])


class SnapshotDiffTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="social-hot-test-")
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)

    def _result(self, items, platform="bilibili", name="B站"):
        return {"platform": platform, "name": name, "status": "ok", "backend": "mock",
                "retrieved_at": "2026-12-19T10:00:00+08:00", "region": None,
                "count": len(items), "items": items, "error": None}

    def _item(self, rank, title):
        return hot.item(rank, title, f"https://example.com/{rank}")

    def test_save_snapshot_skips_failed(self):
        failed = {"platform": "threads", "name": "Threads", "status": "failed", "items": []}
        self.assertIsNone(hot.save_snapshot(self.tmp, failed))
        self.assertFalse(os.path.exists(os.path.join(self.tmp, "threads")))

    def test_diff_baseline_then_changes(self):
        first = self._result([self._item(1, "话题A"), self._item(2, "话题B"), self._item(3, "话题C")])
        self.assertTrue(hot.save_snapshot(self.tmp, first))
        self.assertEqual(hot.diff_platform(self.tmp, "bilibili")["status"], "baseline")

        second = self._result([self._item(1, "话题B"), self._item(2, "话题D"), self._item(3, "话题A")])
        hot.save_snapshot(self.tmp, second)
        diff = hot.diff_platform(self.tmp, "bilibili")
        self.assertEqual(diff["status"], "ok")
        self.assertEqual([x["title"] for x in diff["new"]], ["话题D"])
        self.assertEqual([x["title"] for x in diff["dropped"]], ["话题C"])
        self.assertEqual({m["title"]: m["delta"] for m in diff["moved"]}, {"话题B": 1, "话题A": -2})
        md = hot.render_diff_md({"generated_at": "t", "dir": self.tmp, "platforms": [diff]})
        self.assertIn("新上榜 1", md)
        self.assertIn("汇总：1 个平台有对比基线 | 新上榜 1 | 掉榜 1 | 排名变化 2", md)
        self.assertIn("↑1", md)
        self.assertIn("↓2", md)

    def test_diff_ignores_punctuation_changes(self):
        hot.save_snapshot(self.tmp, self._result([self._item(1, "话题 A！")]))
        hot.save_snapshot(self.tmp, self._result([self._item(1, "话题A")]))
        diff = hot.diff_platform(self.tmp, "bilibili")
        self.assertEqual((diff["new"], diff["dropped"], diff["moved"]), ([], [], []))

    def test_diff_no_snapshot(self):
        diff = hot.diff_platform(self.tmp, "weibo")
        self.assertEqual(diff["status"], "no_snapshot")
        md = hot.render_diff_md({"generated_at": "t", "dir": self.tmp, "platforms": [diff]})
        self.assertIn("无快照", md)


class CliTests(unittest.TestCase):
    def test_platforms_json(self):
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            rc = hot.main(["platforms", "--format", "json"])
        self.assertEqual(rc, 0)
        data = json.loads(buf.getvalue())
        self.assertEqual(len(data["platforms"]), 12)
        self.assertEqual(data["version"], hot.__version__)

    def test_unknown_platform(self):
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            rc = hot.main(["fetch", "myspace"])
        self.assertEqual(rc, 2)
        self.assertIn("Unknown platform", err.getvalue())

    def test_diff_cli_json(self):
        tmp = tempfile.mkdtemp(prefix="social-hot-cli-")
        self.addCleanup(shutil.rmtree, tmp, ignore_errors=True)
        result = {"platform": "bilibili", "name": "B站", "status": "ok", "backend": "mock",
                  "retrieved_at": "t", "region": None, "count": 1,
                  "items": [hot.item(1, "话题A", "https://example.com/1")], "error": None}
        hot.save_snapshot(tmp, result)
        result2 = dict(result, items=[hot.item(1, "话题B", "https://example.com/2")])
        hot.save_snapshot(tmp, result2)
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            rc = hot.main(["diff", "--dir", tmp, "--platform", "bilibili", "--format", "json"])
        self.assertEqual(rc, 0)
        data = json.loads(buf.getvalue())
        self.assertEqual(data["platforms"][0]["new"][0]["title"], "话题B")
        self.assertEqual(data["platforms"][0]["dropped"][0]["title"], "话题A")

    def test_diff_cli_no_snapshots_exit_2(self):
        tmp = tempfile.mkdtemp(prefix="social-hot-cli-")
        self.addCleanup(shutil.rmtree, tmp, ignore_errors=True)
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            rc = hot.main(["diff", "--dir", tmp, "--platform", "bilibili"])
        self.assertEqual(rc, 2)


if __name__ == "__main__":
    unittest.main(verbosity=2)
