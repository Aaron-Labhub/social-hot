#!/usr/bin/env python3
"""Offline tests for social-hot (no network calls)."""

import contextlib
import email.message
import io
import json
import os
import shutil
import sys
import tempfile
import unittest
import urllib.error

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

    def test_google_trends_rss(self):
        from unittest.mock import patch
        rss = (
            '<?xml version="1.0" encoding="UTF-8"?>'
            '<rss xmlns:ht="https://trends.google.com/trending/rss" version="2.0"><channel>'
            '<item><title>dire wolf</title><ht:approx_traffic>500+</ht:approx_traffic>'
            '<pubDate>Wed, 23 Dec 2026 06:00:00 -0800</pubDate>'
            '<ht:news_item><ht:news_item_title>Headline</ht:news_item_title>'
            '<ht:news_item_source>Slate</ht:news_item_source></ht:news_item></item>'
            '</channel></rss>'
        )
        with patch.object(hot, "http_text", return_value=rss):
            items, backend = hot.hot_google_trends(5, "GB", 5)
        self.assertEqual(backend, "google_trends_rss")
        self.assertEqual(items[0]["title"], "dire wolf")
        self.assertEqual(items[0]["heat"], 500)
        self.assertIn("geo=GB", items[0]["url"])
        self.assertIn("Headline", items[0]["text"])
        self.assertTrue(items[0]["published_at"].startswith("2026-12-23T"))

    def test_hackernews_sorts_by_points(self):
        from unittest.mock import patch
        payload = {"hits": [
            {"title": "Low", "url": "https://a.example", "points": 10, "objectID": "1"},
            {"title": "Ask HN", "url": None, "points": 99, "objectID": "2", "num_comments": 5},
        ]}
        with patch.object(hot, "http_json", return_value=payload):
            items, backend = hot.hot_hackernews(5, "US", 5)
        self.assertEqual(backend, "hackernews_algolia_front_page")
        self.assertEqual(items[0]["title"], "Ask HN")
        self.assertEqual(items[0]["heat"], 99)
        self.assertEqual(items[0]["url"], "https://news.ycombinator.com/item?id=2")

    def test_github_trending_html(self):
        from unittest.mock import patch
        html_text = (
            '<article class="Box-row">'
            '<h2 class="h3 lh-condensed"><a href="/owner/repo">owner / repo</a></h2>'
            '<p class="col-9 color-fg-muted my-1 pr-4"> A cool repo. </p>'
            '<span itemprop="programmingLanguage">Python</span>'
            '<a href="/owner/repo/stargazers"><svg></svg> 1,234 </a>'
            '<a href="/owner/repo/forks"><svg></svg> 56 </a>'
            '<span class="d-inline-block float-sm-right"><svg></svg> 2,976 stars today </span>'
            '</article>'
        )
        with patch.object(hot, "http_text", return_value=html_text):
            items, backend = hot.hot_github(5, "US", 5)
        self.assertEqual(backend, "github_trending_html")
        self.assertEqual(items[0]["title"], "owner/repo")
        self.assertEqual(items[0]["url"], "https://github.com/owner/repo")
        self.assertEqual(items[0]["heat"], 2976)
        self.assertEqual(items[0]["metrics"]["language"], "Python")
        self.assertEqual(items[0]["metrics"]["stars"], 1234)
        self.assertEqual(items[0]["metrics"]["forks"], 56)

    def test_bluesky_trending_topics(self):
        from unittest.mock import patch
        payload = {"topics": [{
            "link": "/profile/did:plc:abc/feed/1", "description": "desc",
            "topic": "topic", "displayName": "Topic Name",
        }]}
        with patch.object(hot, "http_json", return_value=payload):
            items, backend = hot.hot_bluesky(5, "US", 5)
        self.assertEqual(backend, "bluesky_trending_topics")
        self.assertEqual(items[0]["title"], "Topic Name")
        self.assertEqual(items[0]["url"], "https://bsky.app/profile/did:plc:abc/feed/1")

    def test_mastodon_trending_tags(self):
        from unittest.mock import patch
        payload = [{
            "name": "clinteastwood", "url": "https://mastodon.social/tags/clinteastwood",
            "history": [{"day": "1", "accounts": "357", "uses": "552"}],
        }]
        with patch.object(hot, "http_json", return_value=payload):
            items, backend = hot.hot_mastodon(5, "US", 5)
        self.assertEqual(backend, "mastodon_trending_tags")
        self.assertEqual(items[0]["title"], "#clinteastwood")
        self.assertEqual(items[0]["heat"], 552)
        self.assertEqual(items[0]["heat_label"], "552 posts")

    def test_wikipedia_filters_non_articles(self):
        from unittest.mock import patch
        payload = {"items": [{"articles": [
            {"article": "Main_Page", "views": 1, "rank": 1},
            {"article": "Avengers:_Doomsday", "views": 723906, "rank": 2},
        ]}]}
        with patch.object(hot, "http_json", return_value=payload):
            items, backend = hot.hot_wikipedia(5, "US", 5)
        self.assertEqual(backend, "wikipedia_top_pageviews")
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0]["title"], "Avengers: Doomsday")
        self.assertEqual(items[0]["heat"], 723906)
        self.assertEqual(items[0]["url"], "https://en.wikipedia.org/wiki/Avengers:_Doomsday")

    def test_appstore_top_free(self):
        from unittest.mock import patch
        payload = {"feed": {"results": [{
            "name": "App A", "artistName": "Dev", "url": "https://apps.apple.com/app/id1",
            "genres": ["Utilities"], "releaseDate": "2026-01-01", "id": "1",
        }]}}
        with patch.object(hot, "http_json", return_value=payload):
            items, backend = hot.hot_appstore(5, "GB", 5)
        self.assertEqual(backend, "appstore_top_free_rss")
        self.assertEqual(items[0]["title"], "App A")
        self.assertEqual(items[0]["author"], "Dev")
        self.assertEqual(items[0]["url"], "https://apps.apple.com/app/id1")

    def test_steam_top_sellers_dedupes(self):
        from unittest.mock import patch
        payload = {"top_sellers": {"items": [
            {"id": 730, "name": "Counter-Strike 2", "final_price": 0, "currency": "USD"},
            {"id": 730, "name": "Counter-Strike 2", "final_price": 0, "currency": "USD"},
            {"id": 570, "name": "Dota 2", "final_price": 0, "currency": "USD"},
        ]}}
        with patch.object(hot, "http_json", return_value=payload):
            items, backend = hot.hot_steam(5, "US", 5)
        self.assertEqual(backend, "steam_top_sellers_api")
        self.assertEqual(len(items), 2)
        self.assertEqual(items[0]["title"], "Counter-Strike 2")
        self.assertEqual(items[0]["url"], "https://store.steampowered.com/app/730/")
        self.assertEqual(items[0]["heat_label"], "Free")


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
        self.assertEqual(len(data["platforms"]), len(hot.PLATFORMS))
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


class HttpErrorCodeTests(unittest.TestCase):
    def _http_error(self, code, retry_after=None):
        headers = email.message.Message()
        if retry_after is not None:
            headers["Retry-After"] = retry_after
        return urllib.error.HTTPError("https://example.com", code, "err", headers, None)

    def test_fetch_error_default_code(self):
        self.assertEqual(hot.FetchError("boom").code, "fetch_error")
        self.assertEqual(hot.FetchError("boom", code="http_403").code, "http_403")

    def test_429_honours_retry_after(self):
        from unittest.mock import patch
        calls = []

        def fake(*args, **kwargs):
            calls.append(1)
            if len(calls) == 1:
                raise self._http_error(429, "2")
            return 200, b"ok", {}

        with patch.object(hot, "_request_once", side_effect=fake), \
             patch.object(hot.time, "sleep") as sleep:
            status, body, _ = hot.http_request("GET", "https://example.com")
        self.assertEqual((status, body), (200, b"ok"))
        self.assertEqual(len(calls), 2)
        sleep.assert_called_once_with(2.0)

    def test_429_gives_up_with_code(self):
        from unittest.mock import patch
        with patch.object(hot, "_request_once", side_effect=self._http_error(429, "0")), \
             patch.object(hot.time, "sleep"):
            with self.assertRaises(hot.FetchError) as ctx:
                hot.http_request("GET", "https://example.com", retries=1)
        self.assertEqual(ctx.exception.code, "http_429")

    def test_403_is_not_retried(self):
        from unittest.mock import patch
        calls = []

        def fake(*args, **kwargs):
            calls.append(1)
            raise self._http_error(403)

        with patch.object(hot, "_request_once", side_effect=fake), \
             patch.object(hot.time, "sleep") as sleep:
            with self.assertRaises(hot.FetchError) as ctx:
                hot.http_request("GET", "https://example.com")
        self.assertEqual(ctx.exception.code, "http_403")
        self.assertEqual(len(calls), 1)
        sleep.assert_not_called()

    def test_500_retries_then_fails(self):
        from unittest.mock import patch
        calls = []

        def fake(*args, **kwargs):
            calls.append(1)
            raise self._http_error(500)

        with patch.object(hot, "_request_once", side_effect=fake), \
             patch.object(hot.time, "sleep"):
            with self.assertRaises(hot.FetchError) as ctx:
                hot.http_request("GET", "https://example.com", retries=1)
        self.assertEqual(ctx.exception.code, "http_500")
        self.assertEqual(len(calls), 2)

    def test_network_error_code(self):
        from unittest.mock import patch
        with patch.object(hot, "_request_once", side_effect=urllib.error.URLError("reset")), \
             patch.object(hot.time, "sleep"):
            with self.assertRaises(hot.FetchError) as ctx:
                hot.http_request("GET", "https://example.com", retries=0)
        self.assertEqual(ctx.exception.code, "network_error")

    def test_timeout_error_code(self):
        from unittest.mock import patch
        with patch.object(hot, "_request_once", side_effect=TimeoutError("timed out")), \
             patch.object(hot.time, "sleep"):
            with self.assertRaises(hot.FetchError) as ctx:
                hot.http_request("GET", "https://example.com", retries=0)
        self.assertEqual(ctx.exception.code, "timeout")

    def test_non_json_code(self):
        from unittest.mock import patch
        with patch.object(hot, "_request_once", return_value=(200, b"<html>", {})):
            with self.assertRaises(hot.FetchError) as ctx:
                hot.http_json("https://example.com")
        self.assertEqual(ctx.exception.code, "non_json")

    def test_fetch_hot_records_error_code(self):
        from unittest.mock import patch

        def boom(limit, region, timeout):
            raise hot.FetchError("denied", code="http_403")

        with patch.dict(hot.ADAPTERS, {"bilibili": boom}):
            res = hot.fetch_hot("bilibili")
        self.assertEqual(res["status"], "failed")
        self.assertEqual(res["error_code"], "http_403")

        def crash(limit, region, timeout):
            raise ValueError("bad shape")

        with patch.dict(hot.ADAPTERS, {"bilibili": crash}):
            res = hot.fetch_hot("bilibili")
        self.assertEqual(res["error_code"], "unexpected_error")


class ProxyRuleTests(unittest.TestCase):
    def tearDown(self):
        hot.set_proxy(None)

    def test_single_url_applies_to_all(self):
        hot.set_proxy("http://127.0.0.1:7890")
        self.assertEqual(hot.proxy_for("bilibili"), "http://127.0.0.1:7890")
        self.assertEqual(hot.proxy_for("youtube"), "http://127.0.0.1:7890")

    def test_intl_and_cn_split(self):
        hot.set_proxy("intl=http://127.0.0.1:7890,cn=direct")
        self.assertEqual(hot.proxy_for("youtube"), "http://127.0.0.1:7890")
        self.assertEqual(hot.proxy_for("x"), "http://127.0.0.1:7890")
        self.assertIsNone(hot.proxy_for("bilibili"))
        self.assertIsNone(hot.proxy_for("weibo"))

    def test_all_plus_cn_direct(self):
        hot.set_proxy("all=http://p:1,cn=direct")
        self.assertIsNone(hot.proxy_for("bilibili"))
        self.assertEqual(hot.proxy_for("reddit"), "http://p:1")

    def test_platform_rule_beats_group(self):
        hot.set_proxy("youtube=http://y:1,intl=http://i:1")
        self.assertEqual(hot.proxy_for("youtube"), "http://y:1")
        self.assertEqual(hot.proxy_for("reddit"), "http://i:1")
        self.assertIsNone(hot.proxy_for("zhihu"))

    def test_invalid_scope_rejected(self):
        with self.assertRaises(ValueError):
            hot.set_proxy("bogus=http://x:1")
        with self.assertRaises(ValueError):
            hot.set_proxy("intl=")

    def test_url_with_query_is_single_rule(self):
        hot.set_proxy("http://p:8080/?a=b")
        self.assertEqual(hot.proxy_for("bilibili"), "http://p:8080/?a=b")

    def test_clear_proxy(self):
        hot.set_proxy("intl=http://i:1")
        hot.set_proxy(None)
        self.assertIsNone(hot.proxy_for("youtube"))


class ClusteringRecallTests(unittest.TestCase):
    def test_hashtag_tokens(self):
        tokens = hot.topic_tokens("#尊界V800# 调查结果公布")
        self.assertIn("#尊界v800", tokens)

    def test_shared_hashtag_is_strong_match(self):
        a = hot.topic_tokens("#尊界V800# 调查结果公布")
        b = hot.topic_tokens("#尊界V800# 召回公告")
        self.assertTrue(hot.is_similar_topics(a, b))

    def test_short_cjk_word_joins_longer_topic(self):
        self.assertTrue(hot.is_similar_topics(
            hot.topic_tokens("考研"), hot.topic_tokens("2027考研开考")))
        self.assertFalse(hot.is_similar_topics(
            hot.topic_tokens("考研"), hot.topic_tokens("高考分数线公布")))

    def test_same_platform_multiple_members(self):
        results = [
            {"platform": "bilibili", "name": "B站", "status": "ok", "items": [
                {"rank": 2, "title": "iPhone 18 苹果新机上手评测", "url": "u1", "heat_label": None},
            ]},
            {"platform": "weibo", "name": "微博", "status": "ok", "items": [
                {"rank": 1, "title": "苹果 iPhone 18 新机发布", "url": "u2", "heat_label": "热度 1"},
                {"rank": 4, "title": "苹果 iPhone 18 新机开售", "url": "u3", "heat_label": "热度 2"},
            ]},
        ]
        clusters = hot.cluster_topics(results)
        self.assertEqual(len(clusters), 1)
        cluster = clusters[0]
        self.assertEqual(cluster["platform_count"], 2)
        self.assertEqual(cluster["platforms"], ["bilibili", "weibo"])
        self.assertEqual(len(cluster["members"]), 3)
        self.assertEqual([m["url"] for m in cluster["members"]], ["u1", "u2", "u3"])

    def test_render_tags_dedupe_platforms(self):
        data = {
            "generated_at": "t", "limit": 5,
            "summary": {"total": 2, "ok": 2, "failed": 0},
            "platforms": [
                {"platform": "bilibili", "name": "B站", "status": "ok", "count": 1, "backend": "m",
                 "retrieved_at": "t", "items": [hot.item(2, "iPhone 18 苹果新机上手评测", "https://b/1")]},
                {"platform": "weibo", "name": "微博", "status": "ok", "count": 2, "backend": "m",
                 "retrieved_at": "t", "items": [
                     hot.item(1, "苹果 iPhone 18 新机发布", "https://w/1"),
                     hot.item(4, "苹果 iPhone 18 新机开售", "https://w/2"),
                 ]},
            ],
        }
        data["cross_platform"] = hot.cluster_topics(data["platforms"])
        md = hot.render_all_md(data)
        tag_lines = [ln for ln in md.splitlines() if "平台：" in ln and "跨平台" not in ln]
        self.assertEqual(len(tag_lines), 1)
        self.assertIn("2 平台：B站 #2、微博 #1", tag_lines[0])
        self.assertNotIn("微博 #4", tag_lines[0])
        self.assertIn("   - 微博 #4：苹果 iPhone 18 新机开售", md)


class DoctorLiveTests(unittest.TestCase):
    def test_doctor_live_mixed(self):
        from unittest.mock import patch
        original = dict(hot.ADAPTERS)

        def ok(limit, region, timeout):
            return [hot.item(1, "topic", "https://example.com", heat=10)], "mock_ok"

        def boom(limit, region, timeout):
            raise hot.FetchError("no token", code="missing_token")

        try:
            hot.ADAPTERS.clear()
            hot.ADAPTERS["bilibili"] = ok
            hot.ADAPTERS["threads"] = boom
            with patch.object(hot, "doctor_payload", return_value={"platforms": [
                {"platform": "bilibili", "ready": True, "mode": "free"},
                {"platform": "threads", "ready": False, "mode": "set THREADS_ACCESS_TOKEN"},
            ]}):
                data = hot.doctor_live(timeout=1, platforms=["bilibili", "threads"])
            self.assertEqual(data["summary"], {"total": 2, "ok": 1, "failed": 1})
            rows = {r["platform"]: r for r in data["platforms"]}
            self.assertEqual(rows["bilibili"]["status"], "ok")
            self.assertEqual(rows["bilibili"]["backend"], "mock_ok")
            self.assertIsInstance(rows["bilibili"]["latency_ms"], int)
            self.assertEqual(rows["threads"]["error_code"], "missing_token")
            md = hot.render_doctor_live_md(data)
            self.assertIn("成功 1/2", md)
            self.assertIn("missing_token", md)
        finally:
            hot.ADAPTERS.clear()
            hot.ADAPTERS.update(original)


class SnapshotGovernanceTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="social-hot-gov-")
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)

    def _result(self, items, platform="bilibili", name="B站"):
        return {"platform": platform, "name": name, "status": "ok", "backend": "mock",
                "retrieved_at": "t", "region": None, "count": len(items), "items": items, "error": None}

    def test_prune_keeps_newest_and_ignores_stray_files(self):
        folder = os.path.join(self.tmp, "bilibili")
        for i in range(3):
            hot.save_snapshot(self.tmp, self._result([hot.item(1, f"t{i}", f"https://e/{i}")]))
        with open(os.path.join(folder, "notes.txt"), "w", encoding="utf-8") as fh:
            fh.write("keep me")
        files_before = sorted(os.listdir(folder))
        stamp_files = [f for f in files_before if f.endswith(".json")]
        self.assertEqual(len(stamp_files), 3)
        result = hot.prune_snapshots(self.tmp, 2)
        self.assertEqual(result["removed_count"], 1)
        self.assertEqual(result["removed"], [f"bilibili/{stamp_files[0]}"])
        remaining = sorted(f for f in os.listdir(folder) if f.endswith(".json"))
        self.assertEqual(remaining, stamp_files[1:])
        self.assertTrue(os.path.exists(os.path.join(folder, "notes.txt")))
        self.assertEqual(result["remaining"], {"bilibili": 2})

    def test_diff_compare_to_first(self):
        hot.save_snapshot(self.tmp, self._result([hot.item(1, "话题A", "https://e/a")]))
        hot.save_snapshot(self.tmp, self._result([hot.item(1, "话题B", "https://e/b")]))
        hot.save_snapshot(self.tmp, self._result([hot.item(1, "话题A", "https://e/a")]))
        prev = hot.diff_platform(self.tmp, "bilibili", compare_to="prev")
        self.assertEqual([x["title"] for x in prev["new"]], ["话题A"])
        self.assertEqual([x["title"] for x in prev["dropped"]], ["话题B"])
        first = hot.diff_platform(self.tmp, "bilibili", compare_to="first")
        self.assertEqual((first["new"], first["dropped"], first["moved"]), ([], [], []))
        data = hot.diff_snapshots(self.tmp, ["bilibili"], compare_to="first")
        self.assertEqual(data["compare_to"], "first")
        self.assertIn("首次快照 → 最新快照", hot.render_diff_md(data))

    def test_prune_cli_json(self):
        for i in range(2):
            hot.save_snapshot(self.tmp, self._result([hot.item(1, f"t{i}", f"https://e/{i}")]))
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            rc = hot.main(["prune", "--dir", self.tmp, "--keep", "1", "--format", "json"])
        self.assertEqual(rc, 0)
        data = json.loads(buf.getvalue())
        self.assertEqual(data["removed_count"], 1)


