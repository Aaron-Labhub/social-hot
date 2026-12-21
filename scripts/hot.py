#!/usr/bin/env python3
"""social-hot: 12-platform public hot-list / trending fetcher (stdlib only).

Platforms
  Free, zero-config : bilibili douyin weibo zhihu xiaohongshu kuaishou wechat x
  Free best-effort  : tiktok (TikWM), youtube (trending HTML), reddit (public JSON)
  Official key      : youtube (YOUTUBE_API_KEY), reddit (REDDIT_CLIENT_ID/SECRET),
                      threads (THREADS_ACCESS_TOKEN)

Usage
  python3 -IB scripts/hot.py platforms
  python3 -IB scripts/hot.py doctor
  python3 -IB scripts/hot.py fetch bilibili --limit 10
  python3 -IB scripts/hot.py fetch all --limit 5 --format json
  python3 -IB scripts/hot.py fetch all --save-dir snapshots
  python3 -IB scripts/hot.py diff --dir snapshots
  python3 -IB scripts/hot.py trend --dir snapshots
  python3 -IB scripts/hot.py brief --dir snapshots --top 5
"""

from __future__ import annotations

import argparse
import base64
import concurrent.futures
import gzip
import html as html_lib
import json
import os
import random
import re
import socket
import ssl
import sys
import threading
import time
import unicodedata
import urllib.error
import urllib.parse
import urllib.request
import zlib
from datetime import datetime, timezone, timedelta
from email.utils import parsedate_to_datetime
from typing import Any, Callable, Dict, List, Optional, Tuple

__version__ = "0.5.0"

UA = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/125.0 Safari/537.36"
)
CN_TZ = timezone(timedelta(hours=8))

# slug, display name, path type, note
PLATFORMS: List[Tuple[str, str, str, str]] = [
    ("bilibili", "B站", "free", "综合热门视频榜"),
    ("douyin", "抖音", "free", "总热榜（含置顶）"),
    ("weibo", "微博", "free", "热搜总榜"),
    ("zhihu", "知乎", "free", "热榜 30 条"),
    ("xiaohongshu", "小红书", "free", "rednote trends SSR"),
    ("kuaishou", "快手", "free", "visionHotRank"),
    ("wechat", "微信公众号", "free", "精选文章列表（非严格热榜）"),
    ("x", "X", "free", "FxTwitter trends（美国区）"),
    ("tiktok", "TikTok", "free-risky", "TikWM feed/list（易被 403）"),
    ("youtube", "YouTube", "key-or-html", "官方 API 优先，公开 trending 页兜底"),
    ("reddit", "Reddit", "key-or-json", "官方 OAuth 优先，公开 hot.json 兜底"),
    ("threads", "Threads", "key-only", "仅官方 trending_topics，需 THREADS_ACCESS_TOKEN"),
]

PLATFORM_ORDER = [p[0] for p in PLATFORMS]
PLATFORM_NAMES = {p[0]: p[1] for p in PLATFORMS}
PLATFORM_KIND = {p[0]: p[2] for p in PLATFORMS}

BROWSER_HEADERS = {
    "User-Agent": UA,
    "Accept": "application/json, text/html;q=0.9, */*;q=0.8",
    "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
}


class FetchError(RuntimeError):
    """Raised when a platform route cannot be fetched.

    ``code`` is a stable machine-readable tag such as ``http_403``, ``http_429``,
    ``network_error``, ``timeout``, ``non_json``, ``parse_error`` or ``missing_token``.
    """

    def __init__(self, message: str, code: str = "fetch_error") -> None:
        super().__init__(message)
        self.code = code


INTL_PLATFORMS = {"x", "tiktok", "youtube", "reddit", "threads"}

# Proxy rules: scope -> proxy URL, or None to force a direct connection.
# Scopes: "all", "intl" (overseas platforms), "cn" (mainland platforms) or a slug.
# More specific scopes win: platform > group > all > direct.
_PROXY_RULES: Dict[str, Optional[str]] = {}
_PROXY_SCOPES = {"all", "intl", "cn"} | set(PLATFORM_ORDER)
_TLS = threading.local()
_CACHE_MINUTES: int = 0
_CACHE_DIR: str = os.path.join(os.path.expanduser("~"), ".cache", "social-hot")


def set_proxy(proxy: Optional[str]) -> None:
    """Configure proxy routing.

    Accepts a single URL (applies to every platform) or comma-separated rules
    ``scope=URL`` where scope is ``all`` / ``intl`` / ``cn`` / a platform slug.
    The special value ``direct`` forces a direct connection for that scope.
    """
    global _PROXY_RULES
    rules: Dict[str, Optional[str]] = {}
    text = (proxy or "").strip()
    if text:
        if "://" in text and "=" not in text.split("://", 1)[0]:
            if "," not in text or "=" not in text:
                rules["all"] = text
            else:
                rules = _parse_proxy_rules(text)
        elif "=" not in text:
            rules["all"] = text
        else:
            rules = _parse_proxy_rules(text)
    _PROXY_RULES = rules


def _parse_proxy_rules(text: str) -> Dict[str, Optional[str]]:
    rules: Dict[str, Optional[str]] = {}
    for chunk in text.split(","):
        chunk = chunk.strip()
        if not chunk:
            continue
        scope, sep, value = chunk.partition("=")
        scope = scope.strip().lower()
        value = value.strip()
        if not sep or scope not in _PROXY_SCOPES:
            raise ValueError(
                f"invalid proxy rule '{chunk}'; use a URL or scope=URL with scope in: "
                "all, intl, cn, or a platform slug"
            )
        if not value:
            raise ValueError(f"missing proxy URL in rule '{chunk}'")
        rules[scope] = None if value.lower() == "direct" else value
    return rules


def proxy_for(slug: Optional[str]) -> Optional[str]:
    """Resolve the effective proxy URL for a platform slug (None = direct)."""
    if not _PROXY_RULES:
        return None
    if slug:
        if slug in _PROXY_RULES:
            return _PROXY_RULES[slug]
        group = "intl" if slug in INTL_PLATFORMS else "cn"
        if group in _PROXY_RULES:
            return _PROXY_RULES[group]
    if "all" in _PROXY_RULES:
        return _PROXY_RULES["all"]
    return None


def set_cache(minutes: int, directory: Optional[str] = None) -> None:
    global _CACHE_MINUTES, _CACHE_DIR
    _CACHE_MINUTES = max(0, int(minutes or 0))
    if directory:
        _CACHE_DIR = os.path.expanduser(directory)


# --------------------------------------------------------------------------- #
# HTTP helpers
# --------------------------------------------------------------------------- #

def _request_once(
    method: str, url: str, headers: Dict[str, str], body: Optional[bytes], timeout: float,
) -> Tuple[int, bytes, Dict[str, str]]:
    req = urllib.request.Request(url, data=body, headers=headers, method=method)
    ctx = ssl.create_default_context()
    proxy = proxy_for(getattr(_TLS, "slug", None))
    if proxy:
        handler = urllib.request.ProxyHandler({"http": proxy, "https": proxy})
    else:
        handler = urllib.request.ProxyHandler({})
    opener = urllib.request.build_opener(handler, urllib.request.HTTPSHandler(context=ctx))
    with opener.open(req, timeout=timeout) as resp:
        raw = resp.read()
        status = resp.status
        resp_headers = {k.lower(): v for k, v in resp.headers.items()}
    encoding = resp_headers.get("content-encoding", "").lower()
    if "gzip" in encoding:
        raw = gzip.decompress(raw)
    elif "deflate" in encoding:
        raw = zlib.decompress(raw)
    return status, raw, resp_headers


def _retry_delay(attempt: int, retry_after: Optional[str] = None) -> float:
    """Backoff in seconds: honour Retry-After (capped) or use linear backoff + jitter."""
    if retry_after:
        seconds: Optional[float] = None
        try:
            seconds = float(str(retry_after).strip())
        except ValueError:
            try:
                when = parsedate_to_datetime(str(retry_after))
                if when.tzinfo is None:
                    when = when.replace(tzinfo=timezone.utc)
                seconds = (when - datetime.now(timezone.utc)).total_seconds()
            except (TypeError, ValueError):
                seconds = None
        if seconds is not None:
            return max(0.0, min(seconds, 8.0))
    return min(0.6 * (attempt + 1) + random.uniform(0, 0.3), 8.0)


def _error_code_for(exc: BaseException) -> str:
    if isinstance(exc, (TimeoutError, socket.timeout)) or "timed out" in str(exc).lower():
        return "timeout"
    return "network_error"


def http_request(
    method: str,
    url: str,
    headers: Optional[Dict[str, str]] = None,
    body: Optional[bytes] = None,
    timeout: float = 15.0,
    retries: int = 1,
) -> Tuple[int, bytes, Dict[str, str]]:
    req_headers = {"User-Agent": UA}
    if headers:
        req_headers.update({k: v for k, v in headers.items() if v is not None})
    if getattr(_TLS, "live_probe", False):
        # doctor --live probes must stay fast: one attempt, no retry/backoff.
        retries = 0
    host = urllib.parse.urlsplit(url).netloc
    last_error: Optional[Exception] = None
    for attempt in range(retries + 1):
        try:
            return _request_once(method, url, req_headers, body, timeout)
        except urllib.error.HTTPError as exc:
            retryable = exc.code == 429 or exc.code >= 500
            if retryable and attempt < retries:
                last_error = exc
                retry_after = None
                try:
                    retry_after = exc.headers.get("Retry-After") if exc.headers else None
                except AttributeError:
                    retry_after = None
                time.sleep(_retry_delay(attempt, retry_after))
                continue
            raise FetchError(f"HTTP {exc.code} from {host}", code=f"http_{exc.code}") from exc
        except (urllib.error.URLError, OSError, ssl.SSLError, TimeoutError) as exc:
            last_error = exc
            if attempt < retries:
                time.sleep(_retry_delay(attempt))
                continue
            raise FetchError(f"Network error for {host}: {exc}", code=_error_code_for(exc)) from exc
    raise FetchError(f"Network error for {host}: {last_error}", code="network_error")


def http_text(url: str, headers: Optional[Dict[str, str]] = None, timeout: float = 15.0) -> str:
    status, raw, _ = http_request("GET", url, headers, None, timeout)
    if status != 200:
        raise FetchError(f"HTTP {status} from {urllib.parse.urlsplit(url).netloc}", code=f"http_{status}")
    return raw.decode("utf-8", errors="replace")


def http_json(
    url: str,
    headers: Optional[Dict[str, str]] = None,
    timeout: float = 15.0,
) -> Any:
    text = http_text(url, headers, timeout)
    try:
        return json.loads(text)
    except ValueError as exc:
        raise FetchError(
            f"Non-JSON response from {urllib.parse.urlsplit(url).netloc}", code="non_json"
        ) from exc


# --------------------------------------------------------------------------- #
# Text / JSON helpers
# --------------------------------------------------------------------------- #

def clean(value: Any, max_chars: int = 500) -> Optional[str]:
    if value is None:
        return None
    text = str(value)
    text = re.sub(r"<[^>]+>", " ", text)
    text = html_lib.unescape(text)
    text = re.sub(r"\s+", " ", text).strip()
    if not text:
        return None
    return text[:max_chars]


def to_int(value: Any) -> Optional[int]:
    if value is None or value == "":
        return None
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return int(value)
    text = str(value).strip().replace(",", "")
    m = re.search(r"([0-9]+(?:\.[0-9]+)?)\s*(万|亿|w|k|m)?", text, re.IGNORECASE)
    if not m:
        return None
    num = float(m.group(1))
    unit = (m.group(2) or "").lower()
    num *= {"万": 1e4, "w": 1e4, "亿": 1e8, "k": 1e3, "m": 1e6}.get(unit, 1)
    return int(num)


def unix_to_iso(value: Any) -> Optional[str]:
    if value is None or value == "":
        return None
    try:
        num = float(value)
    except (TypeError, ValueError):
        return clean(value, 40)
    if num > 1e12:
        num /= 1000.0
    try:
        return datetime.fromtimestamp(num, tz=timezone.utc).isoformat()
    except (OverflowError, OSError, ValueError):
        return None


def _balanced_end(text: str, start: int) -> Optional[int]:
    """Return index just past the JSON object/array starting at text[start]."""
    open_ch = text[start]
    close_ch = "}" if open_ch == "{" else "]"
    depth = 0
    in_str = False
    escape = False
    for i in range(start, len(text)):
        ch = text[i]
        if in_str:
            if escape:
                escape = False
            elif ch == "\\":
                escape = True
            elif ch == '"':
                in_str = False
            continue
        if ch == '"':
            in_str = True
        elif ch == open_ch:
            depth += 1
        elif ch == close_ch:
            depth -= 1
            if depth == 0:
                return i + 1
    return None


def extract_json_after(text: str, marker: str) -> Any:
    """Extract a JSON/JS object literal following marker (tolerates JS `undefined`)."""
    idx = text.find(marker)
    if idx < 0:
        return None
    tail = text[idx + len(marker):]
    start = None
    for i, ch in enumerate(tail):
        if ch in "{[":
            start = i
            break
    if start is None:
        return None
    try:
        obj, _ = json.JSONDecoder().raw_decode(tail[start:])
        return obj
    except ValueError:
        pass
    end = _balanced_end(tail, start)
    if end is None:
        return None
    chunk = tail[start:end]
    chunk = re.sub(r"\bnew\s+Set\(\[[^\]]*\]\)", "[]", chunk)
    chunk = re.sub(r"\bnew\s+Map\([^)]*\)", "{}", chunk)
    chunk = re.sub(r"\bnew\s+Date\([^)]*\)", "null", chunk)
    chunk = re.sub(r"\bundefined\b", "null", chunk)
    chunk = re.sub(r"\bNaN\b", "null", chunk)
    try:
        return json.loads(chunk)
    except ValueError:
        return None


def now_iso() -> str:
    return datetime.now(tz=CN_TZ).isoformat(timespec="seconds")


def item(
    rank: int,
    title: Any,
    url: Optional[str] = None,
    *,
    text: Any = None,
    author: Any = None,
    heat: Any = None,
    heat_label: Optional[str] = None,
    metrics: Optional[Dict[str, Any]] = None,
    published_at: Optional[str] = None,
    platform_rank: Any = None,
) -> Dict[str, Any]:
    heat_value = to_int(heat)
    if heat_label is not None and "None" in heat_label:
        # adapters sometimes format a missing value into the label (e.g. "热度 None")
        heat_label = None
    return {
        "rank": rank,
        "title": clean(title, 200) or "",
        "url": url,
        "text": clean(text, 300),
        "author": clean(author, 80),
        "heat": heat_value,
        "heat_label": heat_label,
        "metrics": metrics or {},
        "published_at": published_at,
        "platform_rank": platform_rank if platform_rank is not None else rank,
    }


# --------------------------------------------------------------------------- #
# Free adapters (verified 2026-12-18)
# --------------------------------------------------------------------------- #

def hot_bilibili(limit: int, region: str, timeout: float) -> Tuple[List[dict], str]:
    url = f"https://api.bilibili.com/x/web-interface/popular?ps={min(limit, 50)}&pn=1"
    payload = http_json(url, {"Referer": "https://www.bilibili.com/", **BROWSER_HEADERS}, timeout)
    if payload.get("code") != 0:
        raise FetchError("Bilibili popular chart is unavailable", code="api_error")
    rows = (payload.get("data") or {}).get("list") or []
    out = []
    for idx, row in enumerate(rows[:limit], 1):
        stat = row.get("stat") or {}
        owner = row.get("owner") or {}
        bvid = str(row.get("bvid") or "")
        out.append(item(
            idx, row.get("title"),
            f"https://www.bilibili.com/video/{bvid}/" if bvid else None,
            text=row.get("desc"), author=owner.get("name"),
            heat=stat.get("view"), heat_label=f"播放 {stat.get('view')}",
            metrics={"views": stat.get("view"), "likes": stat.get("like"),
                     "comments": stat.get("reply"), "shares": stat.get("share"),
                     "bookmarks": stat.get("favorite")},
            published_at=unix_to_iso(row.get("pubdate")),
        ))
    if not out:
        raise FetchError("Bilibili popular chart returned no entries", code="empty_result")
    return out, "bilibili_popular_api"


def hot_douyin(limit: int, region: str, timeout: float) -> Tuple[List[dict], str]:
    params = {
        "device_platform": "webapp", "aid": "6383", "channel": "channel_pc_web",
        "detail_list": "1", "version_code": "170400", "version_name": "17.4.0",
        "board_type": "0",
    }
    url = "https://www.douyin.com/aweme/v1/web/hot/search/list/?" + urllib.parse.urlencode(params)
    payload = http_json(url, {"Referer": "https://www.douyin.com/hot", **BROWSER_HEADERS}, timeout)
    words = list((payload.get("data") or {}).get("word_list") or [])
    if not words:
        raise FetchError("Douyin public hot chart returned no entries", code="empty_result")
    out = []
    for idx, entry in enumerate(words[:limit], 1):
        word = clean(entry.get("word"), 200)
        if not word:
            continue
        sid = entry.get("sentence_id") or word
        out.append(item(
            idx, word, f"https://www.douyin.com/hot/{urllib.parse.quote(str(sid))}",
            text=entry.get("hot_tag") or entry.get("label"),
            heat=entry.get("hot_value"),
            heat_label=f"热度 {entry.get('hot_value')}",
            published_at=unix_to_iso(entry.get("event_time")),
            platform_rank=entry.get("position") or idx,
        ))
    return out, "douyin_web_hot_api"


def hot_weibo(limit: int, region: str, timeout: float) -> Tuple[List[dict], str]:
    url = "https://weibo.com/ajax/statuses/hot_band"
    payload = http_json(url, {"Referer": "https://weibo.com/hot/search", **BROWSER_HEADERS}, timeout)
    rows = (payload.get("data") or {}).get("band_list") or []
    if not rows:
        raise FetchError("Weibo hot_band returned no entries", code="empty_result")
    out = []
    for entry in rows:
        if len(out) >= limit:
            break
        if entry.get("is_ad"):
            continue
        word = clean(entry.get("word") or entry.get("note"), 200)
        if not word:
            continue
        idx = len(out) + 1
        out.append(item(
            idx, word,
            "https://s.weibo.com/weibo?q=" + urllib.parse.quote("#" + word + "#"),
            text=entry.get("category") or entry.get("label_name"),
            heat=entry.get("raw_hot") or entry.get("num"),
            heat_label=f"热度 {entry.get('raw_hot') or entry.get('num')}",
            metrics={"category": entry.get("category")},
            platform_rank=entry.get("realpos") or idx,
        ))
    return out, "weibo_ajax_hot_band"


def hot_zhihu(limit: int, region: str, timeout: float) -> Tuple[List[dict], str]:
    url = f"https://api.zhihu.com/topstory/hot-list?limit={min(limit, 50)}"
    payload = http_json(url, {"Accept": "application/json", **BROWSER_HEADERS}, timeout)
    rows = payload.get("data") or []
    if not rows:
        raise FetchError("Zhihu hot list returned no entries", code="empty_result")
    out = []
    for idx, row in enumerate(rows[:limit], 1):
        target = row.get("target") or {}
        qid = target.get("id")
        raw_url = str(target.get("url") or "")
        canonical = (
            f"https://www.zhihu.com/question/{qid}"
            if qid and ("questions" in raw_url or target.get("type") == "question")
            else raw_url.replace("api.zhihu.com/questions/", "www.zhihu.com/question/")
        )
        detail = str(row.get("detail_text") or "")
        heat = detail.replace("热度", "").strip() or None
        out.append(item(
            idx, target.get("title"), canonical or None,
            text=target.get("excerpt"),
            heat=heat, heat_label=detail or None,
            metrics={"answers": target.get("answer_count"),
                     "followers": target.get("follower_count")},
            published_at=unix_to_iso(target.get("created")),
        ))
    return out, "zhihu_open_hot_list"


def hot_xiaohongshu(limit: int, region: str, timeout: float) -> Tuple[List[dict], str]:
    # rednote SSR pages are large (~430 KB) and can be slow; keep a floor of 25s.
    # doctor --live probes are the exception: they honour the probe timeout strictly.
    if not getattr(_TLS, "live_probe", False):
        timeout = max(timeout, 25.0)
    html_text = http_text(
        "https://www.rednote.com/en/trends",
        {"User-Agent": UA, "Accept-Language": "en-US,en;q=0.9"},
        timeout,
    )
    state = extract_json_after(html_text, "window.__INITIAL_STATE__=") or {}
    trends_state = state.get("trends") or {}
    raw_list: List[dict] = []
    for key in ("keywords", "trendList", "hotList", "list", "topics", "items"):
        candidate = trends_state.get(key)
        if isinstance(candidate, list) and candidate:
            raw_list = candidate
            break
    if not raw_list:
        for val in trends_state.values():
            if isinstance(val, list) and val and isinstance(val[0], dict):
                raw_list = val
                break
    if not raw_list:
        raise FetchError("Xiaohongshu trends state returned no entries", code="empty_result")
    out = []
    for idx, entry in enumerate(raw_list[:limit], 1):
        title = clean(entry.get("query") or entry.get("title") or entry.get("name") or entry.get("word"), 200)
        if not title:
            continue
        slug = entry.get("queryId") or entry.get("id") or entry.get("slug") or title
        out.append(item(
            idx, title,
            f"https://www.rednote.com/en/trends?topic={urllib.parse.quote(str(slug), safe='')}",
            text=entry.get("desc") or entry.get("summary"),
            heat=entry.get("searchUv"),
            heat_label=f"搜索人数 {entry.get('searchUv')}",
            metrics={"search_users": entry.get("searchUv"), "posts": entry.get("noteCount")},
            platform_rank=entry.get("rank") or idx,
        ))
    return out, "xiaohongshu_rednote_en_trends_ssr"


def hot_kuaishou(limit: int, region: str, timeout: float) -> Tuple[List[dict], str]:
    query = (
        "query visionHotRank($page: String) {"
        "  visionHotRank(page: $page) { result items { rank name hotValue iconUrl photoIds } }"
        "}"
    )
    body = json.dumps({
        "operationName": "visionHotRank",
        "variables": {"page": "home"},
        "query": query,
    }).encode("utf-8")
    status, raw, _ = http_request(
        "POST", "https://www.kuaishou.com/graphql",
        {"Content-Type": "application/json", "Referer": "https://www.kuaishou.com/?isHome=1",
         "Origin": "https://www.kuaishou.com", "Accept": "application/json"},
        body, timeout,
    )
    if status != 200:
        raise FetchError(f"Kuaishou visionHotRank returned HTTP {status}", code=f"http_{status}")
    payload = json.loads(raw.decode("utf-8", errors="replace"))
    rows = (((payload.get("data") or {}).get("visionHotRank") or {}).get("items")) or []
    if not rows:
        raise FetchError("Kuaishou visionHotRank returned no entries", code="empty_result")
    out = []
    for idx, row in enumerate(rows[:limit], 1):
        name = clean(row.get("name"), 200)
        if not name:
            continue
        photo_ids = list(row.get("photoIds") or [])
        url = (
            f"https://www.kuaishou.com/short-video/{photo_ids[0]}"
            if photo_ids
            else f"https://www.kuaishou.com/search/video?searchKey={urllib.parse.quote(name)}"
        )
        out.append(item(
            idx, name, url,
            heat=row.get("hotValue"), heat_label=f"热度 {row.get('hotValue')}",
            platform_rank=row.get("rank") or idx,
        ))
    return out, "kuaishou_graphql_visionHotRank"


def hot_wechat(limit: int, region: str, timeout: float) -> Tuple[List[dict], str]:
    html_text = http_text("https://qnmlgb.tech/", {"Accept": "text/html"}, timeout)
    pattern = re.compile(
        r'<a[^>]+href=["\'](https?://mp\.weixin\.qq\.com/s[^"\']+)["\'][^>]*>(.*?)</a>',
        re.IGNORECASE | re.DOTALL,
    )
    seen = set()
    out = []
    for href, raw_title in pattern.findall(html_text):
        url = "https:" + href.split(":", 1)[1].replace("&amp;", "&")
        title = clean(raw_title, 200)
        if not title or url in seen:
            continue
        seen.add(url)
        out.append(item(len(out) + 1, title, url))
        if len(out) >= limit:
            break
    if not out:
        raise FetchError("WeChat curated article list returned no entries", code="empty_result")
    return out, "wechat_curated_articles"


def hot_x(limit: int, region: str, timeout: float) -> Tuple[List[dict], str]:
    payload: Any = {}
    out = []
    rows: Any = []
    for attempt in range(2):
        try:
            payload = http_json("https://api.fxtwitter.com/2/trends", {"Accept": "application/json"}, timeout)
        except FetchError:
            payload = {}
        if not isinstance(payload, dict):
            payload = {}
        rows = payload.get("trends") or (payload.get("data") or {}).get("trends") or []
        if rows:
            break
        if attempt == 0:
            time.sleep(1.2)
    if isinstance(rows, list):
        for idx, entry in enumerate(rows[:limit], 1):
            if not isinstance(entry, dict):
                continue
            name = clean(entry.get("name") or entry.get("title") or entry.get("query"), 200)
            if not name:
                continue
            out.append(item(
                idx, name,
                f"https://x.com/search?q={urllib.parse.quote(name)}",
                text=entry.get("context") or entry.get("category"),
                heat=entry.get("tweet_volume") or entry.get("posts"),
                platform_rank=entry.get("rank") or idx,
            ))
    if out:
        return out, "fxtwitter_v2_trends"
    # fallback: trends24.in HTML
    try:
        html_text = http_text("https://trends24.in/", {"Accept": "text/html"}, timeout)
    except FetchError:
        html_text = ""
    matches = re.findall(
        r'<a[^>]+href=["\']https?://(?:twitter|x)\.com/search[^"\']*["\'][^>]*>(.*?)</a>',
        html_text, re.IGNORECASE | re.DOTALL,
    )
    seen = set()
    out = []
    for raw_name in matches:
        name = clean(raw_name, 200)
        if not name or name in seen:
            continue
        seen.add(name)
        out.append(item(len(out) + 1, name, f"https://x.com/search?q={urllib.parse.quote(name)}"))
        if len(out) >= limit:
            break
    if out:
        return out, "trends24_html"
    # third fallback: getdaytrends.com HTML
    gd_html = http_text("https://getdaytrends.com/", {"Accept": "text/html"}, timeout)
    out = _parse_getdaytrends(gd_html, limit)
    if not out:
        raise FetchError("X trends unavailable from FxTwitter, trends24.in and getdaytrends.com", code="sources_exhausted")
    return out, "getdaytrends_html"