class _SnapshotFactoryMixin:
    """Write snapshots with explicit timestamps (for trend / brief tests)."""

    def write_snapshot(self, slug, stamp, iso, items, limit=None):
        folder = os.path.join(self.tmp, slug)
        os.makedirs(folder, exist_ok=True)
        record = {
            "platform": slug, "name": hot.PLATFORM_NAMES.get(slug, slug), "status": "ok",
            "backend": "mock", "retrieved_at": iso, "snapshot_at": iso, "region": None,
            "count": len(items), "items": items, "error": None, "error_code": None,
        }
        if limit is not None:
            record["limit"] = limit
        path = os.path.join(folder, f"{stamp}.json")
        with open(path, "w", encoding="utf-8") as fh:
            json.dump(record, fh, ensure_ascii=False)
        return path


class TrendTests(_SnapshotFactoryMixin, unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="social-hot-trend-")
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)

    def _it(self, rank, title, heat=None):
        return hot.item(rank, title, f"https://example.com/{rank}", heat=heat)

    def _three_rounds(self, slug="bilibili"):
        self.write_snapshot(slug, "20261219T090000000000", "2026-12-19T09:00:00+08:00", [
            self._it(3, "话题A", 1000), self._it(5, "话题B", 500)])
        self.write_snapshot(slug, "20261219T100000000000", "2026-12-19T10:00:00+08:00", [
            self._it(2, "话题A", 1500), self._it(4, "话题B", 500), self._it(6, "话题C", 100)])
        self.write_snapshot(slug, "20261219T110000000000", "2026-12-19T11:00:00+08:00", [
            self._it(1, "话题A", 2000), self._it(3, "话题B", 500),
            self._it(7, "话题C", 100), self._it(8, "话题D", 100)])

    def test_persistence_and_heat_growth(self):
        self._three_rounds()
        row = hot.trend_platform(self.tmp, "bilibili", top=10)
        self.assertEqual(row["status"], "ok")
        self.assertEqual(row["snapshot_count"], 3)
        self.assertEqual(row["persistent_total"], 3)
        self.assertEqual([p["title"] for p in row["persistent"]], ["话题A", "话题B", "话题C"])
        first = row["persistent"][0]
        self.assertEqual(first["streak"], 3)
        self.assertEqual(first["appearances"], 3)
        self.assertEqual(first["snapshots_total"], 3)
        self.assertEqual(first["rank"], 1)
        self.assertEqual(first["rank_delta"], 2)
        self.assertEqual(first["first_seen"], "2026-12-19T09:00:00+08:00")
        self.assertEqual(row["persistent"][2]["streak"], 2)

        self.assertEqual(row["rising_total"], 2)
        heat_rise = row["rising"][0]
        self.assertEqual(heat_rise["title"], "话题A")
        self.assertEqual(heat_rise["basis"], "heat")
        self.assertEqual(heat_rise["heat_growth_pct"], 100.0)
        self.assertEqual((heat_rise["first_heat"], heat_rise["heat"]), (1000, 2000))
        self.assertEqual(heat_rise["heat_delta"], 1000)
        self.assertEqual(heat_rise["span_minutes"], 120)
        rank_rise = row["rising"][1]
        self.assertEqual(rank_rise["title"], "话题B")
        self.assertEqual(rank_rise["basis"], "rank")
        self.assertEqual(rank_rise["rank_delta"], 2)
        self.assertEqual((rank_rise["first_rank"], rank_rise["rank"]), (5, 3))

        limited = hot.trend_platform(self.tmp, "bilibili", top=1)
        self.assertEqual(limited["persistent_total"], 3)
        self.assertEqual(limited["rising_total"], 2)
        self.assertEqual(len(limited["persistent"]), 1)
        self.assertEqual(len(limited["rising"]), 1)

    def test_baseline_and_no_snapshot(self):
        empty = hot.trend_platform(self.tmp, "weibo")
        self.assertEqual(empty["status"], "no_snapshot")
        self._three_rounds("bilibili")
        folder = os.path.join(self.tmp, "bilibili")
        for name in sorted(os.listdir(folder))[:-1]:
            os.remove(os.path.join(folder, name))
        one = hot.trend_platform(self.tmp, "bilibili")
        self.assertEqual(one["status"], "baseline")
        self.assertEqual((one["persistent"], one["rising"]), ([], []))
        data = hot.trend_snapshots(self.tmp, ["bilibili", "weibo"], top=3)
        self.assertEqual(data["summary"]["platforms_with_trend"], 0)
        md = hot.render_trend_md(data)
        self.assertIn("仅 1 份快照", md)
        self.assertIn("无快照", md)

    def test_window_and_as_of(self):
        self._three_rounds()
        self.write_snapshot("bilibili", "20261220T090000000000", "2026-12-20T09:00:00+08:00", [
            self._it(1, "话题A", 4000), self._it(2, "话题E", 300)])
        win = hot.trend_platform(self.tmp, "bilibili", window=2)
        self.assertEqual(win["snapshot_count"], 2)
        self.assertEqual(win["first_at"], "2026-12-19T11:00:00+08:00")
        a = [p for p in win["persistent"] if p["title"] == "话题A"][0]
        self.assertEqual(a["streak"], 2)
        self.assertEqual(a["appearances"], 2)

        cutoff = hot.trend_platform(self.tmp, "bilibili", as_of="2026-12-19")
        self.assertEqual(cutoff["snapshot_count"], 3)
        self.assertEqual(cutoff["last_at"], "2026-12-19T11:00:00+08:00")
        self.assertNotIn("话题E", [p["title"] for p in cutoff["persistent"]])

        data = hot.trend_snapshots(self.tmp, ["bilibili"], as_of="2026-12-19", top=5)
        self.assertEqual(data["as_of"], "2026-12-19")
        with self.assertRaises(ValueError):
            hot.trend_snapshots(self.tmp, ["bilibili"], as_of="2026-13-40")

    def test_diffusion_order(self):
        self.write_snapshot("weibo", "20261219T090000000000", "2026-12-19T09:00:00+08:00", [
            self._it(1, "某品牌发布新机", 100000)])
        self.write_snapshot("zhihu", "20261219T103000000000", "2026-12-19T10:30:00+08:00", [
            self._it(2, "如何评价某品牌发布新机？", 50000)])
        self.write_snapshot("douyin", "20261219T110000000000", "2026-12-19T11:00:00+08:00", [
            self._it(3, "某品牌发布新机", 9000)])
        self.write_snapshot("bilibili", "20261219T093000000000", "2026-12-19T09:30:00+08:00", [
            self._it(1, "完全无关的视频标题", 100)])
        diffusion = hot.topic_diffusion(self.tmp)
        self.assertEqual(len(diffusion), 1)
        topic = diffusion[0]
        self.assertEqual(topic["platform_count"], 3)
        self.assertEqual(topic["platforms"], ["weibo", "zhihu", "douyin"])
        self.assertEqual(topic["span_minutes"], 120)
        self.assertEqual([o["first_seen"] for o in topic["order"]],
                         ["2026-12-19T09:00:00+08:00", "2026-12-19T10:30:00+08:00", "2026-12-19T11:00:00+08:00"])
        self.assertEqual([o["rank"] for o in topic["order"]], [1, 2, 3])

        data = hot.trend_snapshots(self.tmp, top=3)
        self.assertEqual(data["summary"]["diffusion_topics"], 1)
        md = hot.render_trend_md(data)
        self.assertIn("跨平台扩散顺序", md)
        self.assertIn("跨 2 小时", md)
        self.assertIn("微博 #1", md)

    def test_trend_cli(self):
        self._three_rounds()
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            rc = hot.main(["trend", "--dir", self.tmp, "--platform", "bilibili", "--format", "json"])
        self.assertEqual(rc, 0)
        data = json.loads(buf.getvalue())
        self.assertEqual(data["summary"]["platforms_with_trend"], 1)
        self.assertEqual(data["platforms"][0]["persistent_total"], 3)

        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            rc = hot.main(["trend", "--dir", self.tmp, "--platform", "bilibili"])
        self.assertEqual(rc, 0)
        self.assertIn("# 热榜趋势分析", buf.getvalue())
        self.assertIn("持续在榜", buf.getvalue())
        self.assertIn("热度 +100.0%", buf.getvalue())

        err = io.StringIO()
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(err):
            rc = hot.main(["trend", "--dir", self.tmp, "--platform", "weibo"])
        self.assertEqual(rc, 2)
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            rc = hot.main(["trend", "--dir", self.tmp, "--as-of", "bad-date"])
        self.assertEqual(rc, 2)


class BriefTests(_SnapshotFactoryMixin, unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="social-hot-brief-")
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self._build()

    def _it(self, rank, title, heat=None):
        return hot.item(rank, title, f"https://example.com/{rank}", heat=heat)

    def _build(self):
        self.write_snapshot("bilibili", "20261218T100000000000", "2026-12-18T10:00:00+08:00", [
            self._it(1, "话题A", 1000), self._it(2, "话题B", 800), self._it(3, "话题E", 300)])
        self.write_snapshot("bilibili", "20261219T090000000000", "2026-12-19T09:00:00+08:00", [
            self._it(1, "话题A", 1500), self._it(2, "话题C", 600), self._it(3, "话题E", 300)])
        self.write_snapshot("bilibili", "20261219T100000000000", "2026-12-19T10:00:00+08:00", [
            self._it(1, "话题A", 2000), self._it(2, "话题C", 700), self._it(3, "话题D", 400)])
        self.write_snapshot("weibo", "20261219T093000000000", "2026-12-19T09:30:00+08:00", [
            self._it(1, "某品牌发布新机", 100000)])
        self.write_snapshot("zhihu", "20261219T100000000000", "2026-12-19T10:00:00+08:00", [
            self._it(2, "如何评价某品牌发布新机？", 50000)])

    def test_brief_snapshot_data(self):
        data = hot.brief_snapshots(self.tmp, date="2026-12-19", top=3)
        self.assertEqual(data["date"], "2026-12-19")
        self.assertEqual(data["title"], "每日热点简报 · 2026-12-19")
        s = data["summary"]
        self.assertEqual(s["platforms_total"], len(hot.DEFAULT_PLATFORM_ORDER))
        self.assertEqual(s["platforms_included"], 3)
        self.assertEqual(s["platforms_missing"], len(hot.DEFAULT_PLATFORM_ORDER) - 3)
        self.assertEqual(s["items_total"], 5)
        self.assertEqual(s["cross_platform_topics"], 1)
        self.assertEqual(s["new_items"], 1)
        self.assertEqual(s["dropped_items"], 1)
        self.assertEqual(s["persistent_items"], 2)
        self.assertEqual(s["rising_items"], 2)
        self.assertEqual(s["diffusion_topics"], 1)
        self.assertEqual(data["cross_platform"][0]["platform_count"], 2)
        self.assertEqual(data["platforms"][0]["items"][-1]["title"], "话题D")
        missing = {m["platform"] for m in data["missing"]}
        self.assertIn("tiktok", missing)
        self.assertNotIn("bilibili", missing)

    def test_brief_default_date_and_errors(self):
        data = hot.brief_snapshots(self.tmp, top=2)
        self.assertEqual(data["date"], "2026-12-19")
        with self.assertRaises(ValueError):
            hot.brief_snapshots(self.tmp, date="2026-12-01")
        with self.assertRaises(ValueError):
            hot.brief_snapshots(self.tmp, date="not-a-date")
        empty = tempfile.mkdtemp(prefix="social-hot-empty-")
        self.addCleanup(shutil.rmtree, empty, ignore_errors=True)
        with self.assertRaises(ValueError):
            hot.brief_snapshots(empty)

    def test_brief_markdown_sections(self):
        data = hot.brief_snapshots(self.tmp, date="2026-12-19", top=3)
        md = hot.render_brief_md(data)
        for heading in ["## 一、跨平台热议话题", "## 二、新上榜与排名变化", "## 三、趋势亮点",
                        "### 跨平台扩散顺序", "### 持续在榜", "### 热度增速",
                        "## 四、各平台 Top 3", "## 五、数据说明"]:
            self.assertIn(heading, md)
        self.assertIn("新上榜 #3 话题D", md)
        self.assertIn("热度 +100.0%", md)
        self.assertIn("跨 30 分钟", md)
        self.assertIn("当日无快照平台", md)
        self.assertIn("TikTok", md)

    def test_brief_cli_json_and_output(self):
        out_path = os.path.join(self.tmp, "out", "brief.md")
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf), contextlib.redirect_stderr(io.StringIO()):
            rc = hot.main(["brief", "--dir", self.tmp, "--date", "2026-12-19", "--top", "3",
                           "--output", out_path])
        self.assertEqual(rc, 0)
        self.assertIn("# 每日热点简报 · 2026-12-19", buf.getvalue())
        with open(out_path, "r", encoding="utf-8") as fh:
            self.assertEqual(fh.read(), buf.getvalue())

        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            rc = hot.main(["brief", "--dir", self.tmp, "--date", "2026-12-19",
                           "--platform", "bilibili", "--format", "json"])
        self.assertEqual(rc, 0)
        data = json.loads(buf.getvalue())
        self.assertEqual(data["summary"]["platforms_total"], 1)
        self.assertEqual(data["summary"]["platforms_included"], 1)

        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            rc = hot.main(["brief", "--dir", self.tmp, "--date", "2026-12-01"])
        self.assertEqual(rc, 2)
        self.assertIn("no snapshots", err.getvalue())


class LiveProbeTests(unittest.TestCase):
    def test_doctor_live_sets_and_clears_live_probe(self):
        from unittest.mock import patch
        original = dict(hot.ADAPTERS)
        seen = []

        def adapter(limit, region, timeout):
            seen.append(getattr(hot._TLS, "live_probe", False))
            return [hot.item(1, "topic", "https://example.com", heat=10)], "mock_live"

        try:
            hot.ADAPTERS.clear()
            hot.ADAPTERS["bilibili"] = adapter
            with patch.object(hot, "doctor_payload", return_value={"platforms": [
                {"platform": "bilibili", "ready": True, "mode": "free"}]}):
                data = hot.doctor_live(timeout=1, platforms=["bilibili"])
            self.assertEqual(seen, [True])
            self.assertFalse(getattr(hot._TLS, "live_probe", False))
            self.assertEqual(data["platforms"][0]["status"], "ok")
        finally:
            hot._TLS.live_probe = False
            hot.ADAPTERS.clear()
            hot.ADAPTERS.update(original)

    def test_xiaohongshu_timeout_floor_disabled_in_live_probe(self):
        captured = {}
        html_text = 'x window.__INITIAL_STATE__={"trends":{"keywords":[{"query":"测试话题","searchUv":1000}]}} tail'

        def fake_http_text(url, headers=None, timeout=15.0):
            captured["timeout"] = timeout
            return html_text

        original = hot.http_text
        hot.http_text = fake_http_text
        try:
            hot._TLS.live_probe = True
            items, _backend = hot.hot_xiaohongshu(1, "US", 4.0)
            self.assertEqual(captured["timeout"], 4.0)
            self.assertEqual(items[0]["title"], "测试话题")
            hot._TLS.live_probe = False
            hot.hot_xiaohongshu(1, "US", 4.0)
            self.assertEqual(captured["timeout"], 20.0)
        finally:
            hot._TLS.live_probe = False
            hot.http_text = original

    def test_http_request_no_retry_in_live_probe(self):
        calls = []
        original = hot._request_once

        def fake_once(method, url, headers, body, timeout):
            calls.append(url)
            raise urllib.error.URLError("boom")

        hot._request_once = fake_once
        try:
            hot._TLS.live_probe = True
            with self.assertRaises(hot.FetchError) as ctx:
                hot.http_request("GET", "https://example.com", timeout=1)
            self.assertEqual(len(calls), 1)
            self.assertEqual(ctx.exception.code, "network_error")
            calls.clear()
            hot._TLS.live_probe = False
            with self.assertRaises(hot.FetchError):
                hot.http_request("GET", "https://example.com", timeout=1)
            self.assertEqual(len(calls), 2)
        finally:
            hot._TLS.live_probe = False
            hot._request_once = original


class BriefHtmlTests(_SnapshotFactoryMixin, unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="social-hot-html-")
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        danger = {"rank": 2, "title": '<b>危险</b> & "引号"', "url": "javascript:alert(1)",
                  "heat": 500, "heat_label": None}
        self.write_snapshot("bilibili", "20261219T090000000000", "2026-12-19T09:00:00+08:00", [
            hot.item(1, "话题A", "https://example.com/a", heat=1000), danger,
        ])
        self.write_snapshot("bilibili", "20261219T100000000000", "2026-12-19T10:00:00+08:00", [
            hot.item(1, "话题A", "https://example.com/a", heat=2000),
            dict(danger, heat=600),
            hot.item(3, "话题B", "https://example.com/b", heat=300),
        ])
        self.write_snapshot("weibo", "20261219T093000000000", "2026-12-19T09:30:00+08:00", [
            hot.item(1, "话题A", "https://example.com/w", heat=9000),
        ])

    def test_render_brief_html_escapes_and_refreshes(self):
        data = hot.brief_snapshots(self.tmp, date="2026-12-19", top=3)
        html_text = hot.render_brief_html(data, refresh=60)
        self.assertTrue(html_text.startswith("<!DOCTYPE html>"))
        self.assertIn('<meta http-equiv="refresh" content="60">', html_text)
        self.assertIn("<title>每日热点简报 · 2026-12-19</title>", html_text)
        self.assertIn("&lt;b&gt;危险&lt;/b&gt; &amp; &quot;引号&quot;", html_text)
        self.assertNotIn("<b>危险</b>", html_text)
        self.assertNotIn('href="javascript:', html_text)
        self.assertIn('href="https://example.com/a"', html_text)
        self.assertIn('id="topics"', html_text)
        self.assertIn("热度 +100.0%", html_text)
        self.assertIn("跨平台热议话题", html_text)
        self.assertNotIn('<meta http-equiv="refresh"', hot.render_brief_html(data))

    def test_brief_cli_html_output_dir(self):
        out_dir = os.path.join(self.tmp, "web")
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf), contextlib.redirect_stderr(io.StringIO()):
            rc = hot.main(["brief", "--dir", self.tmp, "--date", "2026-12-19", "--top", "3",
                           "--format", "html", "--output-dir", out_dir, "--refresh", "120"])
        self.assertEqual(rc, 0)
        page = os.path.join(out_dir, "index.html")
        self.assertTrue(os.path.exists(page))
        with open(page, "r", encoding="utf-8") as fh:
            content = fh.read()
        self.assertEqual(content, buf.getvalue())
        self.assertIn('<meta http-equiv="refresh" content="120">', content)
        self.assertIn("每日热点简报 · 2026-12-19", content)

    def test_brief_cli_markdown_output_dir(self):
        out_dir = os.path.join(self.tmp, "md")
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            rc = hot.main(["brief", "--dir", self.tmp, "--date", "2026-12-19",
                           "--format", "markdown", "--output-dir", out_dir])
        self.assertEqual(rc, 0)
        self.assertTrue(os.path.exists(os.path.join(out_dir, "social-hot-每日简报-2026-12-19.md")))