def _parse_getdaytrends(html_text: str, limit: int) -> List[dict]:
    rows = re.findall(
        r'<th scope="row" class="pos">\s*\d+\s*</th>\s*<td class="main">'
        r'<a href="/trend/[^"]+">(.*?)</a>(.*?)</td>',
        html_text, re.IGNORECASE | re.DOTALL,
    )
    out = []
    for raw_name, desc in rows:
        name = clean(raw_name, 200)
        if not name:
            continue
        count = None
        m = re.search(r'([0-9][0-9.,]*\s*[KMB]?)\s*tweets', desc, re.IGNORECASE)
        if m:
            count = m.group(1).strip()
        out.append(item(
            len(out) + 1, name,
            f"https://x.com/search?q={urllib.parse.quote(name)}",
            heat=count, heat_label=f"{count} tweets" if count else None,
        ))
        if len(out) >= limit:
            break
    return out


# --------------------------------------------------------------------------- #
# Best-effort free adapters
# --------------------------------------------------------------------------- #

def hot_tiktok(limit: int, region: str, timeout: float) -> Tuple[List[dict], str]:
    params = urllib.parse.urlencode({"region": (region or "US").upper(), "count": min(limit, 30)})
    payload = http_json(f"https://www.tikwm.com/api/feed/list?{params}",
                        {"Accept": "application/json"}, timeout)
    if payload.get("code") not in (0, None):
        raise FetchError("TikWM feed/list returned an error code", code="api_error")
    rows = payload.get("data") or []
    out = []
    for idx, row in enumerate(rows[:limit], 1):
        vid = str(row.get("video_id") or row.get("id") or "")
        author = row.get("author") or {}
        handle = clean(author.get("unique_id"), 60)
        url = f"https://www.tiktok.com/@{handle}/video/{vid}" if handle and vid else None
        out.append(item(
            idx, row.get("title"), url,
            text=row.get("title"), author=author.get("nickname") or handle,
            heat=row.get("play_count"),
            metrics={"views": row.get("play_count"), "likes": row.get("digg_count"),
                     "comments": row.get("comment_count"), "shares": row.get("share_count"),
                     "bookmarks": row.get("collect_count")},
            published_at=unix_to_iso(row.get("create_time")),
        ))
    if not out:
        raise FetchError("TikWM feed/list returned no entries", code="empty_result")
    return out, "tikwm_feed_list"


def _parse_youtube_html(html_text: str, limit: int) -> List[dict]:
    data = extract_json_after(html_text, "ytInitialData")
    if not isinstance(data, dict):
        return []
    found: List[dict] = []

    def walk(node: Any) -> None:
        if len(found) >= limit * 3:
            return
        if isinstance(node, dict):
            if "videoRenderer" in node and isinstance(node["videoRenderer"], dict):
                found.append(node["videoRenderer"])
            for value in node.values():
                walk(value)
        elif isinstance(node, list):
            for value in node:
                walk(value)

    walk(data)
    out, seen = [], set()
    for vr in found:
        vid = vr.get("videoId")
        if not vid or vid in seen:
            continue
        seen.add(vid)
        title = "".join(r.get("text", "") for r in ((vr.get("title") or {}).get("runs") or []))
        if not title:
            title = (vr.get("title") or {}).get("simpleText") or ""
        channel = "".join(r.get("text", "") for r in (((vr.get("ownerText") or {}).get("runs")) or []))
        views = (vr.get("viewCountText") or {}).get("simpleText") or ""
        out.append(item(
            len(out) + 1, title, f"https://www.youtube.com/watch?v={vid}",
            text=views or None, author=channel,
            heat=views or None, heat_label=views or None,
            published_at=clean((vr.get("publishedTimeText") or {}).get("simpleText"), 60),
        ))
        if len(out) >= limit:
            break
    return out


def hot_youtube(limit: int, region: str, timeout: float) -> Tuple[List[dict], str]:
    key = os.environ.get("YOUTUBE_API_KEY", "").strip()
    region_code = (region or "US").upper()
    if key:
        params = urllib.parse.urlencode({
            "part": "snippet,statistics", "chart": "mostPopular",
            "regionCode": region_code, "maxResults": min(limit, 50), "key": key,
        })
        payload = http_json(f"https://www.googleapis.com/youtube/v3/videos?{params}",
                            {"Accept": "application/json"}, timeout)
        out = []
        for idx, row in enumerate(payload.get("items") or [], 1):
            snippet = row.get("snippet") or {}
            stats = row.get("statistics") or {}
            out.append(item(
                idx, snippet.get("title"), f"https://www.youtube.com/watch?v={row.get('id')}",
                text=snippet.get("description"), author=snippet.get("channelTitle"),
                heat=stats.get("viewCount"), heat_label=f"views {stats.get('viewCount')}",
                metrics={"views": to_int(stats.get("viewCount")),
                         "likes": to_int(stats.get("likeCount")),
                         "comments": to_int(stats.get("commentCount"))},
                published_at=snippet.get("publishedAt"),
            ))
        if out:
            return out[:limit], "youtube_data_api_v3"
    # free fallback: public trending page HTML
    html_text = http_text(
        f"https://www.youtube.com/feed/trending?gl={urllib.parse.quote(region_code)}&hl=en",
        {"Accept": "text/html", "Accept-Language": "en-US,en;q=0.9"}, timeout,
    )
    out = _parse_youtube_html(html_text, limit)
    if not out:
        raise FetchError("YouTube trending HTML parse returned no entries", code="parse_error")
    return out, "youtube_feed_trending_html"


def _reddit_items(children: List[dict], limit: int) -> List[dict]:
    out = []
    for child in children:
        row = child.get("data") or {}
        title = clean(row.get("title"), 200)
        if not title:
            continue
        permalink = row.get("permalink") or ""
        out.append(item(
            len(out) + 1, title,
            f"https://www.reddit.com{permalink}" if permalink else row.get("url"),
            text=row.get("selftext"), author=row.get("author"),
            heat=row.get("score"), heat_label=f"score {row.get('score')}",
            metrics={"score": row.get("score"), "comments": row.get("num_comments"),
                     "upvote_ratio": row.get("upvote_ratio")},
            published_at=unix_to_iso(row.get("created_utc")),
        ))
        if len(out) >= limit:
            break
    return out


def hot_reddit(limit: int, region: str, timeout: float) -> Tuple[List[dict], str]:
    client_id = os.environ.get("REDDIT_CLIENT_ID", "").strip()
    client_secret = os.environ.get("REDDIT_CLIENT_SECRET", "").strip()
    user_agent = os.environ.get("REDDIT_USER_AGENT", "").strip() or "social-hot/0.1"
    if client_id and client_secret:
        auth = base64.b64encode(f"{client_id}:{client_secret}".encode()).decode()
        status, raw, _ = http_request(
            "POST", "https://www.reddit.com/api/v1/access_token",
            {"Authorization": f"Basic {auth}", "User-Agent": user_agent,
             "Content-Type": "application/x-www-form-urlencoded"},
            b"grant_type=client_credentials", timeout,
        )
        if status != 200:
            raise FetchError(f"Reddit OAuth token request returned HTTP {status}", code=f"http_{status}")
        token = json.loads(raw.decode("utf-8", errors="replace")).get("access_token")
        if not token:
            raise FetchError("Reddit OAuth response contained no access_token", code="auth_error")
        payload = http_json(
            f"https://oauth.reddit.com/r/all/hot?limit={limit}&raw_json=1",
            {"Authorization": f"Bearer {token}", "User-Agent": user_agent}, timeout,
        )
        children = ((payload.get("data") or {}).get("children")) or []
        out = _reddit_items(children, limit)
        if not out:
            raise FetchError("Reddit OAuth hot returned no entries", code="empty_result")
        return out, "reddit_oauth_r_all_hot"
    # free fallback: public JSON
    payload = http_json(
        f"https://www.reddit.com/r/all/hot.json?limit={limit}&raw_json=1",
        {"User-Agent": UA, "Accept": "application/json"}, timeout,
    )
    children = ((payload.get("data") or {}).get("children")) or []
    out = _reddit_items(children, limit)
    if not out:
        raise FetchError("Reddit public hot.json returned no entries", code="empty_result")
    return out, "reddit_public_hot_json"


def hot_threads(limit: int, region: str, timeout: float) -> Tuple[List[dict], str]:
    token = os.environ.get("THREADS_ACCESS_TOKEN", "").strip()
    if not token:
        raise FetchError(
            "Threads hot topics require THREADS_ACCESS_TOKEN "
            "(Meta Threads API, regions: BR/JP/TW/US/VN); no free public route exists",
            code="missing_token",
        )
    region_code = (region or "US").upper()
    params = urllib.parse.urlencode({"country_code": region_code})
    payload = http_json(
        f"https://graph.threads.com/v1.0/trending_topics?{params}",
        {"Authorization": f"Bearer {token}", "Accept": "application/json"}, timeout,
    )
    rows = payload.get("trends", payload.get("data"))
    if not isinstance(rows, list):
        raise FetchError("Unrecognized Threads trending_topics response", code="parse_error")
    out = []
    for idx, row in enumerate(rows, 1):
        if len(out) >= limit:
            break
        if not isinstance(row, dict):
            continue
        title = row.get("title") or row.get("name") or row.get("topic")
        topic = clean(title, 200) if isinstance(title, str) else None
        if not topic:
            continue
        out.append(item(
            len(out) + 1, topic,
            f"https://www.threads.com/search?q={urllib.parse.quote(topic, safe='')}",
            text=row.get("description"),
            platform_rank=row.get("rank") or idx,
        ))
    if not out:
        raise FetchError("Threads trending_topics returned no entries", code="empty_result")
    return out, "threads_official_trending"


ADAPTERS: Dict[str, Callable[[int, str, float], Tuple[List[dict], str]]] = {
    "bilibili": hot_bilibili,
    "douyin": hot_douyin,
    "weibo": hot_weibo,
    "zhihu": hot_zhihu,
    "xiaohongshu": hot_xiaohongshu,
    "kuaishou": hot_kuaishou,
    "wechat": hot_wechat,
    "x": hot_x,
    "tiktok": hot_tiktok,
    "youtube": hot_youtube,
    "reddit": hot_reddit,
    "threads": hot_threads,
}


# --------------------------------------------------------------------------- #
# Cross-platform topic clustering (heuristic, stdlib only)
# --------------------------------------------------------------------------- #

_CN_STOP_BIGRAMS = {
    "什么", "怎么", "如何", "一个", "我们", "他们", "你们", "这个", "那个", "可以",
    "已经", "正在", "还是", "或者", "以及", "因为", "所以", "但是", "如果", "自己",
    "没有", "不是", "就是", "这样", "那样", "真的", "竟然", "居然", "到底", "视频",
    "热搜", "热门", "话题", "网友", "回应", "发布", "官方", "最新", "今天", "今日",
    "刚刚", "突发", "曝光", "揭秘", "盘点", "推荐", "评论", "现场", "直播", "合集",
    "教程", "完整版", "高清", "中文", "字幕", "全网", "持续", "关注", "为什么",
}

_EN_STOPWORDS = {
    "the", "a", "an", "of", "to", "in", "on", "for", "and", "or", "is", "are", "was",
    "were", "be", "been", "being", "it", "its", "this", "that", "these", "those",
    "with", "from", "at", "by", "as", "into", "about", "after", "before", "over",
    "under", "how", "why", "what", "when", "where", "who", "which", "will", "would",
    "can", "could", "should", "you", "your", "we", "our", "they", "their", "he",
    "she", "his", "her", "my", "me", "i", "not", "no", "but", "if", "then", "than",
    "so", "up", "out", "off", "just", "now", "new", "more", "most", "all", "any",
    "news", "video", "videos", "live", "watch", "official", "update", "updates",
    "breaking", "trailer", "full", "episode", "part", "day", "today", "week",
    "world", "vs", "top", "best", "first", "last", "get", "got", "has", "have",
    "had", "do", "does", "did", "one", "two", "us", "uk",
}


def normalize_title(title: Any) -> str:
    """Lower-case, NFKC-normalize and strip hashtag markers for comparison."""
    text = unicodedata.normalize("NFKC", str(title or "")).lower()
    text = re.sub(r"#([^#]+)#", r" \1 ", text)
    return text.replace("#", " ")


def topic_tags(title: Any) -> set:
    """Normalised ``#topic#`` hashtags found in a title, prefixed with '#'."""
    tags = set()
    for raw in re.findall(r"#([^#\s]{2,40})#", str(title or "")):
        tag = re.sub(r"[^0-9a-z\u4e00-\u9fff]+", "", normalize_title(raw))
        if len(tag) >= 2:
            tags.add("#" + tag)
    return tags


def topic_tokens(title: Any) -> set:
    """Token set for similarity: #tags#, ASCII words + CJK character bigrams."""
    text = normalize_title(title)
    tokens = topic_tags(title)
    for word in re.findall(r"[a-z0-9]+", text):
        if len(word) >= 2 and word not in _EN_STOPWORDS:
            tokens.add(word)
    for run in re.findall(r"[\u4e00-\u9fff]+", text):
        for i in range(len(run) - 1):
            bg = run[i:i + 2]
            if bg not in _CN_STOP_BIGRAMS:
                tokens.add(bg)
    return tokens


def is_similar_topics(a: set, b: set) -> bool:
    """Similarity test between two token sets.

    - Any shared ``#tag#`` hashtag is a strong match, or
    - Two or more shared tokens with containment >= 0.5, or
    - One shared strong ASCII token (length >= 5) with containment >= 0.6, or
    - One shared CJK bigram when one side consists of that single token only
      (e.g. "考研" joins "2027考研开考").
    """
    if not a or not b:
        return False
    shared = a & b
    if not shared:
        return False
    if any(t.startswith("#") for t in shared):
        return True
    containment = len(shared) / min(len(a), len(b))
    if len(shared) >= 2:
        return containment >= 0.5
    token = next(iter(shared))
    if token.isascii() and len(token) >= 5 and containment >= 0.6:
        return True
    return (not token.isascii()) and len(token) == 2 and (len(a) == 1 or len(b) == 1)


def cluster_topics(platform_results: List[Dict[str, Any]], min_platforms: int = 2) -> List[Dict[str, Any]]:
    """Greedy topic clustering of hot-list titles.

    Each cluster is seeded by the first (best-ranked) item; later items join a
    cluster if they are similar to the seed. A platform may contribute several
    items to one cluster; ``platform_count`` counts distinct platforms. Greedy
    assignment avoids transitive chaining of unrelated topics.
    """
    order = {slug: i for i, slug in enumerate(PLATFORM_ORDER)}
    clusters: List[Dict[str, Any]] = []
    for result in platform_results:
        if result.get("status") != "ok":
            continue
        slug = result["platform"]
        for it in result.get("items") or []:
            tokens = topic_tokens(it.get("title"))
            if not tokens:
                continue
            target = None
            for cluster in clusters:
                if is_similar_topics(tokens, cluster["tokens"]):
                    target = cluster
                    break
            if target is None:
                target = {"tokens": tokens, "topic": it.get("title") or "", "platforms": set(), "members": []}
                clusters.append(target)
            target["platforms"].add(slug)
            target["members"].append({
                "platform": slug,
                "name": result.get("name") or PLATFORM_NAMES.get(slug, slug),
                "rank": it.get("rank"),
                "title": it.get("title") or "",
                "url": it.get("url"),
                "heat_label": it.get("heat_label"),
            })
    merged = [c for c in clusters if len(c["platforms"]) >= min_platforms]
    for c in merged:
        c["members"].sort(key=lambda m: (order.get(m["platform"], 99), m.get("rank") or 999))
        distinct: List[str] = []
        for m in c["members"]:
            if m["platform"] not in distinct:
                distinct.append(m["platform"])
        c["platforms"] = distinct
    merged.sort(key=lambda c: (-len(c["platforms"]), min((m.get("rank") or 999) for m in c["members"]), c["topic"]))
    return [{
        "topic": c["topic"],
        "platform_count": len(c["platforms"]),
        "platforms": c["platforms"],
        "members": c["members"],
    } for c in merged]


# --------------------------------------------------------------------------- #
# Snapshots & diff
# --------------------------------------------------------------------------- #

def save_snapshot(directory: str, result: Dict[str, Any]) -> Optional[str]:
    """Save an ok platform result to <directory>/<platform>/<timestamp>.json."""
    if result.get("status") != "ok":
        return None
    slug = result["platform"]
    folder = os.path.join(os.path.expanduser(directory), slug)
    os.makedirs(folder, exist_ok=True)
    stamp = datetime.now(tz=CN_TZ).strftime("%Y%m%dT%H%M%S%f")
    path = os.path.join(folder, f"{stamp}.json")
    record = dict(result)
    record["snapshot_at"] = now_iso()
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(record, fh, ensure_ascii=False)
    os.replace(tmp, path)
    return path


_SNAPSHOT_RE = re.compile(r"^\d{8}T\d{6}\d{6}\.json$")


def _snapshot_files(folder: str) -> List[str]:
    if not os.path.isdir(folder):
        return []
    return sorted(f for f in os.listdir(folder) if _SNAPSHOT_RE.match(f))


def _normalize_date_key(value: Optional[str]) -> Optional[str]:
    """Normalise 'YYYY-MM-DD' / 'YYYYMMDD' to 'YYYYMMDD' (None stays None)."""
    if not value:
        return None
    text = str(value).strip()
    m = re.match(r"^(\d{4})-?(\d{2})-?(\d{2})$", text)
    if not m:
        raise ValueError(f"invalid date '{value}', expected YYYY-MM-DD")
    year, month, day = (int(g) for g in m.groups())
    try:
        datetime(year, month, day)
    except ValueError as exc:
        raise ValueError(f"invalid date '{value}': {exc}") from exc
    return f"{year:04d}{month:02d}{day:02d}"


def _format_date_key(date_key: Optional[str]) -> Optional[str]:
    if not date_key:
        return None
    return f"{date_key[:4]}-{date_key[4:6]}-{date_key[6:8]}"


def _parse_iso(text: Optional[str]) -> Optional[datetime]:
    if not text:
        return None
    s = str(text).strip()
    if s.endswith("Z"):
        s = s[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(s)
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=CN_TZ)
    return dt.astimezone(CN_TZ)


def _snapshot_iso(filename: str, snap: Dict[str, Any]) -> str:
    """Best-effort snapshot timestamp: snapshot_at / retrieved_at / filename."""
    iso = snap.get("snapshot_at") or snap.get("retrieved_at")
    if iso:
        return str(iso)
    try:
        dt = datetime.strptime(filename[:15], "%Y%m%dT%H%M%S").replace(tzinfo=CN_TZ)
        return dt.isoformat()
    except ValueError:
        return ""


def _short_time(iso: Optional[str]) -> str:
    dt = _parse_iso(iso)
    if dt is None:
        return iso or "-"
    return dt.strftime("%m-%d %H:%M")


def _fmt_num(value: Any) -> str:
    if value is None:
        return "-"
    try:
        return f"{int(value):,}"
    except (TypeError, ValueError):
        return str(value)


def _fmt_span(minutes: Optional[int]) -> str:
    if minutes is None:
        return "-"
    if minutes < 60:
        return f"{minutes} 分钟"
    return f"{minutes / 60.0:.1f} 小时"


def _growth_pct(delta: int, base: int) -> float:
    pct = round(delta / base * 100.0, 2)
    return round(pct, 1) if abs(pct) >= 10 else pct


def prune_snapshots(directory: str, keep: int) -> Dict[str, Any]:
    """Delete old snapshots so each platform keeps at most ``keep`` newest files.

    Only files matching the snapshot timestamp pattern are ever removed.
    """
    root = os.path.expanduser(directory)
    keep = max(1, int(keep))
    removed: List[str] = []
    remaining: Dict[str, int] = {}
    if os.path.isdir(root):
        for slug in sorted(os.listdir(root)):
            folder = os.path.join(root, slug)
            if not os.path.isdir(folder):
                continue
            files = _snapshot_files(folder)
            if not files:
                continue
            excess = files[:-keep] if len(files) > keep else []
            for name in excess:
                try:
                    os.remove(os.path.join(folder, name))
                except OSError:
                    continue
                removed.append(f"{slug}/{name}")
            remaining[slug] = len(files) - len(excess)
    return {
        "dir": os.path.abspath(root),
        "keep": keep,
        "removed_count": len(removed),
        "removed": removed,
        "remaining": remaining,
    }


def _item_key(it: Dict[str, Any]) -> str:
    text = normalize_title(it.get("title"))
    key = re.sub(r"[^0-9a-z\u4e00-\u9fff]+", "", text)
    return key or str(it.get("url") or "")


def _load_json(path: str) -> Dict[str, Any]:
    with open(path, "r", encoding="utf-8") as fh:
        data = json.load(fh)
    if not isinstance(data, dict):
        raise ValueError("snapshot is not a JSON object")
    return data


def diff_platform(directory: str, slug: str, compare_to: str = "prev",
                  as_of: Optional[str] = None) -> Dict[str, Any]:
    """Compare snapshots for one platform.

    ``compare_to="prev"`` compares the latest two snapshots; ``"first"`` compares
    the earliest snapshot with the latest one. ``as_of`` (YYYY-MM-DD or YYYYMMDD)
    limits the comparison to snapshots taken on or before that date.
    """
    as_of_key = _normalize_date_key(as_of)
    base: Dict[str, Any] = {
        "platform": slug,
        "name": PLATFORM_NAMES.get(slug, slug),
        "status": "no_snapshot",
        "previous_at": None,
        "current_at": None,
        "new": [],
        "dropped": [],
        "moved": [],
        "message": None,
    }
    folder = os.path.join(os.path.expanduser(directory), slug)
    files = _snapshot_files(folder)
    if as_of_key:
        files = [f for f in files if f[:8] <= as_of_key]
    if not files:
        base["message"] = "no snapshots found"
        return base
    try:
        current = _load_json(os.path.join(folder, files[-1]))
    except (OSError, ValueError) as exc:
        base["status"] = "error"
        base["message"] = f"cannot read latest snapshot: {exc}"
        return base
    base["current_at"] = current.get("snapshot_at") or current.get("retrieved_at")
    if len(files) < 2:
        base["status"] = "baseline"
        base["message"] = "only one snapshot; nothing to compare"
        return base
    baseline_file = files[0] if compare_to == "first" else files[-2]
    try:
        previous = _load_json(os.path.join(folder, baseline_file))
    except (OSError, ValueError) as exc:
        base["status"] = "error"
        base["message"] = f"cannot read previous snapshot: {exc}"
        return base
    base["previous_at"] = previous.get("snapshot_at") or previous.get("retrieved_at")

    prev_items = previous.get("items") or []
    curr_items = current.get("items") or []
    prev_map = {_item_key(it): it for it in prev_items}
    curr_map = {_item_key(it): it for it in curr_items}

    base["new"] = [{
        "rank": it.get("rank"), "title": it.get("title") or "", "url": it.get("url"),
    } for it in curr_items if _item_key(it) not in prev_map]
    base["dropped"] = [{
        "prev_rank": it.get("rank"), "title": it.get("title") or "", "url": it.get("url"),
    } for it in prev_items if _item_key(it) not in curr_map]
    moved = []
    for it in curr_items:
        key = _item_key(it)
        old = prev_map.get(key)
        if not old:
            continue
        delta = int(old.get("rank") or 0) - int(it.get("rank") or 0)
        if delta:
            moved.append({
                "title": it.get("title") or "", "url": it.get("url"),
                "prev_rank": old.get("rank"), "rank": it.get("rank"), "delta": delta,
            })
    moved.sort(key=lambda m: (-abs(m["delta"]), m.get("rank") or 999))
    base["moved"] = moved
    base["status"] = "ok"
    return base


def diff_snapshots(directory: str, platforms: Optional[List[str]] = None,
                   compare_to: str = "prev", as_of: Optional[str] = None) -> Dict[str, Any]:
    as_of_key = _normalize_date_key(as_of)
    slugs = platforms or PLATFORM_ORDER
    return {
        "generated_at": now_iso(),
        "dir": os.path.abspath(os.path.expanduser(directory)),
        "compare_to": compare_to,
        "as_of": _format_date_key(as_of_key),
        "platforms": [diff_platform(directory, slug, compare_to, as_of_key) for slug in slugs],
    }