class ScheduleTests(unittest.TestCase):
    def _spec(self):
        tmp = tempfile.mkdtemp(prefix="social-hot-sched-")
        self.addCleanup(shutil.rmtree, tmp, ignore_errors=True)
        return hot.build_schedule_spec(
            skill_dir=tmp + "/skill", snap_dir=tmp + "/snap", brief_dir=tmp + "/web",
            times="09:00,14:00,21:00", brief_time="21:05", limit=10, keep=90, top=5,
            refresh=300, python="/usr/bin/python3",
        )

    def test_parse_times(self):
        self.assertEqual(hot._parse_times("09:00,14:00,21:00"), [(9, 0), (14, 0), (21, 0)])
        self.assertEqual(hot._parse_times("21:05, 09:00, 09:00"), [(9, 0), (21, 5)])
        for bad in ("", "9", "25:00", "09:61", "abc"):
            with self.assertRaises(ValueError):
                hot._parse_times(bad)

    def test_build_schedule_spec(self):
        spec = self._spec()
        self.assertEqual(spec["fetch_times"], [(9, 0), (14, 0), (21, 0)])
        self.assertEqual(spec["brief_time"], (21, 5))
        self.assertIn("fetch", spec["fetch_cmd"])
        self.assertIn("--keep", spec["fetch_cmd"])
        self.assertIn("90", spec["fetch_cmd"])
        self.assertIn("--format", spec["brief_cmd"])
        self.assertIn("html", spec["brief_cmd"])
        self.assertIn("--output-dir", spec["brief_cmd"])
        self.assertIn("--refresh", spec["brief_cmd"])
        self.assertTrue(spec["page"].endswith(os.path.join("web", "index.html")))
        self.assertTrue(spec["log"].endswith("social-hot-schedule.log"))
        no_brief = hot.build_schedule_spec(
            skill_dir=spec["skill_dir"], snap_dir=spec["snap_dir"], brief_dir=spec["brief_dir"],
            brief_time="", python="/usr/bin/python3")
        self.assertIsNone(no_brief["brief_time"])

    def test_cron_block_and_strip(self):
        spec = self._spec()
        block = hot.cron_block(spec)
        self.assertIn("# >>> social-hot schedule >>>", block)
        self.assertIn("0 9,14,21 * * * ", block)
        self.assertIn("5 21 * * * ", block)
        self.assertEqual(block.count("--format html"), 2)
        existing = "MAILTO=me@example.com\n0 1 * * * echo keep\n\n" + block + "\n"
        kept = hot._strip_cron_block(existing)
        self.assertIn("MAILTO=me@example.com", kept)
        self.assertIn("0 1 * * * echo keep", kept)
        self.assertNotIn("social-hot schedule", kept)
        self.assertNotIn("scripts/hot.py", kept)
        grouped = hot.cron_block(hot.build_schedule_spec(
            skill_dir=spec["skill_dir"], snap_dir=spec["snap_dir"], brief_dir=spec["brief_dir"],
            times="09:15,14:30,21:15", brief_time="21:45", python="/usr/bin/python3"))
        self.assertIn("15 9,21 * * * ", grouped)
        self.assertIn("30 14 * * * ", grouped)
        self.assertIn("45 21 * * * ", grouped)

    def test_launchd_plists(self):
        import plistlib
        spec = self._spec()
        plists = hot.launchd_plists(spec)
        self.assertEqual(set(plists), {"collect", "brief"})
        collect = plists["collect"]
        self.assertEqual(collect["Label"], "com.social-hot.collect")
        self.assertEqual(collect["StartCalendarInterval"],
                         [{"Hour": 9, "Minute": 0}, {"Hour": 14, "Minute": 0}, {"Hour": 21, "Minute": 0}])
        self.assertEqual(collect["ProgramArguments"][:2], ["/bin/sh", "-c"])
        self.assertIn("brief", collect["ProgramArguments"][2])
        self.assertIn("--format html", collect["ProgramArguments"][2])
        brief = plists["brief"]
        self.assertEqual(brief["Label"], "com.social-hot.brief")
        self.assertEqual(brief["StartCalendarInterval"], [{"Hour": 21, "Minute": 5}])
        self.assertNotIn("fetch", brief["ProgramArguments"][2])
        parsed = plistlib.loads(plistlib.dumps(collect))
        self.assertEqual(parsed["Label"], "com.social-hot.collect")
        self.assertEqual(parsed["RunAtLoad"], False)

    def test_schedule_cli_dry_run(self):
        tmp = tempfile.mkdtemp(prefix="social-hot-sched-cli-")
        self.addCleanup(shutil.rmtree, tmp, ignore_errors=True)
        base = ["schedule", "install", "--snap-dir", tmp + "/snap", "--brief-dir", tmp + "/web",
                "--times", "09:00,14:00,21:00", "--brief-time", "21:05", "--dry-run"]
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            rc = hot.main(base + ["--backend", "cron"])
        self.assertEqual(rc, 0)
        out = buf.getvalue()
        self.assertIn("backend: cron (dry-run)", out)
        self.assertIn("0 9,14,21 * * *", out)
        self.assertIn("5 21 * * *", out)
        self.assertIn("index.html", out)
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            rc = hot.main(base + ["--backend", "launchd"])
        self.assertEqual(rc, 0)
        out = buf.getvalue()
        self.assertIn("backend: launchd (dry-run)", out)
        self.assertIn("com.social-hot.collect", out)
        self.assertIn("com.social-hot.brief", out)
        self.assertIn("StartCalendarInterval", out)
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            rc = hot.main(["schedule", "install", "--backend", "cron", "--times", "25:00", "--dry-run"])
        self.assertEqual(rc, 2)
        self.assertIn("invalid time", err.getvalue())


class PackagingTests(unittest.TestCase):
    def test_skill_only_packaging_and_version(self):
        # Pure Skill project: no Python packaging / console-script entry point.
        self.assertFalse(os.path.exists(os.path.join(ROOT, "pyproject.toml")))
        with open(os.path.join(ROOT, "SKILL.md"), "r", encoding="utf-8") as fh:
            skill = fh.read()
        self.assertTrue(skill.startswith("---\n"))
        self.assertIn("name: social-hot", skill.split("---", 2)[1])
        self.assertIn("description:", skill.split("---", 2)[1])
        self.assertTrue(os.path.exists(os.path.join(ROOT, "scripts", "hot.py")))
        with open(os.path.join(ROOT, "CHANGELOG.md"), "r", encoding="utf-8") as fh:
            changelog = fh.read()
        self.assertIn(f"## {hot.__version__} ", changelog)
        with open(os.path.join(ROOT, "README.md"), "r", encoding="utf-8") as fh:
            readme = fh.read()
        self.assertIn("Agent Skill", readme)
        self.assertNotIn("pipx install", readme)
        self.assertNotIn("uv tool install", readme)
        self.assertNotIn("pip install .", readme)

    def test_invalid_proxy_cli(self):
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            rc = hot.main(["--proxy", "bogus=http://x:1", "platforms"])
        self.assertEqual(rc, 2)
        self.assertIn("Invalid --proxy", err.getvalue())


class DepthAlignmentTests(_SnapshotFactoryMixin, unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="social-hot-depth-")
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)

    def _it(self, rank, title, heat=None):
        return hot.item(rank, title, f"https://example.com/{rank}", heat=heat)

    def _list(self, n, prefix="话题"):
        return [self._it(i, f"{prefix}{i}", 1000 + i) for i in range(1, n + 1)]

    def test_snapshot_depth_inference(self):
        self.assertEqual(hot._snapshot_depth({"items": self._list(5)}), 5)
        self.assertEqual(hot._snapshot_depth({"items": self._list(5), "limit": 10}), 5)
        self.assertEqual(hot._snapshot_depth({"items": self._list(10), "limit": 10}), 10)
        sparse = [self._it(3, "A"), self._it(5, "B")]
        self.assertIsNone(hot._snapshot_depth({"items": sparse}))
        self.assertIsNone(hot._snapshot_depth({"items": []}))

    def test_diff_ignores_deeper_ranks(self):
        self.write_snapshot("bilibili", "20261221T090000000000", "2026-12-21T09:00:00+08:00",
                            self._list(5), limit=5)
        self.write_snapshot("bilibili", "20261221T100000000000", "2026-12-21T10:00:00+08:00",
                            self._list(5) + [self._it(i, f"新话题{i}", 500) for i in range(6, 11)],
                            limit=10)
        diff = hot.diff_platform(self.tmp, "bilibili")
        self.assertEqual((diff["new"], diff["dropped"], diff["moved"]), ([], [], []))
        self.assertTrue(diff["truncated"])
        self.assertEqual(diff["depth"], {"previous": 5, "current": 10, "compared": 5})
        md = hot.render_diff_md({"generated_at": "t", "dir": self.tmp, "platforms": [diff]})
        self.assertIn("按共同深度 #1–5 对比（上份 5 条 / 本份 10 条）", md)

    def test_diff_equal_depth_keeps_real_changes(self):
        first = self._list(10)
        second = self._list(10)
        second[5] = self._it(6, "真正的新话题", 500)
        self.write_snapshot("bilibili", "20261221T090000000000", "2026-12-21T09:00:00+08:00",
                            first, limit=10)
        self.write_snapshot("bilibili", "20261221T100000000000", "2026-12-21T10:00:00+08:00",
                            second, limit=10)
        diff = hot.diff_platform(self.tmp, "bilibili")
        self.assertFalse(diff["truncated"])
        self.assertEqual([x["title"] for x in diff["new"]], ["真正的新话题"])
        self.assertEqual([x["title"] for x in diff["dropped"]], ["话题6"])

    def test_trend_caps_to_shallowest_snapshot(self):
        self.write_snapshot("bilibili", "20261221T090000000000", "2026-12-21T09:00:00+08:00",
                            self._list(5), limit=5)
        self.write_snapshot("bilibili", "20261221T100000000000", "2026-12-21T10:00:00+08:00",
                            self._list(5) + [self._it(i, f"深位{i}", 100 * i) for i in range(6, 11)],
                            limit=10)
        row = hot.trend_platform(self.tmp, "bilibili", top=20)
        self.assertEqual(row["depth"], 5)
        self.assertTrue(row["truncated"])
        self.assertEqual(row["persistent_total"], 5)
        titles = [p["title"] for p in row["persistent"]]
        self.assertNotIn("深位6", titles)
        self.assertTrue(all(p["rank"] <= 5 for p in row["persistent"]))
        md = hot.render_trend_md(hot.trend_snapshots(self.tmp, ["bilibili"], top=20))
        self.assertNotIn("深位6", md)

    def test_diffusion_ignores_deeper_ranks(self):
        self.write_snapshot("weibo", "20261221T090000000000", "2026-12-21T09:00:00+08:00", [
            self._it(1, "某品牌发布新机", 100000)], limit=5)
        self.write_snapshot("zhihu", "20261221T080000000000", "2026-12-21T08:00:00+08:00",
                            self._list(5, "知乎话题"), limit=5)
        self.write_snapshot("zhihu", "20261221T090000000000", "2026-12-21T09:00:00+08:00",
                            self._list(5, "知乎话题") + [
                                self._it(8, "如何评价某品牌发布新机？", 5000)], limit=10)
        self.assertEqual(hot.topic_diffusion(self.tmp, platforms=["weibo", "zhihu"]), [])


class DataQualityTests(unittest.TestCase):
    def test_heat_zero_is_dropped(self):
        it = hot.item(1, "置顶话题", "https://example.com", heat=0, heat_label="热度 0")
        self.assertIsNone(it["heat"])
        self.assertIsNone(it["heat_label"])
        ok = hot.item(2, "正常话题", "https://example.com", heat=123, heat_label="热度 123")
        self.assertEqual(ok["heat"], 123)
        self.assertEqual(ok["heat_label"], "热度 123")

    def test_fmt_span(self):
        self.assertEqual(hot._fmt_span(45), "45 分钟")
        self.assertEqual(hot._fmt_span(120), "2 小时")
        self.assertEqual(hot._fmt_span(90), "1.5 小时")
        self.assertEqual(hot._fmt_span(1440), "1 天")
        self.assertEqual(hot._fmt_span(1530), "1 天 1 小时")

    def test_getdaytrends_new_markup(self):
        html_text = (
            '<table><tbody>'
            '<tr><th scope="row" class="pos">1</th><td class="main">'
            '<a class="string" href="/united-states/trend/Good%20Tuesday/">Good Tuesday</a>'
            '<div class="desc"><span class="small text-muted">24.7K tweets</span></div></td>'
            '<td class="graph"></td></tr>'
            '<tr><th scope="row" class="pos">2</th><td class="main">'
            '<a class="string" href="/united-states/trend/Mahomes/">Mahomes</a>'
            '<div class="desc"><span class="small text-muted">64.7K tweets</span></div></td>'
            '<td class="graph"></td></tr>'
            '</tbody></table>'
        )
        items = hot._parse_getdaytrends(html_text, 5)
        self.assertEqual([it["title"] for it in items], ["Good Tuesday", "Mahomes"])
        self.assertEqual(items[0]["heat"], 24700)
        self.assertEqual(items[0]["heat_label"], "24.7K tweets")
        self.assertTrue(hot._getdaytrends_url("US").endswith("/united-states/"))
        self.assertTrue(hot._getdaytrends_url("JP").endswith("/japan/"))

    def test_getdaytrends_legacy_markup(self):
        html_text = (
            '<th scope="row" class="pos">1</th><td class="main">'
            '<a href="/trend/Old/">Old Trend</a>'
            '<span>12.5K tweets</span></td>'
        )
        items = hot._parse_getdaytrends(html_text, 5)
        self.assertEqual(items[0]["title"], "Old Trend")
        self.assertEqual(items[0]["heat"], 12500)

    def test_youtube_without_key_reports_missing_token(self):
        from unittest.mock import patch
        home = 'var ytInitialData = {"contents":{"twoColumnBrowseResultsRenderer":{"tabs":[{"tabRenderer":{"content":{}}}]}}};'
        with patch.dict(os.environ, {"YOUTUBE_API_KEY": ""}), \
             patch.object(hot, "http_text", return_value=home):
            with self.assertRaises(hot.FetchError) as ctx:
                hot.hot_youtube(5, "US", 5)
        self.assertEqual(ctx.exception.code, "missing_token")
        self.assertIn("YOUTUBE_API_KEY", str(ctx.exception))

    def test_reddit_public_403_hints_oauth(self):
        from unittest.mock import patch
        with patch.dict(os.environ, {"REDDIT_CLIENT_ID": "", "REDDIT_CLIENT_SECRET": ""}), \
             patch.object(hot, "http_json", side_effect=hot.FetchError("HTTP 403 from www.reddit.com", code="http_403")):
            with self.assertRaises(hot.FetchError) as ctx:
                hot.hot_reddit(5, "US", 5)
        self.assertEqual(ctx.exception.code, "http_403")
        self.assertIn("REDDIT_CLIENT_ID", str(ctx.exception))


class ProxyAutoTests(unittest.TestCase):
    def tearDown(self):
        hot.set_proxy(None)
        hot._AUTO_PROXY_DETECTED = False
        hot._AUTO_PROXY_CACHE = None

    def test_parse_scutil_proxy(self):
        text = (
            "<dictionary> {\n"
            "  HTTPEnable : 1\n  HTTPPort : 7897\n  HTTPProxy : 127.0.0.1\n"
            "  HTTPSEnable : 1\n  HTTPSPort : 7897\n  HTTPSProxy : 127.0.0.1\n"
            "  SOCKSEnable : 1\n}\n"
        )
        self.assertEqual(hot._parse_scutil_proxy(text), "http://127.0.0.1:7897")
        self.assertIsNone(hot._parse_scutil_proxy("HTTPEnable : 0\nHTTPProxy : 1.2.3.4\nHTTPPort : 80"))
        self.assertIsNone(hot._parse_scutil_proxy(""))

    def test_auto_uses_detected_proxy_for_intl(self):
        from unittest.mock import patch
        with patch.object(hot, "detect_system_proxy", return_value="http://127.0.0.1:7897"):
            hot.set_proxy("auto")
        self.assertEqual(hot.proxy_for("youtube"), "http://127.0.0.1:7897")
        self.assertEqual(hot.proxy_for("tiktok"), "http://127.0.0.1:7897")
        self.assertIsNone(hot.proxy_for("bilibili"))
        self.assertTrue(hot._PROXY_AUTO["enabled"])
        self.assertEqual(hot._PROXY_AUTO["resolved"], "http://127.0.0.1:7897")

    def test_auto_without_proxy_stays_direct(self):
        from unittest.mock import patch
        with patch.object(hot, "detect_system_proxy", return_value=None):
            hot.set_proxy("auto")
        self.assertIsNone(hot.proxy_for("youtube"))
        self.assertTrue(hot._PROXY_AUTO["enabled"])
        self.assertIsNone(hot._PROXY_AUTO["resolved"])

    def test_rule_value_auto(self):
        from unittest.mock import patch
        with patch.object(hot, "detect_system_proxy", return_value="http://127.0.0.1:7890"):
            hot.set_proxy("intl=auto")
        self.assertEqual(hot.proxy_for("reddit"), "http://127.0.0.1:7890")
        self.assertIsNone(hot.proxy_for("weibo"))

    def test_proxy_accepted_after_subcommand(self):
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            rc = hot.main(["doctor", "--proxy", "http://127.0.0.1:7897"])
        self.assertEqual(rc, 0)
        self.assertIn("proxy: all=http://127.0.0.1:7897", buf.getvalue())

    def test_schedule_embeds_proxy(self):
        tmp = tempfile.mkdtemp(prefix="social-hot-sched-proxy-")
        self.addCleanup(shutil.rmtree, tmp, ignore_errors=True)
        spec = hot.build_schedule_spec(
            skill_dir=tmp + "/skill", snap_dir=tmp + "/snap", brief_dir=tmp + "/web",
            python="/usr/bin/python3", proxy="auto")
        self.assertEqual(spec["fetch_cmd"][-2:], ["--proxy", "auto"])
        plists = hot.launchd_plists(spec)
        self.assertIn("--proxy auto", plists["collect"]["ProgramArguments"][2])
        self.assertIn("--proxy auto", hot.cron_block(spec))
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            rc = hot.main(["schedule", "install", "--snap-dir", tmp + "/snap",
                           "--brief-dir", tmp + "/web", "--backend", "cron",
                           "--proxy", "intl=http://127.0.0.1:7897", "--dry-run"])
        self.assertEqual(rc, 0)
        self.assertIn("--proxy intl=http://127.0.0.1:7897", buf.getvalue())


class DeadlineTests(unittest.TestCase):
    def tearDown(self):
        hot._TLS.deadline = None
        hot._TLS.live_probe = False

    def test_http_request_stops_when_deadline_passed(self):
        import time as _time
        from unittest.mock import patch
        calls = []

        def fake_once(*args, **kwargs):
            calls.append(1)
            return 200, b"ok", {}

        hot._TLS.deadline = _time.monotonic() - 1
        with patch.object(hot, "_request_once", side_effect=fake_once):
            with self.assertRaises(hot.FetchError) as ctx:
                hot.http_request("GET", "https://example.com", timeout=5)
        self.assertEqual(ctx.exception.code, "timeout")
        self.assertEqual(calls, [])

    def test_fetch_hot_records_limit_and_clears_deadline(self):
        original = dict(hot.ADAPTERS)
        seen = {}

        def adapter(limit, region, timeout):
            seen["deadline"] = getattr(hot._TLS, "deadline", None)
            return [hot.item(1, "topic", "https://example.com", heat=10)], "mock"

        try:
            hot.ADAPTERS.clear()
            hot.ADAPTERS["bilibili"] = adapter
            res = hot.fetch_hot("bilibili", limit=7, timeout=5)
            self.assertEqual(res["limit"], 7)
            self.assertEqual(res["status"], "ok")
            self.assertIsNotNone(seen["deadline"])
            self.assertIsNone(getattr(hot._TLS, "deadline", None))
        finally:
            hot.ADAPTERS.clear()
            hot.ADAPTERS.update(original)