def render_diff_md(data: Dict[str, Any]) -> str:
    compared = [r for r in data["platforms"] if r["status"] == "ok"]
    missing = [r for r in data["platforms"] if r["status"] == "no_snapshot"]
    mode = "首次快照 → 最新快照" if data.get("compare_to") == "first" else "相邻两次快照"
    lines = [
        "# 热榜变化",
        "",
        f"- 生成时间：{data['generated_at']} | 快照目录：`{data['dir']}`",
        f"- 对比方式：{mode}",
        f"- 汇总：{len(compared)} 个平台有对比基线 | 新上榜 {sum(len(r['new']) for r in compared)}"
        f" | 掉榜 {sum(len(r['dropped']) for r in compared)}"
        f" | 排名变化 {sum(len(r['moved']) for r in compared)}"
        f" | {len(missing)} 个平台无快照",
    ]
    for r in data["platforms"]:
        lines.append("")
        head = f"## {r['name']} `{r['platform']}`"
        if r["status"] == "no_snapshot":
            lines.append(f"{head} — 无快照")
            continue
        if r["status"] == "baseline":
            lines.append(f"{head} — 仅 1 份快照（{r['current_at']}），暂无对比基线")
            continue
        if r["status"] != "ok":
            lines.append(f"{head} — {r['status']}: {r.get('message')}")
            continue
        lines.append(
            f"{head} — 新上榜 {len(r['new'])} | 掉榜 {len(r['dropped'])} | 排名变化 {len(r['moved'])}"
        )
        lines.append(f"- 对比：{r['previous_at']} → {r['current_at']}")
        if r["new"]:
            lines.append("- **新上榜**")
            for it in r["new"]:
                line = f"  - #{it['rank']} {it['title']}"
                if it.get("url"):
                    line += f" <{it['url']}>"
                lines.append(line)
        if r["dropped"]:
            lines.append("- **掉榜**")
            for it in r["dropped"]:
                line = f"  - 原 #{it['prev_rank']} {it['title']}"
                if it.get("url"):
                    line += f" <{it['url']}>"
                lines.append(line)
        if r["moved"]:
            lines.append("- **排名变化**")
            for it in r["moved"]:
                arrow = "↑" if it["delta"] > 0 else "↓"
                lines.append(f"  - {arrow}{abs(it['delta'])} #{it['prev_rank']} → #{it['rank']} {it['title']}")
        if not (r["new"] or r["dropped"] or r["moved"]):
            lines.append("- 与上次快照一致")
    return "\n".join(lines).strip() + "\n"


# --------------------------------------------------------------------------- #
# Trend analysis & daily brief (from snapshots)
# --------------------------------------------------------------------------- #

def _load_platform_snapshots(directory: str, slug: str, window: int = 20,
                             as_of_key: Optional[str] = None) -> Tuple[List[Tuple[str, Dict[str, Any]]], int]:
    """Load snapshots for one platform, oldest → newest, limited to the window."""
    folder = os.path.join(os.path.expanduser(directory), slug)
    files = _snapshot_files(folder)
    if as_of_key:
        files = [f for f in files if f[:8] <= as_of_key]
    if window and window > 0:
        files = files[-window:]
    snaps: List[Tuple[str, Dict[str, Any]]] = []
    unreadable = 0
    for name in files:
        try:
            snaps.append((name, _load_json(os.path.join(folder, name))))
        except (OSError, ValueError):
            unreadable += 1
    return snaps, unreadable


def trend_platform(directory: str, slug: str, window: int = 20, as_of: Optional[str] = None,
                   min_streak: int = 2, top: int = 5) -> Dict[str, Any]:
    """Per-platform trend metrics from its snapshot history.

    - persistent: items on the latest snapshot whose consecutive streak (ending
      at the latest snapshot) is at least ``min_streak``.
    - rising: items on the latest snapshot whose heat grew (numeric heat, basis
      "heat") or, when heat is unavailable/flat, whose rank improved (basis "rank").
    """
    as_of_key = _normalize_date_key(as_of)
    base: Dict[str, Any] = {
        "platform": slug,
        "name": PLATFORM_NAMES.get(slug, slug),
        "status": "no_snapshot",
        "snapshot_count": 0,
        "first_at": None,
        "last_at": None,
        "persistent_total": 0,
        "rising_total": 0,
        "persistent": [],
        "rising": [],
        "message": None,
    }
    snaps, _unreadable = _load_platform_snapshots(directory, slug, window, as_of_key)
    base["snapshot_count"] = len(snaps)
    if not snaps:
        base["message"] = "no snapshots found"
        return base
    base["first_at"] = _snapshot_iso(*snaps[0])
    base["last_at"] = _snapshot_iso(*snaps[-1])
    if len(snaps) < 2:
        base["status"] = "baseline"
        base["message"] = "only one snapshot; trend analysis needs at least two"
        return base
    base["status"] = "ok"

    timeline: List[Dict[str, Any]] = []
    for name, snap in snaps:
        iso = _snapshot_iso(name, snap)
        keymap: Dict[str, Dict[str, Any]] = {}
        for it in snap.get("items") or []:
            if not isinstance(it, dict):
                continue
            key = _item_key(it)
            if key in keymap:
                continue
            keymap[key] = it
        timeline.append({"iso": iso, "dt": _parse_iso(iso), "map": keymap})
    latest = timeline[-1]
    total = len(timeline)

    persistent: List[Dict[str, Any]] = []
    rising: List[Dict[str, Any]] = []
    for key, latest_item in latest["map"].items():
        streak = 0
        for entry in reversed(timeline):
            if key in entry["map"]:
                streak += 1
            else:
                break
        appearances = sum(1 for entry in timeline if key in entry["map"])
        streak_start = timeline[total - streak]
        first_item = streak_start["map"][key]
        latest_rank = latest_item.get("rank")
        first_rank = first_item.get("rank")
        rank_delta = None
        if isinstance(latest_rank, int) and isinstance(first_rank, int):
            rank_delta = first_rank - latest_rank

        heat_series: List[Tuple[Dict[str, Any], int]] = []
        for entry in timeline:
            it = entry["map"].get(key)
            if not it:
                continue
            heat = to_int(it.get("heat"))
            if heat is not None and heat > 0:
                heat_series.append((entry, heat))
        first_heat = None
        heat_delta = None
        heat_growth_pct = None
        span_minutes = None
        if len(heat_series) >= 2:
            first_heat = heat_series[0][1]
            last_heat = heat_series[-1][1]
            heat_delta = last_heat - first_heat
            heat_growth_pct = _growth_pct(heat_delta, first_heat)
            t0, t1 = heat_series[0][0]["dt"], heat_series[-1][0]["dt"]
            if t0 and t1:
                span_minutes = int(round((t1 - t0).total_seconds() / 60.0))

        if streak >= max(1, int(min_streak)):
            persistent.append({
                "rank": latest_rank,
                "title": latest_item.get("title") or "",
                "url": latest_item.get("url"),
                "streak": streak,
                "appearances": appearances,
                "snapshots_total": total,
                "first_seen": streak_start["iso"],
                "last_seen": latest["iso"],
                "rank_delta": rank_delta,
                "heat": to_int(latest_item.get("heat")),
            })

        basis = None
        if heat_growth_pct is not None and heat_delta and heat_delta > 0:
            basis = "heat"
        elif rank_delta is not None and rank_delta > 0:
            basis = "rank"
        if basis:
            rising.append({
                "title": latest_item.get("title") or "",
                "url": latest_item.get("url"),
                "basis": basis,
                "rank": latest_rank,
                "first_rank": first_rank,
                "rank_delta": rank_delta,
                "heat": to_int(latest_item.get("heat")),
                "first_heat": first_heat,
                "heat_delta": heat_delta,
                "heat_growth_pct": heat_growth_pct,
                "span_minutes": span_minutes,
                "streak": streak,
                "appearances": appearances,
                "first_seen": streak_start["iso"],
                "last_seen": latest["iso"],
            })

    persistent.sort(key=lambda p: (-p["streak"], p.get("rank") if isinstance(p.get("rank"), int) else 999))
    rising.sort(key=lambda p: (
        0 if p["basis"] == "heat" else 1,
        -(p["heat_growth_pct"] or 0.0),
        -(p["rank_delta"] or 0),
        p.get("rank") if isinstance(p.get("rank"), int) else 999,
    ))
    base["persistent_total"] = len(persistent)
    base["rising_total"] = len(rising)
    if top and top > 0:
        persistent = persistent[:top]
        rising = rising[:top]
    base["persistent"] = persistent
    base["rising"] = rising
    return base


def topic_diffusion(directory: str, platforms: Optional[List[str]] = None, window: int = 20,
                    as_of: Optional[str] = None) -> List[Dict[str, Any]]:
    """Cross-platform diffusion order: when a topic first appeared on each platform.

    Items from all snapshots in the window are clustered with the same heuristic
    as ``cluster_topics``; for every cluster spanning ≥2 platforms, the earliest
    appearance per platform is recorded and ordered by time.
    """
    as_of_key = _normalize_date_key(as_of)
    slugs = platforms or PLATFORM_ORDER
    order = {slug: i for i, slug in enumerate(PLATFORM_ORDER)}
    far_future = datetime(9999, 12, 31, tzinfo=CN_TZ)
    clusters: List[Dict[str, Any]] = []
    for slug in slugs:
        snaps, _unreadable = _load_platform_snapshots(directory, slug, window, as_of_key)
        name = PLATFORM_NAMES.get(slug, slug)
        for filename, snap in snaps:
            iso = _snapshot_iso(filename, snap)
            dt = _parse_iso(iso)
            for it in snap.get("items") or []:
                if not isinstance(it, dict):
                    continue
                title = it.get("title") or ""
                tokens = topic_tokens(title)
                if not tokens:
                    continue
                target = None
                for cluster in clusters:
                    if is_similar_topics(tokens, cluster["tokens"]):
                        target = cluster
                        break
                if target is None:
                    target = {"tokens": tokens, "topic": title, "members": []}
                    clusters.append(target)
                target["members"].append({
                    "platform": slug, "name": name, "rank": it.get("rank"),
                    "title": title, "url": it.get("url"), "iso": iso, "dt": dt,
                })

    out: List[Dict[str, Any]] = []
    for cluster in clusters:
        earliest: Dict[str, Tuple[Tuple[datetime, int], Dict[str, Any]]] = {}
        for m in cluster["members"]:
            rank = m.get("rank") if isinstance(m.get("rank"), int) else 999
            key = (m["dt"] or far_future, rank)
            current = earliest.get(m["platform"])
            if current is None or key < current[0]:
                earliest[m["platform"]] = (key, m)
        if len(earliest) < 2:
            continue
        entries = [v[1] for v in earliest.values()]
        entries.sort(key=lambda m: (m["dt"] or far_future, order.get(m["platform"], 99)))
        times = [m["dt"] for m in entries if m["dt"] is not None]
        span_minutes = int(round((max(times) - min(times)).total_seconds() / 60.0)) if len(times) >= 2 else 0
        out.append({
            "topic": cluster["topic"],
            "platform_count": len(entries),
            "platforms": [m["platform"] for m in entries],
            "first_seen": entries[0]["iso"],
            "last_seen": entries[-1]["iso"],
            "span_minutes": span_minutes,
            "order": [{
                "platform": m["platform"], "name": m["name"], "first_seen": m["iso"],
                "rank": m.get("rank"), "title": m.get("title") or "", "url": m.get("url"),
            } for m in entries],
        })

    def _last_ts(item: Dict[str, Any]) -> float:
        dt = _parse_iso(item.get("last_seen"))
        return dt.timestamp() if dt else 0.0

    out.sort(key=lambda c: (-c["platform_count"], -_last_ts(c), c["topic"]))
    return out


def trend_snapshots(directory: str, platforms: Optional[List[str]] = None, window: int = 20,
                    as_of: Optional[str] = None, min_streak: int = 2, top: int = 5) -> Dict[str, Any]:
    as_of_key = _normalize_date_key(as_of)
    slugs = platforms or PLATFORM_ORDER
    rows = [trend_platform(directory, slug, window=window, as_of=as_of_key,
                           min_streak=min_streak, top=top) for slug in slugs]
    diffusion = topic_diffusion(directory, platforms=slugs, window=window, as_of=as_of_key)
    summary = {
        "platforms_total": len(rows),
        "platforms_with_trend": sum(1 for r in rows if r["status"] == "ok"),
        "persistent_items": sum(r["persistent_total"] for r in rows),
        "rising_items": sum(r["rising_total"] for r in rows),
        "diffusion_topics": len(diffusion),
    }
    return {
        "generated_at": now_iso(),
        "dir": os.path.abspath(os.path.expanduser(directory)),
        "window": window,
        "as_of": _format_date_key(as_of_key),
        "min_streak": min_streak,
        "top": top,
        "summary": summary,
        "platforms": rows,
        "diffusion": diffusion,
    }