class BriefV08Tests(_SnapshotFactoryMixin, unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="social-hot-v08-")
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self._build()

    def _it(self, rank, title, heat=None):
        return hot.item(rank, title, f"https://example.com/{rank}", heat=heat)

    def _build(self):
        self.write_snapshot("bilibili", "20261218T100000000000", "2026-12-18T10:00:00+08:00", [
            self._it(1, "话题A", 1000), self._it(2, "话题B", 800), self._it(3, "话题C", 300)], limit=3)
        self.write_snapshot("bilibili", "20261219T090000000000", "2026-12-19T09:00:00+08:00", [
            self._it(1, "话题B", 900), self._it(2, "话题A", 1200), self._it(3, "话题D", 400)], limit=3)
        self.write_snapshot("bilibili", "20261219T100000000000", "2026-12-19T10:00:00+08:00", [
            self._it(1, "话题A", 1500), self._it(2, "话题B", 1000), self._it(3, "话题D", 450)], limit=3)
        self.write_snapshot("weibo", "20261219T093000000000", "2026-12-19T09:30:00+08:00", [
            self._it(1, "话题A", 9000)], limit=3)

    def test_rank_history_and_sparkline(self):
        data = hot.brief_snapshots(self.tmp, date="2026-12-19", top=3)
        bili = next(r for r in data["platforms"] if r["platform"] == "bilibili")
        by_title = {it["title"]: it for it in bili["items"]}
        self.assertEqual(by_title["话题A"]["rank_history"], [1, 2, 1])
        self.assertEqual(by_title["话题B"]["rank_history"], [2, 1, 2])
        self.assertEqual(by_title["话题D"]["rank_history"], [None, 3, 3])
        self.assertEqual(hot._sparkline([1]), "")
        self.assertIn("polyline", hot._sparkline([1, 2, 1]))
        self.assertIn("排名轨迹：1 → 2 → 1", hot._sparkline([1, 2, 1]))

        html_text = hot.render_brief_html(data, refresh=60)
        self.assertIn('class="spark"', html_text)
        self.assertIn("排名轨迹：1 → 2 → 1", html_text)
        self.assertIn('id="toolbar"', html_text)
        self.assertIn('id="q"', html_text)
        self.assertIn('id="platform"', html_text)
        self.assertIn('<option value="bilibili">B站</option>', html_text)
        self.assertIn('id="filter-empty"', html_text)
        self.assertIn('data-platforms="bilibili"', html_text)
        self.assertIn("sessionStorage", html_text)
        self.assertIn('property="og:title"', html_text)
        self.assertIn('name="social-hot-generated"', html_text)
        self.assertIn('<meta http-equiv="refresh" content="60">', html_text)

    def test_archive_bundle_and_date_switcher(self):
        out = os.path.join(self.tmp, "web")
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf), contextlib.redirect_stderr(io.StringIO()):
            rc = hot.main(["brief", "--dir", self.tmp, "--date", "2026-12-19", "--top", "3",
                           "--format", "html", "--output-dir", out, "--archive-all", "--refresh", "60"])
        self.assertEqual(rc, 0)
        index = os.path.join(out, "index.html")
        for path in [index, os.path.join(out, "archive", "2026-12-18.html"),
                     os.path.join(out, "archive", "2026-12-19.html"),
                     os.path.join(out, "archive", "index.html"),
                     os.path.join(out, "archive", "manifest.json")]:
            self.assertTrue(os.path.exists(path), path)
        with open(index, "r", encoding="utf-8") as fh:
            root = fh.read()
        self.assertEqual(root, buf.getvalue())
        self.assertIn('href="archive/2026-12-18.html"', root)
        self.assertIn('href="archive/index.html"', root)
        with open(os.path.join(out, "archive", "2026-12-19.html"), "r", encoding="utf-8") as fh:
            archived = fh.read()
        self.assertIn('href="2026-12-18.html"', archived)
        self.assertIn('href="../index.html"', archived)
        self.assertIn("归档页", archived)
        with open(os.path.join(out, "archive", "index.html"), "r", encoding="utf-8") as fh:
            archive_index = fh.read()
        self.assertIn("2026-12-18", archive_index)
        self.assertIn("2026-12-19", archive_index)
        self.assertIn("最新", archive_index)
        with open(os.path.join(out, "archive", "manifest.json"), "r", encoding="utf-8") as fh:
            manifest = json.load(fh)
        self.assertEqual([e["date"] for e in manifest["entries"]], ["2026-12-18", "2026-12-19"])

    def test_archive_without_archive_all(self):
        out = os.path.join(self.tmp, "web2")
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            rc = hot.main(["brief", "--dir", self.tmp, "--date", "2026-12-19", "--top", "3",
                           "--format", "html", "--output-dir", out])
        self.assertEqual(rc, 0)
        self.assertTrue(os.path.exists(os.path.join(out, "archive", "2026-12-19.html")))
        self.assertFalse(os.path.exists(os.path.join(out, "archive", "2026-12-18.html")))
        with open(os.path.join(out, "archive", "manifest.json"), "r", encoding="utf-8") as fh:
            manifest = json.load(fh)
        self.assertEqual([e["date"] for e in manifest["entries"]], ["2026-12-19"])
        with open(os.path.join(out, "index.html"), "r", encoding="utf-8") as fh:
            root = fh.read()
        self.assertIn("历史归档", root)
        self.assertIn('href="archive/index.html"', root)


class BriefV09Tests(_SnapshotFactoryMixin, unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="social-hot-v09-")
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self._build()

    def _it(self, rank, title, heat=None, **extra):
        return hot.item(rank, title, f"https://example.com/{rank}", heat=heat, **extra)

    def _build(self):
        # bilibili: 10 -> 10 items, 7 new + 7 dropped (14 rows, starts collapsed)
        self.write_snapshot("bilibili", "20261218T100000000000", "2026-12-18T10:00:00+08:00", [
            self._it(1, "苹果", 1000), self._it(2, "香蕉", 900), self._it(3, "葡萄", 800),
            self._it(4, "旧题D", 700), self._it(5, "旧题E", 600), self._it(6, "旧题F", 500),
            self._it(7, "旧题G", 400), self._it(8, "旧题H", 300)], limit=8)
        self.write_snapshot("bilibili", "20261219T090000000000", "2026-12-19T09:00:00+08:00", [
            self._it(1, "苹果", 1000), self._it(2, "香蕉", 900), self._it(3, "葡萄", 800),
            self._it(4, "旧题D", 700), self._it(5, "旧题E", 600), self._it(6, "旧题F", 500),
            self._it(7, "旧题G", 400), self._it(8, "旧题H", 300), self._it(9, "旧题I", 200),
            self._it(10, "旧题J", 100)], limit=10)
        self.write_snapshot("bilibili", "20261219T100000000000", "2026-12-19T10:00:00+08:00", [
            self._it(1, "苹果", 1500), self._it(2, "香蕉", 1000), self._it(3, "葡萄", 900),
            self._it(4, "新题K1", 800), self._it(5, "新题K2", 700), self._it(6, "新题K3", 600),
            self._it(7, "新题K4", 500), self._it(8, "新题K5", 400), self._it(9, "新题K6", 300),
            {"rank": 10, "title": "置顶占位", "url": "https://example.com/z", "heat": 0,
             "heat_label": "热度 0"}], limit=10)
        # weibo: same 3 topics, no changes between its two snapshots
        self.write_snapshot("weibo", "20261219T093000000000", "2026-12-19T09:30:00+08:00", [
            self._it(1, "苹果", 9000), self._it(2, "香蕉", 8000), self._it(3, "葡萄", 7000)], limit=3)
        self.write_snapshot("weibo", "20261219T103000000000", "2026-12-19T10:30:00+08:00", [
            self._it(1, "苹果", 9500), self._it(2, "香蕉", 8100), self._it(3, "葡萄", 7000)], limit=3)
        # douyin: small change group (2 rows, starts expanded)
        self.write_snapshot("douyin", "20261219T090000000000", "2026-12-19T09:00:00+08:00", [
            self._it(1, "甲方", 500), self._it(2, "乙方", 400)], limit=2)
        self.write_snapshot("douyin", "20261219T100000000000", "2026-12-19T10:00:00+08:00", [
            self._it(1, "甲方", 520), self._it(2, "丙方", 300)], limit=2)

    def test_count_badge(self):
        self.assertEqual(hot._count_badge(5, 6, "组"), '<span class="count">显示 5 / 共 6 组</span>')
        self.assertEqual(hot._count_badge(3, 3, "条"), '<span class="count">共 3 条</span>')

    def test_collapsible_changes_and_count_badges(self):
        data = hot.brief_snapshots(self.tmp, date="2026-12-19", top=1)
        html_text = hot.render_brief_html(data, stale_after_hours=0)
        # stat cards are anchor links into the page sections
        self.assertIn('<a class="stat" href="#topics">', html_text)
        self.assertIn('<a class="stat" href="#changes">', html_text)
        self.assertIn('<a class="stat" href="#trend">', html_text)
        # top=1 truncates the 3 cross-platform topics / diffusion groups
        self.assertEqual(html_text.count("显示 1 / 共 3 组"), 2)
        # big change group (14 rows) starts collapsed, small one (2 rows) stays open
        self.assertIn('data-platforms="bilibili" data-search="b站 bilibili" data-open="0">', html_text)
        self.assertIn('data-platforms="douyin" data-search="抖音 douyin" data-open="1" open>', html_text)
        self.assertIn('<span class="change-counts">新上榜 7 · 掉榜 7</span>', html_text)
        self.assertIn('<span class="change-counts">新上榜 1 · 掉榜 1</span>', html_text)
        self.assertIn("较上一份快照 · 共 16 条", html_text)
        # section counts are explicit when trend lists are truncated by --top
        self.assertIn("显示 3 / 共 7 条", html_text)  # persistent rows vs totals
        self.assertIn("显示 3 / 共 6 条", html_text)  # rising rows vs totals

    def test_data_at_and_stale_banner(self):
        data = hot.brief_snapshots(self.tmp, date="2026-12-19", top=3)
        self.assertEqual(data["data_at"], "2026-12-19T10:30:00+08:00")
        fresh = hot.render_brief_html(data, stale_after_hours=12,
                                      now=hot._parse_iso("2026-12-19T15:00:00+08:00"))
        self.assertIn('id="stale" role="status" hidden', fresh)
        self.assertIn("数据时间 12-19 10:30", fresh)
        stale = hot.render_brief_html(data, stale_after_hours=12,
                                      now=hot._parse_iso("2026-12-20T12:00:00+08:00"))
        self.assertIn('<div class="stale" id="stale" role="status">', stale)
        self.assertIn('<span id="stale-age">1 天 1 小时</span>未更新', stale)
        # archive pages are historical: never flagged as stale
        archived = hot.render_brief_html(data, archive_mode=True, stale_after_hours=12,
                                         now=hot._parse_iso("2026-12-25T12:00:00+08:00"))
        self.assertNotIn('id="stale"', archived)

    def test_inline_script_has_shortcuts_and_details_logic(self):
        data = hot.brief_snapshots(self.tmp, date="2026-12-19", top=3)
        html_text = hot.render_brief_html(data, refresh=30)
        self.assertIn('ev.key === "/"', html_text)
        self.assertIn("nav.dates a[rel=\"prev\"]", html_text)
        self.assertIn('grp.tagName === "DETAILS"', html_text)
        self.assertIn('grp.getAttribute("data-open") === "1"', html_text)
        self.assertIn("var STALE_HOURS = 12;", html_text)
        self.assertIn("var IS_ARCHIVE = false;", html_text)
        self.assertIn("<kbd>/</kbd>", html_text)
        self.assertIn("点击平台名展开", html_text)
        self.assertNotIn("__STALE_HOURS__", html_text)
        self.assertNotIn("__ARCHIVE__", html_text)

    def test_legacy_heat_zero_is_cleaned_on_load(self):
        data = hot.brief_snapshots(self.tmp, date="2026-12-19", top=10)
        bili = next(r for r in data["platforms"] if r["platform"] == "bilibili")
        pinned = next(it for it in bili["items"] if it["title"] == "置顶占位")
        self.assertIsNone(pinned["heat"])
        self.assertIsNone(pinned["heat_label"])
        html_text = hot.render_brief_html(data, stale_after_hours=0)
        self.assertNotIn("热度 0", html_text)

    def test_archive_bundle_cards_and_no_refresh_on_archives(self):
        out = os.path.join(self.tmp, "web")
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            rc = hot.main(["brief", "--dir", self.tmp, "--date", "2026-12-19", "--top", "3",
                           "--format", "html", "--output-dir", out, "--archive-all", "--refresh", "60"])
        self.assertEqual(rc, 0)
        with open(os.path.join(out, "index.html"), "r", encoding="utf-8") as fh:
            root = fh.read()
        self.assertIn('<meta http-equiv="refresh" content="60">', root)
        with open(os.path.join(out, "archive", "2026-12-19.html"), "r", encoding="utf-8") as fh:
            archived = fh.read()
        self.assertNotIn('<meta http-equiv="refresh"', archived)
        self.assertNotIn('id="stale"', archived)  # archive pages are never flagged as stale
        self.assertIn("var IS_ARCHIVE = true;", archived)
        with open(os.path.join(out, "archive", "index.html"), "r", encoding="utf-8") as fh:
            archive_index = fh.read()
        self.assertIn('class="arch-card" href="2026-12-19.html"', archive_index)
        self.assertIn('class="arch-card" href="2026-12-18.html"', archive_index)
        self.assertIn("周六", archive_index)
        self.assertIn("最新", archive_index)
        self.assertIn("累计收录", archive_index)
        self.assertIn('href="../index.html"', archive_index)
        self.assertIn('class="arch-bar"', archive_index)
        self.assertNotIn("<table>", archive_index)


class BriefV10Tests(_SnapshotFactoryMixin, unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="social-hot-v10-")
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)

    def _it(self, rank, title, heat=None):
        return hot.item(rank, title, f"https://example.com/{rank}", heat=heat)

    def _build_cross_and_surge(self):
        self.write_snapshot("bilibili", "20261219T090000000000", "2026-12-19T09:00:00+08:00", [
            self._it(1, "苹果", 100)] + [self._it(r, f"旧闻{r}", 50) for r in range(2, 11)], limit=10)
        self.write_snapshot("bilibili", "20261219T100000000000", "2026-12-19T10:00:00+08:00", [
            self._it(1, "苹果", 250)] + [self._it(r, f"突发新闻{r}", 60) for r in range(2, 11)], limit=10)
        self.write_snapshot("weibo", "20261219T110000000000", "2026-12-19T11:00:00+08:00", [
            self._it(2, "苹果", 500), self._it(3, "政策新规发布", 400)], limit=5)

    def test_resolve_watch_custom_presets_and_limits(self):
        kws = hot.resolve_watch("AI, 芯片，楼市", ["ai"])
        self.assertEqual(kws[0], "AI")
        self.assertEqual(kws.count("AI"), 1)
        self.assertIn("芯片", kws)
        self.assertIn("楼市", kws)
        self.assertIn("大模型", kws)  # from ai preset
        all_kws = hot.resolve_watch("", "all")
        for sample in ("AI", "政策", "融资", "芯片"):
            self.assertIn(sample, all_kws)
        self.assertEqual(len(hot.resolve_watch(", ".join(f"词{i}" for i in range(60)))), 30)
        self.assertEqual(hot.resolve_watch("", None), [])
        with self.assertRaises(ValueError):
            hot.resolve_watch("", "not-a-pack")

    def test_keyword_matching_word_boundaries(self):
        self.assertEqual(hot.match_keywords("he said it again", ["AI"]), [])
        self.assertEqual(hot.match_keywords("国产AI芯片发布", ["AI"]), ["AI"])
        self.assertEqual(hot.match_keywords("新公司IPO获批", ["IPO"]), ["IPO"])
        self.assertEqual(hot.match_keywords("RIPObot", ["IPO"]), [])
        self.assertEqual(hot.match_keywords("并购重组完成", ["并购"]), ["并购"])

    def test_classify_tags(self):
        tags = hot.classify_tags("央行宣布政策调整，A股大涨")
        self.assertIn("政策监管", tags)
        self.assertIn("财经商业", tags)
        self.assertIn("科技AI", hot.classify_tags("AI大模型发布"))
        self.assertEqual(hot.classify_tags(""), [])
        self.assertLessEqual(len(hot.classify_tags("AI 融资 政策 汽车 房价 电影 旅游 美国")), 3)

    def test_verdicts_alerts_and_watch_section(self):
        self._build_cross_and_surge()
        data = hot.brief_snapshots(self.tmp, date="2026-12-19", top=1,
                                   watch="突发新闻2,政策", watch_packs=["ai"])
        self.assertIn("突发新闻2", data["watch"])
        cross = next(c for c in data["cross_platform"] if "苹果" in c["topic"])
        self.assertIn("2 个平台", cross["verdict"])
        self.assertIn("扩散至 微博 #2", cross["verdict"])
        self.assertTrue(data["trend"]["diffusion"])
        self.assertTrue(all(c.get("verdict") for c in data["trend"]["diffusion"]))
        kinds = {a["kind"] for a in data["alerts"]}
        self.assertIn("heat_surge", kinds)  # 100 -> 250 = +150%
        self.assertTrue("churn_high" in kinds or "churn_platform" in kinds)
        self.assertIn("missing_platforms", kinds)

        # rank #2 watch item still shows even though top=1 truncates Top 1 lists
        html_text = hot.render_brief_html(data, stale_after_hours=0)
        self.assertIn('<section id="watch">', html_text)
        self.assertIn('id="watch-input"', html_text)
        self.assertIn('data-pack="ai"', html_text)
        self.assertIn('data-pack="all"', html_text)
        self.assertIn("突发新闻2", html_text.split('<section id="watch">')[1].split("</section>")[0])
        self.assertIn('<section id="sentinel">', html_text)
        self.assertIn('id="tagbar"', html_text)
        self.assertIn('id="only-notes"', html_text)
        self.assertIn('id="export-notes"', html_text)
        self.assertIn('class="verdict"', html_text)
        self.assertIn('data-tags="', html_text)
        self.assertIn('data-note-key="', html_text)
        for placeholder in ("__INITIAL_WATCH__", "__TAG_NAMES__", "__STALE_HOURS__"):
            self.assertNotIn(placeholder, html_text)

        md = hot.render_brief_md(data)
        self.assertIn("## 重点关注（关注词命中）", md)
        self.assertIn("## 数据哨兵", md)
        self.assertIn("结论：", md)

    def test_html_watch_data_island_escapes_script_breakout(self):
        danger_title = '</script><script>alert("xss")</script>'
        raw_item = {"rank": 1, "title": danger_title, "url": "https://example.com/1",
                    "heat": None, "heat_label": None}
        self.write_snapshot("bilibili", "20261219T100000000000", "2026-12-19T10:00:00+08:00",
                            [raw_item], limit=1)
        data = hot.brief_snapshots(self.tmp, date="2026-12-19", top=1, watch="danger")
        html_text = hot.render_brief_html(data, stale_after_hours=0)
        self.assertNotIn('</script><script>alert("xss")</script>', html_text)
        self.assertIn('<\\/script>', html_text)

    def test_brief_cli_watch_and_invalid_pack(self):
        self._build_cross_and_surge()
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf), contextlib.redirect_stderr(io.StringIO()):
            rc = hot.main(["brief", "--dir", self.tmp, "--date", "2026-12-19", "--top", "1",
                           "--watch", "苹果", "--watch-pack", "ai", "--format", "json"])
        self.assertEqual(rc, 0)
        payload = json.loads(buf.getvalue())
        self.assertIn("苹果", payload["watch"])
        self.assertIn("大模型", payload["watch"])
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()) as err:
            rc = hot.main(["brief", "--dir", self.tmp, "--watch-pack", "bogus", "--format", "json"])
        self.assertEqual(rc, 2)
        self.assertIn("unknown watch preset", err.getvalue())

    def test_audit_log_records_without_secrets(self):
        old_rules = dict(hot._PROXY_RULES)
        hot.set_proxy("http://user:secretpass@127.0.0.1:7890")
        try:
            results = [
                {"platform": "x", "status": "ok", "count": 5, "backend": "mock",
                 "latency_ms": 321, "error_code": None,
                 "error": "http://user:secretpass@example.com/key=SECRET"},
                {"platform": "reddit", "status": "failed", "count": 0, "backend": None,
                 "latency_ms": 1200, "error_code": "http_403", "error": "token=SECRET"},
            ]
            path = os.path.join(self.tmp, "logs", "audit.jsonl")
            hot.append_audit_log(path, results)
            hot.append_audit_log(path, results[:1])
        finally:
            hot._PROXY_RULES.clear()
            hot._PROXY_RULES.update(old_rules)
        with open(path, "r", encoding="utf-8") as fh:
            text = fh.read()
        self.assertNotIn("SECRET", text)
        self.assertNotIn("secretpass", text)
        lines = [json.loads(line) for line in text.strip().splitlines()]
        self.assertEqual(len(lines), 3)
        self.assertEqual(lines[0]["platform"], "x")
        self.assertTrue(lines[0]["proxied"])
        self.assertEqual(lines[0]["latency_ms"], 321)
        self.assertEqual(lines[1]["error_code"], "http_403")

    def test_fetch_cli_audit_log_and_schedule_flags(self):
        def fake_adapter(limit, region, timeout):
            return [self._it(1, "审计话题", 10)], "mock_audit"
        original = hot.ADAPTERS.get("bilibili")
        hot.ADAPTERS["bilibili"] = fake_adapter
        try:
            audit = os.path.join(self.tmp, "fetch-audit.jsonl")
            with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
                rc = hot.main(["fetch", "bilibili", "--limit", "1", "--format", "json", "--audit-log", audit])
            self.assertEqual(rc, 0)
            self.assertTrue(os.path.exists(audit))
        finally:
            if original is not None:
                hot.ADAPTERS["bilibili"] = original

        spec = hot.build_schedule_spec(skill_dir=self.tmp, snap_dir=self.tmp + "/s",
                                       brief_dir=self.tmp + "/w", watch="政策", watch_packs=["ai"])
        self.assertIn("--audit-log", spec["fetch_cmd"])
        self.assertIn("--watch", spec["brief_cmd"])
        joined = " ".join(spec["brief_cmd"])
        self.assertIn("政策", joined)
        self.assertIn("大模型", joined)
        rc, msg = hot.run_schedule("install", skill_dir=self.tmp, snap_dir=self.tmp + "/s",
                                   brief_dir=self.tmp + "/w", backend="cron", dry_run=True,
                                   watch_packs="bogus")
        self.assertEqual(rc, 2)
        self.assertIn("watch preset", msg)