def render_trend_md(data: Dict[str, Any]) -> str:
    s = data["summary"]
    window_text = f"每平台最近 {data['window']} 份快照" if data.get("window") else "全部快照"
    lines = [
        "# 热榜趋势分析",
        "",
        f"- 生成时间：{data['generated_at']} | 快照目录：`{data['dir']}`",
        f"- 窗口：{window_text}" + (f" | 截至 {data['as_of']}" if data.get("as_of") else ""),
        f"- 汇总：{s['platforms_with_trend']} 个平台有趋势数据 | 持续在榜 {s['persistent_items']} 条"
        f" | 上升 {s['rising_items']} 条 | 跨平台扩散 {s['diffusion_topics']} 组",
        "",
        f"## 跨平台扩散顺序（{len(data['diffusion'])} 组）",
        "",
    ]
    if not data["diffusion"]:
        lines.append("- 窗口内未发现同一话题在 ≥2 个平台先后出现。")
    top = data.get("top") or 0
    diffusion = data["diffusion"][:top] if top else data["diffusion"]
    for idx, c in enumerate(diffusion, 1):
        chain = " → ".join(
            f"{o['name']} #{o['rank']}（{_short_time(o['first_seen'])}）" for o in c["order"]
        )
        lines.append(f"{idx}. **{c['topic']}** — {c['platform_count']} 平台，跨 {c['span_minutes']} 分钟：{chain}")
        for o in c["order"]:
            line = f"   - {o['name']} #{o['rank']}（{_short_time(o['first_seen'])}）：{o['title']}"
            if o.get("url"):
                line += f" <{o['url']}>"
            lines.append(line)

    for r in data["platforms"]:
        lines.append("")
        head = f"## {r['name']} `{r['platform']}`"
        if r["status"] == "no_snapshot":
            lines.append(f"{head} — 无快照")
            continue
        if r["status"] == "baseline":
            lines.append(f"{head} — 仅 1 份快照（{_short_time(r['last_at'])}），趋势分析至少需要 2 份")
            continue
        if r["status"] != "ok":
            lines.append(f"{head} — {r['status']}: {r.get('message')}")
            continue
        lines.append(
            f"{head} — {r['snapshot_count']} 份快照"
            f"（{_short_time(r['first_at'])} → {_short_time(r['last_at'])}）"
        )
        lines.append(f"- **持续在榜**（连续 ≥{data['min_streak']} 次，共 {r['persistent_total']} 条）")
        if r["persistent"]:
            for p in r["persistent"]:
                extra = f"连续 {p['streak']} 次 | 在榜 {p['appearances']}/{p['snapshots_total']} 份"
                if p.get("rank_delta"):
                    arrow = "↑" if p["rank_delta"] > 0 else "↓"
                    extra += f" | 排名 {arrow}{abs(p['rank_delta'])}"
                line = f"  - #{p['rank']} {p['title']} — {extra}"
                if p.get("url"):
                    line += f" <{p['url']}>"
                lines.append(line)
        else:
            lines.append("  - 无")
        lines.append(f"- **热度增速**（共 {r['rising_total']} 条）")
        if r["rising"]:
            for p in r["rising"]:
                rank_desc = (f"#{p['first_rank']} → #{p['rank']}"
                             if p.get("first_rank") is not None else f"#{p['rank']}")
                if p["basis"] == "heat":
                    desc = f"热度 +{p['heat_growth_pct']}%（{_fmt_num(p['first_heat'])} → {_fmt_num(p['heat'])}"
                    if p.get("span_minutes") is not None:
                        desc += f"，{_fmt_span(p['span_minutes'])}"
                    desc += "）"
                else:
                    desc = f"无热度值，按排名上升 ↑{p['rank_delta']}"
                line = f"  - {p['title']} — {desc} | {rank_desc}"
                if p.get("url"):
                    line += f" <{p['url']}>"
                lines.append(line)
        else:
            lines.append("  - 无")
    return "\n".join(lines).strip() + "\n"


def brief_snapshots(directory: str, date: Optional[str] = None, top: int = 5,
                    platforms: Optional[List[str]] = None,
                    title: Optional[str] = None) -> Dict[str, Any]:
    """Build a daily brief from the latest snapshot of each platform on ``date``."""
    root = os.path.abspath(os.path.expanduser(directory))
    slugs = platforms or PLATFORM_ORDER
    date_key = _normalize_date_key(date)
    if not date_key:
        keys = [f[:8] for slug in slugs for f in _snapshot_files(os.path.join(root, slug))]
        if not keys:
            raise ValueError(f"no snapshots found under {root}")
        date_key = max(keys)
    date_display = _format_date_key(date_key)

    latest_results: List[Dict[str, Any]] = []
    missing: List[Dict[str, Any]] = []
    for slug in slugs:
        folder = os.path.join(root, slug)
        files = [f for f in _snapshot_files(folder) if f[:8] == date_key]
        name = PLATFORM_NAMES.get(slug, slug)
        if not files:
            missing.append({"platform": slug, "name": name})
            continue
        try:
            snap = _load_json(os.path.join(folder, files[-1]))
        except (OSError, ValueError) as exc:
            missing.append({"platform": slug, "name": name, "error": str(exc)})
            continue
        snap.setdefault("platform", slug)
        snap.setdefault("name", name)
        snap.setdefault("status", "ok")
        snap.setdefault("count", len(snap.get("items") or []))
        snap["snapshot_at"] = _snapshot_iso(files[-1], snap)
        latest_results.append(snap)
    if not latest_results:
        raise ValueError(f"no snapshots found for {date_display} under {root}")

    cross = cluster_topics(latest_results)
    changes = diff_snapshots(directory, slugs, compare_to="prev", as_of=date_key)
    trend = trend_snapshots(directory, slugs, window=20, as_of=date_key, top=top)
    change_rows = changes["platforms"]
    ok_changes = [r for r in change_rows if r["status"] == "ok"]
    summary = {
        "platforms_total": len(slugs),
        "platforms_included": len(latest_results),
        "platforms_missing": len(missing),
        "items_total": sum(len(r.get("items") or []) for r in latest_results),
        "cross_platform_topics": len(cross),
        "new_items": sum(len(r["new"]) for r in ok_changes),
        "dropped_items": sum(len(r["dropped"]) for r in ok_changes),
        "moved_items": sum(len(r["moved"]) for r in ok_changes),
        "persistent_items": trend["summary"]["persistent_items"],
        "rising_items": trend["summary"]["rising_items"],
        "diffusion_topics": trend["summary"]["diffusion_topics"],
    }
    return {
        "generated_at": now_iso(),
        "title": title or f"每日热点简报 · {date_display}",
        "date": date_display,
        "dir": root,
        "top": top,
        "summary": summary,
        "missing": missing,
        "cross_platform": cross,
        "changes": change_rows,
        "trend": {"platforms": trend["platforms"], "diffusion": trend["diffusion"]},
        "platforms": latest_results,
    }


def render_brief_md(data: Dict[str, Any]) -> str:
    s = data["summary"]
    top = data.get("top") or 0
    lines = [
        f"# {data['title']}",
        "",
        f"- 日期：{data['date']} | 生成时间：{data['generated_at']} | 快照目录：`{data['dir']}`",
        f"- 收录：{s['platforms_included']}/{s['platforms_total']} 个平台 | 共 {s['items_total']} 条"
        f" | 跨平台热议 {s['cross_platform_topics']} 组 | 新上榜 {s['new_items']} | 掉榜 {s['dropped_items']}"
        f" | 排名变化 {s['moved_items']} | 持续在榜 {s['persistent_items']} | 上升 {s['rising_items']}"
        f" | 跨平台扩散 {s['diffusion_topics']} 组",
        "",
        "## 一、跨平台热议话题",
        "",
    ]
    cross = data["cross_platform"][:top] if top else data["cross_platform"]
    if cross:
        for idx, c in enumerate(cross, 1):
            best: Dict[str, Dict[str, Any]] = {}
            for m in c["members"]:
                best.setdefault(m["platform"], m)
            tags = "、".join(f"{m['name']} #{m['rank']}" for m in best.values())
            lines.append(f"{idx}. **{c['topic']}** — {c['platform_count']} 平台：{tags}")
            for m in c["members"]:
                line = f"   - {m['name']} #{m['rank']}：{m['title']}"
                if m.get("heat_label"):
                    line += f"（{m['heat_label']}）"
                if m.get("url"):
                    line += f" <{m['url']}>"
                lines.append(line)
    else:
        lines.append("- 当日快照未发现同一话题出现在 ≥2 个平台。")

    lines += ["", "## 二、新上榜与排名变化（较各自上一份快照）", ""]
    any_change = False
    for r in data["changes"]:
        if r["status"] != "ok" or not (r["new"] or r["dropped"] or r["moved"]):
            continue
        any_change = True
        lines.append(
            f"- **{r['name']}** `{r['platform']}`：新上榜 {len(r['new'])} | 掉榜 {len(r['dropped'])}"
            f" | 排名变化 {len(r['moved'])}"
        )
        for it in r["new"]:
            line = f"  - 新上榜 #{it['rank']} {it['title']}"
            if it.get("url"):
                line += f" <{it['url']}>"
            lines.append(line)
        for it in r["dropped"]:
            line = f"  - 掉榜（原 #{it['prev_rank']}）{it['title']}"
            if it.get("url"):
                line += f" <{it['url']}>"
            lines.append(line)
        moved = r["moved"][:top] if top else r["moved"]
        for it in moved:
            arrow = "↑" if it["delta"] > 0 else "↓"
            lines.append(f"  - {arrow}{abs(it['delta'])} #{it['prev_rank']} → #{it['rank']} {it['title']}")
    if not any_change:
        lines.append("- 各平台与上一份快照相比无变化，或仅有 1 份快照（暂无对比基线）。")

    lines += ["", "## 三、趋势亮点", "", "### 跨平台扩散顺序", ""]
    diffusion = data["trend"]["diffusion"][:top] if top else data["trend"]["diffusion"]
    if diffusion:
        for idx, c in enumerate(diffusion, 1):
            chain = " → ".join(f"{o['name']}（{_short_time(o['first_seen'])}）" for o in c["order"])
            lines.append(f"{idx}. **{c['topic']}** — {c['platform_count']} 平台，跨 {c['span_minutes']} 分钟：{chain}")
    else:
        lines.append("- 窗口内无跨平台扩散话题。")

    lines += ["", "### 持续在榜", ""]
    persistent_lines: List[Tuple[int, str, Dict[str, Any]]] = []
    for r in data["trend"]["platforms"]:
        for p in r.get("persistent") or []:
            persistent_lines.append((p["streak"], r["name"], p))
    persistent_lines.sort(key=lambda x: (-x[0], x[2].get("rank") if isinstance(x[2].get("rank"), int) else 999))
    if persistent_lines:
        shown = persistent_lines[:top] if top else persistent_lines
        for streak, pname, p in shown:
            lines.append(
                f"- **{pname}** #{p['rank']} {p['title']} — 连续 {p['streak']} 次在榜"
                f"（在榜 {p['appearances']}/{p['snapshots_total']} 份）"
            )
    else:
        lines.append("- 暂无连续在榜条目（需要至少 2 份快照）。")

    lines += ["", "### 热度增速", ""]
    rising_lines: List[Tuple[int, float, int, str, Dict[str, Any]]] = []
    for r in data["trend"]["platforms"]:
        for p in r.get("rising") or []:
            rising_lines.append((0 if p["basis"] == "heat" else 1,
                                 p.get("heat_growth_pct") or 0.0,
                                 p.get("rank_delta") or 0, r["name"], p))
    rising_lines.sort(key=lambda x: (x[0], -x[1], -x[2]))
    if rising_lines:
        shown = rising_lines[:top] if top else rising_lines
        for basis, _pct, _delta, pname, p in shown:
            if p["basis"] == "heat":
                lines.append(
                    f"- **{pname}** {p['title']} — 热度 +{p['heat_growth_pct']}%"
                    f"（{_fmt_num(p['first_heat'])} → {_fmt_num(p['heat'])}）"
                )
            else:
                lines.append(
                    f"- **{pname}** {p['title']} — 排名 ↑{p['rank_delta']}"
                    f"（#{p['first_rank']} → #{p['rank']}，无热度值）"
                )
    else:
        lines.append("- 暂无上升条目。")

    lines += ["", f"## 四、各平台 Top {top}", ""]
    for r in data["platforms"]:
        lines.append(f"### {r['name']} `{r['platform']}`（{_short_time(r.get('snapshot_at'))}）")
        items = r.get("items") or []
        for it in (items[:top] if top else items):
            heat = it.get("heat_label") or (f"heat {it['heat']}" if it.get("heat") is not None else "")
            line = f"{it['rank']}. {it['title']}"
            if heat:
                line += f" — {heat}"
            if it.get("url"):
                line += f" <{it['url']}>"
            lines.append(line)
        lines.append("")

    lines.append("## 五、数据说明")
    if data["missing"]:
        lines.append("- 当日无快照平台：" + "、".join(f"{m['name']}（{m['platform']}）" for m in data["missing"]))
    lines.append("- 热度口径各平台不同（热度 / 播放 / 搜索人数 / 无热度值），不可跨平台比较数值。")
    lines.append("- 跨平台聚类、扩散顺序与趋势均为启发式结果，引用前请核对原始标题与链接。")
    return "\n".join(lines).strip() + "\n"


# --------------------------------------------------------------------------- #
# Public API
# --------------------------------------------------------------------------- #

def _cache_path(slug: str, limit: int, region: str) -> str:
    return os.path.join(_CACHE_DIR, f"{slug}-{limit}-{(region or 'US').upper()}.json")


def _read_cache(path: str) -> Optional[Dict[str, Any]]:
    try:
        if _CACHE_MINUTES <= 0 or not os.path.exists(path):
            return None
        age = time.time() - os.path.getmtime(path)
        if age > _CACHE_MINUTES * 60:
            return None
        with open(path, "r", encoding="utf-8") as fh:
            data = json.load(fh)
        if isinstance(data, dict) and data.get("status") == "ok":
            data["cached"] = True
            data.setdefault("error_code", None)
            return data
    except (OSError, ValueError):
        return None
    return None


def _write_cache(path: str, data: Dict[str, Any]) -> None:
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as fh:
            json.dump(data, fh, ensure_ascii=False)
    except OSError:
        pass


def fetch_hot(platform: str, *, limit: int = 10, region: str = "US", timeout: float = 15.0) -> Dict[str, Any]:
    slug = platform.strip().lower()
    if slug not in ADAPTERS:
        raise ValueError(f"Unknown platform '{platform}'. Choose one of: {', '.join(PLATFORM_ORDER)}")
    limit = max(1, min(limit, 100))
    _TLS.slug = slug
    cache_path = _cache_path(slug, limit, region)
    cached = _read_cache(cache_path)
    if cached:
        return cached
    result: Dict[str, Any] = {
        "platform": slug,
        "name": PLATFORM_NAMES[slug],
        "status": "ok",
        "backend": None,
        "retrieved_at": now_iso(),
        "region": region.upper() if slug in {"tiktok", "youtube", "threads"} else None,
        "count": 0,
        "items": [],
        "error": None,
        "error_code": None,
    }
    try:
        items, backend = ADAPTERS[slug](limit, region, timeout)
    except Exception as exc:  # noqa: BLE001 - report every failure as data
        result["status"] = "failed"
        result["error"] = str(exc)
        result["error_code"] = getattr(exc, "code", None) or "unexpected_error"
        return result
    result["items"] = items[:limit]
    result["count"] = len(result["items"])
    result["backend"] = backend
    _write_cache(cache_path, result)
    return result


def fetch_all(*, limit: int = 10, region: str = "US", timeout: float = 15.0,
              platforms: Optional[List[str]] = None, cluster: bool = True) -> Dict[str, Any]:
    slugs = PLATFORM_ORDER if platforms is None else platforms
    results: Dict[str, Dict[str, Any]] = {}
    if not slugs:
        return {
            "generated_at": now_iso(), "limit": limit,
            "summary": {"total": 0, "ok": 0, "failed": 0},
            "platforms": [],
            "cross_platform": [] if cluster else None,
        }
    with concurrent.futures.ThreadPoolExecutor(max_workers=min(8, len(slugs))) as pool:
        futures = {pool.submit(fetch_hot, slug, limit=limit, region=region, timeout=timeout): slug
                   for slug in slugs}
        for future in concurrent.futures.as_completed(futures):
            slug = futures[future]
            try:
                results[slug] = future.result()
            except Exception as exc:  # noqa: BLE001
                results[slug] = {
                    "platform": slug, "name": PLATFORM_NAMES.get(slug, slug),
                    "status": "failed", "backend": None, "retrieved_at": now_iso(),
                    "region": None, "count": 0, "items": [], "error": str(exc),
                    "error_code": getattr(exc, "code", None) or "unexpected_error",
                }
    ordered = [results[s] for s in slugs if s in results]
    ok = sum(1 for r in ordered if r["status"] == "ok")
    return {
        "generated_at": now_iso(),
        "limit": limit,
        "summary": {"total": len(ordered), "ok": ok, "failed": len(ordered) - ok},
        "platforms": ordered,
        "cross_platform": cluster_topics(ordered) if cluster else None,
    }


# --------------------------------------------------------------------------- #
# Rendering
# --------------------------------------------------------------------------- #

def render_platform_md(result: Dict[str, Any]) -> str:
    lines = [f"## {result['name']} `{result['platform']}` — {result['status']} ({result['count']})"]
    if result["status"] == "failed":
        code = result.get("error_code")
        lines.append(f"- error: {code + ': ' if code else ''}{result['error']}")
        return "\n".join(lines)
    lines.append(f"- backend: `{result['backend']}` | retrieved_at: {result['retrieved_at']}")
    for it in result["items"]:
        heat = it.get("heat_label") or (f"heat {it['heat']}" if it.get("heat") is not None else "")
        meta = " | ".join(x for x in [it.get("author"), heat] if x)
        line = f"{it['rank']}. {it['title']}"
        if meta:
            line += f" — {meta}"
        if it.get("url"):
            line += f" <{it['url']}>"
        lines.append(line)
    return "\n".join(lines)


def render_all_md(data: Dict[str, Any]) -> str:
    s = data["summary"]
    lines = [
        "# 各平台热榜",
        "",
        f"- 生成时间：{data['generated_at']} | 每平台前 {data['limit']} 条 | 成功 {s['ok']}/{s['total']}",
        "",
        "| 平台 | 状态 | 条数 | 来源 | 说明 |",
        "|---|---|---|---|---|",
    ]
    for r in data["platforms"]:
        if r["status"] == "ok":
            note = "OK（缓存）" if r.get("cached") else "OK"
        else:
            note = r.get("error") or ""
            if r.get("error_code"):
                note = f"{r['error_code']}: {note}"
        lines.append(f"| {r['name']} `{r['platform']}` | {r['status']} | {r['count']} | "
                     f"{r.get('backend') or '-'} | {note.replace('|', '/')} |")
    lines.append("")
    cross = data.get("cross_platform")
    if cross is not None:
        if cross:
            lines.append(f"## 跨平台热议话题（{len(cross)} 组，同一话题出现在 ≥2 个平台）")
            lines.append("")
            for idx, c in enumerate(cross, 1):
                best: Dict[str, Dict[str, Any]] = {}
                for m in c["members"]:
                    best.setdefault(m["platform"], m)
                tags = "、".join(f"{m['name']} #{m['rank']}" for m in best.values())
                lines.append(f"{idx}. **{c['topic']}** — {c['platform_count']} 平台：{tags}")
                for m in c["members"]:
                    line = f"   - {m['name']} #{m['rank']}：{m['title']}"
                    if m.get("heat_label"):
                        line += f"（{m['heat_label']}）"
                    if m.get("url"):
                        line += f" <{m['url']}>"
                    lines.append(line)
        else:
            lines.append("## 跨平台热议话题")
            lines.append("")
            lines.append("- 本次抓取未发现同一话题出现在 ≥2 个平台。")
        lines.append("")
    for r in data["platforms"]:
        if r["status"] == "ok":
            lines.append(render_platform_md(r))
            lines.append("")
    failed = [r for r in data["platforms"] if r["status"] != "ok"]
    if failed:
        lines.append("## 失败平台")
        for r in failed:
            code = r.get("error_code")
            lines.append(f"- **{r['name']}** `{r['platform']}`: {code + ': ' if code else ''}{r.get('error')}")
    return "\n".join(lines).strip() + "\n"


def platforms_md() -> str:
    lines = [
        "# social-hot 支持平台",
        "",
        "| 平台 | slug | 路径 | 说明 | 所需凭据 |",
        "|---|---|---|---|---|",
    ]
    needs = {
        "youtube": "可选 YOUTUBE_API_KEY（无则抓公开 trending 页）",
        "reddit": "可选 REDDIT_CLIENT_ID/SECRET（无则用公开 hot.json）",
        "threads": "必需 THREADS_ACCESS_TOKEN",
        "tiktok": "无（TikWM，可能 403）",
    }
    for slug, name, kind, note in PLATFORMS:
        lines.append(f"| {name} | `{slug}` | {kind} | {note} | {needs.get(slug, '无')} |")
    return "\n".join(lines) + "\n"


def doctor_payload() -> Dict[str, Any]:
    env = {
        "YOUTUBE_API_KEY": bool(os.environ.get("YOUTUBE_API_KEY", "").strip()),
        "REDDIT_CLIENT_ID": bool(os.environ.get("REDDIT_CLIENT_ID", "").strip()),
        "REDDIT_CLIENT_SECRET": bool(os.environ.get("REDDIT_CLIENT_SECRET", "").strip()),
        "THREADS_ACCESS_TOKEN": bool(os.environ.get("THREADS_ACCESS_TOKEN", "").strip()),
    }
    rows = []
    for slug, name, kind, note in PLATFORMS:
        if slug == "threads":
            ready = env["THREADS_ACCESS_TOKEN"]
            hint = "set THREADS_ACCESS_TOKEN" if not ready else "ready"
        elif slug == "youtube":
            ready = True
            hint = "official API" if env["YOUTUBE_API_KEY"] else "free HTML fallback"
        elif slug == "reddit":
            ready = True
            hint = "official OAuth" if (env["REDDIT_CLIENT_ID"] and env["REDDIT_CLIENT_SECRET"]) else "free JSON fallback"
        else:
            ready = True
            hint = "free"
        rows.append({"platform": slug, "name": name, "kind": kind, "ready": bool(ready),
                     "mode": hint, "note": note})
    return {"version": __version__, "env": env, "proxy_rules": dict(_PROXY_RULES), "platforms": rows}


def doctor_live(timeout: float = 10.0, platforms: Optional[List[str]] = None) -> Dict[str, Any]:
    """Probe every platform with a real 1-item fetch (cache bypassed) and report latency."""
    slugs = PLATFORM_ORDER if platforms is None else platforms
    readiness = {row["platform"]: row for row in doctor_payload()["platforms"]}
    old_cache = _CACHE_MINUTES
    set_cache(0)
    rows: Dict[str, Dict[str, Any]] = {}

    def probe(slug: str) -> Tuple[str, Dict[str, Any], int]:
        started = time.monotonic()
        # Live probes are single attempts with a strict timeout: no retry/backoff
        # and no 25s floor for xiaohongshu, so a slow platform cannot stall the run.
        _TLS.live_probe = True
        try:
            res = fetch_hot(slug, limit=1, timeout=timeout)
        except Exception as exc:  # noqa: BLE001
            res = {
                "platform": slug, "name": PLATFORM_NAMES.get(slug, slug), "status": "failed",
                "backend": None, "count": 0, "error": str(exc),
                "error_code": getattr(exc, "code", None) or "unexpected_error",
            }
        finally:
            _TLS.live_probe = False
        return slug, res, int((time.monotonic() - started) * 1000)

    try:
        if slugs:
            with concurrent.futures.ThreadPoolExecutor(max_workers=min(8, len(slugs))) as pool:
                for slug, res, latency in pool.map(probe, slugs):
                    base = readiness.get(slug, {"ready": False, "mode": "unknown"})
                    rows[slug] = {
                        "platform": slug,
                        "name": PLATFORM_NAMES.get(slug, slug),
                        "ready": base["ready"],
                        "mode": base["mode"],
                        "status": res["status"],
                        "latency_ms": latency,
                        "count": res.get("count", 0),
                        "backend": res.get("backend"),
                        "error_code": res.get("error_code"),
                        "error": res.get("error"),
                    }
    finally:
        set_cache(old_cache)
    ordered = [rows[s] for s in slugs if s in rows]
    ok = sum(1 for r in ordered if r["status"] == "ok")
    return {
        "version": __version__,
        "generated_at": now_iso(),
        "timeout": timeout,
        "proxy_rules": dict(_PROXY_RULES),
        "summary": {"total": len(ordered), "ok": ok, "failed": len(ordered) - ok},
        "platforms": ordered,
    }


def render_doctor_live_md(data: Dict[str, Any]) -> str:
    s = data["summary"]
    lines = [
        "# social-hot doctor --live",
        "",
        f"- 生成时间：{data['generated_at']} | 单请求超时 {data['timeout']}s | 成功 {s['ok']}/{s['total']}",
    ]
    if data.get("proxy_rules"):
        rules = ", ".join(f"{k}={v or 'direct'}" for k, v in data["proxy_rules"].items())
        lines.append(f"- 代理规则：`{rules}`")
    lines += [
        "",
        "| 平台 | 就绪 | 模式 | 实测 | 耗时 | 条数 | 来源 / 错误 |",
        "|---|---|---|---|---|---|---|",
    ]
    for r in data["platforms"]:
        if r["status"] == "ok":
            detail = r.get("backend") or "-"
        else:
            detail = r.get("error") or ""
            if r.get("error_code"):
                detail = f"{r['error_code']}: {detail}"
        lines.append(
            f"| {r['name']} `{r['platform']}` | {'yes' if r['ready'] else 'no'} | {r['mode']} | "
            f"{r['status']} | {r['latency_ms']}ms | {r['count']} | {detail.replace('|', '/')} |"
        )
    return "\n".join(lines).strip() + "\n"