class BriefV11BilingualTests(_SnapshotFactoryMixin, unittest.TestCase):
    """v0.11.0: bilingual output + first-collection baseline + simultaneous-vs-diffusion verdicts."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="social-hot-v11-")
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.addCleanup(hot.set_lang, "zh")

    def tearDown(self):
        hot.set_lang("zh")

    def _it(self, rank, title, heat=None):
        return hot.item(rank, title, f"https://example.com/{rank}", heat=heat)

    def _build_two_rounds(self):
        # Round 1 (09:00): baseline only, identical items on two platforms.
        self.write_snapshot("bilibili", "20261219T090000000000", "2026-12-19T09:00:00+08:00", [
            self._it(1, "苹果", 100), self._it(2, "旧闻A", 50), self._it(3, "旧闻B", 40)], limit=3)
        self.write_snapshot("weibo", "20261219T090000000000", "2026-12-19T09:00:00+08:00", [
            self._it(1, "苹果", 500), self._it(2, "旧闻C", 300)], limit=2)
        # Round 2 (11:00): same topic on both platforms, 2h apart in collection time.
        self.write_snapshot("bilibili", "20261219T110000000000", "2026-12-19T11:00:00+08:00", [
            self._it(1, "苹果", 250), self._it(2, "旧闻A", 50), self._it(3, "旧闻B", 40)], limit=3)
        self.write_snapshot("weibo", "20261219T110000000000", "2026-12-19T11:00:00+08:00", [
            self._it(1, "苹果", 900), self._it(2, "旧闻C", 300)], limit=2)

    # -- simultaneous vs diffusion ---------------------------------------

    def test_simultaneous_boards_are_not_called_diffusion(self):
        members = [
            {"platform": "bilibili", "name": "B站", "rank": 1, "title": "苹果"},
            {"platform": "weibo", "name": "微博", "rank": 2, "title": "苹果"},
        ]
        same = {"bilibili": "2026-12-19T09:00:00+08:00", "weibo": "2026-12-19T09:00:00+08:00"}
        zh = hot.cross_verdict("苹果", members, same)
        self.assertIn("同步上榜", zh)
        self.assertNotIn("扩散", zh)
        en = hot.cross_verdict("苹果", members, same, "en")
        self.assertIn("at the same time", en)
        self.assertNotIn("spread over", en)
        self.assertNotIn("扩散", en)
        # 3 minutes apart is still "same round", not diffusion.
        near = {"bilibili": "2026-12-19T09:00:00+08:00", "weibo": "2026-12-19T09:03:00+08:00"}
        self.assertIn("同步上榜", hot.cross_verdict("苹果", members, near))
        # 10+ minutes apart IS diffusion.
        far = {"bilibili": "2026-12-19T09:00:00+08:00", "weibo": "2026-12-19T11:00:00+08:00"}
        self.assertIn("扩散至", hot.cross_verdict("苹果", members, far))
        self.assertIn("spread over 2 h", hot.cross_verdict("苹果", members, far, "en"))

    # -- first-collection baseline ----------------------------------------

    def test_first_collection_produces_friendly_baseline_not_empty_wall(self):
        self.write_snapshot("bilibili", "20261219T090000000000", "2026-12-19T09:00:00+08:00", [
            self._it(1, "苹果", 100), self._it(2, "旧闻A", 50)], limit=2)
        data = hot.brief_snapshots(self.tmp, date="2026-12-19", top=2)
        baseline = data["baseline"]
        self.assertEqual(baseline["platforms"], ["bilibili"])
        self.assertIn("首轮基线采集", baseline["hint"])
        self.assertIn("Baseline collected for 1 platform", baseline["hint_alt"])
        html_text = hot.render_brief_html(data, stale_after_hours=0)
        self.assertIn('id="baseline"', html_text)
        self.assertIn("下一轮采集后这里会自动出现换榜与趋势", html_text)
        self.assertIn("after the next round", html_text)
        # The changes section shows the friendly empty state, not a bare "no changes".
        changes_html = html_text.split('<section id="changes">')[1].split("</section>")[0]
        self.assertIn("首次基线采集", changes_html)
        self.assertNotIn("暂无对比基线", changes_html)

    def test_baseline_hint_disappears_after_second_round(self):
        # Fresh directory holding only round 1 (09:00): baseline for both platforms.
        self._build_two_rounds()
        first = os.path.join(self.tmp, "first")
        for slug in ("bilibili", "weibo"):
            os.makedirs(os.path.join(first, slug), exist_ok=True)
            src = os.path.join(self.tmp, slug, "20261219T090000000000.json")
            shutil.copy(src, os.path.join(first, slug, "20261219T090000000000.json"))
        d0 = hot.brief_snapshots(first, date="2026-12-19", top=3)
        self.assertEqual(d0["baseline"]["platforms"], ["bilibili", "weibo"])
        self.assertIn("首轮基线采集", d0["baseline"]["hint"])
        self.assertIn("Baseline collected", d0["baseline"]["hint_alt"])
        # Both rounds present: no baseline hint, real cross-platform topic instead.
        self._build_two_rounds()
        second = hot.brief_snapshots(self.tmp, date="2026-12-19", top=3)
        self.assertEqual(second["baseline"]["platforms"], [])
        self.assertEqual(second["baseline"]["hint"], "")
        self.assertIn("苹果", [c["topic"] for c in second["cross_platform"]])

    # -- bilingual markdown ------------------------------------------------

    def test_english_markdown_and_html(self):
        self._build_two_rounds()
        hot.set_lang("en")
        data = hot.brief_snapshots(self.tmp, date="2026-12-19", top=3)
        self.assertEqual(data["title"], "Daily Hot Topics Brief · 2026-12-19")
        self.assertTrue(data["cross_platform"])
        cross = data["cross_platform"][0]
        self.assertIn("platforms", cross["verdict_en"])
        self.assertTrue(cross["verdict_en"].isascii() or "（" not in cross["verdict_en"])
        md = hot.render_brief_md(data)
        self.assertIn("# Daily Hot Topics Brief · 2026-12-19", md)
        self.assertIn("## 1. Cross-platform topics", md)
        self.assertIn("## 5. Data notes", md)
        self.assertNotIn("## 一、", md)
        self.assertNotIn("数据说明", md)
        # Unsetting the thread-local language returns to Chinese (default).
        hot.set_lang("zh")
        zh_md = hot.render_brief_md(hot.brief_snapshots(self.tmp, date="2026-12-19", top=3))
        self.assertIn("## 一、跨平台热议", zh_md)

        # HTML generated in English starts in English and still carries Chinese nodes for the toggle.
        hot.set_lang("en")
        en_data = hot.brief_snapshots(self.tmp, date="2026-12-19", top=3)
        html_text = hot.render_brief_html(en_data, stale_after_hours=0)
        self.assertIn('<html lang="en" data-lang="en">', html_text)
        self.assertIn('<h1>Daily Hot Topics Brief · 2026-12-19</h1>', html_text)
        self.assertIn('id="lang-toggle"', html_text)
        self.assertIn('class="i-zh lang-off"', html_text)
        self.assertIn('class="i-en"', html_text)
        for placeholder in ("__LANG__", "__EXPORT_LABEL__"):
            self.assertNotIn(placeholder, html_text)

    def test_html_default_language_is_chinese_with_english_fallback_nodes(self):
        self._build_two_rounds()
        data = hot.brief_snapshots(self.tmp, date="2026-12-19", top=3)
        html_text = hot.render_brief_html(data, stale_after_hours=0)
        self.assertIn('<html lang="zh-CN" data-lang="zh">', html_text)
        self.assertIn('class="i-zh"', html_text)
        self.assertIn('class="i-en lang-off"', html_text)
        # The Chinese page still contains the English strings for one-click switching.
        self.assertIn("Cross-platform topics", html_text)
        self.assertIn("Daily Hot Topics Brief", html_text)
        self.assertIn("Watchlist", html_text)
        self.assertIn("Data sentinel", html_text)
        # Count chips and platform options keep the exact Chinese form for the default page.
        self.assertIn('<option value="bilibili">B站</option>', html_text)
        self.assertIn('id="lang-toggle"', html_text)
        # Count chips stay Chinese on the default page and render "Showing X / Y groups" in English.
        self.assertIn("共 5 条", html_text)
        self.assertIn("5 items", html_text)
        self.assertIn("显示", html_text)

    def test_english_renders_for_diff_trend_and_archive_index(self):
        self._build_two_rounds()
        hot.set_lang("en")
        diff_md = hot.render_diff_md(hot.diff_snapshots(self.tmp, ["bilibili", "weibo"]))
        self.assertIn("# Hot list changes", diff_md)
        trend_md = hot.render_trend_md(hot.trend_snapshots(self.tmp, ["bilibili"]))
        self.assertIn("# Hot list trend analysis", trend_md)
        arch = hot.render_archive_index([
            {"date": "2026-12-19", "generated_at": "2026-12-19T21:05:00+08:00",
             "platforms_included": 2, "platforms_total": 12, "items_total": 5,
             "cross_platform_topics": 1, "new_items": 3, "dropped_items": 2,
             "persistent_items": 1, "rising_items": 1},
        ], latest_date="2026-12-19")
        self.assertIn('<html lang="en">', arch)
        self.assertIn("Daily Hot Topics Brief · Archive", arch)
        self.assertIn("Open latest", arch)
        hot.set_lang("zh")
        zh_arch = hot.render_archive_index([{"date": "2026-12-19"}])
        self.assertIn("每日热点简报 · 历史归档", zh_arch)

    def test_cli_lang_en_switches_markdown_and_html(self):
        self._build_two_rounds()
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf), contextlib.redirect_stderr(io.StringIO()):
            rc = hot.main(["brief", "--dir", self.tmp, "--date", "2026-12-19", "--top", "2",
                           "--lang", "en", "--format", "markdown"])
        self.assertEqual(rc, 0)
        out = buf.getvalue()
        self.assertIn("# Daily Hot Topics Brief · 2026-12-19", out)
        self.assertIn("## 5. Data notes", out)
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf), contextlib.redirect_stderr(io.StringIO()):
            rc = hot.main(["-L", "en", "platforms"])
        self.assertEqual(rc, 0)
        self.assertIn("# social-hot supported platforms", buf.getvalue())
        # --lang en on a subcommand is not sticky: the next call defaults to Chinese again.
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf), contextlib.redirect_stderr(io.StringIO()):
            rc = hot.main(["platforms"])
        self.assertEqual(rc, 0)
        self.assertIn("# social-hot 支持平台", buf.getvalue())
        self.assertEqual(hot._lang_full(None), "zh")

    def test_schedule_spec_carries_lang_en(self):
        spec = hot.build_schedule_spec(skill_dir=self.tmp, snap_dir=self.tmp + "/s",
                                       brief_dir=self.tmp + "/w", lang="en")
        self.assertIn("--lang", spec["brief_cmd"])
        self.assertEqual(spec["brief_cmd"][spec["brief_cmd"].index("--lang") + 1], "en")
        zh_spec = hot.build_schedule_spec(skill_dir=self.tmp, snap_dir=self.tmp + "/s2",
                                          brief_dir=self.tmp + "/w2")
        self.assertNotIn("--lang", zh_spec["brief_cmd"])

    def test_bundle_carries_lang_to_archive_pages(self):
        self._build_two_rounds()
        data = hot.brief_snapshots(self.tmp, date="2026-12-19", top=2)
        out = os.path.join(self.tmp, "site")
        hot.set_lang("en")
        bundle = hot.write_brief_html_bundle(out, data, directory=self.tmp, archive_all=True,
                                             top=2, lang="en")
        with open(os.path.join(out, "index.html"), "r", encoding="utf-8") as fh:
            index_html = fh.read()
        with open(os.path.join(out, "archive", "index.html"), "r", encoding="utf-8") as fh:
            archive_index = fh.read()
        with open(os.path.join(out, "archive", "2026-12-19.html"), "r", encoding="utf-8") as fh:
            archive_page = fh.read()
        self.assertIn('<html lang="en" data-lang="en">', index_html)
        self.assertIn('<html lang="en" data-lang="en">', archive_page)
        self.assertIn("Daily Hot Topics Brief · Archive", archive_index)
        self.assertEqual(bundle["archive_index"], os.path.join(out, "archive", "index.html"))
        self.assertIn('href="archive/index.html"', index_html)
        self.assertIn('href="index.html"', archive_page)


class RssAndRuleTests(unittest.TestCase):
    """v0.13.0: custom RSS/Atom sources and advanced watch-rule syntax."""

    def test_watch_rule_syntax(self):
        self.assertEqual(hot.match_keywords("AI 招聘", ["AI", "!招聘"]), [])
        self.assertEqual(hot.match_keywords("AI 芯片", ["AI", "!招聘"]), ["AI"])
        self.assertEqual(hot.match_keywords("AI 芯片", ["+AI+芯片"]), ["+AI+芯片"])
        self.assertEqual(hot.match_keywords("AI 芯片", ["+AI+芯片+!招聘"]), ["+AI+芯片+!招聘"])
        self.assertEqual(hot.match_keywords("AI 招聘", ["+AI+芯片+!招聘"]), [])
        self.assertEqual(hot.match_keywords("GPT-4 发布", ["/GPT-?4/"]), ["/GPT-?4/"])
        self.assertEqual(hot.match_keywords("GPT 发布", ["/GPT-?4/"]), [])
        rules = hot.resolve_watch("AI, !招聘, +芯片+算力, /GPT-4/, /a,b/")
        self.assertIn("!招聘", rules)
        self.assertIn("+芯片+算力", rules)
        self.assertIn("/GPT-4/", rules)
        self.assertIn("/a,b/", rules)

    def test_rss_feeds_merge_sort_and_dedupe(self):
        from unittest.mock import patch
        rss = (
            '<?xml version="1.0" encoding="UTF-8"?>'
            '<rss version="2.0"><channel><title>Feed A</title>'
            '<item><title>Old</title><link>https://a.example/old</link>'
            '<pubDate>Mon, 22 Dec 2026 08:00:00 +0000</pubDate><description>old</description></item>'
            '<item><title>New</title><link>https://a.example/new</link>'
            '<pubDate>Tue, 23 Dec 2026 08:00:00 +0000</pubDate></item>'
            '<item><title>New duplicate</title><link>https://a.example/new</link>'
            '<pubDate>Tue, 23 Dec 2026 07:00:00 +0000</pubDate></item>'
            '</channel></rss>'
        )
        atom = (
            '<?xml version="1.0" encoding="utf-8"?>'
            '<feed xmlns="http://www.w3.org/2005/Atom"><title>Feed B</title>'
            '<entry><title>Atom Newest</title><link rel="alternate" href="/post/1"/>'
            '<updated>2026-12-23T10:00:00Z</updated><summary>atom summary</summary></entry>'
            '</feed>'
        )
        def fake_http_text(url, *_args, **_kwargs):
            if "b.example" in url:
                return atom
            if "c.example" in url:
                raise hot.FetchError("HTTP 500 from c.example", code="http_500")
            return rss

        old_feeds, old_file = hot._RSS_FEEDS, hot._RSS_FILE
        try:
            hot.set_rss_config(
                ["https://a.example/rss", "https://b.example/atom", "https://c.example/broken"], None
            )
            with patch.object(hot, "http_text", side_effect=fake_http_text):
                items, backend = hot.hot_rss(10, "US", 5)
        finally:
            hot._RSS_FEEDS, hot._RSS_FILE = old_feeds, old_file
        self.assertEqual(backend, "rss_atom_custom_feeds")
        self.assertEqual([i["title"] for i in items], ["Atom Newest", "New", "Old"])
        self.assertEqual(items[0]["url"], "https://b.example/post/1")
        self.assertEqual(items[0]["heat_label"], "Feed B")
        self.assertEqual(items[1]["heat_label"], "Feed A")

    def test_rss_file_and_missing_config(self):
        tmp = tempfile.mkdtemp(prefix="social-hot-rss-")
        self.addCleanup(shutil.rmtree, tmp, ignore_errors=True)
        path = os.path.join(tmp, "feeds.txt")
        with open(path, "w", encoding="utf-8") as fh:
            fh.write("# comment\nMy Feed | https://example.com/rss\nhttps://example.org/atom\n")
        old_feeds, old_file = hot._RSS_FEEDS, hot._RSS_FILE
        try:
            hot.set_rss_config(None, path)
            self.assertEqual(hot.rss_feeds(), [
                ("My Feed", "https://example.com/rss"),
                ("", "https://example.org/atom"),
            ])
            self.assertTrue(hot.rss_configured())
            hot.set_rss_config(None, os.path.join(tmp, "missing.txt"))
            with self.assertRaises(hot.FetchError) as ctx:
                hot.hot_rss(5, "US", 5)
            self.assertEqual(ctx.exception.code, "missing_config")
        finally:
            hot._RSS_FEEDS, hot._RSS_FILE = old_feeds, old_file

    def test_default_slugs_include_rss_only_when_configured(self):
        tmp = tempfile.mkdtemp(prefix="social-hot-rssdir-")
        self.addCleanup(shutil.rmtree, tmp, ignore_errors=True)
        old_feeds, old_file = hot._RSS_FEEDS, hot._RSS_FILE
        old_defaults = hot._RSS_DEFAULT_FILES
        old_env = os.environ.pop("SOCIAL_HOT_RSS_FEEDS", None)
        try:
            hot._RSS_DEFAULT_FILES = ()
            hot.set_rss_config([], "")
            self.assertNotIn("rss", hot.fetch_default_slugs())
            self.assertNotIn("rss", hot.default_slugs_for_dir(tmp))
            os.makedirs(os.path.join(tmp, "rss"))
            self.assertIn("rss", hot.default_slugs_for_dir(tmp))
            hot.set_rss_config(["https://example.com/rss"], None)
            self.assertIn("rss", hot.fetch_default_slugs())
        finally:
            hot._RSS_FEEDS, hot._RSS_FILE = old_feeds, old_file
            hot._RSS_DEFAULT_FILES = old_defaults
            if old_env is not None:
                os.environ["SOCIAL_HOT_RSS_FEEDS"] = old_env


class NotifyTests(_SnapshotFactoryMixin, unittest.TestCase):
    """v0.14.0: webhook push notifications (notify) and schedule --notify."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="social-hot-notify-")
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self._write_data()

    def _it(self, rank, title, heat=None):
        return hot.item(rank, title, f"https://example.com/{rank}", heat=heat)

    def _write_data(self):
        self.write_snapshot("bilibili", "20261223T090000000000", "2026-12-23T09:00:00+08:00", [
            self._it(1, "旧闻一", 100), self._it(2, "旧闻二", 90), self._it(3, "旧闻三", 80)], limit=3)
        self.write_snapshot("bilibili", "20261223T100000000000", "2026-12-23T10:00:00+08:00", [
            self._it(1, "AI 新突破发布", 150), self._it(2, "旧闻二", 95), self._it(3, "旧闻三", 85)], limit=3)
        self.write_snapshot("weibo", "20261223T100500000000", "2026-12-23T10:05:00+08:00", [
            self._it(1, "AI 新突破发布", 500), self._it(2, "其他话题", 300)], limit=3)

    def _data(self, watch="AI", lang="zh"):
        prev = hot._LANG
        hot.set_lang(lang)
        try:
            return hot.brief_snapshots(self.tmp, date="2026-12-23", top=3, watch=watch)
        finally:
            hot.set_lang(prev)

    def test_detect_kind_and_parse_webhooks(self):
        cases = {
            "https://qyapi.weixin.qq.com/cgi-bin/webhook/send?key=abc": "wecom",
            "https://open.feishu.cn/open-apis/bot/v2/hook/xyz": "feishu",
            "https://open.larksuite.com/open-apis/bot/v2/hook/xyz": "feishu",
            "https://oapi.dingtalk.com/robot/send?access_token=t": "dingtalk",
            "https://hooks.slack.com/services/T/B/X": "slack",
            "https://discord.com/api/webhooks/1/2": "discord",
            "https://api.telegram.org/botTOKEN/sendMessage?chat_id=42": "telegram",
            "https://ntfy.sh/my-topic": "ntfy",
            "https://api.day.app/KEY": "bark",
            "https://example.com/hook": "json",
        }
        for url, kind in cases.items():
            self.assertEqual(hot.detect_webhook_kind(url), kind, url)
        self.assertEqual(hot._parse_webhook_entry("ntfy | https://ntfy.example.com/topic"),
                         ("ntfy", "https://ntfy.example.com/topic"))
        self.assertIsNone(hot._parse_webhook_entry("# comment"))
        self.assertIsNone(hot._parse_webhook_entry(""))
        for bad in ("ftp://example.com/hook", "bogus | https://example.com/hook",
                    "https://api.telegram.org/botTOKEN/sendMessage"):
            with self.assertRaises(ValueError):
                hot._parse_webhook_entry(bad)

        old_env = os.environ.pop("SOCIAL_HOT_WEBHOOKS", None)
        old_files = hot._NOTIFY_DEFAULT_FILES
        hot._NOTIFY_DEFAULT_FILES = ()
        try:
            path = os.path.join(self.tmp, "hooks.txt")
            with open(path, "w", encoding="utf-8") as fh:
                fh.write("# my hooks\nhttps://qyapi.weixin.qq.com/cgi-bin/webhook/send?key=SECRET1\n"
                         "ntfy | https://ntfy.example.com/topic\n")
            targets = hot.resolve_webhooks(None, path)
            self.assertEqual([t["kind"] for t in targets], ["wecom", "ntfy"])
            self.assertNotIn("SECRET1", json.dumps([t["target"] for t in targets]))
            self.assertIn("qyapi.weixin.qq.com/***", targets[0]["target"])
            # dedupe identical targets
            self.assertEqual(len(hot.resolve_webhooks(
                ["https://example.com/a", "https://example.com/a"], None)), 1)
            # env fallback when no CLI/file config
            os.environ["SOCIAL_HOT_WEBHOOKS"] = "https://hooks.slack.com/services/T/B/X,https://example.com/hook"
            try:
                env_targets = hot.resolve_webhooks()
                self.assertEqual([t["kind"] for t in env_targets], ["slack", "json"])
                # explicit CLI specs win over env
                explicit = hot.resolve_webhooks(["https://api.day.app/KEY"])
                self.assertEqual([t["kind"] for t in explicit], ["bark"])
            finally:
                os.environ.pop("SOCIAL_HOT_WEBHOOKS", None)
            with self.assertRaises(ValueError):
                hot.resolve_webhooks(None, os.path.join(self.tmp, "missing.txt"))
        finally:
            hot._NOTIFY_DEFAULT_FILES = old_files
            if old_env is not None:
                os.environ["SOCIAL_HOT_WEBHOOKS"] = old_env

    def test_message_sections_languages_only_and_seen(self):
        data = self._data(watch="AI")
        msg = hot.build_notify_message(data, lang="zh", max_items=5, page_url="https://example.com/brief")
        names = [s["name"] for s in msg["sections"]]
        self.assertEqual(names, ["重点关注", "跨平台共振", "新上榜", "数据哨兵"])
        self.assertEqual(len(msg["sections"][0]["items"]), 2)  # bilibili + weibo watch hits
        self.assertEqual(msg["sections"][0]["items"][0]["label"], "B站 #1")
        self.assertIn("命中 AI", msg["sections"][0]["items"][0]["note"])
        self.assertEqual(msg["sections"][1]["items"][0]["title"], "AI 新突破发布")
        self.assertEqual(msg["sections"][2]["items"][0]["title"], "AI 新突破发布")
        self.assertIn("2026-12-23", msg["title"])
        self.assertIn("完整简报：https://example.com/brief", msg["footer"])
        self.assertEqual(len(msg["keys"]), 5)  # 2 watch hits + 1 cross + 1 new + 1 alert

        # English message
        en_data = self._data(watch="AI", lang="en")
        en_msg = hot.build_notify_message(en_data, lang="en", max_items=5)
        self.assertEqual([s["name"] for s in en_msg["sections"]],
                         ["Watchlist", "Cross-platform topics", "New entries", "Sentinel alerts"])
        self.assertIn("Daily Hot Brief", en_msg["title"])
        self.assertIn("match: AI", en_msg["sections"][0]["items"][0]["note"])
        self.assertIn("platforms", en_msg["meta"])

        # --only filters
        watch_only = hot.build_notify_message(data, lang="zh", only="watch")
        self.assertEqual([s["name"] for s in watch_only["sections"]], ["重点关注"])
        alerts_only = hot.build_notify_message(data, lang="zh", only="alerts")
        self.assertEqual([s["name"] for s in alerts_only["sections"]], ["数据哨兵"])

        # max_items hides the tail but keeps the count
        capped = hot.build_notify_message(data, lang="zh", max_items=1)
        self.assertTrue(all(len(s["items"]) == 1 for s in capped["sections"]))
        self.assertGreater(capped["sections"][0]["hidden"], 0)
        self.assertEqual(len(capped["keys"]), len(capped["sections"]))
        # state advances for every fresh item (including hidden ones) so old entries never drip back
        self.assertEqual(len(capped["state_keys"]), 5)

        # incremental: seen keys are filtered out; all seen -> no sections
        seen = {k: "t" for k in msg["keys"]}
        self.assertEqual(hot.build_notify_message(data, lang="zh", seen=seen)["sections"], [])
        partial = hot.build_notify_message(data, lang="zh", seen={msg["keys"][0]: "t"})
        self.assertEqual(len(partial["keys"]), len(msg["keys"]) - 1)

    def test_payloads_per_channel(self):
        data = self._data(watch="AI")
        msg = hot.build_notify_message(data, lang="zh", page_url="https://example.com/brief")
        kinds = {
            "wecom": "https://qyapi.weixin.qq.com/cgi-bin/webhook/send?key=K",
            "feishu": "https://open.feishu.cn/open-apis/bot/v2/hook/K",
            "dingtalk": "https://oapi.dingtalk.com/robot/send?access_token=K",
            "slack": "https://hooks.slack.com/services/T/B/X",
            "discord": "https://discord.com/api/webhooks/1/2",
            "telegram": "https://api.telegram.org/botTOKEN/sendMessage?chat_id=42",
            "ntfy": "https://ntfy.sh/my-topic",
            "bark": "https://api.day.app/KEY",
            "json": "https://example.com/hook",
        }
        reqs = {}
        for kind, url in kinds.items():
            text = hot.render_webhook_text(msg, kind)
            reqs[kind] = hot._build_webhook_request(kind, url, msg, text)
        self.assertTrue(all(r[0] == "POST" for r in reqs.values()))
        wecom = reqs["wecom"][2]
        self.assertEqual(wecom["msgtype"], "markdown")
        self.assertIn("## 每日热点简报", wecom["markdown"]["content"])
        self.assertIn("[AI 新突破发布](https://example.com/1)", wecom["markdown"]["content"])
        self.assertIn("### 重点关注", wecom["markdown"]["content"])

        feishu = reqs["feishu"][2]
        self.assertEqual(feishu["msg_type"], "post")
        post = feishu["content"]["post"]["zh_cn"]
        self.assertIn("每日热点简报", post["title"])
        links = [node for row in post["content"] for node in row if node.get("tag") == "a"]
        self.assertTrue(links)
        self.assertEqual(links[0]["href"], "https://example.com/1")
        self.assertEqual(links[0]["text"], "AI 新突破发布")

        ding = reqs["dingtalk"][2]
        self.assertEqual(ding["msgtype"], "markdown")
        self.assertIn("每日热点简报", ding["markdown"]["title"])
        self.assertIn("重点关注", ding["markdown"]["text"])

        slack_text = reqs["slack"][2]["text"]
        self.assertIn("*每日热点简报", slack_text)
        self.assertIn("<https://example.com/1|AI 新突破发布>", slack_text)

        discord = reqs["discord"][2]
        self.assertEqual(discord["allowed_mentions"], {"parse": []})
        self.assertIn("[AI 新突破发布](https://example.com/1)", discord["content"])

        tg = reqs["telegram"][2]
        self.assertEqual(tg["parse_mode"], "HTML")
        self.assertIn('<a href="https://example.com/1">AI 新突破发布</a>', tg["text"])
        self.assertTrue(tg["disable_web_page_preview"])

        ntfy_method, ntfy_url, ntfy_payload, ntfy_headers, ntfy_body = reqs["ntfy"]
        self.assertIsNone(ntfy_payload)
        self.assertIn("text/plain", ntfy_headers["Content-Type"])
        self.assertEqual(ntfy_headers["Click"], "https://example.com/brief")
        self.assertIn("AI 新突破发布".encode("utf-8"), ntfy_body)

        bark = reqs["bark"][2]
        self.assertEqual(bark["url"], "https://example.com/brief")
        self.assertIn("AI 新突破发布", bark["body"])
        self.assertEqual(bark["group"], "social-hot")

        generic = reqs["json"][2]
        self.assertEqual(generic["source"], "social-hot")
        self.assertEqual(generic["version"], hot.__version__)
        self.assertIn("每日热点简报", generic["text"])

        # English Feishu posts use the en_us locale key
        en_msg = hot.build_notify_message(self._data(watch="AI", lang="en"), lang="en")
        en_post = hot._build_webhook_request("feishu", kinds["feishu"], en_msg,
                                             hot.render_webhook_text(en_msg, "feishu"))[2]
        self.assertIn("en_us", en_post["content"]["post"])

    def test_overseas_im_payloads(self):
        data = self._data(watch="AI")
        msg = hot.build_notify_message(data, lang="zh", page_url="https://example.com/brief")
        urls = {
            "whatsapp": "https://graph.facebook.com/v21.0/123/messages?access_token=WA_TOKEN&to=8613800000000",
            "line": "https://api.line.me/v2/bot/message/push?to=U123&token=LINE_TOKEN",
            "viber": "https://chatapi.viber.com/pa/send_message?token=VIBER_TOKEN&receiver=abc",
            "signal": "http://127.0.0.1:8080/v2/send?number=%2B15550001111&recipients=%2B16660002222,%2B17770003333",
            "matrix": "https://matrix.example.org/_matrix/client/v3/rooms/!room%3Aexample.org/send/m.room.message?access_token=MATRIX_TOKEN",
            "teams": "https://prod-00.westus.logic.azure.com/workflows/abc/triggers/manual/paths/invoke?api-version=2016-06-01&sig=SIG",
            "googlechat": "https://chat.googleapis.com/v1/spaces/AAAA/messages?key=K&token=T",
            "webex": "https://webexapis.com/v1/messages?roomId=ROOM123&token=WEBEX_TOKEN",
            "mattermost": "https://mattermost.example.com/hooks/HOOK1",
            "rocketchat": "https://rocket.example.com/hooks/HOOK2",
            "pushover": "https://api.pushover.net/1/messages.json?token=APP_TOKEN&user=USER_KEY",
            "gotify": "https://gotify.example.com/message?token=GOTIFY_TOKEN",
        }
        reqs = {}
        for kind, url in urls.items():
            reqs[kind] = hot._build_webhook_request(kind, url, msg, hot.render_webhook_text(msg, kind))
        legacy_teams = hot._build_webhook_request(
            "teams", "https://corp.webhook.office.com/webhookb2/abc@def/IncomingWebhook/xyz/123",
            msg, hot.render_webhook_text(msg, "teams"))

        # WhatsApp Cloud API: token -> header, to -> body, URL stripped
        method, post_url, payload, headers, raw = reqs["whatsapp"]
        self.assertEqual(method, "POST")
        self.assertNotIn("WA_TOKEN", post_url)
        self.assertNotIn("to=", post_url)
        self.assertEqual(headers["Authorization"], "Bearer WA_TOKEN")
        self.assertEqual(payload["messaging_product"], "whatsapp")
        self.assertEqual(payload["to"], "8613800000000")
        self.assertEqual(payload["type"], "text")
        self.assertIn("AI 新突破发布", payload["text"]["body"])
        self.assertFalse(payload["text"]["preview_url"])

        # LINE push
        method, post_url, payload, headers, raw = reqs["line"]
        self.assertNotIn("LINE_TOKEN", post_url)
        self.assertNotIn("to=", post_url)
        self.assertEqual(headers["Authorization"], "Bearer LINE_TOKEN")
        self.assertEqual(payload["to"], "U123")
        self.assertEqual(payload["messages"][0]["type"], "text")
        self.assertIn("AI 新突破发布", payload["messages"][0]["text"])

        # Viber REST bot
        method, post_url, payload, headers, raw = reqs["viber"]
        self.assertNotIn("VIBER_TOKEN", post_url)
        self.assertEqual(headers["X-Viber-Auth-Token"], "VIBER_TOKEN")
        self.assertEqual(payload["receiver"], "abc")
        self.assertEqual(payload["type"], "text")
        self.assertIn("AI 新突破发布", payload["text"])

        # Signal (signal-cli-rest-api): number + comma separated recipients
        method, post_url, payload, headers, raw = reqs["signal"]
        self.assertNotIn("number=", post_url)
        self.assertEqual(payload["number"], "+15550001111")
        self.assertEqual(payload["recipients"], ["+16660002222", "+17770003333"])
        self.assertIn("AI 新突破发布", payload["message"])

        # Matrix: PUT with a fresh txnId, token in header, HTML formatted body
        method, post_url, payload, headers, raw = reqs["matrix"]
        self.assertEqual(method, "PUT")
        self.assertRegex(post_url, r"/rooms/!room%3Aexample\.org/send/m\.room\.message/socialhot\d+\d{4}$")
        self.assertNotIn("MATRIX_TOKEN", post_url)
        self.assertEqual(headers["Authorization"], "Bearer MATRIX_TOKEN")
        self.assertEqual(payload["msgtype"], "m.text")
        self.assertIn("AI 新突破发布", payload["body"])
        self.assertIn('<a href="https://example.com/1">AI 新突破发布</a>', payload["formatted_body"])
        self.assertIn("<br/>", payload["formatted_body"])
        second = hot._build_webhook_request("matrix", urls["matrix"], msg, hot.render_webhook_text(msg, "matrix"))
        self.assertNotEqual(second[1], post_url)

        # Microsoft Teams: Workflows Adaptive Card vs legacy MessageCard
        payload = reqs["teams"][2]
        self.assertEqual(payload["type"], "message")
        att = payload["attachments"][0]
        self.assertEqual(att["contentType"], "application/vnd.microsoft.card.adaptive")
        card_text = att["content"]["body"][0]["text"]
        self.assertIn("每日热点简报", card_text)
        self.assertIn("[AI 新突破发布](https://example.com/1)", card_text)
        self.assertTrue(att["content"]["body"][0]["wrap"])
        self.assertEqual(legacy_teams[2]["@type"], "MessageCard")
        self.assertIn("每日热点简报", legacy_teams[2]["text"])

        # Google Chat card with HTML text
        payload = reqs["googlechat"][2]
        card = payload["cardsV2"][0]["card"]
        self.assertIn("每日热点简报", card["header"]["title"])
        chat_html = card["sections"][0]["widgets"][0]["textParagraph"]["text"]
        self.assertIn('<a href="https://example.com/1">AI 新突破发布</a>', chat_html)
        self.assertIn("<br>", chat_html)

        # Webex markdown message
        method, post_url, payload, headers, raw = reqs["webex"]
        self.assertNotIn("WEBEX_TOKEN", post_url)
        self.assertEqual(headers["Authorization"], "Bearer WEBEX_TOKEN")
        self.assertEqual(payload["roomId"], "ROOM123")
        self.assertIn("**B站 #1**", payload["markdown"])

        # Mattermost / Rocket.Chat incoming webhooks
        self.assertIn("每日热点简报", reqs["mattermost"][2]["text"])
        self.assertEqual(reqs["rocketchat"][2]["alias"], "social-hot")
        self.assertIn("每日热点简报", reqs["rocketchat"][2]["text"])

        # Pushover: form-encoded body, token/user moved out of the URL
        method, post_url, payload, headers, raw = reqs["pushover"]
        self.assertIsNone(payload)
        self.assertNotIn("APP_TOKEN", post_url)
        self.assertNotIn("user=", post_url)
        self.assertIn("x-www-form-urlencoded", headers["Content-Type"])
        from urllib.parse import parse_qs
        form = parse_qs(raw.decode("utf-8"))
        self.assertEqual(form["token"], ["APP_TOKEN"])
        self.assertEqual(form["user"], ["USER_KEY"])
        self.assertEqual(form["url"], ["https://example.com/brief"])
        self.assertIn("AI 新突破发布", form["message"][0])

        # Gotify: token stays in the query, Markdown message
        method, post_url, payload, headers, raw = reqs["gotify"]
        self.assertIn("token=GOTIFY_TOKEN", post_url)
        self.assertEqual(payload["title"], "每日热点简报 · 2026-12-23")
        self.assertEqual(payload["priority"], 5)
        self.assertIn("每日热点简报", payload["message"])

    def test_channel_catalog_and_validation(self):
        self.assertEqual(len(hot.WEBHOOK_CHANNELS), 21)
        self.assertEqual(len(hot.WEBHOOK_KINDS), 21)
        for kind in ("whatsapp", "line", "viber", "signal", "matrix", "teams", "googlechat",
                     "webex", "mattermost", "rocketchat", "pushover", "gotify"):
            self.assertIn(kind, hot.WEBHOOK_KINDS)
        # detection for the new overseas channels
        cases = {
            "https://graph.facebook.com/v21.0/123/messages?access_token=T&to=1": "whatsapp",
            "https://api.line.me/v2/bot/message/push?to=U1&token=T": "line",
            "https://chatapi.viber.com/pa/send_message?token=T&receiver=1": "viber",
            "https://matrix.example.org/_matrix/client/v3/rooms/!r:ex/send/m.room.message?access_token=T": "matrix",
            "https://prod-00.westus.logic.azure.com/workflows/x/triggers/manual/paths/invoke?sig=1": "teams",
            "https://corp.webhook.office.com/webhookb2/x/IncomingWebhook/y/z": "teams",
            "https://chat.googleapis.com/v1/spaces/S/messages?key=K&token=T": "googlechat",
            "https://webexapis.com/v1/messages?roomId=R&token=T": "webex",
            "https://api.pushover.net/1/messages.json?token=T&user=U": "pushover",
        }
        for url, kind in cases.items():
            self.assertEqual(hot.detect_webhook_kind(url), kind, url)
        # explicit kind required for self-hosted services with unknown hosts
        self.assertEqual(hot._parse_webhook_entry("mattermost | https://chat.example.com/hooks/abc"),
                         ("mattermost", "https://chat.example.com/hooks/abc"))
        self.assertEqual(hot._parse_webhook_entry("signal | http://127.0.0.1:8080/v2/send?number=%2B1&recipients=%2B2")[0], "signal")
        bad_specs = [
            "whatsapp | https://graph.facebook.com/v21.0/123/messages?to=1",              # no token
            "whatsapp | https://graph.facebook.com/v21.0/123/messages?access_token=T",     # no to
            "line | https://api.line.me/v2/bot/message/push?to=U1",                        # no token
            "viber | https://chatapi.viber.com/pa/send_message?token=T",                   # no receiver
            "signal | http://127.0.0.1:8080/v2/send?number=%2B1",                          # no recipients
            "matrix | https://matrix.example.org/_matrix/client/v3/rooms/!r/send/m.room.message",  # no token
            "matrix | https://matrix.example.org/send?access_token=T",                     # not a room send URL
            "webex | https://webexapis.com/v1/messages?token=T",                           # no roomId
            "pushover | https://api.pushover.net/1/messages.json?token=T",                 # no user
            "gotify | https://gotify.example.com/message",                                 # no token
        ]
        for spec in bad_specs:
            with self.assertRaises(ValueError, msg=spec):
                hot._parse_webhook_entry(spec)
        # `notify --channels` lists every channel in both languages and as JSON
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            rc = hot.main(["notify", "--channels"])
        self.assertEqual(rc, 0)
        out = buf.getvalue()
        self.assertIn("海外 IM 与团队协作", out)
        for kind in hot.WEBHOOK_KINDS:
            self.assertIn(f"`{kind}`", out)
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            rc = hot.main(["notify", "--channels", "--format", "json"])
        self.assertEqual(rc, 0)
        catalog = json.loads(buf.getvalue())
        self.assertEqual([c["kind"] for c in catalog["channels"]], list(hot.WEBHOOK_KINDS))
        self.assertEqual(catalog["version"], hot.__version__)
        for row in catalog["channels"]:
            self.assertTrue(row["url"].startswith("http"))
            self.assertIn(row["group"], ("cn", "intl", "push", "generic"))
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            rc = hot.main(["notify", "--channels", "--lang", "en"])
        self.assertEqual(rc, 0)
        self.assertIn("Overseas IM & team chat", buf.getvalue())
        self.assertIn("WhatsApp", buf.getvalue())
        # missing --dir is a clear error (unless --channels is used)
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            rc = hot.main(["notify", "--watch", "AI", "--dry-run"])
        self.assertEqual(rc, 2)
        self.assertIn("--dir is required", err.getvalue())

    def test_webhook_proxy_scopes(self):
        old_rules = hot._PROXY_RULES
        try:
            hot.set_proxy("intl=http://127.0.0.1:7890,cn=direct")
            self.assertEqual(hot._notify_proxy("whatsapp"), "http://127.0.0.1:7890")
            self.assertEqual(hot._notify_proxy("line"), "http://127.0.0.1:7890")
            self.assertEqual(hot._notify_proxy("matrix"), "http://127.0.0.1:7890")
            self.assertEqual(hot._notify_proxy("googlechat"), "http://127.0.0.1:7890")
            self.assertIsNone(hot._notify_proxy("wecom"))
            self.assertIsNone(hot._notify_proxy("signal"))
            self.assertIsNone(hot._notify_proxy("gotify"))
            # per-channel override wins over the group rule
            hot.set_proxy("intl=http://127.0.0.1:7890,slack=direct,matrix=http://127.0.0.1:7891")
            self.assertIsNone(hot._notify_proxy("slack"))
            self.assertEqual(hot._notify_proxy("matrix"), "http://127.0.0.1:7891")
            self.assertEqual(hot._notify_proxy("discord"), "http://127.0.0.1:7890")
        finally:
            hot._PROXY_RULES = old_rules

    def test_trimming_and_markup_escaping(self):
        items = [{"rank": r, "title": f"很长的标题{r}" + "长" * 60, "url": f"https://example.com/{r}",
                  "heat": None, "heat_label": None} for r in range(1, 6)]
        tmp2 = tempfile.mkdtemp(prefix="social-hot-trim-")
        self.addCleanup(shutil.rmtree, tmp2, ignore_errors=True)
        old_tmp = self.tmp
        self.tmp = tmp2
        try:
            for i, slug in enumerate(("bilibili", "weibo", "zhihu", "douyin")):
                self.write_snapshot(slug, f"20261223T100{i}00000000",
                                    f"2026-12-23T10:{i}0:00+08:00", items)
        finally:
            self.tmp = old_tmp
        prev = hot._LANG
        hot.set_lang("zh")
        try:
            data = hot.brief_snapshots(tmp2, date="2026-12-23", top=5, watch="标题")
        finally:
            hot.set_lang(prev)
        msg = hot.build_notify_message(data, lang="zh", max_items=0)
        self.assertEqual(len(msg["sections"][0]["items"]), 20)
        for kind, limit, unit, must_trim in (("discord", 1900, "chars", True), ("wecom", 3800, "bytes", True),
                                             ("bark", 900, "chars", True), ("telegram", 3800, "chars", False)):
            text = hot.render_webhook_text(msg, kind)
            size = len(text.encode("utf-8")) if unit == "bytes" else len(text)
            self.assertLessEqual(size, limit, f"{kind} exceeded budget")
            if must_trim:
                self.assertIn("未显示", text)
        post = hot._build_webhook_request("feishu", "https://open.feishu.cn/open-apis/bot/v2/hook/K",
                                          msg, "")[2]
        rows = post["content"]["post"]["zh_cn"]["content"]
        self.assertTrue(any(node.get("tag") == "a" for row in rows for node in row))
        post_chars = sum(len(str(node.get("text") or "")) for row in rows for node in row)
        self.assertLessEqual(post_chars, 3800)

        # hostile titles must not break markup or ping mentions
        hostile = {"rank": 1, "title": "坏]标题[ <script>@everyone</script> | x", "url": "https://example.com/a)b",
                   "heat": None, "heat_label": None}
        evil_msg = {
            "title": "T", "meta": "M", "footer": "", "lang": "zh", "keys": [],
            "sections": [{"name": "S", "items": [{
                "key": "k", "label": "L", "title": hostile["title"], "url": hostile["url"], "note": "",
            }], "hidden": 0}],
        }
        md = hot._render_notify_blocks(evil_msg, evil_msg["sections"], "md")
        self.assertNotIn("[坏]", md)  # brackets replaced so the markdown link stays intact
        self.assertIn("［", md)
        self.assertIn("https://example.com/a)b", md)  # unsafe URL is appended as plain text
        slack_text = hot._render_notify_blocks(evil_msg, evil_msg["sections"], "slack")
        self.assertNotIn("<script>", slack_text)
        self.assertIn("&lt;script&gt;", slack_text)
        self.assertNotIn("| x>", slack_text)
        tg_text = hot._render_notify_blocks(evil_msg, evil_msg["sections"], "telegram")
        self.assertNotIn("<script>", tg_text)
        self.assertIn("&lt;script&gt;", tg_text)
        self.assertIn('<a href="https://example.com/a)b">', tg_text)
        # a URL containing quotes is never placed into the href attribute
        quoted_msg = {
            "title": "T", "meta": "M", "footer": "", "lang": "zh", "keys": [],
            "sections": [{"name": "S", "items": [{
                "key": "k", "label": "L", "title": "t", "url": 'https://example.com/"onmouseover="x', "note": "",
            }], "hidden": 0}],
        }
        quoted_tg = hot._render_notify_blocks(quoted_msg, quoted_msg["sections"], "telegram")
        self.assertNotIn("<a href=", quoted_tg)

    def test_webhook_outcome(self):
        ok, err = hot._webhook_outcome("wecom", 200, '{"errcode":0,"errmsg":"ok"}')
        self.assertTrue(ok)
        ok, err = hot._webhook_outcome("wecom", 200, '{"errcode":93000,"errmsg":"invalid webhook url"}')
        self.assertFalse(ok)
        self.assertIn("93000", err)
        ok, err = hot._webhook_outcome("dingtalk", 200, '{"errcode":310000,"errmsg":"keywords not in content"}')
        self.assertFalse(ok)
        ok, err = hot._webhook_outcome("feishu", 200, '{"code":19021,"msg":"sign match fail"}')
        self.assertFalse(ok)
        ok, _ = hot._webhook_outcome("feishu", 200, '{"StatusCode":0,"StatusMessage":"success"}')
        self.assertTrue(ok)
        ok, err = hot._webhook_outcome("slack", 400, "invalid_token")
        self.assertFalse(ok)
        self.assertIn("http_400", err)
        ok, err = hot._webhook_outcome("telegram", 200, '{"ok":false,"description":"Bad Request: chat not found"}')
        self.assertFalse(ok)
        ok, _ = hot._webhook_outcome("telegram", 200, '{"ok":true,"result":{}}')
        self.assertTrue(ok)
        ok, _ = hot._webhook_outcome("bark", 200, '{"code":200,"message":"success"}')
        self.assertTrue(ok)
        ok, err = hot._webhook_outcome("bark", 200, '{"code":400,"message":"bad key"}')
        self.assertFalse(ok)
        ok, _ = hot._webhook_outcome("discord", 204, "")
        self.assertTrue(ok)
        # overseas IM / push channels
        ok, _ = hot._webhook_outcome("viber", 200, '{"status":0,"status_message":"ok"}')
        self.assertTrue(ok)
        ok, err = hot._webhook_outcome("viber", 200, '{"status":2,"status_message":"invalid receiver"}')
        self.assertFalse(ok)
        self.assertIn("invalid receiver", err)
        ok, _ = hot._webhook_outcome("pushover", 200, '{"status":1,"request":"abc"}')
        self.assertTrue(ok)
        ok, err = hot._webhook_outcome("pushover", 200, '{"status":0,"errors":["user key is invalid"]}')
        self.assertFalse(ok)
        self.assertIn("user key is invalid", err)
        ok, _ = hot._webhook_outcome("whatsapp", 200, '{"messages":[{"id":"wamid.1"}]}')
        self.assertTrue(ok)
        ok, err = hot._webhook_outcome("whatsapp", 400, '{"error":{"message":"Invalid OAuth access token","code":190}}')
        self.assertFalse(ok)
        self.assertIn("Invalid OAuth access token", err)
        ok, err = hot._webhook_outcome("whatsapp", 200, '{"error":{"message":"recipient not in 24h window","code":131047}}')
        self.assertFalse(ok)
        self.assertIn("24h window", err)
        ok, _ = hot._webhook_outcome("matrix", 200, '{"event_id":"$abc"}')
        self.assertTrue(ok)
        ok, err = hot._webhook_outcome("matrix", 200, '{"errcode":"M_FORBIDDEN","error":"Invalid access token"}')
        self.assertFalse(ok)
        self.assertIn("M_FORBIDDEN", err)
        ok, _ = hot._webhook_outcome("line", 200, "{}")
        self.assertTrue(ok)
        ok, err = hot._webhook_outcome("line", 400, '{"message":"Invalid reply token"}')
        self.assertFalse(ok)
        self.assertIn("Invalid reply token", err)
        ok, err = hot._webhook_outcome("gotify", 401, '{"error":"You are not allowed to send message","errorCode":401}')
        self.assertFalse(ok)
        self.assertIn("not allowed", err)
        ok, err = hot._webhook_outcome("signal", 400, '{"error":"Failed to send message"}')
        self.assertFalse(ok)
        self.assertIn("Failed to send", err)
        ok, err = hot._webhook_outcome("googlechat", 403, '{"error":{"code":403,"message":"The caller does not have permission"}}')
        self.assertFalse(ok)
        self.assertIn("does not have permission", err)
        ok, err = hot._webhook_outcome("webex", 401, '{"message":"Invalid token"}')
        self.assertFalse(ok)
        self.assertIn("Invalid token", err)
        # error details must never echo URLs
        ok, err = hot._webhook_outcome("json", 400, '{"message":"bad hook https://secret.example/abc"}')
        self.assertNotIn("secret.example", err)
        self.assertIn("[url]", err)

    def test_deliver_incremental_state_and_failures(self):
        from unittest.mock import patch
        data = self._data(watch="AI")
        state = os.path.join(self.tmp, "state.json")
        targets = hot.resolve_webhooks([
            "https://qyapi.weixin.qq.com/cgi-bin/webhook/send?key=TOPSECRET",
            "https://hooks.slack.com/services/T/B/SECRETPATH",
        ])
        calls = []

        def fake_post(url, payload=None, **kwargs):
            calls.append((url, payload, kwargs))
            if "slack" in url:
                return 200, "ok"
            return 200, '{"errcode":0,"errmsg":"ok"}'

        with patch.object(hot, "_post_webhook", side_effect=fake_post):
            res = hot.notify_deliver(data, webhooks=targets, state_path=state)
        self.assertEqual(res["status"], "sent")
        self.assertEqual((res["sent"], res["failed"]), (2, 0))
        self.assertTrue(res["state_updated"])
        self.assertEqual(len(calls), 2)
        self.assertNotIn("TOPSECRET", json.dumps(res))
        self.assertNotIn("SECRETPATH", json.dumps(res))
        self.assertEqual(calls[0][1]["msgtype"], "markdown")
        self.assertEqual(calls[1][1], {"text": calls[1][1]["text"]})
        with open(state, "r", encoding="utf-8") as fh:
            saved = json.load(fh)
        self.assertEqual(set(saved["seen"]), set(res["keys"]))
        self.assertTrue(res["keys"])

        # second run: nothing new -> no request at all
        calls.clear()
        with patch.object(hot, "_post_webhook", side_effect=fake_post):
            res2 = hot.notify_deliver(data, webhooks=targets, state_path=state)
        self.assertEqual(res2["status"], "no_changes")
        self.assertEqual(calls, [])

        # a new snapshot adds a brand new AI item -> only that item is pushed
        self.write_snapshot("weibo", "20261223T110000000000", "2026-12-23T11:00:00+08:00", [
            self._it(1, "AI 新突破发布", 500), self._it(2, "全新的AI话题", 450)], limit=3)
        data2 = self._data(watch="AI")
        calls.clear()
        with patch.object(hot, "_post_webhook", side_effect=fake_post):
            res3 = hot.notify_deliver(data2, webhooks=targets, state_path=state)
        self.assertEqual(res3["status"], "sent")
        self.assertTrue(res3["keys"])
        self.assertTrue(set(res3["keys"]).isdisjoint(set(res["keys"])))
        sent_text = calls[1][1]["text"]
        self.assertIn("全新的AI话题", sent_text)
        self.assertNotIn("AI 新突破发布", sent_text)

        # all channels fail: state must not advance, so the next run retries the same keys
        data3 = self._data(watch="AI")
        self.write_snapshot("weibo", "20261223T120000000000", "2026-12-23T12:00:00+08:00", [
            self._it(1, "AI 新突破发布", 500), self._it(2, "全新的AI话题", 450),
            self._it(3, "又一个AI消息", 400)], limit=3)
        data3 = self._data(watch="AI")
        with open(state, "r", encoding="utf-8") as fh:
            seen_before = json.load(fh)["seen"]
        with patch.object(hot, "_post_webhook", return_value=(500, '{"message":"boom"}')):
            res4 = hot.notify_deliver(data3, webhooks=targets, state_path=state)
        self.assertEqual(res4["status"], "failed")
        self.assertEqual((res4["sent"], res4["failed"]), (0, 2))
        self.assertFalse(res4.get("state_updated"))
        with open(state, "r", encoding="utf-8") as fh:
            self.assertEqual(json.load(fh)["seen"], seen_before)
        # retry succeeds -> the unseen keys from the failed run are delivered now
        calls.clear()
        with patch.object(hot, "_post_webhook", side_effect=fake_post):
            res5 = hot.notify_deliver(data3, webhooks=targets, state_path=state)
        self.assertEqual(res5["status"], "sent")
        self.assertEqual(set(res5["keys"]), set(res4["keys"]))

        # partial failure still counts as delivered somewhere and advances state
        with patch.object(hot, "_post_webhook", side_effect=[(200, '{"errcode":0}'), (400, "bad")]):
            res6 = hot.notify_deliver(self._data(watch="AI"), webhooks=targets, state_path=state,
                                      mode="digest")
        self.assertEqual(res6["status"], "partial")
        self.assertEqual((res6["sent"], res6["failed"]), (1, 1))

        # digest mode ignores state and resends everything
        calls.clear()
        with patch.object(hot, "_post_webhook", side_effect=fake_post):
            res7 = hot.notify_deliver(data3, webhooks=targets, state_path=state, mode="digest")
        self.assertEqual(res7["status"], "sent")
        self.assertEqual(len(calls), 2)
        self.assertTrue(res7["keys"])

    def test_deliver_dry_run_and_errors(self):
        data = self._data(watch="AI")
        res = hot.notify_deliver(data, dry_run=True)
        self.assertEqual(res["status"], "dry_run")
        self.assertIn("每日热点简报", res["message"])
        self.assertIn("重点关注", res["message"])
        targets = hot.resolve_webhooks(["https://ntfy.sh/topic-x", "https://example.com/hook",
                                        "matrix | https://matrix.example.org/_matrix/client/v3/rooms/!r:ex/send/m.room.message?access_token=SECRET"])
        res = hot.notify_deliver(data, webhooks=targets, dry_run=True)
        self.assertEqual([p["kind"] for p in res["previews"]], ["ntfy", "json", "matrix"])
        self.assertNotIn("topic-x", json.dumps(res["previews"]))
        self.assertNotIn("SECRET", json.dumps(res["previews"]))
        matrix_preview = res["previews"][2]["text"]
        self.assertNotIn("<b>", matrix_preview)
        self.assertIn("每日热点简报", matrix_preview)
        self.assertIn("(https://example.com/1)", matrix_preview)
        with self.assertRaises(ValueError):
            hot.notify_deliver(data)
        # dry-run never writes state
        state = os.path.join(self.tmp, "dry-state.json")
        hot.notify_deliver(data, dry_run=True, state_path=state)
        self.assertFalse(os.path.exists(state))

    def test_notify_cli(self):
        old_env = os.environ.pop("SOCIAL_HOT_WEBHOOKS", None)
        old_files = hot._NOTIFY_DEFAULT_FILES
        hot._NOTIFY_DEFAULT_FILES = ()
        state = os.path.join(self.tmp, "cli-state.json")
        try:
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                rc = hot.main(["notify", "--dir", self.tmp, "--watch", "AI", "--dry-run", "--state", state])
            self.assertEqual(rc, 0)
            out = buf.getvalue()
            self.assertIn("dry-run", out)
            self.assertIn("每日热点简报", out)
            self.assertIn("重点关注", out)
            self.assertFalse(os.path.exists(state))

            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                rc = hot.main(["notify", "--dir", self.tmp, "--watch", "AI", "--dry-run",
                               "--state", state, "--format", "json"])
            self.assertEqual(rc, 0)
            payload = json.loads(buf.getvalue())
            self.assertEqual(payload["status"], "dry_run")
            self.assertTrue(payload["keys"])

            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                rc = hot.main(["notify", "--dir", self.tmp, "--watch", "AI", "--lang", "en",
                               "--dry-run", "--state", state])
            self.assertEqual(rc, 0)
            self.assertIn("Watchlist", buf.getvalue())

            err = io.StringIO()
            with contextlib.redirect_stderr(err):
                rc = hot.main(["notify", "--dir", self.tmp, "--only", "watch", "--dry-run"])
            self.assertEqual(rc, 2)
            self.assertIn("--only watch requires watch keywords", err.getvalue())

            err = io.StringIO()
            with contextlib.redirect_stderr(err):
                rc = hot.main(["notify", "--dir", self.tmp, "--watch", "AI"])
            self.assertEqual(rc, 2)
            self.assertIn("no webhook configured", err.getvalue())

            err = io.StringIO()
            with contextlib.redirect_stderr(err):
                rc = hot.main(["notify", "--dir", self.tmp, "--watch", "AI", "--dry-run",
                               "--page-url", "javascript:alert(1)"])
            self.assertEqual(rc, 2)
            self.assertIn("--page-url", err.getvalue())

            err = io.StringIO()
            with contextlib.redirect_stderr(err):
                rc = hot.main(["notify", "--dir", self.tmp, "--watch", "AI", "--dry-run",
                               "--webhook", "ftp://example.com/x"])
            self.assertEqual(rc, 2)
            self.assertIn("webhook", err.getvalue())

            err = io.StringIO()
            with contextlib.redirect_stderr(err):
                rc = hot.main(["notify", "--dir", self.tmp, "--watch", "AI", "--dry-run",
                               "--platform", "myspace"])
            self.assertEqual(rc, 2)
            self.assertIn("Unknown platform", err.getvalue())

            # dry-run with explicit webhook previews the channel rendering, masked
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                rc = hot.main(["notify", "--dir", self.tmp, "--watch", "AI", "--dry-run",
                               "--webhook", "https://hooks.slack.com/services/T/B/CLI-SECRET",
                               "--state", state])
            self.assertEqual(rc, 0)
            self.assertIn("slack", buf.getvalue())
            self.assertNotIn("CLI-SECRET", buf.getvalue())
        finally:
            hot._NOTIFY_DEFAULT_FILES = old_files
            if old_env is not None:
                os.environ["SOCIAL_HOT_WEBHOOKS"] = old_env

    def test_schedule_notify_spec_and_cli(self):
        tmp = tempfile.mkdtemp(prefix="social-hot-sched-")
        self.addCleanup(shutil.rmtree, tmp, ignore_errors=True)
        spec = hot.build_schedule_spec(
            skill_dir=tmp + "/skill", snap_dir=tmp + "/snap", brief_dir=tmp + "/web",
            python="/usr/bin/python3", watch="AI,政策", proxy="auto", lang="en",
            notify=True, notify_file=tmp + "/hooks.txt", notify_mode="digest",
        )
        self.assertIsNotNone(spec["notify_cmd"])
        self.assertIn("notify", spec["notify_cmd"])
        self.assertIn("--webhook-file", spec["notify_cmd"])
        self.assertIn("--state", spec["notify_cmd"])
        self.assertIn("digest", spec["notify_cmd"])
        self.assertIn("--watch", spec["notify_cmd"])
        self.assertIn("AI,政策", spec["notify_cmd"])
        self.assertIn("--proxy", spec["notify_cmd"])
        self.assertIn("--lang", spec["notify_cmd"])
        self.assertTrue(spec["notify_state"].endswith(".notify-state.json"))
        collect = hot._collect_shell(spec)
        self.assertIn("notify", collect)
        self.assertLess(collect.index("brief"), collect.index("notify"))
        plist_collect = hot.launchd_plists(spec)["collect"]["ProgramArguments"][2]
        self.assertIn("notify", plist_collect)
        block = hot.cron_block(spec)
        self.assertIn("notify", block)

        plain = hot.build_schedule_spec(
            skill_dir=tmp + "/skill", snap_dir=tmp + "/snap", brief_dir=tmp + "/web",
            python="/usr/bin/python3")
        self.assertIsNone(plain["notify_cmd"])
        self.assertNotIn("notify", hot._collect_shell(plain))

        hooks = os.path.join(tmp, "hooks.txt")
        with open(hooks, "w", encoding="utf-8") as fh:
            fh.write("https://qyapi.weixin.qq.com/cgi-bin/webhook/send?key=SCHEDSECRET\n")
        base = ["schedule", "install", "--backend", "cron", "--dry-run",
                "--snap-dir", tmp + "/snap", "--brief-dir", tmp + "/web"]
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            rc = hot.main(base + ["--notify"])
        self.assertEqual(rc, 2)
        self.assertIn("webhook list", err.getvalue())

        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            rc = hot.main(base + ["--notify", "--notify-webhook-file", hooks])
        self.assertEqual(rc, 0)
        out = buf.getvalue()
        self.assertIn("notify", out)
        self.assertIn("hooks.txt", out)
        self.assertNotIn("SCHEDSECRET", out)

        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            rc = hot.main(base + ["--notify", "--notify-webhook-file", tmp + "/missing.txt"])
        self.assertEqual(rc, 2)
        self.assertIn("webhook file not found", err.getvalue())



class DocConsistencyTests(unittest.TestCase):
    """Keep README / SKILL / CHANGELOG / module docstring / CLI help in sync with the code."""

    def _read(self, name):
        with open(os.path.join(ROOT, name), "r", encoding="utf-8") as fh:
            return fh.read()

    def test_version_badges_and_changelog(self):
        readme = self._read("README.md")
        self.assertIn(f"version-{hot.__version__}-blue", readme)
        self.assertIn(f"## {hot.__version__} ", self._read("CHANGELOG.md"))

    def test_module_docstring_and_cli_help_are_current(self):
        doc = hot.__doc__ or ""
        self.assertNotIn("12-platform", doc)
        self.assertIn("21", doc)
        for needle in ("rss", "whatsapp", "matrix", "teams", "notify", "wecom"):
            self.assertIn(needle, doc)
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            with self.assertRaises(SystemExit):
                hot.main(["--help"])
        help_text = buf.getvalue()
        self.assertIn("RSS/Atom", help_text)
        self.assertIn("webhook", help_text)
        self.assertIn("notify", help_text)
        self.assertIn("20 social platforms", help_text)

    def test_readme_and_skill_list_every_platform_and_channel(self):
        readme = self._read("README.md")
        skill = self._read("SKILL.md")
        for _slug, name, _kind, _note in hot.PLATFORMS:
            self.assertIn(name, readme, f"README missing platform {name}")
        self.assertIn(f"{len(hot.PLATFORMS)} 个来源", readme)
        for slug in hot.PLATFORM_ORDER:
            self.assertIn(f"| `{slug}` |", skill, f"SKILL platform table missing {slug}")
        self.assertEqual(len(hot.WEBHOOK_CHANNELS), 21)
        self.assertIn(f"{len(hot.WEBHOOK_CHANNELS)} 种通道", readme)
        self.assertIn(f"共 {len(hot.WEBHOOK_CHANNELS)} 种", skill)
        for channel in hot.WEBHOOK_CHANNELS:
            self.assertIn(f"`{channel['kind']}`", skill, f"SKILL channel list missing {channel['kind']}")