# --------------------------------------------------------------------------- #
# CLI
# --------------------------------------------------------------------------- #

def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        prog="social-hot",
        description="Fetch public hot lists / trending topics across 12 social platforms.",
    )
    proxy_help = (
        "Proxy URL (applies to all), or comma-separated rules scope=URL with scope in "
        "all, intl, cn or a platform slug; value 'direct' forces a direct connection. "
        "Example: intl=http://127.0.0.1:7890,cn=direct"
    )
    parser.add_argument("--version", action="version", version=f"social-hot {__version__}")
    parser.add_argument("--proxy", default=os.environ.get("SOCIAL_HOT_PROXY") or None, help=proxy_help)
    parser.add_argument("--cache-minutes", type=int, default=0,
                        help="Cache successful results in ~/.cache/social-hot for N minutes (0 = off)")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_platforms = sub.add_parser("platforms", help="List supported platforms")
    p_platforms.add_argument("--format", choices=["markdown", "json"], default="markdown")

    p_doctor = sub.add_parser("doctor", help="Show credential / route readiness (use --live to probe)")
    p_doctor.add_argument("--live", action="store_true", help="Probe every platform with a real 1-item fetch")
    p_doctor.add_argument("--platform", default="all", help="With --live: platform slug or 'all'")
    p_doctor.add_argument("--timeout", type=float, default=10.0, help="With --live: per-request timeout seconds")
    p_doctor.add_argument("--format", choices=["markdown", "json"], default="markdown")

    p_fetch = sub.add_parser("fetch", help="Fetch hot list for one platform or all")
    p_fetch.add_argument("platform", help="Platform slug, or 'all'")
    p_fetch.add_argument("--limit", type=int, default=10)
    p_fetch.add_argument("--region", default="US", help="Region for tiktok/youtube/threads (default US)")
    p_fetch.add_argument("--timeout", type=float, default=15.0)
    p_fetch.add_argument("--format", choices=["markdown", "json"], default="markdown")
    p_fetch.add_argument("--platforms", default="",
                         help="With 'all': comma-separated slugs to limit the set, e.g. bilibili,weibo")
    p_fetch.add_argument("--proxy", default=argparse.SUPPRESS, help=proxy_help)
    p_fetch.add_argument("--cache-minutes", type=int, default=argparse.SUPPRESS,
                         help="Cache successful results for N minutes (0 = off)")
    p_fetch.add_argument("--no-cluster", action="store_true",
                         help="With 'all': skip cross-platform topic clustering")
    p_fetch.add_argument("--save-dir", default="",
                         help="Save successful results as snapshots under this directory (for 'diff')")
    p_fetch.add_argument("--keep", type=int, default=0,
                         help="With --save-dir: keep only the newest N snapshots per platform (0 = keep all)")

    p_diff = sub.add_parser("diff", help="Compare snapshots per platform")
    p_diff.add_argument("--dir", required=True, help="Snapshot directory written by fetch --save-dir")
    p_diff.add_argument("--platform", default="all", help="Platform slug, or 'all'")
    p_diff.add_argument("--compare-to", choices=["prev", "first"], default="prev",
                        help="prev: latest two snapshots (default); first: earliest snapshot vs latest")
    p_diff.add_argument("--as-of", default="",
                        help="Only use snapshots on or before this date (YYYY-MM-DD)")
    p_diff.add_argument("--format", choices=["markdown", "json"], default="markdown")

    p_prune = sub.add_parser("prune", help="Delete old snapshots, keeping the newest N per platform")
    p_prune.add_argument("--dir", required=True, help="Snapshot directory written by fetch --save-dir")
    p_prune.add_argument("--keep", type=int, required=True, help="Number of newest snapshots to keep per platform")
    p_prune.add_argument("--format", choices=["markdown", "json"], default="markdown")

    p_trend = sub.add_parser("trend", help="Trend analysis from snapshots: persistence, heat growth, diffusion order")
    p_trend.add_argument("--dir", required=True, help="Snapshot directory written by fetch --save-dir")
    p_trend.add_argument("--platform", default="all", help="Platform slug, or 'all'")
    p_trend.add_argument("--window", type=int, default=20,
                         help="Analyze at most the newest N snapshots per platform (0 = all, default 20)")
    p_trend.add_argument("--top", type=int, default=5, help="Max entries per list (0 = all, default 5)")
    p_trend.add_argument("--min-streak", type=int, default=2,
                         help="Minimum consecutive snapshots to count as persistent (default 2)")
    p_trend.add_argument("--as-of", default="",
                         help="Only use snapshots on or before this date (YYYY-MM-DD)")
    p_trend.add_argument("--format", choices=["markdown", "json"], default="markdown")

    p_brief = sub.add_parser("brief", help="Render a daily hot-topic brief from snapshots")
    p_brief.add_argument("--dir", required=True, help="Snapshot directory written by fetch --save-dir")
    p_brief.add_argument("--date", default="", help="Snapshot date YYYY-MM-DD (default: latest available)")
    p_brief.add_argument("--platform", default="all", help="Platform slug, or 'all'")
    p_brief.add_argument("--top", type=int, default=5, help="Items per platform / list (default 5)")
    p_brief.add_argument("--title", default="", help="Custom brief title")
    p_brief.add_argument("--output", default="", help="Also write the rendered brief to this file")
    p_brief.add_argument("--format", choices=["markdown", "json"], default="markdown")

    args = parser.parse_args(argv)
    try:
        set_proxy(args.proxy)
    except ValueError as exc:
        print(f"Invalid --proxy: {exc}", file=sys.stderr)
        return 2
    set_cache(args.cache_minutes)

    if args.cmd == "platforms":
        if args.format == "json":
            print(json.dumps({
                "version": __version__,
                "platforms": [{"slug": s, "name": n, "kind": k, "note": note}
                              for s, n, k, note in PLATFORMS],
            }, ensure_ascii=False, indent=2))
        else:
            sys.stdout.write(platforms_md())
        return 0

    if args.cmd == "doctor":
        if args.live:
            target = args.platform.strip().lower()
            if target == "all":
                slugs = None
            else:
                slugs = [x.strip().lower() for x in target.split(",") if x.strip()]
                bad = [x for x in slugs if x not in ADAPTERS]
                if bad or not slugs:
                    print(f"Unknown platform(s): {', '.join(bad) or args.platform}. "
                          f"Try: {', '.join(PLATFORM_ORDER)}, all", file=sys.stderr)
                    return 2
            live = doctor_live(timeout=args.timeout, platforms=slugs)
            if args.format == "json":
                print(json.dumps(live, ensure_ascii=False, indent=2))
            else:
                sys.stdout.write(render_doctor_live_md(live))
            return 0 if live["summary"]["ok"] > 0 else 2
        data = doctor_payload()
        if args.format == "json":
            print(json.dumps(data, ensure_ascii=False, indent=2))
        else:
            print(f"social-hot {data['version']}")
            print("env:", ", ".join(f"{k}={'set' if v else 'missing'}" for k, v in data["env"].items()))
            if data.get("proxy_rules"):
                rules = ", ".join(f"{k}={v or 'direct'}" for k, v in data["proxy_rules"].items())
                print(f"proxy: {rules}")
            for row in data["platforms"]:
                print(f"- {row['name']:<10} {row['platform']:<12} ready={str(row['ready']):<5} mode={row['mode']}")
        return 0

    if args.cmd == "prune":
        data = prune_snapshots(args.dir, args.keep)
        if args.format == "json":
            print(json.dumps(data, ensure_ascii=False, indent=2))
        else:
            print(f"prune {data['dir']}: keep {data['keep']} per platform, removed {data['removed_count']} snapshot(s)")
            for rel in data["removed"]:
                print(f"- removed {rel}")
        return 0

    if args.cmd == "diff":
        target = args.platform.strip().lower()
        if target == "all":
            slugs = None
        elif target in ADAPTERS:
            slugs = [target]
        else:
            print(f"Unknown platform '{args.platform}'. Try: {', '.join(PLATFORM_ORDER)}, all", file=sys.stderr)
            return 2
        try:
            data = diff_snapshots(args.dir, slugs, compare_to=args.compare_to, as_of=args.as_of or None)
        except ValueError as exc:
            print(f"Invalid --as-of: {exc}", file=sys.stderr)
            return 2
        if args.format == "json":
            print(json.dumps(data, ensure_ascii=False, indent=2))
        else:
            sys.stdout.write(render_diff_md(data))
        return 0 if any(r["status"] in ("ok", "baseline") for r in data["platforms"]) else 2

    if args.cmd == "trend":
        target = args.platform.strip().lower()
        if target == "all":
            slugs = None
        elif target in ADAPTERS:
            slugs = [target]
        else:
            print(f"Unknown platform '{args.platform}'. Try: {', '.join(PLATFORM_ORDER)}, all", file=sys.stderr)
            return 2
        try:
            data = trend_snapshots(args.dir, slugs, window=args.window, as_of=args.as_of or None,
                                   min_streak=args.min_streak, top=args.top)
        except ValueError as exc:
            print(f"Invalid --as-of: {exc}", file=sys.stderr)
            return 2
        if args.format == "json":
            print(json.dumps(data, ensure_ascii=False, indent=2))
        else:
            sys.stdout.write(render_trend_md(data))
        return 0 if data["summary"]["platforms_with_trend"] > 0 else 2

    if args.cmd == "brief":
        target = args.platform.strip().lower()
        if target == "all":
            slugs = None
        elif target in ADAPTERS:
            slugs = [target]
        else:
            print(f"Unknown platform '{args.platform}'. Try: {', '.join(PLATFORM_ORDER)}, all", file=sys.stderr)
            return 2
        try:
            data = brief_snapshots(args.dir, date=args.date or None, top=args.top,
                                   platforms=slugs, title=args.title or None)
        except ValueError as exc:
            print(f"brief: {exc}", file=sys.stderr)
            return 2
        if args.format == "json":
            text = json.dumps(data, ensure_ascii=False, indent=2) + "\n"
        else:
            text = render_brief_md(data)
        if args.output:
            out_path = os.path.expanduser(args.output)
            parent = os.path.dirname(os.path.abspath(out_path))
            try:
                os.makedirs(parent, exist_ok=True)
                with open(out_path, "w", encoding="utf-8") as fh:
                    fh.write(text)
            except OSError as exc:
                print(f"brief: cannot write {out_path}: {exc}", file=sys.stderr)
                return 2
            print(f"[social-hot] wrote brief to {out_path}", file=sys.stderr)
        sys.stdout.write(text if text.endswith("\n") else text + "\n")
        return 0

    if args.cmd == "fetch":
        target = args.platform.strip().lower()
        if target == "all":
            selected = None
            if args.platforms:
                selected = [x.strip().lower() for x in args.platforms.split(",") if x.strip()]
                bad = [x for x in selected if x not in ADAPTERS]
                if bad:
                    print(f"Unknown platform(s): {', '.join(bad)}", file=sys.stderr)
                    return 2
                if not selected:
                    print("--platforms did not contain any platform slug", file=sys.stderr)
                    return 2
            data = fetch_all(limit=args.limit, region=args.region, timeout=args.timeout,
                             platforms=selected, cluster=not args.no_cluster)
            if args.save_dir:
                saved = sum(1 for r in data["platforms"] if save_snapshot(args.save_dir, r))
                if args.keep > 0:
                    pruned = prune_snapshots(args.save_dir, args.keep)
                    print(f"[social-hot] saved {saved} snapshot(s), pruned {pruned['removed_count']} old snapshot(s) "
                          f"under {args.save_dir} (keep {args.keep}/platform)", file=sys.stderr)
                elif saved:
                    print(f"[social-hot] saved {saved} snapshot(s) under {args.save_dir}", file=sys.stderr)
            if args.format == "json":
                print(json.dumps(data, ensure_ascii=False, indent=2))
            else:
                sys.stdout.write(render_all_md(data))
            return 0 if data["summary"]["ok"] > 0 else 2
        if target not in ADAPTERS:
            print(f"Unknown platform '{args.platform}'. Try: {', '.join(PLATFORM_ORDER)}, all", file=sys.stderr)
            return 2
        result = fetch_hot(target, limit=args.limit, region=args.region, timeout=args.timeout)
        if args.save_dir:
            if save_snapshot(args.save_dir, result):
                print(f"[social-hot] saved snapshot for {target} under {args.save_dir}", file=sys.stderr)
            if args.keep > 0:
                pruned = prune_snapshots(args.save_dir, args.keep)
                if pruned["removed_count"]:
                    print(f"[social-hot] pruned {pruned['removed_count']} old snapshot(s) "
                          f"under {args.save_dir} (keep {args.keep}/platform)", file=sys.stderr)
        if args.format == "json":
            print(json.dumps(result, ensure_ascii=False, indent=2))
        else:
            sys.stdout.write(render_platform_md(result) + "\n")
        return 0 if result["status"] == "ok" else 2

    return 1


if __name__ == "__main__":
    raise SystemExit(main())