class OptimizationTests(_SnapshotFactoryMixin, unittest.TestCase):
    """Coverage for the 0.16.0 reliability, concurrency, cache and UI improvements."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="social-hot-opt-")
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)

    def _http_error(self, code, retry_after=None):
        headers = email.message.Message()
        if retry_after is not None:
            headers["Retry-After"] = retry_after
        return urllib.error.HTTPError("https://example.com", code, "err", headers, None)

    def tearDown(self):
        hot._TLS.deadline = None
        hot._TLS.live_probe = False
        hot._TLS.slug = None

    def test_opener_cache_reuses_per_proxy(self):
        saved = dict(hot._OPENER_CACHE)
        hot._OPENER_CACHE.clear()
        try:
            direct = hot._opener_for(None)
            self.assertIs(direct, hot._opener_for(None))
            proxied = hot._opener_for("http://127.0.0.1:7890")
            self.assertIs(proxied, hot._opener_for("http://127.0.0.1:7890"))
            self.assertIsNot(direct, proxied)
        finally:
            hot._OPENER_CACHE.clear()
            hot._OPENER_CACHE.update(saved)

    def test_request_once_handles_gzip_and_raw_deflate(self):
        import gzip
        import zlib
        from unittest.mock import patch

        class FakeResp:
            def __init__(self, raw, encoding):
                self.status = 200
                self.headers = {"Content-Encoding": encoding}
                self._raw = raw

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def read(self):
                return self._raw

        class FakeOpener:
            def __init__(self, resp):
                self.resp = resp

            def open(self, req, timeout=None):
                return self.resp

        with patch.object(hot, "_opener_for", return_value=FakeOpener(FakeResp(gzip.compress(b"hello"), "gzip"))):
            self.assertEqual(hot._request_once("GET", "https://example.com", {}, None, 5)[1], b"hello")
        raw_deflate = zlib.compress(b"world")[2:-4]
        with patch.object(hot, "_opener_for", return_value=FakeOpener(FakeResp(raw_deflate, "deflate"))):
            self.assertEqual(hot._request_once("GET", "https://example.com", {}, None, 5)[1], b"world")

    def test_request_once_bad_compression_is_parse_error(self):
        from unittest.mock import patch

        class FakeResp:
            status = 200
            headers = {"Content-Encoding": "gzip"}

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def read(self):
                return b"\x1f\x8bnot-a-valid-gzip-stream"

        class FakeOpener:
            def open(self, req, timeout=None):
                return FakeResp()

        with patch.object(hot, "_opener_for", return_value=FakeOpener()):
            with self.assertRaises(hot.FetchError) as ctx:
                hot._request_once("GET", "https://example.com", {}, None, 5)
        self.assertEqual(ctx.exception.code, "parse_error")

    def test_http_request_skips_retry_when_deadline_tight(self):
        import time as _time
        from unittest.mock import patch

        def fake_once(*args, **kwargs):
            raise self._http_error(429, "5")

        hot._TLS.deadline = _time.monotonic() + 0.2
        with patch.object(hot, "_request_once", side_effect=fake_once), \
             patch.object(hot.time, "sleep") as sleep:
            with self.assertRaises(hot.FetchError) as ctx:
                hot.http_request("GET", "https://example.com", retries=1)
        self.assertEqual(ctx.exception.code, "http_429")
        sleep.assert_not_called()

    def test_hot_x_skips_fallback_wait_in_live_probe(self):
        from unittest.mock import patch

        html_text = '<a href="https://x.com/search?q=foo">Foo</a>'
        hot._TLS.live_probe = True
        with patch.object(hot, "http_json", return_value={}), \
             patch.object(hot, "http_text", return_value=html_text), \
             patch.object(hot.time, "sleep") as sleep:
            items, backend = hot.hot_x(2, "US", 5)
        self.assertEqual(backend, "trends24_html")
        self.assertEqual(len(items), 1)
        sleep.assert_not_called()

    def test_effective_workers_bounds(self):
        self.assertEqual(hot._effective_workers(None), 12)
        self.assertEqual(hot._effective_workers(0), 1)
        self.assertEqual(hot._effective_workers(5), 5)
        self.assertEqual(hot._effective_workers(999), 32)

    def test_fetch_all_respects_workers(self):
        from unittest.mock import patch
        import concurrent.futures

        seen = {}
        real = concurrent.futures.ThreadPoolExecutor

        def factory(*args, **kwargs):
            seen["max_workers"] = kwargs.get("max_workers")
            return real(*args, **kwargs)

        ok = {"platform": "bilibili", "status": "ok", "items": [], "count": 0}
        with patch.object(hot.concurrent.futures, "ThreadPoolExecutor", side_effect=factory), \
             patch.object(hot, "fetch_hot", return_value=ok):
            hot.fetch_all(platforms=["bilibili", "weibo", "zhihu", "x", "douyin"], workers=3)
        self.assertEqual(seen["max_workers"], 3)

    def test_doctor_live_respects_workers(self):
        from unittest.mock import patch
        import concurrent.futures

        seen = {}
        real = concurrent.futures.ThreadPoolExecutor

        def factory(*args, **kwargs):
            seen["max_workers"] = kwargs.get("max_workers")
            return real(*args, **kwargs)

        ok = {"platform": "bilibili", "status": "ok", "items": [], "count": 0}
        with patch.object(hot.concurrent.futures, "ThreadPoolExecutor", side_effect=factory), \
             patch.object(hot, "fetch_hot", return_value=ok):
            res = hot.doctor_live(platforms=["bilibili", "weibo", "zhihu", "x"], workers=2)
        self.assertEqual(seen["max_workers"], 2)
        self.assertEqual(res["summary"]["ok"], 4)

    def test_cli_workers_flag_help_and_dispatch(self):
        from unittest.mock import patch

        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            with self.assertRaises(SystemExit):
                hot.main(["fetch", "--help"])
        self.assertIn("--workers", buf.getvalue())
        seen = {}
        with patch.object(hot, "fetch_all", side_effect=lambda **kw: seen.update(kw) or {
            "platforms": [], "summary": {"ok": 0, "failed": 0, "total": 0}}), \
             contextlib.redirect_stdout(io.StringIO()):
            rc = hot.main(["fetch", "all", "--workers", "4", "--format", "json"])
        self.assertEqual(rc, 2)
        self.assertEqual(seen["workers"], 4)

    def test_cache_path_isolated_by_proxy(self):
        saved = dict(hot._PROXY_RULES)
        try:
            hot.set_proxy(None)
            direct_x = hot._cache_path("x", 10, "US")
            direct_bili = hot._cache_path("bilibili", 10, "US")
            hot.set_proxy("intl=http://127.0.0.1:7890,cn=direct")
            self.assertEqual(hot._cache_path("bilibili", 10, "US"), direct_bili)
            proxied_x = hot._cache_path("x", 10, "US")
            self.assertNotEqual(proxied_x, direct_x)
            hot.set_proxy("intl=http://127.0.0.1:7891,cn=direct")
            self.assertNotEqual(hot._cache_path("x", 10, "US"), proxied_x)
        finally:
            hot._PROXY_RULES = saved

    def test_write_cache_is_atomic(self):
        saved = hot._CACHE_DIR
        try:
            hot._CACHE_DIR = os.path.join(self.tmp, "cache")
            target = hot._cache_path("bilibili", 10, "US")
            hot._write_cache(target, {"status": "ok", "count": 1})
            with open(target, "r", encoding="utf-8") as fh:
                self.assertEqual(json.load(fh)["count"], 1)
            self.assertFalse(os.path.exists(target + ".tmp"))
        finally:
            hot._CACHE_DIR = saved

    def test_resolve_platform_filter(self):
        self.assertIsNone(hot._resolve_platform_filter("all"))
        self.assertIsNone(hot._resolve_platform_filter(None))
        self.assertEqual(hot._resolve_platform_filter("BILIBILI"), ["bilibili"])
        with self.assertRaises(ValueError):
            hot._resolve_platform_filter("bogus")
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            rc = hot.main(["diff", "--dir", self.tmp, "--platform", "bogus"])
        self.assertEqual(rc, 2)
        self.assertIn("Unknown platform", err.getvalue())

    def test_change_expand_toggle_in_html(self):
        self.write_snapshot("bilibili", "20261219T090000000000", "2026-12-19T09:00:00+08:00", [
            hot.item(1, "话题A", "https://example.com/a"),
        ])
        self.write_snapshot("bilibili", "20261219T100000000000", "2026-12-19T10:00:00+08:00", [
            hot.item(1, "话题B", "https://example.com/b"),
        ])
        data = hot.brief_snapshots(self.tmp, date="2026-12-19", top=3)
        html_text = hot.render_brief_html(data)
        self.assertIn('data-change-toggle="1"', html_text)
        self.assertIn("全部展开", html_text)
        self.assertIn("Expand all", html_text)
        self.assertIn("changeToggle.addEventListener", html_text)

    def test_main_is_split_into_handlers(self):
        self.assertEqual(set(hot._COMMANDS), {
            "platforms", "doctor", "prune", "diff", "trend", "brief", "notify", "schedule", "fetch"})
        import inspect
        self.assertLess(len(inspect.getsource(hot.main).splitlines()), 30)

    def test_load_json_text_cache_isolates_mutations(self):
        path = os.path.join(self.tmp, "snap.json")
        with open(path, "w", encoding="utf-8") as fh:
            json.dump({"platform": "weibo", "items": [{"rank": 1, "title": "A"}]}, fh)
        cache = {}
        first = hot._load_json(path, cache)
        first["items"][0]["title"] = "mutated"
        second = hot._load_json(path, cache)
        self.assertEqual(second["items"][0]["title"], "A")
        self.assertEqual(len(cache), 1)
        self.assertIn(os.path.abspath(path), cache)

    def test_brief_snapshots_shares_one_snapshot_cache(self):
        from unittest.mock import patch
        self.write_snapshot("weibo", "20261219T090000000000", "2026-12-19T09:00:00+08:00", [
            hot.item(1, "AI 突破", "https://example.com/ai", heat=100),
        ])
        self.write_snapshot("weibo", "20261219T100000000000", "2026-12-19T10:00:00+08:00", [
            hot.item(1, "AI 突破", "https://example.com/ai", heat=200),
            hot.item(2, "其他", "https://example.com/b", heat=50),
        ])
        seen = []
        orig = hot._load_json

        def spy(path, cache=None):
            seen.append(cache)
            return orig(path, cache)

        with patch.object(hot, "_load_json", side_effect=spy):
            hot.brief_snapshots(self.tmp, date="2026-12-19", top=3, watch=["AI"])
        self.assertGreater(len(seen), 2)
        self.assertTrue(all(c is seen[0] for c in seen))
        self.assertLess(len(seen[0]), len(seen))

    def _notify_fixture(self):
        self.write_snapshot("weibo", "20261219T090000000000", "2026-12-19T09:00:00+08:00", [
            hot.item(1, "AI 突破", "https://example.com/ai", heat=100),
        ])
        data = hot.brief_snapshots(self.tmp, date="2026-12-19", top=3, watch=["AI"])
        targets = hot.resolve_webhooks([f"https://example.com/hook{i}" for i in range(3)])
        return data, targets

    def test_notify_deliver_concurrent_preserves_order_and_state(self):
        from unittest.mock import patch
        data, targets = self._notify_fixture()
        state = os.path.join(self.tmp, "notify-state.json")
        with patch.object(hot, "_post_webhook", return_value=(200, "{}")):
            res = hot.notify_deliver(data, webhooks=targets, state_path=state, workers=3)
        self.assertEqual(res["status"], "sent")
        self.assertEqual((res["sent"], res["failed"]), (3, 0))
        self.assertEqual([t["kind"] for t in res["targets"]], ["json"] * 3)
        self.assertTrue(res["state_updated"])
        self.assertTrue(res["keys"])
        self.assertNotIn("TOPSECRET", json.dumps(res))

    def test_notify_deliver_concurrent_failure_does_not_advance_state(self):
        from unittest.mock import patch
        data, targets = self._notify_fixture()
        state = os.path.join(self.tmp, "notify-state.json")
        with patch.object(hot, "_post_webhook", return_value=(500, "boom")):
            res = hot.notify_deliver(data, webhooks=targets, state_path=state, workers=3)
        self.assertEqual(res["status"], "failed")
        self.assertEqual((res["sent"], res["failed"]), (0, 3))
        self.assertFalse(res.get("state_updated"))
        self.assertFalse(os.path.exists(state))

    def test_notify_cli_workers_flag(self):
        from unittest.mock import patch
        self._notify_fixture()
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            with self.assertRaises(SystemExit):
                hot.main(["notify", "--help"])
        self.assertIn("--workers", buf.getvalue())
        seen = {}
        with patch.object(hot, "notify_deliver", side_effect=lambda *a, **kw: seen.update(kw) or {
            "status": "dry_run", "targets": [], "sections": [], "message": ""}), \
             contextlib.redirect_stdout(io.StringIO()):
            rc = hot.main(["notify", "--dir", self.tmp, "--workers", "4", "--dry-run"])
        self.assertEqual(rc, 0)
        self.assertEqual(seen.get("workers"), 4)

    def test_doctor_live_md_failure_breakdown(self):
        from unittest.mock import patch
        payload = {"platforms": [
            {"platform": "threads", "name": "Threads", "ready": False, "mode": "token"},
            {"platform": "youtube", "name": "YouTube", "ready": False, "mode": "token"},
            {"platform": "tiktok", "name": "TikTok", "ready": True, "mode": "free"},
        ]}
        def fake_adapter(limit, region, timeout):
            raise hot.FetchError("blocked", code="http_403")
        orig = dict(hot.ADAPTERS)
        try:
            for slug in ("threads", "youtube", "tiktok"):
                hot.ADAPTERS[slug] = fake_adapter
            with patch.object(hot, "doctor_payload", return_value=payload):
                live = hot.doctor_live(timeout=1, platforms=["threads", "youtube", "tiktok"])
        finally:
            hot.ADAPTERS.clear()
            hot.ADAPTERS.update(orig)
        md = hot.render_doctor_live_md(live)
        self.assertIn("失败原因分组", md)
        self.assertIn("`http_403` (3)", md)
        prev = hot._LANG
        hot.set_lang("en")
        try:
            self.assertIn("Failure breakdown", hot.render_doctor_live_md(live))
        finally:
            hot.set_lang(prev)

    def test_deliver_one_target_sanitizes_error_url(self):
        from unittest.mock import patch
        data, targets = self._notify_fixture()
        msg = {
            "title": "t", "date": "2026-12-19", "keys": ["k"],
            "sections": [{"name": "watch", "items": [{"title": "AI 突破", "url": "https://example.com/ai"}]}],
        }
        with patch.object(hot, "_post_webhook", side_effect=OSError("failed https://secret.example/hook")):
            entry = hot._deliver_one_target(targets[0], msg, timeout=1)
        self.assertFalse(entry["ok"])
        self.assertIn("[url]", entry["error"])
        self.assertNotIn("secret.example", entry["error"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
