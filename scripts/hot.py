#!/usr/bin/env python3
"""social-hot: cross-platform hot-list / trending-topic fetcher and notifier (stdlib only).

Sources (21)
  Key-free         : bilibili douyin weibo zhihu xiaohongshu kuaishou wechat x
                     google_trends hackernews github bluesky mastodon wikipedia appstore steam
  Best-effort free : tiktok (TikWM; direct requests are often blocked — a proxy helps)
  Official key     : youtube (YOUTUBE_API_KEY), reddit (REDDIT_CLIENT_ID/SECRET, else public JSON),
                     threads (THREADS_ACCESS_TOKEN)
  Custom feeds     : rss (RSS 2.0 / Atom / RDF via --rss-feed / --rss-file / rss-feeds.txt)

Webhook push (21 channels; list them with `notify --channels`)
  cn   : wecom feishu dingtalk bark
  intl : slack discord telegram whatsapp line viber signal matrix teams googlechat webex mattermost rocketchat
  push : ntfy pushover gotify
  json : generic JSON webhook

Usage
  python3 -IB scripts/hot.py platforms
  python3 -IB scripts/hot.py doctor [--live]
  python3 -IB scripts/hot.py fetch bilibili --limit 10
  python3 -IB scripts/hot.py fetch all --limit 5 --format json
  python3 -IB scripts/hot.py fetch all --save-dir snapshots
  python3 -IB scripts/hot.py diff --dir snapshots
  python3 -IB scripts/hot.py trend --dir snapshots
  python3 -IB scripts/hot.py brief --dir snapshots --top 5
  python3 -IB scripts/hot.py brief --dir snapshots --format html --output-dir web --refresh 300
  python3 -IB scripts/hot.py notify --channels
  python3 -IB scripts/hot.py notify --dir snapshots --watch AI --dry-run
  python3 -IB scripts/hot.py schedule install --snap-dir snapshots --brief-dir web
"""

from __future__ import annotations

import argparse
import base64
import concurrent.futures
import gzip
import hashlib
import html as html_lib
import json
import os
import plistlib
import random
import re
import shlex
import shutil
import socket
import ssl
import subprocess
import sys
import threading
import time
import unicodedata
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
import zlib
from datetime import datetime, timezone, timedelta
from email.utils import parsedate_to_datetime
from typing import Any, Callable, Dict, List, Optional, Tuple

__version__ = "0.17.0"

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
    ("x", "X", "free", "FxTwitter trends（美国区）；getdaytrends 按 region 指定国家"),
    ("tiktok", "TikTok", "free-risky", "TikWM feed/list（易被 403，建议走代理）"),
    ("youtube", "YouTube", "key-only", "官方 API（YOUTUBE_API_KEY）；公开 trending 页已下线"),
    ("reddit", "Reddit", "key-or-json", "官方 OAuth 优先；公开 hot.json 常被 403/429"),
    ("threads", "Threads", "key-only", "仅官方 trending_topics，需 THREADS_ACCESS_TOKEN"),
    ("google_trends", "Google Trends", "free", "每日搜索趋势（按 --region 指定国家）"),
    ("hackernews", "Hacker News", "free", "首页热帖（按 points 排序）"),
    ("github", "GitHub", "free", "Trending 每日热门仓库（部分网络需代理）"),
    ("bluesky", "Bluesky", "free", "趋势话题（部分网络需代理）"),
    ("mastodon", "Mastodon", "free", "趋势标签（mastodon.social，部分网络需代理）"),
    ("wikipedia", "Wikipedia", "free", "昨日最多浏览条目（英文站）"),
    ("appstore", "App Store", "free", "免费应用榜（按 --region 指定国家）"),
    ("steam", "Steam", "free", "热销榜（按 --region 指定地区）"),
    ("rss", "RSS 订阅", "custom", "自定义 RSS/Atom 订阅源（--rss-feed / --rss-file / rss-feeds.txt）"),
]

PLATFORM_ORDER = [p[0] for p in PLATFORMS]
DEFAULT_PLATFORM_ORDER = [p[0] for p in PLATFORMS if p[0] != "rss"]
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


INTL_PLATFORMS = {
    "x", "tiktok", "youtube", "reddit", "threads",
    "google_trends", "hackernews", "github", "bluesky", "mastodon",
    "wikipedia", "appstore", "steam", "rss",
}
REGION_PLATFORMS = {"x", "tiktok", "youtube", "threads", "google_trends", "appstore", "steam"}

# Proxy rules: scope -> proxy URL, or None to force a direct connection.
# Scopes: "all", "intl" (overseas platforms), "cn" (mainland platforms) or a slug.
# More specific scopes win: platform > group > all > direct.
_PROXY_RULES: Dict[str, Optional[str]] = {}
_PROXY_SCOPES = {"all", "intl", "cn"} | set(PLATFORM_ORDER)
_PROXY_AUTO: Dict[str, Any] = {"enabled": False, "resolved": None, "source": None}
_AUTO_PROXY_CACHE: Optional[str] = None
_AUTO_PROXY_DETECTED = False
_LOCAL_PROXY_PORTS = (7897, 7890, 1087, 10809)
_DEFAULT_WORKERS = 12
_MAX_WORKERS = 32
_SSL_CTX = ssl.create_default_context()
_OPENER_LOCK = threading.Lock()
_OPENER_CACHE: Dict[Optional[str], urllib.request.OpenerDirector] = {}
_TLS = threading.local()
_CACHE_MINUTES: int = 0
_CACHE_DIR: str = os.path.join(os.path.expanduser("~"), ".cache", "social-hot")
_RSS_FEEDS: Optional[List[str]] = None
_RSS_FILE: Optional[str] = None


def _parse_scutil_proxy(text: str) -> Optional[str]:
    """Extract an HTTP(S) proxy URL from macOS ``scutil --proxy`` output."""
    kv: Dict[str, str] = {}
    for line in str(text or "").splitlines():
        m = re.match(r"^\s*([A-Za-z0-9]+)\s*:\s*(.*?)\s*$", line)
        if m:
            kv[m.group(1)] = m.group(2)
    for scheme in ("HTTPS", "HTTP"):
        if kv.get(f"{scheme}Enable") == "1":
            host = kv.get(f"{scheme}Proxy")
            port = kv.get(f"{scheme}Port")
            if host and port:
                return f"http://{host}:{port}"
    return None


def _probe_local_proxy(ports: Tuple[int, ...] = _LOCAL_PROXY_PORTS) -> Optional[str]:
    """Return the first reachable local HTTP proxy port (common Clash/V2Ray defaults)."""
    for port in ports:
        try:
            with socket.create_connection(("127.0.0.1", port), timeout=0.15):
                return f"http://127.0.0.1:{port}"
        except OSError:
            continue
    return None


def detect_system_proxy(use_cache: bool = True) -> Optional[str]:
    """Best-effort system proxy detection for ``--proxy auto``.

    Order: macOS ``scutil --proxy`` -> HTTPS_PROXY/HTTP_PROXY env -> probe common
    local ports. Returns ``None`` when nothing is found (callers stay direct).
    """
    global _AUTO_PROXY_CACHE, _AUTO_PROXY_DETECTED
    if use_cache and _AUTO_PROXY_DETECTED:
        return _AUTO_PROXY_CACHE
    url: Optional[str] = None
    source: Optional[str] = None
    if sys.platform == "darwin" and shutil.which("scutil"):
        try:
            proc = subprocess.run(["scutil", "--proxy"], capture_output=True, text=True, timeout=2)
            if proc.returncode == 0:
                url = _parse_scutil_proxy(proc.stdout)
                if url:
                    source = "scutil"
        except (OSError, subprocess.SubprocessError):
            url = None
    if not url:
        for key in ("HTTPS_PROXY", "https_proxy", "HTTP_PROXY", "http_proxy"):
            value = (os.environ.get(key) or "").strip()
            if value.lower().startswith(("http://", "https://")):
                url = value
                source = key
                break
    if not url:
        url = _probe_local_proxy()
        if url:
            source = "port-probe"
    _AUTO_PROXY_CACHE = url
    _AUTO_PROXY_DETECTED = True
    _PROXY_AUTO.update({"resolved": url, "source": source})
    return url


def set_proxy(proxy: Optional[str]) -> None:
    """Configure proxy routing.

    Accepts a single URL (applies to every platform), the special value ``auto``
    (detect the system proxy and use it for overseas platforms, direct for
    domestic ones), or comma-separated rules ``scope=URL`` where scope is
    ``all`` / ``intl`` / ``cn`` / a platform slug. Rule values may also be
    ``auto`` (resolve at call time) or ``direct`` (force a direct connection).
    """
    global _PROXY_RULES
    rules: Dict[str, Optional[str]] = {}
    text = (proxy or "").strip()
    auto_used = False
    resolved_auto: Optional[str] = None
    if text.lower() == "auto":
        auto_used = True
        resolved_auto = detect_system_proxy()
        rules = {"intl": resolved_auto, "cn": None} if resolved_auto else {}
    elif text:
        if "://" in text and "=" not in text.split("://", 1)[0]:
            if "," not in text or "=" not in text:
                rules["all"] = text
            else:
                rules = _parse_proxy_rules(text)
        elif "=" not in text:
            rules["all"] = text
        else:
            rules = _parse_proxy_rules(text)
        for scope, value in list(rules.items()):
            if value and value.lower() == "auto":
                auto_used = True
                resolved = detect_system_proxy()
                if resolved_auto is None:
                    resolved_auto = resolved
                rules[scope] = resolved if resolved else None
    _PROXY_RULES = rules
    if auto_used:
        _PROXY_AUTO["enabled"] = True
        _PROXY_AUTO["resolved"] = resolved_auto
    else:
        _PROXY_AUTO.update({"enabled": False, "resolved": None, "source": None})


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

def _opener_for(proxy: Optional[str]) -> urllib.request.OpenerDirector:
    """Return a cached opener for the given proxy (None = direct).

    Creating an SSL context and an opener per request is measurable overhead under
    concurrent fetches; urllib's default handlers are stateless and safe to share.
    """
    with _OPENER_LOCK:
        opener = _OPENER_CACHE.get(proxy)
        if opener is None:
            if len(_OPENER_CACHE) >= 32:
                _OPENER_CACHE.clear()
            handler = (urllib.request.ProxyHandler({"http": proxy, "https": proxy})
                       if proxy else urllib.request.ProxyHandler({}))
            opener = urllib.request.build_opener(
                handler, urllib.request.HTTPSHandler(context=_SSL_CTX)
            )
            _OPENER_CACHE[proxy] = opener
        return opener


def _request_once(
    method: str, url: str, headers: Dict[str, str], body: Optional[bytes], timeout: float,
) -> Tuple[int, bytes, Dict[str, str]]:
    req = urllib.request.Request(url, data=body, headers=headers, method=method)
    proxy = proxy_for(getattr(_TLS, "slug", None))
    opener = _opener_for(proxy)
    with opener.open(req, timeout=timeout) as resp:
        raw = resp.read()
        status = resp.status
        resp_headers = {k.lower(): v for k, v in resp.headers.items()}
    host = urllib.parse.urlsplit(url).netloc
    encoding = resp_headers.get("content-encoding", "").lower()
    if "gzip" in encoding:
        try:
            raw = gzip.decompress(raw)
        except (OSError, zlib.error) as exc:
            raise FetchError(f"Invalid gzip payload from {host}", code="parse_error") from exc
    elif "deflate" in encoding:
        try:
            raw = zlib.decompress(raw)
        except zlib.error:
            try:  # some servers emit raw deflate without zlib framing
                raw = zlib.decompress(raw, -zlib.MAX_WBITS)
            except zlib.error as exc:
                raise FetchError(f"Invalid deflate payload from {host}", code="parse_error") from exc
    return status, raw, resp_headers


def _request_with_hard_timeout(timeout: float, *args: Any) -> Tuple[int, bytes, Dict[str, str]]:
    """Run ``_request_once`` in a daemon thread so the wall-clock budget is strict.

    urllib's timeout only bounds each socket operation (DNS, connect, each recv),
    so a slow/trickling server can exceed it several times over. The worker is a
    daemon thread: on timeout we abandon it and the CLI can still exit promptly.
    """
    slug = getattr(_TLS, "slug", None)
    box: Dict[str, Any] = {}

    def target() -> None:
        _TLS.slug = slug
        try:
            box["value"] = _request_once(*args)
        except BaseException as exc:  # noqa: BLE001 - re-raised in the caller
            box["error"] = exc

    worker = threading.Thread(target=target, daemon=True)
    worker.start()
    worker.join(timeout)
    if worker.is_alive():
        raise TimeoutError(f"request exceeded {timeout:.1f}s")
    if "error" in box:
        raise box["error"]
    return box["value"]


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


def _remaining_budget() -> Optional[float]:
    """Seconds left before the per-platform fetch deadline (None = unlimited)."""
    deadline = getattr(_TLS, "deadline", None)
    if deadline is None:
        return None
    return deadline - time.monotonic()


def _can_retry(remaining: Optional[float], delay: float) -> bool:
    """Only retry when the deadline leaves room for the backoff plus a real attempt."""
    return remaining is None or delay + 0.5 < remaining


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
        remaining = _remaining_budget()
        if remaining is not None and remaining <= 0:
            raise FetchError(f"Deadline exceeded for {host}", code="timeout")
        attempt_timeout = timeout if remaining is None else max(0.1, min(timeout, remaining))
        try:
            return _request_with_hard_timeout(
                attempt_timeout, method, url, req_headers, body, attempt_timeout
            )
        except urllib.error.HTTPError as exc:
            retryable = exc.code == 429 or exc.code >= 500
            if retryable and attempt < retries:
                last_error = exc
                retry_after = None
                try:
                    retry_after = exc.headers.get("Retry-After") if exc.headers else None
                except AttributeError:
                    retry_after = None
                delay = _retry_delay(attempt, retry_after)
                remaining = _remaining_budget()
                if _can_retry(remaining, delay):
                    time.sleep(delay)
                    continue
            raise FetchError(f"HTTP {exc.code} from {host}", code=f"http_{exc.code}") from exc
        except (urllib.error.URLError, OSError, ssl.SSLError, TimeoutError) as exc:
            last_error = exc
            if attempt < retries:
                delay = _retry_delay(attempt)
                remaining = _remaining_budget()
                if _can_retry(remaining, delay):
                    time.sleep(delay)
                    continue
            remaining = _remaining_budget()
            if remaining is not None and remaining <= 0:
                raise FetchError(f"Deadline exceeded for {host}", code="timeout") from exc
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


_REGION_ALIASES = {"UK": "GB"}


def _region_code(value: Any, default: str = "US") -> str:
    """Normalise a region argument to a two-letter code (UK -> GB)."""
    code = re.sub(r"[^A-Za-z]", "", str(value or default)).upper()[:2] or default
    return _REGION_ALIASES.get(code, code)


def _to_iso_datetime(value: Any) -> Optional[str]:
    """Parse RFC 2822 (RSS) or ISO-8601 timestamps into ISO-8601."""
    text = str(value or "").strip()
    if not text:
        return None
    try:
        dt = parsedate_to_datetime(text)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.isoformat()
    except (TypeError, ValueError, IndexError):
        pass
    try:
        dt = datetime.fromisoformat(text.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.isoformat()
    except ValueError:
        return clean(text, 40)


_RSS_DEFAULT_FILES = (
    os.path.join(".", "rss-feeds.txt"),
    os.path.join(os.path.expanduser("~"), ".config", "social-hot", "rss-feeds.txt"),
)


def _parse_rss_entry(line: Any) -> Optional[Tuple[str, str]]:
    text = str(line or "").strip()
    if not text or text.startswith("#"):
        return None
    name = ""
    if "|" in text:
        left, right = text.split("|", 1)
        name = left.strip()
        url = right.strip()
    else:
        url = text
    if not url.lower().startswith(("http://", "https://")):
        return None
    return name[:80], url


def _parse_rss_lines(text: Any) -> List[Tuple[str, str]]:
    out: List[Tuple[str, str]] = []
    for line in str(text or "").splitlines():
        entry = _parse_rss_entry(line)
        if entry:
            out.append(entry)
    return out


def set_rss_config(feeds: Optional[List[str]] = None, file_path: Optional[str] = None) -> None:
    """Configure custom RSS feeds (CLI --rss-feed / --rss-file)."""
    global _RSS_FEEDS, _RSS_FILE
    _RSS_FEEDS = [str(x).strip() for x in (feeds or []) if str(x).strip()] or None
    _RSS_FILE = str(file_path).strip() if file_path else None


def rss_feeds(raise_errors: bool = False) -> List[Tuple[str, str]]:
    """Resolve configured RSS feeds: CLI feeds -> file -> env -> default files."""
    entries: List[Tuple[str, str]] = []
    for raw in _RSS_FEEDS or []:
        entry = _parse_rss_entry(raw)
        if entry:
            entries.append(entry)
    file_path = _RSS_FILE
    if file_path:
        path = os.path.abspath(os.path.expanduser(file_path))
        try:
            with open(path, "r", encoding="utf-8") as fh:
                entries.extend(_parse_rss_lines(fh.read()))
        except OSError as exc:
            if raise_errors:
                raise FetchError(f"RSS feed file not found: {path}", code="missing_config") from exc
    elif not _RSS_FEEDS:
        env_raw = (os.environ.get("SOCIAL_HOT_RSS_FEEDS") or "").strip()
        if env_raw:
            entries.extend(_parse_rss_lines(env_raw.replace(",", "\n")))
        else:
            for candidate in _RSS_DEFAULT_FILES:
                path = os.path.abspath(os.path.expanduser(candidate))
                if os.path.isfile(path):
                    try:
                        with open(path, "r", encoding="utf-8") as fh:
                            entries.extend(_parse_rss_lines(fh.read()))
                    except OSError:
                        pass
                    break
    out: List[Tuple[str, str]] = []
    seen = set()
    for name, url in entries:
        if url in seen:
            continue
        seen.add(url)
        out.append((name, url))
    return out


def rss_configured() -> bool:
    return bool(rss_feeds())


def default_slugs_for_dir(directory: Optional[str] = None) -> List[str]:
    """Default platform set for snapshot commands: include rss only when it has snapshots."""
    if directory:
        root = os.path.abspath(os.path.expanduser(directory))
        if os.path.isdir(os.path.join(root, "rss")):
            return list(PLATFORM_ORDER)
    return list(DEFAULT_PLATFORM_ORDER)


def fetch_default_slugs() -> List[str]:
    """Default set for `fetch all`: include rss only when feeds are configured."""
    return list(PLATFORM_ORDER) if rss_configured() else list(DEFAULT_PLATFORM_ORDER)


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
    if heat_value is not None and heat_value <= 0:
        # 0 is a placeholder on pinned/promoted entries, not a real heat value
        heat_value = None
    if heat_label is not None and (
        "None" in heat_label or (heat_value is None and re.search(r"(^|\s)0$", heat_label.strip()))
    ):
        # adapters sometimes format a missing value into the label (e.g. "热度 None", "热度 0")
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
    # rednote SSR pages are large (~430 KB) and can be slow; keep a floor of 20s.
    # doctor --live probes are the exception, and every request is capped by the
    # per-platform deadline in fetch_hot(), so a slow page cannot stall the batch.
    if not getattr(_TLS, "live_probe", False):
        timeout = max(timeout, 20.0)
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
        if attempt == 0 and not getattr(_TLS, "live_probe", False):
            remaining = _remaining_budget()
            if remaining is None or remaining > 2.0:
                delay = 1.2 if remaining is None else min(1.2, max(0.0, remaining - 0.5))
                time.sleep(delay)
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
    # third fallback: getdaytrends.com HTML (country-specific page)
    gd_html = http_text(_getdaytrends_url(region), {"Accept": "text/html"}, timeout)
    out = _parse_getdaytrends(gd_html, limit)
    if not out:
        raise FetchError("X trends unavailable from FxTwitter, trends24.in and getdaytrends.com", code="sources_exhausted")
    return out, "getdaytrends_html"


_GETDAYTRENDS_REGIONS = {
    "US": "united-states", "GB": "united-kingdom", "UK": "united-kingdom",
    "JP": "japan", "KR": "south-korea", "IN": "india", "DE": "germany",
    "FR": "france", "CA": "canada", "AU": "australia", "BR": "brazil",
}


def _getdaytrends_url(region: Optional[str]) -> str:
    country = _GETDAYTRENDS_REGIONS.get((region or "US").upper(), "united-states")
    return f"https://getdaytrends.com/{country}/"


def _parse_getdaytrends(html_text: str, limit: int) -> List[dict]:
    """Parse getdaytrends.com ranking rows (supports the 2026 markup and older tables)."""
    rows: List[Tuple[str, str]] = []
    chunks = re.split(r'<th scope="row" class="pos">', html_text)[1:]
    for chunk in chunks:
        chunk = chunk.split("</tr>", 1)[0]
        m = re.search(
            r'<td class="main">\s*<a[^>]*href="[^"]*?/trend/[^"]*"[^>]*>(.*?)</a>(.*?)(?:</td>|$)',
            chunk, re.IGNORECASE | re.DOTALL,
        )
        if m:
            rows.append((m.group(1), m.group(2)))
    if not rows:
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
        # YouTube retired the public /feed/trending page (it now redirects to Home),
        # so without an API key there is no reliable free route left.
        raise FetchError(
            "YouTube retired its public trending page; set YOUTUBE_API_KEY to use the "
            "official mostPopular API (free key in Google Cloud Console)",
            code="missing_token",
        )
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
    # free fallback: public JSON (Reddit blocks most cloud/proxy IPs with 403/429)
    try:
        payload = http_json(
            f"https://www.reddit.com/r/all/hot.json?limit={limit}&raw_json=1",
            {"User-Agent": UA, "Accept": "application/json"}, timeout,
        )
    except FetchError as exc:
        if exc.code in ("http_403", "http_429"):
            raise FetchError(
                f"{exc} (public JSON blocked; configure REDDIT_CLIENT_ID and "
                f"REDDIT_CLIENT_SECRET from a free Reddit script app for OAuth)",
                code=exc.code,
            ) from exc
        raise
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


def hot_google_trends(limit: int, region: str, timeout: float) -> Tuple[List[dict], str]:
    geo = _region_code(region, "US")
    url = f"https://trends.google.com/trending/rss?geo={urllib.parse.quote(geo)}"
    text = http_text(
        url,
        {"Accept": "application/rss+xml, application/xml;q=0.9, */*;q=0.8",
         "Accept-Language": "en-US,en;q=0.9"},
        timeout,
    )
    try:
        root = ET.fromstring(text)
    except ET.ParseError as exc:
        raise FetchError("Google Trends RSS is not valid XML", code="parse_error") from exc
    ns = {"ht": "https://trends.google.com/trending/rss"}
    rows = root.findall("./channel/item")
    if not rows:
        raise FetchError("Google Trends RSS returned no entries", code="empty_result")
    out = []
    for row in rows:
        if len(out) >= limit:
            break
        title = clean(row.findtext("title"), 200)
        if not title:
            continue
        traffic = clean(row.findtext("ht:approx_traffic", namespaces=ns), 40)
        news = row.findall("ht:news_item", ns)
        news_title = clean(news[0].findtext("ht:news_item_title", namespaces=ns), 200) if news else None
        news_source = clean(news[0].findtext("ht:news_item_source", namespaces=ns), 80) if news else None
        summary = " — ".join(x for x in (news_title, news_source) if x) or None
        out.append(item(
            len(out) + 1, title,
            "https://trends.google.com/trends/explore?"
            + urllib.parse.urlencode({"geo": geo, "q": title}),
            text=summary,
            heat=to_int(traffic),
            heat_label=f"{traffic} searches" if traffic else None,
            metrics={"approx_traffic": traffic, "news_source": news_source},
            published_at=_to_iso_datetime(row.findtext("pubDate")),
        ))
    if not out:
        raise FetchError("Google Trends RSS returned no usable entries", code="empty_result")
    return out, "google_trends_rss"


def hot_hackernews(limit: int, region: str, timeout: float) -> Tuple[List[dict], str]:
    n = min(max(limit, 1), 50)
    url = f"https://hn.algolia.com/api/v1/search?tags=front_page&hitsPerPage={n}"
    payload = http_json(url, {"Accept": "application/json", **BROWSER_HEADERS}, timeout)
    rows = payload.get("hits") if isinstance(payload, dict) else None
    if not isinstance(rows, list) or not rows:
        raise FetchError("Hacker News front page returned no entries", code="empty_result")
    clean_rows = [r for r in rows if isinstance(r, dict)]
    clean_rows.sort(key=lambda r: (-(to_int(r.get("points")) or 0), str(r.get("objectID") or "")))
    out = []
    for row in clean_rows[:limit]:
        title = clean(row.get("title"), 200)
        if not title:
            continue
        oid = str(row.get("objectID") or "")
        link = row.get("url") if _safe_url(row.get("url")) else (
            f"https://news.ycombinator.com/item?id={oid}" if oid else None
        )
        points = to_int(row.get("points"))
        out.append(item(
            len(out) + 1, title, link,
            text=row.get("story_text"),
            author=row.get("author"),
            heat=points,
            heat_label=f"{points} points" if points is not None else None,
            metrics={"comments": row.get("num_comments"), "hn_id": oid},
            published_at=_to_iso_datetime(row.get("created_at")),
        ))
    if not out:
        raise FetchError("Hacker News front page returned no usable entries", code="empty_result")
    return out, "hackernews_algolia_front_page"


def hot_github(limit: int, region: str, timeout: float) -> Tuple[List[dict], str]:
    html_text = http_text(
        "https://github.com/trending?since=daily",
        {**BROWSER_HEADERS, "Accept": "text/html,application/xhtml+xml"},
        timeout,
    )
    articles = re.findall(r'<article class="Box-row">(.*?)</article>', html_text, re.S)
    if not articles:
        raise FetchError("GitHub Trending returned no repositories (page layout may have changed)",
                         code="parse_error")
    out = []
    for block in articles:
        if len(out) >= limit:
            break
        m = re.search(r'<h2[^>]*>\s*<a[^>]*href="([^"]+)"', block, re.S)
        if not m:
            continue
        href = m.group(1).strip()
        path = href.split("?")[0].strip("/") if href.startswith("/") else urllib.parse.urlsplit(href).path.strip("/")
        if "/" not in path:
            continue
        repo = path
        desc_m = re.search(r'<p class="col-9[^"]*">(.*?)</p>', block, re.S)
        desc = clean(desc_m.group(1), 300) if desc_m else None
        lang_m = re.search(r'itemprop="programmingLanguage">([^<]+)</span>', block)
        language = clean(lang_m.group(1), 40) if lang_m else None
        stars_m = re.search(r'href="[^"]*/stargazers"[^>]*>.*?</svg>\s*([\d,]+)\s*</a>', block, re.S)
        total_stars = to_int(stars_m.group(1)) if stars_m else None
        today_m = re.search(r'([\d,]+)\s+stars today', block)
        stars_today = to_int(today_m.group(1)) if today_m else None
        forks_m = re.search(r'href="[^"]*/forks"[^>]*>.*?</svg>\s*([\d,]+)\s*</a>', block, re.S)
        forks = to_int(forks_m.group(1)) if forks_m else None
        if stars_today is not None:
            heat_label = f"+{stars_today:,} stars today"
        elif total_stars is not None:
            heat_label = f"{total_stars:,} stars"
        else:
            heat_label = None
        out.append(item(
            len(out) + 1, repo, f"https://github.com/{repo}",
            text=desc,
            author=repo.split("/")[0] if "/" in repo else None,
            heat=stars_today if stars_today is not None else total_stars,
            heat_label=heat_label,
            metrics={"language": language, "stars": total_stars, "forks": forks,
                     "stars_today": stars_today},
        ))
    if not out:
        raise FetchError("GitHub Trending returned no usable repositories", code="empty_result")
    return out, "github_trending_html"


def hot_bluesky(limit: int, region: str, timeout: float) -> Tuple[List[dict], str]:
    n = min(max(limit, 1), 25)
    url = f"https://public.api.bsky.app/xrpc/app.bsky.unspecced.getTrendingTopics?limit={n}"
    payload = http_json(url, {"Accept": "application/json", **BROWSER_HEADERS}, timeout)
    rows = payload.get("topics") if isinstance(payload, dict) else None
    if not isinstance(rows, list) or not rows:
        raise FetchError("Bluesky trending topics returned no entries", code="empty_result")
    out = []
    for row in rows:
        if len(out) >= limit:
            break
        if not isinstance(row, dict):
            continue
        title = clean(row.get("displayName") or row.get("topic"), 200)
        if not title:
            continue
        link = str(row.get("link") or "")
        if link.startswith("/"):
            link = "https://bsky.app" + link
        elif not _safe_url(link):
            link = ""
        out.append(item(
            len(out) + 1, title, link or None,
            text=row.get("description"),
            metrics={"topic": row.get("topic")},
        ))
    if not out:
        raise FetchError("Bluesky trending topics returned no usable entries", code="empty_result")
    return out, "bluesky_trending_topics"


def hot_mastodon(limit: int, region: str, timeout: float) -> Tuple[List[dict], str]:
    n = min(max(limit, 1), 40)
    url = f"https://mastodon.social/api/v1/trends/tags?limit={n}"
    payload = http_json(url, {"Accept": "application/json", **BROWSER_HEADERS}, timeout)
    rows = payload if isinstance(payload, list) else []
    if not rows:
        raise FetchError("Mastodon trending tags returned no entries", code="empty_result")
    out = []
    for row in rows:
        if len(out) >= limit:
            break
        if not isinstance(row, dict):
            continue
        name = clean(row.get("name"), 120)
        if not name:
            continue
        history = row.get("history") if isinstance(row.get("history"), list) else []
        latest = history[0] if history and isinstance(history[0], dict) else {}
        uses = to_int(latest.get("uses"))
        accounts = to_int(latest.get("accounts"))
        out.append(item(
            len(out) + 1, "#" + name, row.get("url"),
            heat=uses,
            heat_label=f"{uses:,} posts" if uses is not None else None,
            metrics={"accounts": accounts, "uses": uses},
        ))
    if not out:
        raise FetchError("Mastodon trending tags returned no usable entries", code="empty_result")
    return out, "mastodon_trending_tags"


def hot_wikipedia(limit: int, region: str, timeout: float) -> Tuple[List[dict], str]:
    today = datetime.now(timezone.utc).date()
    payload = None
    used_date = None
    last_exc: Optional[FetchError] = None
    for days_back in (1, 2):
        day = today - timedelta(days=days_back)
        url = (
            "https://wikimedia.org/api/rest_v1/metrics/pageviews/top/"
            f"en.wikipedia/all-access/{day.year}/{day.month:02d}/{day.day:02d}"
        )
        try:
            payload = http_json(url, {"Accept": "application/json", **BROWSER_HEADERS}, timeout)
            used_date = day.isoformat()
            break
        except FetchError as exc:
            last_exc = exc
            if exc.code == "http_404" and days_back == 1:
                continue
            raise
    if payload is None:
        raise last_exc or FetchError("Wikipedia top pageviews returned no data", code="empty_result")
    items = payload.get("items") if isinstance(payload, dict) else None
    first = items[0] if isinstance(items, list) and items and isinstance(items[0], dict) else {}
    rows = first.get("articles") if isinstance(first.get("articles"), list) else []
    if not rows:
        raise FetchError("Wikipedia top pageviews returned no entries", code="empty_result")
    skip_prefixes = (
        "Main_Page", "Special:", "Wikipedia:", "Portal:", "File:", "Help:", "Talk:",
        "User:", "Category:", "Template:", "Draft:", "Module:", "MediaWiki:",
    )
    out = []
    for row in rows:
        if len(out) >= limit:
            break
        if not isinstance(row, dict):
            continue
        article = str(row.get("article") or "")
        if not article or any(article == p or article.startswith(p) for p in skip_prefixes):
            continue
        title = clean(urllib.parse.unquote(article.replace("_", " ")), 200)
        if not title:
            continue
        link = "https://en.wikipedia.org/wiki/" + urllib.parse.quote(
            article.replace(" ", "_"), safe="()_,-!$&'()*+,;=:@")
        views = to_int(row.get("views"))
        out.append(item(
            len(out) + 1, title, link,
            heat=views,
            heat_label=f"{views:,} views" if views is not None else None,
            metrics={"views": views, "source_rank": row.get("rank")},
            published_at=used_date,
        ))
    if not out:
        raise FetchError("Wikipedia top pageviews returned no usable entries", code="empty_result")
    return out, "wikipedia_top_pageviews"


def hot_appstore(limit: int, region: str, timeout: float) -> Tuple[List[dict], str]:
    country = _region_code(region, "US").lower()
    n = min(max(limit, 1), 50)
    url = f"https://rss.applemarketingtools.com/api/v2/{country}/apps/top-free/{n}/apps.json"
    payload = http_json(url, {"Accept": "application/json", **BROWSER_HEADERS}, timeout)
    feed = payload.get("feed") if isinstance(payload, dict) else None
    rows = feed.get("results") if isinstance(feed, dict) else None
    if not isinstance(rows, list) or not rows:
        raise FetchError("App Store top free chart returned no entries", code="empty_result")
    out = []
    for row in rows:
        if len(out) >= limit:
            break
        if not isinstance(row, dict):
            continue
        title = clean(row.get("name"), 200)
        if not title:
            continue
        out.append(item(
            len(out) + 1, title, row.get("url"),
            text=row.get("artistName"),
            author=row.get("artistName"),
            metrics={"genres": row.get("genres"), "release_date": row.get("releaseDate"),
                     "app_id": row.get("id")},
        ))
    if not out:
        raise FetchError("App Store top free chart returned no usable entries", code="empty_result")
    return out, "appstore_top_free_rss"


def hot_steam(limit: int, region: str, timeout: float) -> Tuple[List[dict], str]:
    cc = _region_code(region, "US")
    url = f"https://store.steampowered.com/api/featuredcategories?cc={cc}&l=en"
    payload = http_json(url, {"Accept": "application/json", **BROWSER_HEADERS}, timeout)
    section = payload.get("top_sellers") if isinstance(payload, dict) else None
    rows = section.get("items") if isinstance(section, dict) else None
    if not isinstance(rows, list) or not rows:
        raise FetchError("Steam top sellers returned no entries", code="empty_result")
    seen = set()
    out = []
    for row in rows:
        if len(out) >= limit:
            break
        if not isinstance(row, dict):
            continue
        appid = row.get("id")
        if appid in seen:
            continue
        seen.add(appid)
        title = clean(row.get("name"), 200)
        if not title:
            continue
        final_price = row.get("final_price")
        currency = clean(row.get("currency"), 8) or "USD"
        price_label = None
        if isinstance(final_price, (int, float)):
            price_label = "Free" if final_price == 0 else f"{final_price / 100:,.2f} {currency}"
        out.append(item(
            len(out) + 1, title,
            f"https://store.steampowered.com/app/{appid}/" if appid else None,
            text=price_label,
            heat=None,
            heat_label=price_label,
            metrics={"app_id": appid, "final_price": final_price, "currency": currency,
                     "discount_percent": row.get("discount_percent")},
        ))
    if not out:
        raise FetchError("Steam top sellers returned no usable entries", code="empty_result")
    return out, "steam_top_sellers_api"


def _rss_local_tag(tag: Any) -> str:
    return str(tag).rsplit("}", 1)[-1].lower()


def _rss_first_text(node: Any, names: Tuple[str, ...]) -> str:
    for child in list(node):
        if _rss_local_tag(child.tag) in names:
            text = "".join(child.itertext()).strip()
            if text:
                return text
    return ""


def _rss_link(node: Any, base_url: str) -> Optional[str]:
    fallback = ""
    for child in list(node):
        if _rss_local_tag(child.tag) != "link":
            continue
        href = str(child.attrib.get("href") or "").strip()
        rel = str(child.attrib.get("rel") or "").strip().lower()
        text = "".join(child.itertext()).strip()
        if href and rel in ("", "alternate"):
            return urllib.parse.urljoin(base_url, href)
        if text and not href:
            return urllib.parse.urljoin(base_url, text)
        if href and not fallback:
            fallback = href
    if fallback:
        return urllib.parse.urljoin(base_url, fallback)
    guid = _rss_first_text(node, ("guid", "id"))
    if guid.lower().startswith(("http://", "https://")):
        return guid
    return None


def _parse_rss_xml(xml_text: str, feed_url: str, feed_name: str = "") -> Tuple[str, List[dict]]:
    try:
        root = ET.fromstring(xml_text)
    except ET.ParseError as exc:
        raise FetchError(
            f"Invalid RSS/Atom XML from {urllib.parse.urlsplit(feed_url).netloc}",
            code="parse_error",
        ) from exc
    root_name = _rss_local_tag(root.tag)
    feed_title = clean(feed_name, 80) or ""
    raw_items: List[Any] = []
    if root_name == "rss":
        channel = next((c for c in list(root) if _rss_local_tag(c.tag) == "channel"), None)
        if channel is None:
            return feed_title, []
        feed_title = feed_title or (clean(_rss_first_text(channel, ("title",)), 80) or "")
        raw_items = [c for c in list(channel) if _rss_local_tag(c.tag) == "item"]
    elif root_name == "feed":
        feed_title = feed_title or (clean(_rss_first_text(root, ("title",)), 80) or "")
        raw_items = [c for c in list(root) if _rss_local_tag(c.tag) == "entry"]
    elif root_name == "rdf":
        feed_title = feed_title or (clean(_rss_first_text(root, ("title",)), 80) or "")
        raw_items = [c for c in list(root) if _rss_local_tag(c.tag) == "item"]
    else:
        raw_items = [c for c in list(root) if _rss_local_tag(c.tag) in ("item", "entry")]
    if not feed_title:
        feed_title = urllib.parse.urlsplit(feed_url).netloc or "RSS"
    out: List[dict] = []
    for node in raw_items:
        title = clean(_rss_first_text(node, ("title",)), 200)
        if not title:
            continue
        date_raw = _rss_first_text(node, ("pubdate", "published", "updated", "date", "modified"))
        categories: List[str] = []
        for child in list(node):
            if _rss_local_tag(child.tag) == "category":
                cat = clean("".join(child.itertext()), 40)
                if cat and cat not in categories:
                    categories.append(cat)
        out.append({
            "title": title,
            "url": _rss_link(node, feed_url),
            "text": clean(_rss_first_text(node, ("description", "summary", "content", "encoded")), 300),
            "author": clean(_rss_first_text(node, ("author", "creator")), 80),
            "published_at": _to_iso_datetime(date_raw) if date_raw else None,
            "categories": categories,
        })
    return feed_title, out


def hot_rss(limit: int, region: str, timeout: float) -> Tuple[List[dict], str]:
    feeds = rss_feeds(raise_errors=True)
    if not feeds:
        raise FetchError(
            "No RSS feeds configured; pass --rss-feed URL or --rss-file FILE, or create "
            "rss-feeds.txt (one URL per line, optional 'Name | URL'), or set SOCIAL_HOT_RSS_FEEDS",
            code="missing_config",
        )
    # Fetch feeds concurrently so one slow server cannot stall the whole run.
    # Worker threads inherit the routing context (proxy scope + time budget)
    # from the thread that invoked the adapter.
    slug = getattr(_TLS, "slug", None)
    deadline = getattr(_TLS, "deadline", None)
    live_probe = bool(getattr(_TLS, "live_probe", False))

    def fetch_one(pair: Tuple[int, Tuple[str, str]]) -> Tuple[int, str, str, List[dict], Optional[BaseException]]:
        idx, (name, feed_url) = pair
        _TLS.slug = slug
        _TLS.deadline = deadline
        _TLS.live_probe = live_probe
        try:
            xml_text = http_text(
                feed_url,
                {"Accept": "application/rss+xml, application/atom+xml, application/xml;q=0.9, */*;q=0.8",
                 **BROWSER_HEADERS},
                timeout,
            )
            feed_title, rows = _parse_rss_xml(xml_text, feed_url, name)
            return idx, feed_url, feed_title, rows, None
        except FetchError as exc:
            return idx, feed_url, "", [], exc
        except Exception as exc:  # noqa: BLE001 - one bad feed must not kill the rest
            return idx, feed_url, "", [], exc

    indexed = list(enumerate(feeds))
    if len(indexed) == 1:
        fetched = [fetch_one(indexed[0])]
    else:
        with concurrent.futures.ThreadPoolExecutor(max_workers=min(8, len(indexed))) as pool:
            fetched = list(pool.map(fetch_one, indexed))

    entries: List[dict] = []
    errors: List[BaseException] = []
    for idx, feed_url, feed_title, rows, err in fetched:
        if err is not None:
            errors.append(err)
            continue
        for row in rows:
            row["feed"] = clean(feed_title, 40) or urllib.parse.urlsplit(feed_url).netloc
            row["feed_index"] = idx
            entries.append(row)
    if not entries:
        if errors:
            first = errors[0]
            raise FetchError(
                f"All {len(feeds)} RSS feed(s) failed: {first}",
                code=getattr(first, "code", "fetch_error"),
            ) from first
        raise FetchError("RSS feeds returned no entries", code="empty_result")

    def _ts(row: dict) -> float:
        dt = _parse_iso(row.get("published_at"))
        return dt.timestamp() if dt else 0.0

    entries.sort(key=lambda r: (-_ts(r), r.get("feed_index", 0)))
    out: List[dict] = []
    seen = set()
    for row in entries:
        if len(out) >= limit:
            break
        if row.get("url"):
            try:
                p = urllib.parse.urlsplit(str(row["url"]))
                key = f"{p.scheme}://{p.netloc.lower()}{p.path.rstrip('/')}"
                if p.query:
                    key += f"?{p.query}"
                key = key.lower()
            except ValueError:
                key = str(row["url"]).lower()
        else:
            key = "t:" + normalize_title(row.get("title"))
        if key in seen:
            continue
        seen.add(key)
        out.append(item(
            len(out) + 1, row["title"],
            row.get("url") if _safe_url(row.get("url")) else None,
            text=row.get("text"),
            author=row.get("author") or row.get("feed"),
            heat=None,
            heat_label=row.get("feed"),
            metrics={"feed": row.get("feed"), "categories": row.get("categories") or []},
            published_at=row.get("published_at"),
        ))
    if not out:
        raise FetchError("RSS feeds returned no usable entries", code="empty_result")
    return out, "rss_atom_custom_feeds"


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
    "google_trends": hot_google_trends,
    "hackernews": hot_hackernews,
    "github": hot_github,
    "bluesky": hot_bluesky,
    "mastodon": hot_mastodon,
    "wikipedia": hot_wikipedia,
    "appstore": hot_appstore,
    "steam": hot_steam,
    "rss": hot_rss,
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


def _fmt_span(minutes: Optional[int], lang: Any = None) -> str:
    en = _lang_full(lang) == "en"
    if minutes is None:
        return "-"
    if minutes < 60:
        return f"{minutes} min" if en else f"{minutes} 分钟"
    if minutes < 1440:
        hours = minutes / 60.0
        if abs(hours - round(hours)) < 0.05:
            return f"{int(round(hours))} h" if en else f"{int(round(hours))} 小时"
        return f"{hours:.1f} h" if en else f"{hours:.1f} 小时"
    days, rem = divmod(int(minutes), 1440)
    hours = rem // 60
    if en:
        return f"{days} d {hours} h" if hours else f"{days} d"
    return f"{days} 天 {hours} 小时" if hours else f"{days} 天"


def _depth_note(row: Dict[str, Any]) -> str:
    """Human-readable note when a comparison was cut to a shared rank depth."""
    depth = row.get("depth") or {}
    compared = depth.get("compared")
    if not row.get("truncated") or not compared:
        return ""
    return (f"按共同深度 #1–{compared} 对比"
            f"（上份 {depth.get('previous')} 条 / 本份 {depth.get('current')} 条）")


def _depth_note_en(row: Dict[str, Any]) -> str:
    depth = row.get("depth") or {}
    compared = depth.get("compared")
    if not row.get("truncated") or not compared:
        return ""
    return (f"compared at shared depth #1–{compared} "
            f"(previous {depth.get('previous')} / current {depth.get('current')} items)")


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


def _sanitize_snapshot(snap: Dict[str, Any]) -> Dict[str, Any]:
    """Normalize legacy placeholder heat values (``heat=0`` / ``"热度 0"``) on load.

    Snapshots written by older versions may still carry the placeholders that
    ``item()`` now strips, so every reader (diff / trend / brief) normalizes
    them the same way instead of rendering "热度 0".
    """
    for it in snap.get("items") or []:
        if not isinstance(it, dict):
            continue
        heat = to_int(it.get("heat"))
        if heat is not None and heat <= 0:
            it["heat"] = None
        label = it.get("heat_label")
        if isinstance(label, str) and (
            "None" in label or (it.get("heat") is None and re.search(r"(^|\s)0$", label.strip()))
        ):
            it["heat_label"] = None
    return snap


def _load_json(path: str, cache: Optional[Dict[str, str]] = None) -> Dict[str, Any]:
    """Load a snapshot JSON object; optional ``cache`` stores raw text per canonical path.

    Caching raw text (rather than parsed objects) keeps every caller isolated from
    mutations by other callers while avoiding repeated file opens in a brief run.
    """
    key = os.path.abspath(os.path.normpath(path)) if cache is not None else ""
    if cache is not None and key in cache:
        raw = cache[key]
    else:
        with open(path, "r", encoding="utf-8") as fh:
            raw = fh.read()
        if cache is not None:
            cache[key] = raw
    data = json.loads(raw)
    if not isinstance(data, dict):
        raise ValueError("snapshot is not a JSON object")
    return _sanitize_snapshot(data)


def _snapshot_depth(snap: Dict[str, Any]) -> Optional[int]:
    """How many ranks a snapshot could observe (1..depth), or None if unknown.

    New snapshots record ``limit``; legacy snapshots are inferred from contiguous
    ranks 1..N. Sparse/unknown rank sets return None so comparisons never
    silently drop entries.
    """
    items = [it for it in (snap.get("items") or []) if isinstance(it, dict)]
    ranks = sorted({it.get("rank") for it in items
                    if isinstance(it.get("rank"), int) and it.get("rank") > 0})
    if not ranks:
        return None
    contiguous = ranks == list(range(1, len(ranks) + 1))
    limit = snap.get("limit")
    if isinstance(limit, int) and limit > 0:
        max_rank = len(ranks) if contiguous else max(ranks)
        return max(1, min(limit, max_rank))
    return len(ranks) if contiguous else None


def _rank_within(it: Dict[str, Any], depth: Optional[int]) -> bool:
    if not depth:
        return True
    rank = it.get("rank")
    return not isinstance(rank, int) or 1 <= rank <= depth


def diff_platform(directory: str, slug: str, compare_to: str = "prev",
                  as_of: Optional[str] = None,
                  cache: Optional[Dict[str, str]] = None) -> Dict[str, Any]:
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
        "depth": None,
        "truncated": False,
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
        current = _load_json(os.path.join(folder, files[-1]), cache)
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
        previous = _load_json(os.path.join(folder, baseline_file), cache)
    except (OSError, ValueError) as exc:
        base["status"] = "error"
        base["message"] = f"cannot read previous snapshot: {exc}"
        return base
    base["previous_at"] = previous.get("snapshot_at") or previous.get("retrieved_at")

    prev_depth = _snapshot_depth(previous)
    curr_depth = _snapshot_depth(current)
    compare_depth = min(prev_depth, curr_depth) if prev_depth and curr_depth else None
    base["depth"] = {"previous": prev_depth, "current": curr_depth, "compared": compare_depth}
    base["truncated"] = bool(
        compare_depth and (prev_depth != compare_depth or curr_depth != compare_depth)
    )
    # Compare only the ranks both snapshots could observe: a 5-item snapshot vs a
    # 10-item snapshot must not report ranks 6-10 as "new".
    prev_items = [it for it in (previous.get("items") or [])
                  if isinstance(it, dict) and _rank_within(it, compare_depth)]
    curr_items = [it for it in (current.get("items") or [])
                  if isinstance(it, dict) and _rank_within(it, compare_depth)]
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
                   compare_to: str = "prev", as_of: Optional[str] = None,
                   cache: Optional[Dict[str, str]] = None) -> Dict[str, Any]:
    as_of_key = _normalize_date_key(as_of)
    slugs = platforms or default_slugs_for_dir(directory)
    return {
        "generated_at": now_iso(),
        "dir": os.path.abspath(os.path.expanduser(directory)),
        "compare_to": compare_to,
        "as_of": _format_date_key(as_of_key),
        "platforms": [diff_platform(directory, slug, compare_to, as_of_key, cache) for slug in slugs],
    }


def render_diff_md(data: Dict[str, Any]) -> str:
    if _lang_full(None) == "en":
        return _render_diff_md_en(data)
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
        if r.get("truncated"):
            lines.append(f"- 口径：{_depth_note(r)}")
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


def _render_diff_md_en(data: Dict[str, Any]) -> str:
    compared = [r for r in data["platforms"] if r["status"] == "ok"]
    missing = [r for r in data["platforms"] if r["status"] == "no_snapshot"]
    mode = "first snapshot -> latest snapshot" if data.get("compare_to") == "first" else "consecutive snapshots"
    lines = [
        "# Hot list changes",
        "",
        f"- Generated: {data['generated_at']} | Snapshot dir: `{data['dir']}`",
        f"- Comparison: {mode}",
        f"- Summary: {len(compared)} platform(s) with a comparison baseline | "
        f"{sum(len(r['new']) for r in compared)} new | "
        f"{sum(len(r['dropped']) for r in compared)} dropped | "
        f"{sum(len(r['moved']) for r in compared)} moved | {len(missing)} without snapshots",
    ]
    for r in data["platforms"]:
        lines.append("")
        name = platform_name(r["platform"], "en") or r["name"]
        head = f"## {name} `{r['platform']}`"
        if r["status"] == "no_snapshot":
            lines.append(f"{head} — no snapshot")
            continue
        if r["status"] == "baseline":
            lines.append(f"{head} — only 1 snapshot ({r['current_at']}), no comparison baseline yet")
            continue
        if r["status"] != "ok":
            lines.append(f"{head} — {r['status']}: {r.get('message')}")
            continue
        lines.append(
            f"{head} — {len(r['new'])} new | {len(r['dropped'])} dropped | {len(r['moved'])} moved"
        )
        lines.append(f"- Compared: {r['previous_at']} -> {r['current_at']}")
        if r.get("truncated"):
            lines.append(f"- Note: {_depth_note_en(r)}")
        if r["new"]:
            lines.append("- **New**")
            for it in r["new"]:
                line = f"  - #{it['rank']} {it['title']}"
                if it.get("url"):
                    line += f" <{it['url']}>"
                lines.append(line)
        if r["dropped"]:
            lines.append("- **Dropped**")
            for it in r["dropped"]:
                line = f"  - was #{it['prev_rank']} {it['title']}"
                if it.get("url"):
                    line += f" <{it['url']}>"
                lines.append(line)
        if r["moved"]:
            lines.append("- **Moved**")
            for it in r["moved"]:
                arrow = "↑" if it["delta"] > 0 else "↓"
                lines.append(f"  - {arrow}{abs(it['delta'])} #{it['prev_rank']} -> #{it['rank']} {it['title']}")
        if not (r["new"] or r["dropped"] or r["moved"]):
            lines.append("- No changes vs. the previous snapshot")
    return "\n".join(lines).strip() + "\n"


# --------------------------------------------------------------------------- #
# Trend analysis & daily brief (from snapshots)
# --------------------------------------------------------------------------- #

def _load_platform_snapshots(directory: str, slug: str, window: int = 20,
                             as_of_key: Optional[str] = None,
                             cache: Optional[Dict[str, str]] = None) -> Tuple[List[Tuple[str, Dict[str, Any]]], int]:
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
            snaps.append((name, _load_json(os.path.join(folder, name), cache)))
        except (OSError, ValueError):
            unreadable += 1
    return snaps, unreadable


def trend_platform(directory: str, slug: str, window: int = 20, as_of: Optional[str] = None,
                   min_streak: int = 2, top: int = 5,
                   cache: Optional[Dict[str, str]] = None) -> Dict[str, Any]:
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
        "depth": None,
        "truncated": False,
        "persistent_total": 0,
        "rising_total": 0,
        "persistent": [],
        "rising": [],
        "message": None,
    }
    snaps, _unreadable = _load_platform_snapshots(directory, slug, window, as_of_key, cache)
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

    # Trend metrics compare only ranks every snapshot in the window could observe
    # (the shallowest snapshot), so a deeper snapshot later on cannot fake streaks
    # or heat growth for entries that were previously outside the list.
    depths = [_snapshot_depth(snap) for _name, snap in snaps]
    depth = min(depths) if depths and all(depths) else None
    base["depth"] = depth
    base["truncated"] = bool(depth and any(d and d > depth for d in depths))

    timeline: List[Dict[str, Any]] = []
    for name, snap in snaps:
        iso = _snapshot_iso(name, snap)
        keymap: Dict[str, Dict[str, Any]] = {}
        for it in snap.get("items") or []:
            if not isinstance(it, dict) or not _rank_within(it, depth):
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
                    as_of: Optional[str] = None,
                    cache: Optional[Dict[str, str]] = None) -> List[Dict[str, Any]]:
    """Cross-platform diffusion order: when a topic first appeared on each platform.

    Items from all snapshots in the window are clustered with the same heuristic
    as ``cluster_topics``; for every cluster spanning ≥2 platforms, the earliest
    appearance per platform is recorded and ordered by time.
    """
    as_of_key = _normalize_date_key(as_of)
    slugs = platforms or default_slugs_for_dir(directory)
    order = {slug: i for i, slug in enumerate(PLATFORM_ORDER)}
    far_future = datetime(9999, 12, 31, tzinfo=CN_TZ)
    clusters: List[Dict[str, Any]] = []
    for slug in slugs:
        snaps, _unreadable = _load_platform_snapshots(directory, slug, window, as_of_key, cache)
        name = PLATFORM_NAMES.get(slug, slug)
        depths = [_snapshot_depth(snap) for _filename, snap in snaps]
        depth = min(depths) if depths and all(depths) else None
        for filename, snap in snaps:
            iso = _snapshot_iso(filename, snap)
            dt = _parse_iso(iso)
            for it in snap.get("items") or []:
                if not isinstance(it, dict) or not _rank_within(it, depth):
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
                    as_of: Optional[str] = None, min_streak: int = 2, top: int = 5,
                    cache: Optional[Dict[str, str]] = None) -> Dict[str, Any]:
    as_of_key = _normalize_date_key(as_of)
    slugs = platforms or default_slugs_for_dir(directory)
    rows = [trend_platform(directory, slug, window=window, as_of=as_of_key,
                           min_streak=min_streak, top=top, cache=cache) for slug in slugs]
    diffusion = topic_diffusion(directory, platforms=slugs, window=window, as_of=as_of_key,
                                cache=cache)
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
    if _lang_full(None) == "en":
        return _render_trend_md_en(data)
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
        lines.append(f"{idx}. **{c['topic']}** — {c['platform_count']} 平台，跨 {_fmt_span(c['span_minutes'])}：{chain}")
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


def _render_trend_md_en(data: Dict[str, Any]) -> str:
    s = data["summary"]
    window_text = (f"last {data['window']} snapshots per platform" if data.get("window") else "all snapshots")
    lines = [
        "# Hot list trend analysis",
        "",
        f"- Generated: {data['generated_at']} | Snapshot dir: `{data['dir']}`",
        f"- Window: {window_text}" + (f" | as of {data['as_of']}" if data.get("as_of") else ""),
        f"- Summary: {s['platforms_with_trend']} platform(s) with trend data | {s['persistent_items']} persistent"
        f" | {s['rising_items']} rising | {s['diffusion_topics']} diffusion topic(s)",
        "",
        f"## Cross-platform diffusion order ({len(data['diffusion'])} group(s))",
        "",
    ]
    if not data["diffusion"]:
        lines.append("- No topic appeared on 2+ platforms within the window.")
    top = data.get("top") or 0
    diffusion = data["diffusion"][:top] if top else data["diffusion"]
    for idx, c in enumerate(diffusion, 1):
        chain = " → ".join(
            f"{platform_name(o['platform'], 'en') or o['name']} #{o['rank']} ({_short_time(o['first_seen'])})"
            for o in c["order"]
        )
        lines.append(f"{idx}. **{c['topic']}** — {c['platform_count']} platforms, span {_fmt_span(c['span_minutes'], 'en')}: {chain}")
        for o in c["order"]:
            line = f"   - {platform_name(o['platform'], 'en') or o['name']} #{o['rank']} ({_short_time(o['first_seen'])}): {o['title']}"
            if o.get("url"):
                line += f" <{o['url']}>"
            lines.append(line)

    for r in data["platforms"]:
        lines.append("")
        name = platform_name(r["platform"], "en") or r["name"]
        head = f"## {name} `{r['platform']}`"
        if r["status"] == "no_snapshot":
            lines.append(f"{head} — no snapshot")
            continue
        if r["status"] == "baseline":
            lines.append(f"{head} — only 1 snapshot ({_short_time(r['last_at'])}); trend analysis needs at least 2")
            continue
        if r["status"] != "ok":
            lines.append(f"{head} — {r['status']}: {r.get('message')}")
            continue
        lines.append(
            f"{head} — {r['snapshot_count']} snapshots"
            f" ({_short_time(r['first_at'])} → {_short_time(r['last_at'])})"
        )
        lines.append(f"- **Persistent** (streak ≥{data['min_streak']}, {r['persistent_total']} total)")
        if r["persistent"]:
            for p in r["persistent"]:
                extra = f"{p['streak']} in a row | seen in {p['appearances']}/{p['snapshots_total']} snapshots"
                if p.get("rank_delta"):
                    arrow = "↑" if p["rank_delta"] > 0 else "↓"
                    extra += f" | rank {arrow}{abs(p['rank_delta'])}"
                line = f"  - #{p['rank']} {p['title']} — {extra}"
                if p.get("url"):
                    line += f" <{p['url']}>"
                lines.append(line)
        else:
            lines.append("  - none")
        lines.append(f"- **Heat growth** ({r['rising_total']} total)")
        if r["rising"]:
            for p in r["rising"]:
                rank_desc = (f"#{p['first_rank']} → #{p['rank']}"
                             if p.get("first_rank") is not None else f"#{p['rank']}")
                if p["basis"] == "heat":
                    desc = f"heat +{p['heat_growth_pct']}% ({_fmt_num(p['first_heat'])} → {_fmt_num(p['heat'])}"
                    if p.get("span_minutes") is not None:
                        desc += f", {_fmt_span(p['span_minutes'], 'en')}"
                    desc += ")"
                else:
                    desc = f"no heat value, rank ↑{p['rank_delta']}"
                line = f"  - {p['title']} — {desc} | {rank_desc}"
                if p.get("url"):
                    line += f" <{p['url']}>"
                lines.append(line)
        else:
            lines.append("  - none")
    return "\n".join(lines).strip() + "\n"


_HISTORY_WINDOW = 12


def _item_rank_history(directory: str, slug: str, as_of_key: Optional[str],
                       window: int = _HISTORY_WINDOW,
                       cache: Optional[Dict[str, str]] = None) -> Dict[str, List[Optional[int]]]:
    """Rank history (oldest → newest) for every item on the latest snapshot.

    Missing snapshots are ``None`` so the sparkline shows gaps; ranks beyond the
    window's shallowest snapshot are treated as missing (same rule as ``trend``).
    """
    snaps, _unreadable = _load_platform_snapshots(directory, slug, window, as_of_key, cache)
    if not snaps:
        return {}
    depths = [_snapshot_depth(snap) for _name, snap in snaps]
    depth = min(depths) if depths and all(depths) else None
    maps: List[Dict[str, Dict[str, Any]]] = []
    for _name, snap in snaps:
        keymap: Dict[str, Dict[str, Any]] = {}
        for it in snap.get("items") or []:
            if not isinstance(it, dict) or not _rank_within(it, depth):
                continue
            keymap.setdefault(_item_key(it), it)
        maps.append(keymap)
    out: Dict[str, List[Optional[int]]] = {}
    for key in maps[-1]:
        ranks: List[Optional[int]] = []
        for keymap in maps:
            it = keymap.get(key)
            rank = it.get("rank") if it else None
            ranks.append(rank if isinstance(rank, int) and rank > 0 else None)
        out[key] = ranks
    return out


def _snapshot_dates(directory: str, platforms: Optional[List[str]] = None) -> List[str]:
    """All snapshot dates (YYYYMMDD, ascending) present under the directory."""
    root = os.path.expanduser(directory)
    slugs = platforms or default_slugs_for_dir(directory)
    dates = set()
    for slug in slugs:
        for name in _snapshot_files(os.path.join(root, slug)):
            dates.add(name[:8])
    return sorted(dates)


# --------------------------------------------------------------------------- #
# Brief intelligence: watchlist, tags, resonance verdicts, sentinel alerts
# --------------------------------------------------------------------------- #

WATCH_PRESETS: Dict[str, Tuple[str, List[str]]] = {
    "ai": ("AI 与人工智能", ["AI", "人工智能", "大模型", "智能体", "Agent", "算力"]),
    "policy": ("政策监管", ["政策", "监管", "国务院", "央行", "发改委", "法规", "关税"]),
    "finance": ("财经商业", ["融资", "收购", "上市", "IPO", "股价", "财报", "市值"]),
    "tech": ("科技与产业", ["芯片", "半导体", "机器人", "新能源", "固态电池", "量子"]),
}
WATCH_PRESETS_EN: Dict[str, str] = {
    "ai": "AI & Artificial Intelligence",
    "policy": "Policy & Regulation",
    "finance": "Finance & Business",
    "tech": "Tech & Industry",
}

def _preset_label(key: str, lang: Any = None) -> str:
    label = WATCH_PRESETS[key][0]
    if _lang_full(lang) == "en":
        return WATCH_PRESETS_EN.get(key, label)
    return label
_WATCH_SPLIT_RE = re.compile(r"[,，、;；\n]+")
_MAX_WATCH_KEYWORDS = 30
_MAX_WATCH_LEN = 80

TAG_RULES: List[Tuple[str, List[str]]] = [
    ("政策监管", ["政策", "监管", "国务院", "央行", "发改委", "关税", "制裁", "条例", "处罚", "立案", "法院", "违法"]),
    ("财经商业", ["融资", "收购", "上市", "IPO", "股价", "股市", "A股", "港股", "美股", "财报", "营收", "市值", "利率", "银行", "估值"]),
    ("科技AI", ["AI", "人工智能", "大模型", "智能体", "Agent", "算力", "芯片", "半导体", "开源", "算法", "机器人", "英伟达", "华为"]),
    ("汽车出行", ["汽车", "新能源车", "电动车", "比亚迪", "特斯拉", "车企", "电池", "充电", "智驾", "自动驾驶"]),
    ("国际局势", ["美国", "俄罗斯", "乌克兰", "以色列", "伊朗", "中东", "欧盟", "日本", "朝鲜", "台海", "北约", "特朗普"]),
    ("社会民生", ["高考", "考研", "学校", "医院", "医保", "就业", "房价", "楼市", "台风", "暴雨", "地震", "火灾", "事故", "警方"]),
    ("文体娱乐", ["电影", "票房", "电视剧", "综艺", "明星", "演唱会", "游戏", "电竞", "足球", "篮球", "世界杯", "冠军", "NBA"]),
    ("生活消费", ["消费", "奶茶", "餐饮", "旅游", "酒店", "机票", "外卖", "电商", "降价", "涨价", "品牌"]),
]
TAG_NAMES: List[str] = [name for name, _kws in TAG_RULES]
TAG_NAMES_EN: List[str] = [
    "Policy", "Finance", "Tech & AI", "Auto & Mobility",
    "World", "Society", "Entertainment", "Lifestyle",
]

# Language of generated prose (markdown / verdicts / alerts / platform notes).
# HTML pages carry both languages and switch client-side (html[data-lang]).
_LANG = "zh"
_LANG_SHORT = {"en": "zh"}   # per-thread override consumed once by the next render call


def _lang_full(lang: Any) -> str:
    """Normalize a language code to 'en' or 'zh'. None -> active language
    (per-thread override for the current rendering call, else the module default)."""
    if lang is None:
        lang = getattr(_TLS, "lang", None) or _LANG
    code = str(lang).strip().lower().replace("_", "-")
    return "zh" if code.startswith("zh") else "en"


class _LangScope:
    """Context manager: set the active output language for the current thread."""

    def __init__(self, lang: Any):
        self.lang = _lang_full(lang)

    def __enter__(self):
        self._prev = getattr(_TLS, "lang", None)
        _TLS.lang = self.lang
        return self

    def __exit__(self, *exc):
        _TLS.lang = self._prev
        return False


def set_lang(lang: Any) -> str:
    """Set the module-default output language ('en' / 'zh')."""
    global _LANG
    code = str(lang).strip().lower().replace("_", "-") if lang is not None else ""
    _LANG = "en" if code.startswith("en") else "zh"
    # A stale per-thread override would shadow the new module default.
    if hasattr(_TLS, "lang"):
        del _TLS.lang
    return _LANG


def _detect_lang(*texts: Any) -> str:
    """Guess output language from the user's text: Chinese if it contains Han characters."""
    joined = " ".join(str(t or "") for t in texts)
    return "zh" if re.search(r"[\u4e00-\u9fff]", joined) else "en"


def _L(en: str, zh: str, lang: Any = None) -> str:
    """Pick the English or Chinese text for the active language."""
    return en if _lang_full(lang) == "en" else zh


def _count_unit(unit: str, lang: Any = None) -> str:
    """Localize the Chinese count unit ('组' / '条') for English output."""
    if _lang_full(lang) != "en":
        return unit
    return {"组": " groups", "条": " items", "个": " platforms"}.get(unit, " " + unit)


def _tag_name_zh(name: Any, lang: Any = None) -> str:
    """Display a tag in the requested language (tags are stored internally in Chinese)."""
    if _lang_full(lang) == "zh":
        return str(name)
    try:
        return TAG_NAMES_EN[TAG_NAMES.index(name)]
    except ValueError:
        return str(name)


def _tag_internal(name: Any) -> str:
    """Inverse of _tag_name_zh: accept either the Chinese or English tag name."""
    text = str(name)
    if text in TAG_NAMES:
        return text
    if text in TAG_NAMES_EN:
        return TAG_NAMES[TAG_NAMES_EN.index(text)]
    return text
_KW_CACHE: Dict[str, Any] = {}
_REGEX_CACHE: Dict[str, Any] = {}


def _kw_re(keyword: str):
    """Compile a keyword matcher: ASCII keywords respect word edges (so "AI" doesn't hit "said"),
    while CJK keywords match as plain substrings."""
    if keyword in _KW_CACHE:
        return _KW_CACHE[keyword]
    kw = keyword.strip()
    first_word = bool(kw) and (kw[0].isalnum() and kw[0].isascii() or kw[0] == "_")
    last_word = bool(kw) and (kw[-1].isalnum() and kw[-1].isascii() or kw[-1] == "_")
    pre = r"(?:^|[^A-Za-z0-9_])" if first_word else ""
    post = r"(?![A-Za-z0-9_])" if last_word else ""
    pat = re.compile(pre + re.escape(kw) + post, re.IGNORECASE)
    _KW_CACHE[keyword] = pat
    return pat


def _regex_rule(term: str):
    """Compile a /regex/ watch term; returns None when the term is not a regex."""
    term = str(term or "").strip()
    if len(term) < 3 or not (term.startswith("/") and term.endswith("/")):
        return None
    if term in _REGEX_CACHE:
        return _REGEX_CACHE[term]
    try:
        rx = re.compile(term[1:-1], re.IGNORECASE)
    except re.error:
        rx = None
    _REGEX_CACHE[term] = rx
    return rx


def _split_plus_terms(rule: str) -> List[str]:
    """Split a '+a+b' rule on '+', ignoring '+' inside /regex/."""
    parts: List[str] = []
    buf: List[str] = []
    in_re = False
    for ch in str(rule or ""):
        if ch == "/":
            in_re = not in_re
            buf.append(ch)
        elif ch == "+" and not in_re:
            parts.append("".join(buf))
            buf = []
        else:
            buf.append(ch)
    if buf:
        parts.append("".join(buf))
    return [p.strip() for p in parts if p.strip()]


def _term_matches(term: str, text: str) -> bool:
    term = str(term or "").strip()
    if not term:
        return False
    rx = _regex_rule(term)
    if rx is not None:
        return bool(rx.search(text))
    return bool(_kw_re(term).search(text))


def _watch_rule_matches(rule: str, text: str) -> bool:
    """Match one positive watch rule: word, /regex/, or +a+b (with optional !negative terms)."""
    rule = str(rule or "").strip()
    if not rule or rule.startswith("!"):
        return False
    if rule.startswith("+"):
        parts = _split_plus_terms(rule[1:])
        positive = [p for p in parts if not p.startswith("!")]
        negative = [p[1:].strip() for p in parts if p.startswith("!") and len(p) > 1]
        if not positive:
            return False
        if not all(_term_matches(p, text) for p in positive):
            return False
        return not any(_term_matches(p, text) for p in negative)
    return _term_matches(rule, text)


def match_keywords(text: Any, keywords: List[str]) -> List[str]:
    """Match watch rules against text.

    Supported syntax: plain keyword, ``!exclude`` (global negative), ``/regex/``,
    and ``+a+b`` (all terms required; ``!term`` inside excludes). ASCII terms keep
    word-boundary matching so ``AI`` does not match ``said``.
    """
    t = str(text or "")
    if not t or not keywords:
        return []
    negatives: List[str] = []
    for kw in keywords:
        s = str(kw or "").strip()
        if s.startswith("!") and len(s) > 1:
            negatives.append(s[1:].strip())
    if any(_watch_rule_matches(n, t) for n in negatives if n):
        return []
    out: List[str] = []
    for kw in keywords:
        s = str(kw or "").strip()
        if not s or s.startswith("!"):
            continue
        if _watch_rule_matches(s, t):
            out.append(s)
    return out


def _split_watch_text(text: Any) -> List[str]:
    """Split watch input on commas/semicolons/newlines, keeping /regex/ intact."""
    parts: List[str] = []
    buf: List[str] = []
    in_re = False
    for ch in str(text or ""):
        if ch == "/":
            in_re = not in_re
            buf.append(ch)
        elif ch in ",，、;；\n" and not in_re:
            parts.append("".join(buf))
            buf = []
        else:
            buf.append(ch)
    if buf:
        parts.append("".join(buf))
    return parts


def resolve_watch(watch: Any = None, watch_packs: Any = None) -> List[str]:
    """Build an ordered, de-duplicated keyword list from custom input + preset packs.

    ``watch`` accepts a comma-separated string or list of strings; ``watch_packs``
    accepts preset keys (``ai`` / ``policy`` / ``finance`` / ``tech``) or ``all``.
    """
    raw_watch: List[str] = []
    if isinstance(watch, str):
        raw_watch = _split_watch_text(watch)
    elif isinstance(watch, (list, tuple, set)):
        for item in watch:
            raw_watch.extend(_split_watch_text(item))

    packs: List[str] = []
    if isinstance(watch_packs, str):
        packs = [p.strip().lower() for p in _WATCH_SPLIT_RE.split(watch_packs) if p.strip()]
    elif isinstance(watch_packs, (list, tuple, set)):
        for item in watch_packs:
            packs.extend(p.strip().lower() for p in _WATCH_SPLIT_RE.split(str(item)) if p.strip())
    if "all" in packs:
        packs = list(WATCH_PRESETS.keys())
    for p in packs:
        if p not in WATCH_PRESETS:
            raise ValueError(f"unknown watch preset '{p}', choose from: {', '.join(list(WATCH_PRESETS) + ['all'])}")

    ordered: List[Tuple[str, str]] = []  # (dedupe key, display keyword)
    seen = set()
    for text in raw_watch:
        kw = re.sub(r"\s+", " ", str(text or "").strip())[:_MAX_WATCH_LEN]
        if kw and kw.lower() not in seen:
            seen.add(kw.lower())
            ordered.append(("w", kw))
    for p in packs:
        for kw in WATCH_PRESETS[p][1]:
            if kw.lower() not in seen:
                seen.add(kw.lower())
                ordered.append(("p", kw))
    return [kw for _src, kw in ordered[:_MAX_WATCH_KEYWORDS]]


def classify_tags(title: Any, limit: int = 3) -> List[str]:
    """Assign up to ``limit`` domain tags to a title by keyword rules."""
    text = str(title or "")
    if not text:
        return []
    scored = []
    for idx, (tag, kws) in enumerate(TAG_RULES):
        hits = len(set(m.lower() for m in match_keywords(text, kws)))
        if hits:
            scored.append((-hits, idx, tag))
    scored.sort()
    return [tag for _neg, _idx, tag in scored[:max(1, int(limit))]]


def _best_members_by_platform(members: List[Dict[str, Any]]) -> Dict[str, Dict[str, Any]]:
    best: Dict[str, Dict[str, Any]] = {}
    for m in members:
        best.setdefault(m["platform"], m)
    return best


def _verdict_platform(slug: str, lang: Any = None) -> str:
    """Platform name for prose: 'Weibo' for CJK platforms, display name for global ones."""
    if _lang_full(lang) == "en":
        return PLATFORM_NAMES.get(slug, slug)
    # zh prose keeps the human display name (B站 / 微博)
    return PLATFORM_NAMES.get(slug, slug)


def cross_verdict(topic: str, members: List[Dict[str, Any]], times: Dict[str, str],
                  lang: Any = None) -> str:
    """Language wrapper around the core verdict (see ``_cross_verdict_core``)."""
    if lang is None and _lang_full(None) == "en":
        return _cross_verdict_core(topic, members, times, "en")
    return _cross_verdict_core(topic, members, times, lang)


def _cross_verdict_core(topic: str, members: List[Dict[str, Any]], times: Dict[str, str],
                        lang: Any = None) -> str:
    """One-sentence resonance conclusion for a cross-platform cluster.

    Timestamps are embedded into snapshots at collection time, so when two
    platforms are collected in the same fetch round they share (almost) the same
    timestamp. Only a gap of >= 10 minutes is described as diffusion; otherwise
    the cluster is reported as "simultaneously on the boards in the same round".
    """
    best = _best_members_by_platform(members)
    # Sort chronologically when timestamps parse; platforms without time come last.
    slugs = sorted(best.keys(), key=lambda s: (0 if times.get(s) and _parse_iso(times.get(s)) else 1,
                                               _iso_ts(times.get(s))))
    first, last = slugs[0], slugs[-1]
    m_first, m_last = best[first], best[last]
    t0, t1 = _parse_iso(times.get(first)), _parse_iso(times.get(last))
    if _lang_full(lang) == "en":
        names_preview = ", ".join(f"{platform_name(s, 'en')} #{best[s].get('rank')}" for s in slugs[:4])
        if len(slugs) > 4:
            names_preview += f" +{len(slugs) - 4} more"
        if t0 and t1 and (t1 - t0).total_seconds() >= 600:
            span = _fmt_span(int(round((t1 - t0).total_seconds() / 60)), "en")
            return (f"\"{topic}\" resonates on {len(slugs)} platforms: first seen on "
                    f"{platform_name(first, 'en')} #{m_first.get('rank')} ({_short_time(times.get(first))}), "
                    f"then spread over {span} to {platform_name(last, 'en')} #{m_last.get('rank')}")
        return f"\"{topic}\" is trending on {len(slugs)} platforms at the same time ({names_preview}) — a cross-platform topic"
    names_preview = "、".join(f"{best[s]['name']} #{best[s].get('rank')}" for s in slugs[:4])
    if len(slugs) > 4:
        names_preview += f" 等 {len(slugs)} 个平台"
    if t0 and t1 and (t1 - t0).total_seconds() >= 600:
        span = _fmt_span(int(round((t1 - t0).total_seconds() / 60)))
        return (f"{topic} 在 {len(slugs)} 个平台共振：最早在 {m_first['name']} #{m_first.get('rank')} "
                f"出现（{_short_time(times.get(first))}），跨 {span} 扩散至 {m_last['name']} #{m_last.get('rank')}")
    return f"{topic} 在 {len(slugs)} 个平台同步上榜（{names_preview}），属跨平台共振热点"


def diffusion_verdict(c: Dict[str, Any], lang: Any = None) -> str:
    order = c.get("order") or []
    if not order:
        return ""
    first, last = order[0], order[-1]
    if _lang_full(lang) == "en":
        n = c.get("platform_count")
        if c.get("span_minutes") and c["span_minutes"] >= 1 and len(order) >= 2:
            return (f"Started on {platform_name(first['platform'], 'en')} #{first.get('rank')} "
                    f"({_short_time(first.get('first_seen'))}), reached "
                    f"{platform_name(last['platform'], 'en')} #{last.get('rank')} "
                    f"{_fmt_span(c['span_minutes'], 'en')} later — {n} platforms in total")
        return (f"On {n} platforms within the same time window, starting on "
                f"{platform_name(first['platform'], 'en')} #{first.get('rank')}")
    if c.get("span_minutes") and c["span_minutes"] >= 1 and len(order) >= 2:
        return (f"扩散起点为 {first['name']} #{first.get('rank')}（{_short_time(first.get('first_seen'))}），"
                f"{_fmt_span(c['span_minutes'])} 后到达 {last['name']} #{last.get('rank')}，共 {c.get('platform_count')} 个平台")
    return f"{c.get('platform_count')} 个平台在同一时间窗口内先后上榜，起点为 {first['name']} #{first.get('rank')}"


def _iso_ts(text: Any) -> float:
    dt = _parse_iso(str(text or ""))
    return dt.timestamp() if dt else 0.0


def _item_tags(it: Dict[str, Any]) -> List[str]:
    tags = it.get("tags")
    return list(tags) if isinstance(tags, list) else classify_tags(it.get("title"))


def _item_tags_ordered(it: Dict[str, Any], lang: Any = None) -> List[str]:
    """Display order of an item's tags: Chinese order (rule order) for zh, English order for en."""
    tags = _item_tags(it)
    if _lang_full(lang) == "en":
        order = {name: idx for idx, name in enumerate(TAG_NAMES_EN)}
        return sorted(tags, key=lambda t: order.get(_tag_name_zh(t, "en"), 99))
    return list(tags)


def platform_name(slug: str, lang: Any = None) -> str:
    """Platform display name: 'B站' in Chinese, 'Bilibili' in English."""
    en = PLATFORM_EN.get(slug)
    return en if (_lang_full(lang) == "en" and en) else PLATFORM_NAMES.get(slug, slug)


PLATFORM_EN: Dict[str, str] = {
    "bilibili": "Bilibili",
    "douyin": "Douyin",
    "weibo": "Weibo",
    "zhihu": "Zhihu",
    "xiaohongshu": "Xiaohongshu (RedNote)",
    "kuaishou": "Kuaishou",
    "wechat": "WeChat",
    "x": "X",
    "tiktok": "TikTok",
    "youtube": "YouTube",
    "reddit": "Reddit",
    "threads": "Threads",
    "google_trends": "Google Trends",
    "hackernews": "Hacker News",
    "github": "GitHub",
    "bluesky": "Bluesky",
    "mastodon": "Mastodon",
    "wikipedia": "Wikipedia",
    "appstore": "App Store",
    "steam": "Steam",
    "rss": "RSS",
}
PLATFORM_NOTES_EN: Dict[str, str] = {
    "bilibili": "popular video ranking",
    "douyin": "overall hot list (includes pinned slots)",
    "weibo": "overall hot-search list",
    "zhihu": "hot list, 30 entries",
    "xiaohongshu": "RedNote trends (server-rendered state)",
    "kuaishou": "vision hot rank",
    "wechat": "curated article feed (not a strict hot list)",
    "x": "FxTwitter trends (US) — getdaytrends by region",
    "tiktok": "TikWM feed/list (frequently blocked with 403 — use a proxy)",
    "youtube": "official API (YOUTUBE_API_KEY); the public trending page is retired",
    "reddit": "official OAuth preferred; public hot.json is often 403/429",
    "threads": "official trending_topics only — needs THREADS_ACCESS_TOKEN",
    "google_trends": "daily search trends (by --region)",
    "hackernews": "front-page stories (ranked by points)",
    "github": "daily trending repositories (proxy may be needed)",
    "bluesky": "trending topics (proxy may be needed)",
    "mastodon": "trending tags on mastodon.social (proxy may be needed)",
    "wikipedia": "most-viewed articles yesterday (English Wikipedia)",
    "appstore": "top free apps (by --region)",
    "steam": "top sellers (by --region)",
    "rss": "custom RSS/Atom feeds (--rss-feed / --rss-file / rss-feeds.txt)",
}
PLATFORM_DESCRIPTIONS_EN: Dict[str, str] = {
    "bilibili": "Popular videos in China",
    "douyin": "Douyin hot search",
    "weibo": "Weibo hot search",
    "zhihu": "Zhihu hot list",
    "xiaohongshu": "Xiaohongshu (RedNote) topics",
    "kuaishou": "Kuaishou hot search",
    "wechat": "WeChat curated articles",
    "x": "X (Twitter) trends by region",
    "tiktok": "TikTok trends",
    "youtube": "YouTube trending videos",
    "reddit": "Reddit r/all hot posts",
    "threads": "Threads trending topics",
    "google_trends": "Google Trends daily searches",
    "hackernews": "Hacker News front page",
    "github": "GitHub Trending repositories",
    "bluesky": "Bluesky trending topics",
    "mastodon": "Mastodon trending tags",
    "wikipedia": "Wikipedia most-viewed articles",
    "appstore": "App Store top free apps",
    "steam": "Steam top sellers",
    "rss": "Custom RSS/Atom feeds",
}


def collect_watch_items(platforms: List[Dict[str, Any]], keywords: List[str]) -> List[Dict[str, Any]]:
    out: List[Dict[str, Any]] = []
    if not keywords:
        return out
    for r in platforms:
        for it in r.get("items") or []:
            matched = match_keywords(it.get("title"), keywords)
            if matched:
                out.append({
                    "platform": r["platform"], "name": r["name"], "rank": it.get("rank"),
                    "title": it.get("title") or "", "url": it.get("url"),
                    "heat_label": it.get("heat_label"), "tags": _item_tags(it),
                    "matched": matched,
                })
    order = {slug: i for i, slug in enumerate(PLATFORM_ORDER)}
    out.sort(key=lambda x: (-len(x["matched"]), x["rank"] if isinstance(x.get("rank"), int) else 999,
                            order.get(x["platform"], 99)))
    return out


def build_alerts(data: Dict[str, Any]) -> List[Dict[str, str]]:
    """Sentinel alerts: platform coverage, abnormal list churn, heat/rank surges."""
    en = _lang_full(None) == "en"

    def pn(slug: str, fallback: str) -> str:
        return platform_name(slug, "en") if en else fallback

    alerts: List[Dict[str, str]] = []
    s = data["summary"]
    missing = data.get("missing") or []
    if missing:
        names = (", " if en else "、").join(pn(m["platform"], m["name"]) for m in missing)
        if en:
            text = f"{len(missing)} platform(s) not covered ({names}) — run doctor --live to see why"
        else:
            text = f"未覆盖 {len(missing)} 个平台（{names}），可用 doctor --live 查看原因"
        alerts.append({"level": "info", "kind": "missing_platforms", "text": text})
    ok_changes = [r for r in (data.get("changes") or []) if r.get("status") == "ok"]
    compared_total = 0
    new_total = 0
    high_platforms: List[str] = []
    for r in ok_changes:
        d = r.get("depth") or {}
        compared = d.get("compared")
        if not isinstance(compared, int) or compared <= 0:
            continue
        n_new = len(r.get("new") or [])
        compared_total += compared
        new_total += n_new
        if compared >= 3 and n_new / compared >= 0.8:
            nm = pn(r["platform"], r["name"])
            high_platforms.append(f"{nm} (new {n_new}/{compared})" if en else f"{r['name']}（新 {n_new}/{compared}）")
    if compared_total >= 20 and new_total / compared_total >= 0.5:
        pct = round(new_total / compared_total * 100, 1)
        if en:
            extra = f"; platforms with >=80% churn: {', '.join(high_platforms[:5])}" if high_platforms else ""
            text = f"High list churn: {new_total}/{compared_total} new entries site-wide ({pct}%){extra}"
        else:
            extra = f"；换榜率 ≥80% 的平台：{'、'.join(high_platforms[:5])}" if high_platforms else ""
            text = f"榜单剧烈换血：全站新上榜 {new_total}/{compared_total}（{pct}%）{extra}"
        alerts.append({"level": "warn", "kind": "churn_high", "text": text})
    elif high_platforms:
        joined = ", ".join(high_platforms[:5]) if en else "、".join(high_platforms[:5])
        text = (f"High churn on some platforms: {joined}" if en
                else f"部分平台换榜率偏高：{joined}")
        alerts.append({"level": "info", "kind": "churn_platform", "text": text})

    surges = []
    for r in data.get("trend", {}).get("platforms", []):
        for p in r.get("rising") or []:
            if p.get("basis") == "heat" and (p.get("heat_growth_pct") or 0) >= 100:
                surges.append((p.get("heat_growth_pct") or 0, pn(r["platform"], r["name"]), p))
    surges.sort(key=lambda x: -x[0])
    if surges:
        if en:
            parts = [f"{name} \u201c{p['title']}\u201d heat +{p['heat_growth_pct']}% "
                     f"({_fmt_span(p.get('span_minutes'), 'en')})"
                     for _pct, name, p in surges[:3]]
            alerts.append({"level": "warn", "kind": "heat_surge",
                           "text": "Heat more than doubled: " + "; ".join(parts)})
        else:
            parts = [f"{name}「{p['title']}」热度 +{p['heat_growth_pct']}%（{_fmt_span(p.get('span_minutes'))}）"
                     for _pct, name, p in surges[:3]]
            alerts.append({"level": "warn", "kind": "heat_surge", "text": "热度翻倍：" + "；".join(parts)})
    return alerts


def _audit_proxy_flag(slug: str) -> bool:
    try:
        return bool(proxy_for(slug))
    except Exception:
        return False


def append_audit_log(path: str, results: List[Dict[str, Any]]) -> str:
    """Append JSONL audit records for fetch results (no URLs, proxy URLs or error text that may hold credentials)."""
    full = os.path.abspath(os.path.expanduser(path))
    parent = os.path.dirname(full)
    if parent:
        os.makedirs(parent, exist_ok=True)
    with open(full, "a", encoding="utf-8") as fh:
        for r in results:
            slug = str(r.get("platform") or "")
            rec = {
                "ts": now_iso(),
                "platform": slug,
                "status": r.get("status"),
                "count": r.get("count", 0),
                "backend": r.get("backend"),
                "error_code": r.get("error_code"),
                "latency_ms": r.get("latency_ms"),
                "proxied": _audit_proxy_flag(slug),
                "version": __version__,
            }
            fh.write(json.dumps(rec, ensure_ascii=False) + "\n")
    return full


def brief_snapshots(directory: str, date: Optional[str] = None, top: int = 5,
                    platforms: Optional[List[str]] = None,
                    title: Optional[str] = None,
                    watch: Any = None, watch_packs: Any = None) -> Dict[str, Any]:
    """Build a daily brief from the latest snapshot of each platform on ``date``."""
    root = os.path.abspath(os.path.expanduser(directory))
    slugs = platforms or default_slugs_for_dir(root)
    date_key = _normalize_date_key(date)
    if not date_key:
        keys = [f[:8] for slug in slugs for f in _snapshot_files(os.path.join(root, slug))]
        if not keys:
            raise ValueError(f"no snapshots found under {root}")
        date_key = max(keys)
    date_display = _format_date_key(date_key)

    snap_cache: Dict[str, str] = {}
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
            snap = _load_json(os.path.join(folder, files[-1]), snap_cache)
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
    latest_by_slug = {r["platform"]: r for r in latest_results}

    for r in latest_results:
        history = _item_rank_history(root, r["platform"], date_key, cache=snap_cache)
        for it in r.get("items") or []:
            if isinstance(it, dict):
                it["rank_history"] = history.get(_item_key(it), [])
                it["tags"] = classify_tags(it.get("title"))

    watch_keywords = resolve_watch(watch, watch_packs)
    data_at = max((str(r.get("snapshot_at") or "") for r in latest_results), default="") or None
    times_map = {r["platform"]: str(r.get("snapshot_at") or "") for r in latest_results}
    cross = cluster_topics(latest_results)
    for c in cross:
        c["verdict"] = _cross_verdict_core(c["topic"], c["members"], times_map, "zh")
        c["verdict_en"] = _cross_verdict_core(c["topic"], c["members"], times_map, "en")
    changes = diff_snapshots(directory, slugs, compare_to="prev", as_of=date_key, cache=snap_cache)
    trend = trend_snapshots(directory, slugs, window=20, as_of=date_key, top=top, cache=snap_cache)
    diffusion_rows = trend["diffusion"]
    for c in diffusion_rows:
        c["verdict"] = diffusion_verdict(c, "zh")
        c["verdict_en"] = diffusion_verdict(c, "en")
    change_rows = changes["platforms"]
    ok_changes = [r for r in change_rows if r["status"] == "ok"]
    # First-collection baseline: platforms that only have today's snapshot cannot be
    # diffed or trended yet. Surface that explicitly so UIs can show a friendly
    # "baseline collected, compare again after the next round" hint instead of a wall of zeros.
    has_older = {}
    for slug in slugs:
        files = _snapshot_files(os.path.join(root, slug))
        if date_key:
            files = [f for f in files if f[:8] <= date_key]
        # Only snapshots strictly older than today's newest one count as history.
        today_files = [f for f in files if f[:8] == date_key]
        latest_name = today_files[-1] if today_files else None
        older = [f for f in files if not latest_name or f < latest_name]
        has_older[slug] = bool(older)
    first_baseline = sorted({s for s in slugs if s in latest_by_slug and not has_older[s]})
    baseline_names_zh = [platform_name(m, "zh") for m in first_baseline]
    baseline_names_en = [platform_name(m, "en") for m in first_baseline]
    baseline_hint_zh = (
        f"已为 {len(first_baseline)} 个平台完成首轮基线采集（{'、'.join(baseline_names_zh)}），"
        "下一轮采集后这里会自动出现换榜与趋势。"
        if first_baseline else ""
    )
    baseline_hint_en = (
        f"Baseline collected for {len(first_baseline)} platform(s) "
        f"({', '.join(baseline_names_en)}). Changes and trends appear after the next round."
        if first_baseline else ""
    )
    baseline_hint = baseline_hint_en if _lang_full(None) == "en" else baseline_hint_zh
    baseline_hint_alt = baseline_hint_en if _lang_full(None) != "en" else baseline_hint_zh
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
    default_title = (f"Daily Hot Topics Brief · {date_display}" if _lang_full(None) == "en"
                     else f"每日热点简报 · {date_display}")
    result_data = {
        "generated_at": now_iso(),
        "title": title or default_title,
        "date": date_display,
        "data_at": data_at,
        "dir": root,
        "top": top,
        "summary": summary,
        "watch": watch_keywords,
        "missing": missing,
        "cross_platform": cross,
        "changes": change_rows,
        "baseline": {
            "platforms": list(first_baseline),
            "names": baseline_names_en,
            "hint": baseline_hint,
            "hint_alt": baseline_hint_alt,
            "hint_zh": baseline_hint_zh,
            "hint_en": baseline_hint_en,
        },
        "trend": {"platforms": trend["platforms"], "diffusion": diffusion_rows},
        "platforms": latest_results,
    }
    result_data["alerts"] = build_alerts(result_data)
    return result_data


def render_brief_md(data: Dict[str, Any]) -> str:
    if _lang_full(None) == "en":
        with _LangScope("en"):
            return _render_brief_md_en(data)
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
    ]
    watch_keywords = data.get("watch") or []
    if watch_keywords:
        lines += ["## 重点关注（关注词命中）", "",
                  "- 关注词：" + "、".join(watch_keywords), ""]
        hits = collect_watch_items(data.get("platforms") or [], watch_keywords)
        if hits:
            for h in hits[:20]:
                matched_str = "、".join(h["matched"])
                line = f"- **{h['name']}** #{h['rank']} {h['title']}（命中：{matched_str}）"
                if h.get("heat_label"):
                    line += f" [{h['heat_label']}]"
                if h.get("url"):
                    line += f" <{h['url']}>"
                lines.append(line)
        else:
            lines.append("- 当日榜单未命中关注词。")
        lines.append("")
    alerts = data.get("alerts") or []
    if alerts:
        lines += ["## 数据哨兵", ""]
        for a in alerts:
            label = "预警" if a.get("level") == "warn" else "提示"
            lines.append(f"- [{label}] {a.get('text')}")
        lines.append("")
    lines += [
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
            if c.get("verdict"):
                lines.append(f"   - 结论：{c['verdict']}")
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
        if r.get("truncated"):
            lines.append(f"  - 口径：{_depth_note(r)}")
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
            lines.append(f"{idx}. **{c['topic']}** — {c['platform_count']} 平台，跨 {_fmt_span(c['span_minutes'])}：{chain}")
            if c.get("verdict"):
                lines.append(f"   - 结论：{c['verdict']}")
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
    lines.append("- 新上榜 / 掉榜按两次快照的共同深度截断后比较，避免榜单条数变化被误判为名次变化。")
    lines.append("- 跨平台聚类、扩散顺序与趋势均为启发式结果，引用前请核对原始标题与链接。")
    return "\n".join(lines).strip() + "\n"



def _render_brief_md_en(data: Dict[str, Any]) -> str:
    """English Markdown brief (same structure as the Chinese renderer)."""
    s = data["summary"]
    top = data.get("top") or 0

    def pn(slug: str, fallback: str) -> str:
        return platform_name(slug, "en") or fallback

    lines = [
        f"# {data['title']}",
        "",
        f"- Date: {data['date']} | Generated: {data['generated_at']} | Snapshot dir: `{data['dir']}`",
        f"- Coverage: {s['platforms_included']}/{s['platforms_total']} platforms | {s['items_total']} items"
        f" | {s['cross_platform_topics']} cross-platform topics | {s['new_items']} new"
        f" | {s['dropped_items']} dropped | {s['moved_items']} moved"
        f" | {s['persistent_items']} persistent | {s['rising_items']} rising"
        f" | {s['diffusion_topics']} diffusion topics",
        "",
    ]
    baseline = data.get("baseline") or {}
    if baseline.get("hint"):
        lines += [f"> {baseline['hint']}", ""]
    watch_keywords = data.get("watch") or []
    if watch_keywords:
        lines += ["## Watchlist (keyword hits)", "",
                  "- Keywords: " + ", ".join(watch_keywords), ""]
        hits = collect_watch_items(data.get("platforms") or [], watch_keywords)
        if hits:
            for h in hits[:20]:
                matched_str = ", ".join(h["matched"])
                line = (f"- **{pn(h['platform'], h['name'])}** #{h['rank']} {h['title']} "
                        f"(matched: {matched_str})")
                if h.get("heat_label"):
                    line += f" [{h['heat_label']}]"
                if h.get("url"):
                    line += f" <{h['url']}>"
                lines.append(line)
        else:
            lines.append("- No items on today's lists matched the watchlist.")
        lines.append("")
    alerts = data.get("alerts") or []
    if alerts:
        lines += ["## Data sentinel", ""]
        for a in alerts:
            label = "warn" if a.get("level") == "warn" else "info"
            lines.append(f"- [{label}] {a.get('text')}")
        lines.append("")
    lines += ["## 1. Cross-platform topics", ""]
    cross = data["cross_platform"][:top] if top else data["cross_platform"]
    if cross:
        for idx, c in enumerate(cross, 1):
            best: Dict[str, Dict[str, Any]] = {}
            for m in c["members"]:
                best.setdefault(m["platform"], m)
            tags = ", ".join(f"{pn(m['platform'], m['name'])} #{m['rank']}" for m in best.values())
            lines.append(f"{idx}. **{c['topic']}** — {c['platform_count']} platforms: {tags}")
            if c.get("verdict"):
                lines.append(f"   - Verdict: {c['verdict']}")
            for m in c["members"]:
                line = f"   - {pn(m['platform'], m['name'])} #{m['rank']}: {m['title']}"
                if m.get("heat_label"):
                    line += f" ({m['heat_label']})"
                if m.get("url"):
                    line += f" <{m['url']}>"
                lines.append(line)
    else:
        lines.append("- No topic appeared on 2+ platforms in the snapshot for this date.")

    lines += ["", "## 2. New entries & rank changes (vs. each platform's previous snapshot)", ""]
    any_change = False
    for r in data["changes"]:
        if r["status"] != "ok" or not (r["new"] or r["dropped"] or r["moved"]):
            continue
        any_change = True
        lines.append(
            f"- **{pn(r['platform'], r['name'])}** `{r['platform']}`: {len(r['new'])} new"
            f" | {len(r['dropped'])} dropped | {len(r['moved'])} moved"
        )
        if r.get("truncated"):
            lines.append(f"  - Note: {_depth_note_en(r)}")
        for it in r["new"]:
            line = f"  - new #{it['rank']} {it['title']}"
            if it.get("url"):
                line += f" <{it['url']}>"
            lines.append(line)
        for it in r["dropped"]:
            line = f"  - dropped (was #{it['prev_rank']}) {it['title']}"
            if it.get("url"):
                line += f" <{it['url']}>"
            lines.append(line)
        moved = r["moved"][:top] if top else r["moved"]
        for it in moved:
            arrow = "↑" if it["delta"] > 0 else "↓"
            lines.append(f"  - {arrow}{abs(it['delta'])} #{it['prev_rank']} → #{it['rank']} {it['title']}")
    if not any_change:
        baseline_rows = data.get("baseline") or {}
        if baseline_rows.get("platforms"):
            lines.append(f"- {baseline_rows.get('hint') or 'Baseline collected — compare again after the next round.'}")
        else:
            lines.append("- No changes vs. the previous snapshot, or only one snapshot exists (no comparison baseline yet).")

    lines += ["", "## 3. Trend highlights", "", "### Cross-platform diffusion order", ""]
    diffusion = data["trend"]["diffusion"][:top] if top else data["trend"]["diffusion"]
    if diffusion:
        for idx, c in enumerate(diffusion, 1):
            chain = " → ".join(f"{pn(o['platform'], o['name'])} ({_short_time(o['first_seen'])})" for o in c["order"])
            lines.append(f"{idx}. **{c['topic']}** — {c['platform_count']} platforms, span {_fmt_span(c['span_minutes'], 'en')}: {chain}")
            if c.get("verdict"):
                lines.append(f"   - Verdict: {c['verdict']}")
    else:
        lines.append("- No cross-platform diffusion topics in the window.")

    lines += ["", "### Persistent entries", ""]
    persistent_lines: List[Tuple[int, str, Dict[str, Any]]] = []
    for r in data["trend"]["platforms"]:
        for p in r.get("persistent") or []:
            persistent_lines.append((p["streak"], pn(r["platform"], r["name"]), p))
    persistent_lines.sort(key=lambda x: (-x[0], x[2].get("rank") if isinstance(x[2].get("rank"), int) else 999))
    if persistent_lines:
        shown = persistent_lines[:top] if top else persistent_lines
        for streak, pname, p in shown:
            lines.append(
                f"- **{pname}** #{p['rank']} {p['title']} — no. {p['streak']} consecutive snapshot(s)"
                f" ({p['appearances']}/{p['snapshots_total']} snapshots)"
            )
    else:
        lines.append("- No persistent entries yet (at least 2 snapshots are needed).")

    lines += ["", "### Heat growth", ""]
    rising_lines: List[Tuple[int, float, int, str, Dict[str, Any]]] = []
    for r in data["trend"]["platforms"]:
        for p in r.get("rising") or []:
            rising_lines.append((0 if p["basis"] == "heat" else 1,
                                 p.get("heat_growth_pct") or 0.0,
                                 p.get("rank_delta") or 0, pn(r["platform"], r["name"]), p))
    rising_lines.sort(key=lambda x: (x[0], -x[1], -x[2]))
    if rising_lines:
        shown = rising_lines[:top] if top else rising_lines
        for basis, _pct, _delta, pname, p in shown:
            if p["basis"] == "heat":
                lines.append(
                    f"- **{pname}** {p['title']} — heat +{p['heat_growth_pct']}%"
                    f" ({_fmt_num(p['first_heat'])} → {_fmt_num(p['heat'])})"
                )
            else:
                lines.append(
                    f"- **{pname}** {p['title']} — rank ↑{p['rank_delta']}"
                    f" (#{p['first_rank']} → #{p['rank']}, no heat value)"
                )
    else:
        lines.append("- No rising entries yet.")

    lines += ["", f"## 4. Top {top} per platform", ""]
    for r in data["platforms"]:
        lines.append(f"### {pn(r['platform'], r['name'])} `{r['platform']}` ({_short_time(r.get('snapshot_at'))})")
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

    lines.append("## 5. Data notes")
    if data["missing"]:
        if (data.get("baseline") or {}).get("platforms"):
            base_names = [pn(m["platform"], m["name"]) for m in data["missing"]
                          if m["platform"] in (data.get("baseline") or {}).get("platforms", [])]
            other = [m for m in data["missing"]
                     if m["platform"] not in (data.get("baseline") or {}).get("platforms", [])]
            if base_names:
                lines.append("- Baseline only (first snapshot today): " + ", ".join(base_names))
            if other:
                lines.append("- No snapshot today: " + ", ".join(f"{pn(m['platform'], m['name'])} ({m['platform']})" for m in other))
        else:
            lines.append("- No snapshot today: " + ", ".join(f"{pn(m['platform'], m['name'])} ({m['platform']})" for m in data["missing"]))
    lines.append("- Heat values use each platform's own scale (heat / views / searches / none) and are not comparable across platforms.")
    lines.append("- New/dropped entries are compared at the shared rank depth of both snapshots, so list-length changes are not mistaken for rank moves.")
    lines.append("- Cross-platform clustering, diffusion order and trends are heuristics — verify titles and links before citing.")
    return "\n".join(lines).strip() + "\n"


_BRIEF_CSS = """
:root{--bg:#f6f7f9;--card:#ffffff;--fg:#1c1f23;--muted:#5f6b7a;--line:#e4e7ec;--accent:#2563eb;--accent-soft:#eaf1ff;--warn:#b45309;--warn-soft:#fff4e0;--ok:#047857;--ok-soft:#e6f6ef;--chip:#f1f3f5}
@media (prefers-color-scheme: dark){:root{--bg:#0f1216;--card:#171b21;--fg:#e6e9ee;--muted:#98a2b3;--line:#2a3038;--accent:#6ea8ff;--accent-soft:#1b2a44;--warn:#f5b45c;--warn-soft:#33270f;--ok:#5fd3a0;--ok-soft:#113326;--chip:#20262e}}
*{box-sizing:border-box}
html[data-lang="zh"] .i-en,html[data-lang="en"] .i-zh{display:none!important}
.head-row{display:flex;align-items:flex-start;justify-content:space-between;gap:12px;flex-wrap:wrap}
.lang-toggle{flex:none;font:inherit;font-size:12px;font-weight:600;line-height:1;padding:6px 12px;border-radius:999px;border:1px solid var(--line);background:var(--card);color:var(--muted);cursor:pointer}
.lang-toggle:hover{border-color:var(--accent);color:var(--accent)}
.change-toggle{flex:none;font:inherit;font-size:12px;line-height:1;padding:6px 10px;border-radius:999px;border:1px solid var(--line);background:var(--card);color:var(--muted);cursor:pointer;margin-left:8px}
.change-toggle:hover{border-color:var(--accent);color:var(--accent)}
body{margin:0;background:var(--bg);color:var(--fg);font:15px/1.65 -apple-system,BlinkMacSystemFont,"Segoe UI","PingFang SC","Hiragino Sans GB","Microsoft YaHei",sans-serif}
a{color:var(--accent);text-decoration:none}
a:hover{text-decoration:underline}
.wrap{max-width:1080px;margin:0 auto;padding:28px 20px 60px}
header.top{padding:8px 0 18px;border-bottom:1px solid var(--line);margin-bottom:20px}
.eyebrow{font-size:12px;letter-spacing:.08em;text-transform:uppercase;color:var(--muted);margin:0 0 6px}
h1{font-size:26px;line-height:1.3;margin:0 0 8px;font-weight:600}
.meta{color:var(--muted);font-size:13px;margin:0}
nav.toc{display:flex;flex-wrap:wrap;gap:8px;margin-top:14px}
nav.toc a{font-size:13px;padding:4px 10px;border:1px solid var(--line);border-radius:999px;color:var(--muted)}
nav.toc a:hover{color:var(--accent);border-color:var(--accent);text-decoration:none}
.stats{display:grid;grid-template-columns:repeat(auto-fit,minmax(118px,1fr));gap:10px;margin:18px 0 6px}
.stat{display:block;background:var(--card);border:1px solid var(--line);border-radius:12px;padding:12px 14px;color:inherit;text-decoration:none;transition:border-color .15s ease}
.stat:hover{border-color:var(--accent);text-decoration:none}
.stat:hover .num{color:var(--accent)}
.stat .num{font-size:22px;font-weight:600;line-height:1.2}
.stat .lbl{font-size:12px;color:var(--muted);margin-top:2px}
section{margin-top:30px}
h2{font-size:18px;margin:0 0 12px;font-weight:600;display:flex;align-items:center;gap:8px;flex-wrap:wrap}
h2 .count,.sub .count{font-size:12px;font-weight:500;color:var(--muted);background:var(--chip);border-radius:999px;padding:1px 8px}
h3.sub{font-size:14px;margin:14px 0 8px;font-weight:600;display:flex;align-items:center;gap:8px;flex-wrap:wrap}
.card{background:var(--card);border:1px solid var(--line);border-radius:14px;padding:16px 18px;margin-bottom:12px}
.topic{font-size:16px;font-weight:600;margin:0 0 6px}
.badges{display:flex;flex-wrap:wrap;gap:6px;margin:4px 0 10px}
.badge{font-size:12px;padding:1px 8px;border-radius:999px;background:var(--accent-soft);color:var(--accent);white-space:nowrap}
.badge.plain{background:var(--chip);color:var(--muted)}
ul.members{list-style:none;margin:0;padding:0;display:grid;gap:6px}
ul.members li{display:flex;gap:8px;flex-wrap:wrap;align-items:baseline;font-size:13.5px}
.member-plat{color:var(--muted);min-width:74px;font-size:12.5px}
.heat{color:var(--muted);font-size:12px}
.grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(300px,1fr));gap:12px}
.plat-card{background:var(--card);border:1px solid var(--line);border-radius:14px;padding:14px 16px}
.plat-head{display:flex;justify-content:space-between;align-items:baseline;gap:8px;margin-bottom:8px}
.plat-name{font-size:15px;font-weight:600}
.plat-time{font-size:12px;color:var(--muted)}
ol.ranked{margin:0;padding-left:22px;display:grid;gap:5px;font-size:13.5px}
ol.ranked li::marker{color:var(--muted)}
.scroll{max-height:430px;overflow:auto;border:1px solid var(--line);border-radius:12px;background:var(--card);margin-bottom:12px}
table{width:100%;border-collapse:collapse;font-size:13px}
th,td{text-align:left;padding:8px 12px;border-bottom:1px solid var(--line);vertical-align:top}
th{font-weight:500;color:var(--muted);font-size:12px;position:sticky;top:0;background:var(--card)}
tr:last-child td{border-bottom:none}
.up{color:var(--ok);font-weight:500}
.down{color:var(--warn);font-weight:500}
.steps{display:flex;flex-wrap:wrap;align-items:center;gap:6px;margin:8px 0 0}
.step{display:inline-flex;align-items:center;gap:6px;background:var(--chip);border-radius:999px;padding:3px 10px;font-size:12.5px}
.step .t{color:var(--muted);font-size:11.5px}
.arrow{color:var(--muted)}
.change-group{margin-bottom:10px;padding:0}
details.change-group>summary{list-style:none;cursor:pointer;padding:12px 16px;display:flex;flex-wrap:wrap;align-items:center;gap:6px;font-size:13.5px;font-weight:600}
details.change-group>summary::-webkit-details-marker{display:none}
details.change-group>summary:hover{color:var(--accent)}
details.change-group>summary .chev{display:inline-block;width:0;height:0;border-left:5px solid var(--muted);border-top:4px solid transparent;border-bottom:4px solid transparent;transition:transform .15s ease;margin-right:2px}
details.change-group[open]>summary .chev{transform:rotate(90deg)}
details.change-group[open]>summary{border-bottom:1px solid var(--line)}
.change-counts{font-weight:500;font-size:12px;color:var(--muted)}
.change-title{font-size:13.5px;font-weight:600;margin-bottom:6px}
ul.change-list{list-style:none;margin:0;padding:10px 16px 8px 18px;display:grid;gap:4px;font-size:13px}
.tag{display:inline-block;font-size:11.5px;border-radius:6px;padding:0 6px;margin-right:6px;background:var(--ok-soft);color:var(--ok)}
.tag.drop{background:var(--warn-soft);color:var(--warn)}
.tag.move{background:var(--accent-soft);color:var(--accent)}
.note{color:var(--muted);font-size:13px}
.empty{color:var(--muted);font-size:13px;margin:0}
.stale{margin:0 0 6px;padding:10px 14px;border:1px solid var(--warn);background:var(--warn-soft);color:var(--warn);border-radius:12px;font-size:13px;line-height:1.6}
.stale b{font-weight:600}
code{font-family:ui-monospace,SFMono-Regular,Menlo,Consolas,monospace;font-size:12px;background:var(--chip);border-radius:5px;padding:1px 5px}
.stale code{background:transparent;border:1px solid var(--warn);padding:0 4px}
kbd{font:inherit;font-size:11px;border:1px solid var(--line);border-bottom-width:2px;border-radius:4px;padding:0 4px;background:var(--chip);color:var(--muted)}
[hidden]{display:none!important}
:focus-visible{outline:2px solid var(--accent);outline-offset:2px}
nav.dates{display:flex;flex-wrap:wrap;gap:8px;align-items:center;margin-top:10px;font-size:13px}
nav.dates a{padding:3px 10px;border:1px solid var(--line);border-radius:999px;color:var(--muted)}
nav.dates a:hover{color:var(--accent);border-color:var(--accent);text-decoration:none}
nav.dates .current{color:var(--fg);font-weight:600;padding:3px 2px}
nav.dates .archive-tag{font-size:11.5px;padding:1px 8px;border-radius:999px;background:var(--warn-soft);color:var(--warn)}
.toolbar{display:flex;flex-wrap:wrap;gap:8px;align-items:center;margin:14px 0 4px;padding:10px 12px;background:var(--card);border:1px solid var(--line);border-radius:12px;position:sticky;top:8px;z-index:5;box-shadow:0 2px 10px rgba(0,0,0,.05)}
.toolbar input[type="search"],.toolbar select{font:inherit;font-size:14px;color:var(--fg);background:var(--bg);border:1px solid var(--line);border-radius:8px;padding:6px 10px;min-width:0}
.toolbar input[type="search"]{flex:1 1 220px}
.toolbar select{flex:0 1 auto}
.toolbar button{font:inherit;font-size:13px;color:var(--muted);background:var(--chip);border:1px solid var(--line);border-radius:8px;padding:6px 10px;cursor:pointer}
.toolbar button:hover{color:var(--accent);border-color:var(--accent)}
.result-count{font-size:12px;color:var(--muted);margin-left:auto}
.spark{display:inline-block;vertical-align:middle;margin-left:6px;color:var(--accent);opacity:.85;flex:none}
section{scroll-margin-top:64px}
footer{margin-top:36px;padding-top:14px;border-top:1px solid var(--line);color:var(--muted);font-size:12px}
@media (max-width:600px){.wrap{padding:18px 14px 40px}h1{font-size:21px}.toolbar{position:static}.toolbar input[type="search"]{flex-basis:100%}.result-count{margin-left:0}}
.verdict{font-size:13px;color:var(--fg);background:var(--bg);border-left:3px solid var(--accent);padding:6px 10px;border-radius:0 8px 8px 0;margin:6px 0 10px}
.tagbar{display:flex;flex-wrap:wrap;align-items:center;gap:6px;margin:8px 0 0;font-size:12px}
.tagbar-label{color:var(--muted);margin-right:2px}
.tag-chip,.wp-btn{font:inherit;font-size:12px;color:var(--muted);background:var(--chip);border:1px solid var(--line);border-radius:999px;padding:2px 10px;cursor:pointer}
.tag-chip:hover,.wp-btn:hover{color:var(--accent);border-color:var(--accent)}
.tag-chip.on{background:var(--accent);border-color:var(--accent);color:#fff}
#only-notes[aria-pressed="true"]{background:var(--accent-soft);color:var(--accent);border-color:var(--accent)}
.alert{padding:9px 14px;border-radius:12px;font-size:13px;margin-bottom:8px;border:1px solid var(--line);background:var(--card)}
.alert.warn{border-color:var(--warn);background:var(--warn-soft);color:var(--warn)}
.alert.info{color:var(--fg)}
.watch-panel{background:var(--card);border:1px solid var(--line);border-radius:14px;padding:12px 16px;margin-bottom:12px}
.kw-chips{display:flex;flex-wrap:wrap;gap:6px;margin-bottom:8px}
.kw-chips:empty{display:none}
.kw-chip{display:inline-flex;align-items:center;gap:4px;background:var(--accent-soft);color:var(--accent);border-radius:999px;padding:2px 6px 2px 10px;font-size:12.5px}
.kw-x{border:none;background:transparent;color:inherit;cursor:pointer;font-size:14px;line-height:1;padding:0 2px}
.watch-controls{display:flex;flex-wrap:wrap;gap:8px;align-items:center}
.watch-controls input[type="text"]{flex:1 1 220px;font:inherit;font-size:13.5px;color:var(--fg);background:var(--bg);border:1px solid var(--line);border-radius:8px;padding:5px 10px}
.watch-controls button{font:inherit;font-size:12.5px;cursor:pointer;color:var(--muted);background:var(--chip);border:1px solid var(--line);border-radius:8px;padding:5px 12px}
.watch-controls button:hover{color:var(--accent);border-color:var(--accent)}
.watch-presets{display:flex;flex-wrap:wrap;align-items:center;gap:6px;margin-top:8px}
.wp-label{color:var(--muted);font-size:12px;margin-right:2px}
ul.watch-list{list-style:none;margin:0;padding:0;display:grid;gap:6px}
.watch-row{display:flex;flex-wrap:wrap;align-items:baseline;gap:4px 10px;background:var(--card);border:1px solid var(--line);border-radius:10px;padding:8px 12px;font-size:13.5px}
.w-plat{font-size:12px;color:var(--accent);font-weight:600}
.w-rank{color:var(--muted);font-size:12.5px}
.w-kws{display:inline-flex;gap:4px;flex-wrap:wrap}
.kw-tag{font-size:11px;background:var(--ok-soft);color:var(--ok);border-radius:5px;padding:0 5px}
.w-tags{font-size:11px;color:var(--muted);background:var(--chip);border-radius:5px;padding:0 5px}
.wl-badge{display:inline-block;font-size:11px;background:var(--ok-soft);color:var(--ok);border-radius:5px;padding:0 5px;margin-left:6px}
.note-btn{font:inherit;font-size:11px;color:var(--muted);background:var(--chip);border:1px solid var(--line);border-radius:5px;padding:0 6px;margin-left:6px;cursor:pointer;vertical-align:baseline}
.note-btn:hover{color:var(--accent);border-color:var(--accent)}
.note-btn.has-note{background:var(--warn-soft);color:var(--warn);border-color:var(--warn)}
.note-box{flex-basis:100%;margin:4px 0 2px}
.note-box textarea{width:100%;font:inherit;font-size:12.5px;color:var(--fg);background:var(--bg);border:1px solid var(--line);border-radius:8px;padding:5px 8px}
.baseline{background:var(--accent-soft);border:1px solid var(--accent);color:var(--fg);border-radius:12px;padding:10px 14px;font-size:13px;line-height:1.6;margin:0 0 12px}
"""

_ARCHIVE_CSS = """
.arch-list{display:grid;gap:12px;margin-top:18px}
.arch-card{display:block;background:var(--card);border:1px solid var(--line);border-radius:14px;padding:14px 16px;color:inherit;text-decoration:none;transition:border-color .15s ease}
.arch-card:hover{border-color:var(--accent);text-decoration:none}
.arch-head{display:flex;align-items:center;gap:8px;flex-wrap:wrap}
.arch-date{font-size:17px;font-weight:600;letter-spacing:.01em}
.arch-week{color:var(--muted);font-size:12.5px}
.arch-go{margin-left:auto;color:var(--accent);font-size:13px;white-space:nowrap}
.arch-chips{display:flex;flex-wrap:wrap;gap:6px;margin:10px 0 9px}
.chip{font-size:12px;background:var(--chip);color:var(--muted);border-radius:999px;padding:2px 9px;white-space:nowrap}
.chip b{color:var(--fg);font-weight:600}
.chip.new b{color:var(--ok)}
.chip.drop b{color:var(--warn)}
.arch-bar{height:6px;border-radius:999px;background:var(--chip);overflow:hidden}
.arch-bar i{display:block;height:100%;background:var(--accent);border-radius:999px;opacity:.75}
.arch-foot{margin-top:7px;color:var(--muted);font-size:11.5px}
"""


def _esc(value: Any) -> str:
    return html_lib.escape(str(value if value is not None else ""), quote=True)


def _safe_url(url: Any) -> str:
    text = str(url or "").strip()
    if re.match(r"^https?://", text, re.IGNORECASE):
        return _esc(text)
    return ""


def _html_link(title: Any, url: Any) -> str:
    safe = _safe_url(url)
    text = _esc(title)
    if safe:
        return f'<a href="{safe}" target="_blank" rel="noopener">{text}</a>'
    return text


def _search_text(*parts: Any) -> str:
    chunks = []
    for part in parts:
        if part is None:
            continue
        text = str(part).strip()
        if text:
            chunks.append(text)
    return re.sub(r"\s+", " ", " ".join(chunks)).lower()[:1500]


def _sparkline(ranks: Any, width: int = 64, height: int = 18) -> str:
    """Inline SVG sparkline of rank history (rank 1 at the top; gaps allowed)."""
    if not isinstance(ranks, list):
        return ""
    points = [(i, r) for i, r in enumerate(ranks) if isinstance(r, int) and r > 0]
    if len(points) < 2:
        return ""
    n = len(ranks)
    lo = min(r for _i, r in points)
    hi = max(r for _i, r in points)
    if hi == lo:
        hi = lo + 1
    pad = 2.0
    span_x = max(1, n - 1)

    def px(i: int) -> float:
        return pad + (width - 2 * pad) * (i / span_x)

    def py(rank: int) -> float:
        return pad + (height - 2 * pad) * ((rank - lo) / (hi - lo))

    segments: List[List[Tuple[float, float]]] = []
    current: List[Tuple[float, float]] = []
    for i, rank in enumerate(ranks):
        if isinstance(rank, int) and rank > 0:
            current.append((px(i), py(rank)))
        elif current:
            segments.append(current)
            current = []
    if current:
        segments.append(current)
    shapes: List[str] = []
    for seg in segments:
        if len(seg) >= 2:
            pts = " ".join(f"{x:.1f},{y:.1f}" for x, y in seg)
            shapes.append(
                f'<polyline points="{pts}" fill="none" stroke="currentColor" stroke-width="1.5" '
                'stroke-linecap="round" stroke-linejoin="round"/>'
            )
    last_i, last_r = points[-1]
    shapes.append(f'<circle cx="{px(last_i):.1f}" cy="{py(last_r):.1f}" r="1.8" fill="currentColor"/>')
    label = " → ".join(str(r) for _i, r in points)
    return (
        f'<svg class="spark" viewBox="0 0 {width} {height}" width="{width}" height="{height}" '
        f'role="img" aria-label="排名轨迹 {_esc(label)}"><title>排名轨迹：{_esc(label)}</title>'
        + "".join(shapes) + "</svg>"
    )


_BRIEF_JS = r"""
(function () {
  var html = document.documentElement;
  html.classList.add("js");
  var metaRefresh = document.querySelector('meta[http-equiv="refresh"]');
  if (metaRefresh && metaRefresh.parentNode) metaRefresh.parentNode.removeChild(metaRefresh);
  var REFRESH = __REFRESH__;
  var GENERATED = __GENERATED__;
  var DATE = __DATE__;
  var STALE_HOURS = __STALE_HOURS__;
  var IS_ARCHIVE = __ARCHIVE__;
  var INITIAL_WATCH = __INITIAL_WATCH__;
  var TAG_NAMES = __TAG_NAMES__;
  var KEY = "social-hot:" + DATE;
  var WATCH_KEY = "social-hot:watch:v1";
  var NOTES_KEY = "social-hot:notes:v1";

  var qEl = document.getElementById("q");
  var platEl = document.getElementById("platform");
  var countEl = document.getElementById("result-count");
  var emptyEl = document.getElementById("filter-empty");
  var toolbar = document.getElementById("toolbar");
  var tagbar = document.getElementById("tagbar");
  if (toolbar) toolbar.hidden = false;
  if (tagbar) tagbar.hidden = false;

  function loadJSON(storage, key, fallback) {
    try {
      var raw = storage.getItem(key);
      return raw ? JSON.parse(raw) : fallback;
    } catch (e) { return fallback; }
  }
  function saveJSON(storage, key, value) {
    try { storage.setItem(key, JSON.stringify(value)); } catch (e) {}
  }

  // ---- Language (zh / en; DOM carries both, CSS shows the active one) ----
  var LANG = document.documentElement.getAttribute("data-lang") === "en" ? "en" : "zh";
  var LANG_KEY = "social-hot:lang:v1";
  var L_zh = {
    shownTotal: function (n, t) { return "显示 " + n + " / " + t + " 条"; },
    noteBtn: "批注", noteAria: function (t) { return "为「" + t + "」添加批注"; },
    notePlaceholder: "记录判断或后续跟进…（自动保存在本机浏览器）",
    noteTitle: "# 热点批注 · ", noteKick: "  - 批注：", noteRec: "  - 记录时间：",
    noteFrom: "（", noteNone: "暂无本日批注。",
    rmKw: function (k) { return "移除关注词 " + k; },
    hits: function (n, c) { return "命中 " + n + " 条 · 关注词 " + c + " 个"; },
    noKw: "未设置关注词（可输入自定义词或点选下方预设）",
    typeHint: "输入关注词或点击预设词包，多平台命中结果会集中显示在这里。",
    noHits: "当前关注词未命中今日榜单。",
    more: function (n, cap) { return "共命中 " + n + " 条，显示前 " + cap + " 条（按命中关键词数与排名排序）。"; },
    staleAge: function (h) { return h >= 24 ? (Math.floor(h / 24) + " 天 " + (h % 24) + " 小时") : (h + " 小时"); }
  };
  var L_en = {
    shownTotal: function (n, t) { return "Showing " + n + " of " + t; },
    noteBtn: "Note", noteAria: function (t) { return "Add a note for \u201c" + t + "\u201d"; },
    notePlaceholder: "Write a judgement or follow-up\u2026 (saved in this browser only)",
    noteTitle: "# Hot Topic Notes \u00b7 ", noteKick: "  - Note: ", noteRec: "  - Recorded: ",
    noteFrom: " (", noteNone: "No notes for this date yet.",
    rmKw: function (k) { return "Remove keyword " + k; },
    hits: function (n, c) { return n + " hits \u00b7 " + c + " keyword" + (c === 1 ? "" : "s"); },
    noKw: "No watch keywords yet (type one or pick a preset below)",
    typeHint: "Type a keyword or click a preset pack \u2014 matching items across platforms appear here.",
    noHits: "No items on today's lists match the watchlist yet.",
    more: function (n, cap) { return n + " hits in total, showing the top " + cap + " (sorted by matched keywords, then rank)."; },
    staleAge: function (h) { return h >= 24 ? (Math.floor(h / 24) + " d " + (h % 24) + " h") : (h + " h"); }
  };
  var L = LANG === "en" ? L_en : L_zh;
  function syncNoteBtns() {
    var btns = document.querySelectorAll(".note-btn");
    for (var i = 0; i < btns.length; i++) {
      var b = btns[i];
      b.textContent = L.noteBtn;
      var h = b.getAttribute("data-note-host") || "";
      if (h) b.setAttribute("aria-label", L.noteAria(h));
    }
    var tas = document.querySelectorAll(".note-box textarea");
    for (var j = 0; j < tas.length; j++) tas[j].placeholder = L.notePlaceholder;
  }
  function syncSparkTitles() {
    var sparks = document.querySelectorAll("svg.spark title");
    var prefix = LANG === "en" ? "Rank trend: " : "排名轨迹：";
    for (var i = 0; i < sparks.length; i++) {
      var parts = (sparks[i].textContent || "").split(" | ");
      var label = (parts[0] || "").replace("排名轨迹：", "");
      sparks[i].textContent = prefix + label;
    }
  }
  function syncLangBtn() {
    var b = document.getElementById("lang-toggle");
    if (!b) return;
    b.textContent = LANG === "en" ? "中文" : "EN";
    b.setAttribute("aria-label", LANG === "en" ? "切换到中文 / Switch to Chinese" : "Switch to English / 切换到英文");
    b.setAttribute("aria-pressed", LANG === "en" ? "true" : "false");
  }
  function syncLangAttrs() {
    var picked = document.querySelectorAll("[data-zh][data-en]");
    for (var p = 0; p < picked.length; p++) {
      var v = LANG === "en" ? picked[p].getAttribute("data-en") : picked[p].getAttribute("data-zh");
      if (v != null) picked[p].textContent = v;
    }
  }
  function setLang(lang) {
    LANG = lang === "en" ? "en" : "zh";
    L = LANG === "en" ? L_en : L_zh;
    document.documentElement.setAttribute("data-lang", LANG);
    try { localStorage.setItem(LANG_KEY, LANG); } catch (e) {}
    syncLangBtn();
    syncLangAttrs();
    syncNoteBtns();
    syncSparkTitles();
    renderWatch();
    applyFilters();
  }

  var state = loadJSON(sessionStorage, KEY, {}) || {};
  var activeTags = Object.prototype.toString.call(state.t) === "[object Array]" ? state.t : [];
  var onlyNotes = !!state.n;
  var notes = loadJSON(localStorage, NOTES_KEY, {}) || {};

  // Embedded watch item dataset (server-rendered JSON, <script type="application/json">).
  var WDATA = { presets: {}, items: [] };
  try {
    var wEl = document.getElementById("watch-data");
    if (wEl) WDATA = JSON.parse(wEl.textContent || "{}") || { presets: {}, items: [] };
  } catch (e) {}
  var watchKws = INITIAL_WATCH.slice();
  var savedKws = loadJSON(localStorage, WATCH_KEY, null);
  if (Object.prototype.toString.call(savedKws) === "[object Array]") {
    watchKws = savedKws.filter(function (k) { return typeof k === "string" && k.trim(); });
  }

  function saveState() {
    saveJSON(sessionStorage, KEY, {
      q: qEl ? qEl.value : "", p: platEl ? platEl.value : "",
      t: activeTags, n: onlyNotes,
      y: window.scrollY || window.pageYOffset || 0, g: GENERATED
    });
  }

  function noteFor(el) {
    var k = el.getAttribute("data-note-key");
    var rec = k && notes[k];
    return rec && rec.t ? String(rec.t).trim() : "";
  }

  function applyFilters() {
    if (!qEl || !platEl) return;
    var q = (qEl.value || "").trim().toLowerCase();
    var plat = platEl.value || "";
    var active = !!(q || plat || activeTags.length || onlyNotes);
    var shown = 0, total = 0;
    var items = document.querySelectorAll(".filter-item");
    for (var i = 0; i < items.length; i++) {
      var el = items[i];
      total++;
      var group = el.closest ? el.closest(".filter-group") : null;
      var plats = (el.getAttribute("data-platforms") || (group && group.getAttribute("data-platforms")) || "").split(",");
      var platOk = !plat || plats.indexOf(plat) !== -1;
      var hay = ((group && group.getAttribute("data-search")) || "") + " " + (el.getAttribute("data-search") || "");
      var textOk = !q || hay.toLowerCase().indexOf(q) !== -1;
      var tagOk = true;
      if (activeTags.length) {
        var tags = (el.getAttribute("data-tags") || "").split(",");
        tagOk = false;
        for (var a = 0; a < activeTags.length; a++) {
          if (tags.indexOf(activeTags[a]) !== -1) { tagOk = true; break; }
        }
      }
      var noteOk = !onlyNotes || !!noteFor(el);
      var vis = platOk && textOk && tagOk && noteOk;
      el.hidden = !vis;
      if (vis) shown++;
    }
    var groups = document.querySelectorAll(".filter-group");
    for (var j = 0; j < groups.length; j++) {
      var grp = groups[j];
      var its = grp.querySelectorAll(".filter-item");
      var any = false;
      for (var k = 0; k < its.length; k++) { if (!its[k].hidden) { any = true; break; } }
      grp.hidden = !any;
      if (!any) { for (var m = 0; m < its.length; m++) its[m].hidden = true; }
      if (grp.tagName === "DETAILS") grp.open = any && (active || grp.getAttribute("data-open") === "1");
    }
    if (countEl) countEl.textContent = active ? L.shownTotal(shown, total) : "";
    if (emptyEl) emptyEl.hidden = shown !== 0;
  }

  function resetFilters() {
    if (qEl) qEl.value = "";
    if (platEl) platEl.value = "";
    activeTags = [];
    onlyNotes = false;
    var onlyBtn = document.getElementById("only-notes");
    if (onlyBtn) onlyBtn.setAttribute("aria-pressed", "false");
    syncTagChips();
    applyFilters();
    saveState();
  }

  function syncTagChips() {
    var chips = document.querySelectorAll(".tag-chip");
    for (var i = 0; i < chips.length; i++) {
      var on = activeTags.indexOf(chips[i].getAttribute("data-tag")) !== -1;
      chips[i].classList.toggle("on", on);
      chips[i].setAttribute("aria-pressed", on ? "true" : "false");
    }
  }

  if (qEl && platEl) {
    qEl.value = state.q || "";
    platEl.value = state.p || "";
    var clearBtn = document.getElementById("clear-filters");
    if (clearBtn) clearBtn.addEventListener("click", resetFilters);
    qEl.addEventListener("input", function () { applyFilters(); saveState(); });
    platEl.addEventListener("change", function () { applyFilters(); saveState(); });
  }
  var tagChips = document.querySelectorAll(".tag-chip");
  for (var ti = 0; ti < tagChips.length; ti++) {
    tagChips[ti].addEventListener("click", function () {
      var t = this.getAttribute("data-tag");
      var idx = activeTags.indexOf(t);
      if (idx === -1) activeTags.push(t); else activeTags.splice(idx, 1);
      syncTagChips();
      applyFilters();
      saveState();
    });
  }
  var onlyBtn = document.getElementById("only-notes");
  if (onlyBtn) {
    onlyBtn.setAttribute("aria-pressed", onlyNotes ? "true" : "false");
    onlyBtn.addEventListener("click", function () {
      onlyNotes = !onlyNotes;
      onlyBtn.setAttribute("aria-pressed", onlyNotes ? "true" : "false");
      applyFilters();
      saveState();
    });
  }

  // ---- Human annotations (localStorage, exportable as Markdown) ----
  function saveNotes() { saveJSON(localStorage, NOTES_KEY, notes); }

  function exportNotes() {
    var lines = [L.noteTitle + DATE, ""];
    var count = 0;
    var keys = Object.keys(notes).sort();
    for (var i = 0; i < keys.length; i++) {
      var rec = notes[keys[i]];
      if (!rec || rec.date !== DATE || !String(rec.t || "").trim()) continue;
      count++;
      lines.push("- " + (rec.title || keys[i]) + (rec.platform ? L.noteFrom + rec.platform + ")" : ""));
      lines.push(L.noteKick + String(rec.t).trim().replace(/\n+/g, " / "));
      lines.push(L.noteRec + (rec.ts || ""));
    }
    if (!count) { lines.push(L.noteNone); }
    lines.push("");
    try {
      var blob = new Blob([lines.join("\n")], { type: "text/markdown;charset=utf-8" });
      var url = URL.createObjectURL(blob);
      var a = document.createElement("a");
      a.href = url;
      a.download = "social-hot-notes-" + DATE + ".md";
      document.body.appendChild(a);
      a.click();
      document.body.removeChild(a);
      setTimeout(function () { URL.revokeObjectURL(url); }, 1000);
    } catch (e) {}
  }
  var exportBtn = document.getElementById("export-notes");
  if (exportBtn) exportBtn.addEventListener("click", exportNotes);

  var noteItems = document.querySelectorAll(".filter-item[data-note-key]");
  for (var ni = 0; ni < noteItems.length; ni++) {
    (function (el) {
      var host = el.tagName === "TR" ? (el.querySelector("td:last-child") || el) : el;
      if (host.querySelector(".note-box")) return;
      var key = el.getAttribute("data-note-key");
      var rec = notes[key] || {};
      var btn = document.createElement("button");
      btn.type = "button";
      btn.className = "note-btn" + (String(rec.t || "").trim() ? " has-note" : "");
      btn.textContent = L.noteBtn;
      btn.setAttribute("data-note-host", String(el.getAttribute("data-search") || "").slice(0, 30));
      btn.setAttribute("aria-label", L.noteAria(btn.getAttribute("data-note-host")));
      var box = document.createElement("div");
      box.className = "note-box";
      box.hidden = true;
      var ta = document.createElement("textarea");
      ta.rows = 2;
      ta.placeholder = L.notePlaceholder;
      ta.value = rec.t || "";
      ta.addEventListener("input", function () {
        var prev = notes[key] || {};
        var titleLink = el.querySelector("a");
        var title = prev.title || (titleLink ? titleLink.textContent : "");
        var plat = prev.platform || el.getAttribute("data-platforms") || (el.querySelector("td") ? el.querySelector("td").textContent : "");
        notes[key] = { t: ta.value, title: title, platform: plat, date: DATE, ts: new Date().toISOString() };
        btn.classList.toggle("has-note", !!ta.value.trim());
        saveNotes();
        if (onlyNotes) applyFilters();
      });
      btn.addEventListener("click", function () {
        box.hidden = !box.hidden;
        if (!box.hidden) ta.focus();
      });
      box.appendChild(ta);
      host.appendChild(btn);
      host.appendChild(box);
    })(noteItems[ni]);
  }

  // ---- Watchlist (custom keywords + preset packs) ----
  function kwRe(kw) {
    if (!kw) return null;
    var esc = kw.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
    var pre = /^[A-Za-z0-9_]/.test(kw) ? "(?:^|[^A-Za-z0-9_])" : "";
    var post = /[A-Za-z0-9_]$/.test(kw) ? "(?![A-Za-z0-9_])" : "";
    return new RegExp(pre + esc + post, "i");
  }
  function ruleTermMatches(term, text) {
    term = String(term || "").trim();
    if (!term) return false;
    if (term.length >= 3 && term.charAt(0) === "/" && term.charAt(term.length - 1) === "/") {
      try { return new RegExp(term.slice(1, -1), "i").test(text); } catch (e) { return false; }
    }
    var re = kwRe(term);
    return !!(re && re.test(text));
  }
  function splitPlusTerms(rule) {
    var parts = [], buf = "", inRe = false;
    for (var i = 0; i < rule.length; i++) {
      var ch = rule.charAt(i);
      if (ch === "/") { inRe = !inRe; buf += ch; }
      else if (ch === "+" && !inRe) { parts.push(buf); buf = ""; }
      else { buf += ch; }
    }
    if (buf) parts.push(buf);
    var out = [];
    for (var j = 0; j < parts.length; j++) {
      var p = parts[j].trim();
      if (p) out.push(p);
    }
    return out;
  }
  function ruleMatches(rule, text) {
    rule = String(rule || "").trim();
    if (!rule || rule.charAt(0) === "!") return false;
    if (rule.charAt(0) === "+") {
      var parts = splitPlusTerms(rule.slice(1));
      var pos = [], neg = [];
      for (var i = 0; i < parts.length; i++) {
        if (parts[i].charAt(0) === "!") neg.push(parts[i].slice(1));
        else pos.push(parts[i]);
      }
      if (!pos.length) return false;
      for (var a = 0; a < pos.length; a++) if (!ruleTermMatches(pos[a], text)) return false;
      for (var b = 0; b < neg.length; b++) if (ruleTermMatches(neg[b], text)) return false;
      return true;
    }
    return ruleTermMatches(rule, text);
  }
  function matchKws(text, kws) {
    var out = [];
    var t = String(text || "");
    if (!t) return out;
    for (var n = 0; n < kws.length; n++) {
      var neg = String(kws[n] || "").trim();
      if (neg.charAt(0) === "!" && neg.length > 1 && ruleMatches(neg.slice(1), t)) return [];
    }
    for (var i = 0; i < kws.length; i++) {
      var kw = String(kws[i] || "").trim();
      if (!kw || kw.charAt(0) === "!") continue;
      if (ruleMatches(kw, t)) out.push(kw);
    }
    return out;
  }
  function splitWatchInput(raw) {
    var parts = [], buf = "", inRe = false;
    for (var i = 0; i < raw.length; i++) {
      var ch = raw.charAt(i);
      if (ch === "/") { inRe = !inRe; buf += ch; }
      else if (!inRe && /[,，、;；\n]/.test(ch)) { parts.push(buf); buf = ""; }
      else { buf += ch; }
    }
    if (buf) parts.push(buf);
    return parts;
  }
  function addWatchKeyword(kw) {
    var clean = String(kw || "").replace(/\s+/g, " ").trim().slice(0, 80);
    if (!clean) return;
    var lower = clean.toLowerCase();
    for (var i = 0; i < watchKws.length; i++) {
      if (watchKws[i].toLowerCase() === lower) return;
    }
    if (watchKws.length >= 30) return;
    watchKws.push(clean);
  }

  function renderWatch() {
    var chipsEl = document.getElementById("kw-chips");
    var resultsEl = document.getElementById("watch-results");
    var countLabel = document.getElementById("watch-count");
    if (!chipsEl || !resultsEl) return;

    chipsEl.textContent = "";
    for (var i = 0; i < watchKws.length; i++) {
      (function (kw) {
        var chip = document.createElement("span");
        chip.className = "kw-chip";
        chip.appendChild(document.createTextNode(kw));
        var x = document.createElement("button");
        x.type = "button";
        x.className = "kw-x";
        x.textContent = "×";
        x.setAttribute("aria-label", L.rmKw(kw));
        x.addEventListener("click", function () {
          watchKws = watchKws.filter(function (k) { return k !== kw; });
          saveJSON(localStorage, WATCH_KEY, watchKws);
          renderWatch();
        });
        chip.appendChild(x);
        chipsEl.appendChild(chip);
      })(watchKws[i]);
    }

    // Highlight matching items in the regular lists too.
    var badges = document.querySelectorAll(".filter-item .wl-badge");
    for (var b = 0; b < badges.length; b++) {
      var hostLi = badges[b].closest ? badges[b].closest(".filter-item") : null;
      var hay = (hostLi && hostLi.getAttribute("data-search")) || "";
      badges[b].hidden = !watchKws.length || !matchKws(hay, watchKws).length;
    }

    var hits = [];
    if (watchKws.length) {
      var pool = WDATA.items || [];
      for (var j = 0; j < pool.length; j++) {
        var it = pool[j];
        var m = matchKws(it.t, watchKws);
        if (m.length) {
          hits.push({ it: it, m: m });
        }
      }
      hits.sort(function (a, c) {
        if (c.m.length !== a.m.length) return c.m.length - a.m.length;
        return (a.it.r || 999) - (c.it.r || 999);
      });
    }

    resultsEl.textContent = "";
    if (countLabel) {
      countLabel.textContent = watchKws.length
        ? L.hits(hits.length, watchKws.length)
        : L.noKw;
    }
    if (!watchKws.length) {
      var p = document.createElement("p");
      p.className = "empty";
      p.textContent = L.typeHint;
      resultsEl.appendChild(p);
      return;
    }
    if (!hits.length) {
      var p0 = document.createElement("p");
      p0.className = "empty";
      p0.textContent = L.noHits;
      resultsEl.appendChild(p0);
      return;
    }

    var ul = document.createElement("ul");
    ul.className = "watch-list";
    var cap = Math.min(hits.length, 60);
    for (var k = 0; k < cap; k++) {
      var h = hits[k];
      var row = document.createElement("li");
      row.className = "watch-row";
      var platSpan = document.createElement("span");
      platSpan.className = "w-plat";
      platSpan.textContent = h.it.n || h.it.p;
      var rankSpan = document.createElement("span");
      rankSpan.className = "w-rank";
      rankSpan.textContent = "#" + h.it.r;
      row.appendChild(platSpan);
      row.appendChild(rankSpan);
      var url = String(h.it.u || "");
      var titleNode;
      if (/^https?:\/\//i.test(url)) {
        titleNode = document.createElement("a");
        titleNode.href = url;
        titleNode.target = "_blank";
        titleNode.rel = "noopener";
        titleNode.textContent = h.it.t;
      } else {
        titleNode = document.createElement("span");
        titleNode.textContent = h.it.t;
      }
      row.appendChild(titleNode);
      if (h.it.h) {
        var heatSpan = document.createElement("span");
        heatSpan.className = "heat";
        heatSpan.textContent = h.it.h;
        row.appendChild(heatSpan);
      }
      var kwsSpan = document.createElement("span");
      kwsSpan.className = "w-kws";
      for (var mIdx = 0; mIdx < h.m.length; mIdx++) {
        var kt = document.createElement("span");
        kt.className = "kw-tag";
        kt.textContent = h.m[mIdx];
        kwsSpan.appendChild(kt);
      }
      row.appendChild(kwsSpan);
      var tags = h.it.g || [];
      for (var tIdx = 0; tIdx < tags.length; tIdx++) {
        var tg = document.createElement("span");
        tg.className = "w-tags";
        var pair = tags[tIdx];
        tg.textContent = (pair && pair.length === 2) ? (LANG === "en" ? pair[1] : pair[0]) : tags[tIdx];
        row.appendChild(tg);
      }
      ul.appendChild(row);
    }
    resultsEl.appendChild(ul);
    if (hits.length > cap) {
      var more = document.createElement("p");
      more.className = "note";
      more.textContent = L.more(hits.length, cap);
      resultsEl.appendChild(more);
    }
    saveJSON(localStorage, WATCH_KEY, watchKws);
  }

  var watchInput = document.getElementById("watch-input");
  var watchAdd = document.getElementById("watch-add");
  function commitWatchInput() {
    if (!watchInput) return;
    var raw = watchInput.value;
    var parts = splitWatchInput(raw);
    for (var i = 0; i < parts.length; i++) addWatchKeyword(parts[i]);
    watchInput.value = "";
    renderWatch();
  }
  if (watchInput) {
    watchInput.addEventListener("keydown", function (ev) {
      if (ev.key === "Enter") { ev.preventDefault(); commitWatchInput(); }
    });
  }
  if (watchAdd) watchAdd.addEventListener("click", commitWatchInput);
  var watchClear = document.getElementById("watch-clear");
  if (watchClear) watchClear.addEventListener("click", function () {
    watchKws = [];
    saveJSON(localStorage, WATCH_KEY, watchKws);
    renderWatch();
  });
  var watchReset = document.getElementById("watch-reset");
  if (watchReset) watchReset.addEventListener("click", function () {
    watchKws = INITIAL_WATCH.slice();
    try { localStorage.removeItem(WATCH_KEY); } catch (e) {}
    renderWatch();
  });
  var packBtns = document.querySelectorAll(".wp-btn[data-pack]");
  for (var pi = 0; pi < packBtns.length; pi++) {
    packBtns[pi].addEventListener("click", function () {
      var pack = this.getAttribute("data-pack");
      var packsObj = WDATA.presets || {};
      var keys = pack === "all" ? Object.keys(packsObj) : [pack];
      for (var k = 0; k < keys.length; k++) {
        var kws = packsObj[keys[k]] || [];
        for (var j = 0; j < kws.length; j++) addWatchKeyword(kws[j]);
      }
      renderWatch();
    });
  }

  // Initial filter / scroll / watch state
  syncTagChips();
  applyFilters();
  renderWatch();
  if (qEl && state.g === GENERATED && state.y) {
    try { window.scrollTo(0, state.y); } catch (e) {}
  }

  document.addEventListener("keydown", function (ev) {
    var t = ev.target || {};
    var tag = (t.tagName || "").toUpperCase();
    var typing = tag === "INPUT" || tag === "SELECT" || tag === "TEXTAREA" || !!t.isContentEditable;
    if (ev.metaKey || ev.ctrlKey || ev.altKey) return;
    if (ev.key === "/" && !typing && qEl) {
      ev.preventDefault();
      qEl.focus();
      qEl.select();
      return;
    }
    if (ev.key === "Escape") {
      if (qEl && qEl.value) { qEl.value = ""; applyFilters(); saveState(); }
      if (typing && t.blur) t.blur();
      return;
    }
    if (!typing && (ev.key === "ArrowLeft" || ev.key === "ArrowRight")) {
      var link = document.querySelector(ev.key === "ArrowLeft"
        ? 'nav.dates a[rel="prev"]' : 'nav.dates a[rel="next"]');
      if (link) { ev.preventDefault(); window.location.href = link.href; }
    }
  });

  // Language toggle button + persisted preference
  var langBtn = document.getElementById("lang-toggle");
  if (langBtn) {
    langBtn.addEventListener("click", function () { setLang(LANG === "en" ? "zh" : "en"); });
  }
  var changeToggle = document.querySelector("[data-change-toggle]");
  if (changeToggle) {
    changeToggle.addEventListener("click", function () {
      var groups = document.querySelectorAll("#changes details.change-group");
      var allOpen = groups.length > 0 && Array.prototype.every.call(groups, function (g) { return g.open; });
      Array.prototype.forEach.call(groups, function (g) { g.open = !allOpen; });
      var zh = changeToggle.querySelector(".i-zh"), en = changeToggle.querySelector(".i-en");
      if (zh) zh.textContent = allOpen ? "全部展开" : "全部收起";
      if (en) en.textContent = allOpen ? "Expand all" : "Collapse all";
    });
  }
  var savedLang = null;
  try { savedLang = localStorage.getItem(LANG_KEY); } catch (e) {}
  if (savedLang === "zh" || savedLang === "en") setLang(savedLang);
  else syncLangBtn();

  var staleEl = document.getElementById("stale");
  var staleAge = document.getElementById("stale-age");
  if (staleEl && !IS_ARCHIVE && STALE_HOURS > 0) {
    var genMs = Date.parse(GENERATED);
    var ageH = isNaN(genMs) ? 0 : (Date.now() - genMs) / 3600000;
    if (ageH > STALE_HOURS) {
      var hrs = Math.floor(ageH);
      var label = L.staleAge(hrs);
      if (staleAge) staleAge.textContent = label;
      var staleAgeEn = document.getElementById("stale-age-en");
      if (staleAgeEn) staleAgeEn.textContent = label;
      staleEl.hidden = false;
    }
  }

  window.addEventListener("pagehide", saveState);
  window.addEventListener("beforeunload", saveState);

  if (REFRESH && REFRESH > 0) {
    setInterval(function () {
      if (document.hidden) return;
      var active = document.activeElement;
      if (active && (active.tagName === "INPUT" || active.tagName === "SELECT" || active.tagName === "TEXTAREA")) return;
      saveState();
      if (window.fetch) {
        fetch(window.location.href, { cache: "no-store" }).then(function (resp) {
          return resp.text();
        }).then(function (text) {
          var m = text.match(/name="social-hot-generated" content="([^"]*)"/);
          if (!m || m[1] !== GENERATED) window.location.reload();
        }).catch(function () { window.location.reload(); });
      } else {
        window.location.reload();
      }
    }, REFRESH * 1000);
  }
})();
"""


_UNIT_EN = {"条": "items", "组": "groups", "个": "platforms", "份": "snapshots"}


def _count_badge(shown: int, total: int, unit: str = "条", lang: Optional[str] = None) -> str:
    """Section count chip that makes truncation explicit ("显示 5 / 共 6 组")."""
    if _lang_full(lang) == "en":
        en_unit = _UNIT_EN.get(unit, "items")
        if shown < total:
            label = f"Showing {shown} / {total} {en_unit}"
        else:
            label = f"{total} {en_unit}"
    else:
        label = f"显示 {shown} / 共 {total} {unit}" if shown < total else f"共 {total} {unit}"
    return f'<span class="count">{_esc(label)}</span>'


def _item_meta_attrs(title: Any) -> str:
    """Extra data-* attributes on filter items for tag filtering and annotations."""
    return (f' data-tags="{_esc(",".join(classify_tags(title)))}"'
            f' data-note-key="{_esc(_item_key({"title": title})[:100])}"')


def _json_for_script(value: Any) -> str:
    """JSON literal safe to embed inside an inline <script> element."""
    return json.dumps(value, ensure_ascii=False).replace("</", "<\\/")


def _render_sentinel_html(data: Dict[str, Any], lang: Optional[str] = None) -> str:
    en = _lang_full(lang) == "en"
    alerts = data.get("alerts") or []
    if alerts:
        body = "".join(
            f'<div class="alert {_esc(a.get("level") or "info")}" role="status">{_esc(a.get("text"))}</div>'
            for a in alerts
        )
        if en:
            # Rebuild alert texts in English when the page is generated in English.
            with _LangScope("en"):
                en_alerts = build_alerts(data)
            if len(en_alerts) == len(alerts):
                body = "".join(
                    f'<div class="alert {_esc(a.get("level") or "info")}" role="status">{_esc(a.get("text"))}</div>'
                    for a in en_alerts
                )
        badge = f'<span class="count">{len(alerts)} 条信号</span>' if not en else f'<span class="count">{len(alerts)} alert' + ("s" if len(alerts) != 1 else "") + '</span>'
    else:
        body = '<p class="empty">平台覆盖与榜单波动未见异常信号。</p>' if not en else '<p class="empty">No anomalies in platform coverage or list churn.</p>'
        badge = '<span class="count">正常</span>' if not en else '<span class="count">OK</span>'
    title = "数据哨兵" if not en else "Data sentinel"
    return f'<section id="sentinel"><h2>{title} {badge}</h2>{body}</section>\n'


def _render_watch_html(data: Dict[str, Any], lang: Optional[str] = None) -> Tuple[str, str]:
    """Render the 重点关注 section and the JSON data island used by the browser editor."""
    en = _lang_full(lang) == "en"
    keywords = list(data.get("watch") or [])
    preset_buttons = "".join(
        f'<button type="button" class="wp-btn" data-pack="{_esc(key)}" data-zh="{_esc(label)}" data-en="{_esc(WATCH_PRESETS_EN.get(key, label))}">{_esc(_preset_label(key, lang))}</button>'
        for key, (label, _kws) in WATCH_PRESETS.items()
    ) + '<button type="button" class="wp-btn" data-pack="all" data-zh="全部预设" data-en="All presets">' + ("全部预设" if not en else "All presets") + '</button>'
    kw_chips = "".join(f'<span class="kw-chip">{_esc(kw)}</span>' for kw in keywords)
    hits = collect_watch_items(data.get("platforms") or [], keywords)
    rows = []
    for h in hits[:60]:
        kws = "".join(f'<span class="kw-tag">{_esc(k)}</span>' for k in h["matched"])
        tag_list = list(h.get("tags") or [])
        tag_list.sort(key=lambda t: TAG_NAMES_EN.index(_tag_name_zh(t, "en")) if _tag_name_zh(t, "en") in TAG_NAMES_EN else 99)
        tags = "".join(
            f'<span class="w-tags" data-zh="{_esc(t)}" data-en="{_esc(_tag_name_zh(t, "en"))}">{_esc(_tag_name_zh(t, lang))}</span>'
            for t in tag_list)
        heat = f'<span class="heat">{_esc(h["heat_label"])}</span>' if h.get("heat_label") else ""
        rows.append(
            f'<li class="watch-row"><span class="w-plat">{_esc(platform_name(h["platform"], lang) or h["name"])}</span>'
            f'<span class="w-rank">#{_esc(h["rank"])}</span>{_html_link(h["title"], h.get("url"))}'
            f'{heat}<span class="w-kws">{kws}</span>{tags}</li>'
        )
    if not keywords:
        results_html = '<p class="empty">' + ("尚未设置关注词：可输入自定义关键词，或点击预设词包（启用脚本后实时生效）。" if not en else "No watch keywords yet — type a custom keyword or click a preset pack (applied live once scripts run).") + '</p>'
        count_text = "未设置关注词（可输入自定义词或点选下方预设）" if not en else "No watch keywords yet"
    elif rows:
        results_html = f'<ul class="watch-list">{"".join(rows)}</ul>'
        count_text = f"命中 {len(hits)} 条 · 关注词 {len(keywords)} 个" if not en else f"{len(hits)} hits · {len(keywords)} keyword(s)"
    else:
        results_html = '<p class="empty">' + ("当前关注词未命中今日榜单。" if not en else "No items on today's lists match the watchlist yet.") + '</p>'
        count_text = f"命中 0 条 · 关注词 {len(keywords)} 个" if not en else f"0 hits · {len(keywords)} keyword(s)"

    island = {
        "presets": {k: list(v[1]) for k, v in WATCH_PRESETS.items()},
        "items": [
            {"p": r["platform"], "n": platform_name(r["platform"], lang) or r["name"], "r": it.get("rank"),
             "t": it.get("title") or "", "u": it.get("url") if _safe_url(it.get("url")) else "",
             "h": it.get("heat_label") or "", "g": [[t, _tag_name_zh(t, "en")] for t in _item_tags(it)]}
            for r in data.get("platforms") or [] for it in (r.get("items") or []) if isinstance(it, dict)
        ],
    }
    section = (
        '<section id="watch"><h2>' + ("重点关注" if not en else "Watchlist") + " "
        f'<span class="count" id="watch-count">{_esc(count_text)}</span></h2>\n'
        '<div class="watch-panel">\n'
        f'<div class="kw-chips" id="kw-chips">{kw_chips}</div>\n'
        '<div class="watch-controls">'
        '<input type="text" id="watch-input" placeholder="' + ("输入关注词/规则，回车添加（!排除、+组合、/正则/）" if not en else "Type keyword/rule, press Enter (!exclude, +and, /regex/)") + '" aria-label="Custom watch keyword" autocomplete="off">'
        '<button type="button" id="watch-add">' + ("添加" if not en else "Add") + '</button>'
        '<button type="button" id="watch-clear">' + ("清空" if not en else "Clear") + '</button>'
        '<button type="button" id="watch-reset">' + ("恢复默认" if not en else "Reset") + '</button>'
        '</div>\n'
        f'<div class="watch-presets" aria-label="Preset packs"><span class="wp-label">' + ("预设词包（可多选叠加）：" if not en else "Preset packs:") + f'</span>{preset_buttons}</div>\n'
        '</div>\n'
        f'<div id="watch-results">{results_html}</div>\n'
        '</section>'
    )
    return section, _json_for_script(island)


def _brief_bi(lang: str) -> Callable[[str, str], str]:
    """Return the bilingual inline-span helper ``bi(zh, en)`` for the active language."""
    zh_cls = "i-zh" if lang == "zh" else "i-zh lang-off"
    en_cls = "i-en" if lang == "en" else "i-en lang-off"

    def bi(zh_text: str, en_text: str) -> str:
        """Bilingual inline span pair (CSS shows the one matching html[data-lang])."""
        return f'<span class="{zh_cls}">{zh_text}</span><span class="{en_cls}">{en_text}</span>'

    return bi


def _brief_stale_html(data: Dict[str, Any], lang: str, bi: Callable[[str, str], str], *,
                      archive_mode: bool, stale_after_hours: int,
                      now: Optional[datetime]) -> Tuple[str, int]:
    """Stale-data banner (server-side check) plus the stale threshold embedded in the page."""
    data_at_raw = str(data.get("data_at") or "")
    stale_hours = 0 if archive_mode else max(0, int(stale_after_hours or 0))
    stale_server = False
    stale_minutes = 0
    if stale_hours > 0 and data_at_raw:
        data_dt = _parse_iso(data_at_raw)
        if data_dt is not None:
            stale_minutes = int(((now or datetime.now(CN_TZ)) - data_dt).total_seconds() // 60)
            if stale_minutes > stale_hours * 60:
                stale_server = True
    stale_html = ""
    if stale_hours > 0:
        disp_minutes = stale_minutes if stale_server else 0
        stale_age_zh = _fmt_span(stale_minutes) if stale_server else ""
        stale_age_en = _fmt_span(disp_minutes, "en") if stale_server else ""
        recent = (f"（最近快照 {_esc(_short_time(data_at_raw))}）" if data_at_raw else "")
        recent_en = (f" (latest snapshot {_esc(_short_time(data_at_raw))})" if data_at_raw else "")
        hidden_attr = "" if stale_server else " hidden"
        stale_html = (
            f'<div class="stale" id="stale" role="status"{hidden_attr}>'
            + bi(
                f'<b>数据已有 <span id="stale-age">{_esc(stale_age_zh)}</span>未更新</b>{recent}。'
                "定时任务可能没有在运行，可用 <code>social-hot schedule status</code> 检查，"
                "或重新执行 <code>schedule install</code>。",
                f'<b>Data is <span id="stale-age-en" hidden>{_esc(stale_age_en)}</span> old</b>{recent_en}. '
                "The scheduled job may not be running — check with <code>social-hot schedule status</code>, "
                "or re-run <code>schedule install</code>."
            ) + "</div>\n"
        )
    return stale_html, stale_hours


def _brief_baseline_html(data: Dict[str, Any], bi: Callable[[str, str], str]) -> Tuple[str, set]:
    """First-collection baseline hint and the set of baseline platform slugs."""
    baseline = data.get("baseline") or {}
    base_slugs = set(baseline.get("platforms") or [])
    baseline_html = ""
    if baseline.get("hint"):
        hint_zh = baseline.get("hint_zh") or baseline["hint"]
        hint_en = baseline.get("hint_en") or baseline["hint_alt"]
        baseline_html = (
            f'<div class="baseline" id="baseline" role="status">'
            + bi(_esc(hint_zh), _esc(hint_en))
            + "</div>\n"
        )
    return baseline_html, base_slugs


def _brief_date_nav_html(data: Dict[str, Any], dates: Optional[List[str]], archive_mode: bool,
                         bi: Callable[[str, str], str]) -> str:
    """Previous / next / archive links for the date navigator."""
    current_date = data.get("date")
    date_nav_html = ""
    if dates:
        dates_sorted = sorted({str(d) for d in dates if d} | ({str(current_date)} if current_date else set()))
        prev_date = next_date = None
        if current_date in dates_sorted:
            idx = dates_sorted.index(current_date)
            if idx > 0:
                prev_date = dates_sorted[idx - 1]
            if idx < len(dates_sorted) - 1:
                next_date = dates_sorted[idx + 1]

        def date_href(value: str) -> str:
            return f"{value}.html" if archive_mode else f"archive/{value}.html"

        date_parts: List[str] = []
        if archive_mode:
            date_parts.append('<a href="../index.html">' + bi("最新一期", "Latest") + "</a>")
        if prev_date:
            date_parts.append(f'<a href="{_esc(date_href(prev_date))}" rel="prev">‹ {_esc(prev_date[5:])}</a>')
        date_parts.append(f'<span class="current">{_esc(current_date or "")}</span>')
        if next_date:
            date_parts.append(f'<a href="{_esc(date_href(next_date))}" rel="next">{_esc(next_date[5:])} ›</a>')
        date_parts.append(('<a href="{href}">'.format(href="index.html" if archive_mode else "archive/index.html")
                           + bi("历史归档", "History") + "</a>"))
        if archive_mode:
            date_parts.append('<span class="archive-tag">' + bi("归档页", "Archive page") + "</span>")
        date_nav_html = f'<nav class="dates" aria-label="Date navigation / 日期导航">{"".join(date_parts)}</nav>\n'
    return date_nav_html


def _brief_toolbar_html(data: Dict[str, Any], s: Dict[str, Any], lang: str,
                        bi: Callable[[str, str], str]) -> Tuple[str, str]:
    """Meta description and the search / platform / tag / notes toolbar."""
    description = (
        f"{data.get('date', '')} 热点简报：收录 {s['platforms_included']}/{s['platforms_total']} 个平台、"
        f"{s['items_total']} 条；跨平台热议 {s['cross_platform_topics']} 组，新上榜 {s['new_items']}、"
        f"掉榜 {s['dropped_items']}、排名变化 {s['moved_items']}。"
        f" Daily hot topics brief: {s['platforms_included']}/{s['platforms_total']} platforms, "
        f"{s['items_total']} items, {s['cross_platform_topics']} cross-platform topics, "
        f"{s['new_items']} new, {s['dropped_items']} dropped, {s['moved_items']} moved."
    )
    platform_options = [f'<option value="">{"All platforms" if lang == "en" else "全部平台"}</option>']
    included_slugs = [r.get("platform") for r in data.get("platforms", [])]
    for slug, name, _kind, _note in PLATFORMS:
        if slug in included_slugs:
            disp = platform_name(slug, "en") if lang == "en" else name
            platform_options.append(f'<option value="{_esc(slug)}">{_esc(disp)}</option>')
    for slug in included_slugs:
        if slug and slug not in PLATFORM_NAMES:
            platform_options.append(f'<option value="{_esc(slug)}">{_esc(slug)}</option>')
    tag_buttons = "".join(
        f'<button type="button" class="tag-chip" data-tag="{_esc(t)}" aria-pressed="false">'
        f'{bi(_esc(t), _esc(_tag_name_zh(t, "en")))}</button>'
        for t in TAG_NAMES
    )
    toolbar_html = (
        '<div class="toolbar" id="toolbar" hidden>'
        f'<input type="search" id="q" placeholder="{_esc("搜索话题 / 关键词…" if lang == "zh" else "Search topics / keywords…")}" '
        f'aria-label="Search / 搜索" autocomplete="off">'
        f'<select id="platform" aria-label="Filter by platform / 按平台筛选">{"".join(platform_options)}</select>'
        f'<button type="button" id="clear-filters">{bi("清除", "Clear")}</button>'
        f'<button type="button" id="only-notes" aria-pressed="false">{bi("只看批注", "Annotated only")}</button>'
        f'<button type="button" id="export-notes">{bi("导出批注", "Export notes")}</button>'
        '<span class="result-count" id="result-count" aria-live="polite"></span>'
        "</div>\n"
        f'<div class="tagbar" id="tagbar" hidden aria-label="Filter by tag / 按标签筛选">'
        f'<span class="tagbar-label">{bi("标签筛选", "Tags")}</span>{tag_buttons}</div>\n'
        f'<p class="empty" id="filter-empty" hidden>{bi("当前筛选条件下没有匹配的条目。", "No items match the current filters.")}</p>\n'
    )
    return description, toolbar_html


def _brief_stats_html(s: Dict[str, Any], bi: Callable[[str, str], str]) -> str:
    """Stat cards linking to the page sections."""
    stats = [
        (bi("跨平台热议", "Cross-platform"), s["cross_platform_topics"], "#topics"),
        (bi("新上榜", "New"), s["new_items"], "#changes"),
        (bi("掉榜", "Dropped"), s["dropped_items"], "#changes"),
        (bi("排名变化", "Moved"), s["moved_items"], "#changes"),
        (bi("持续在榜", "Persistent"), s["persistent_items"], "#trend"),
        (bi("热度上升", "Rising"), s["rising_items"], "#trend"),
        (bi("跨平台扩散", "Diffusion"), s["diffusion_topics"], "#trend"),
    ]
    stat_html = "".join(
        f'<a class="stat" href="{_esc(href)}"><div class="num">{_esc(num)}</div>'
        f'<div class="lbl">{lbl}</div></a>'
        for lbl, num, href in stats
    )
    return stat_html


def _brief_topics_html(data: Dict[str, Any], top: int, lang: str,
                       bi: Callable[[str, str], str]) -> Tuple[str, int]:
    """Cross-platform topic cards and how many are shown (``top`` caps the list)."""
    # 1. cross-platform topics
    cross = data["cross_platform"][:top] if top else data["cross_platform"]
    if cross:
        cross_parts = []
        for c in cross:
            best: Dict[str, Dict[str, Any]] = {}
            for m in c["members"]:
                best.setdefault(m["platform"], m)
            badges = "".join(
                f'<span class="badge">{_esc(platform_name(m["platform"], lang) or m["name"])} #{_esc(m["rank"])}</span>'
                for m in best.values()
            )
            plats = ",".join(dict.fromkeys(m["platform"] for m in c["members"]))
            group_search = _search_text(c["topic"], *[f'{m["name"]} {m["title"]}' for m in c["members"]])
            members = "".join(
                '<li class="filter-item" data-platforms="{}" data-search="{}"{}>'
                '<span class="member-plat">{} #{}</span>{}<span class="heat">{}</span></li>'.format(
                    _esc(m["platform"]), _esc(_search_text(m["title"], m.get("heat_label"))),
                    _item_meta_attrs(m["title"]),
                    _esc(m["name"]), _esc(m["rank"]), _html_link(m["title"], m.get("url")),
                    _esc(m.get("heat_label") or ""))
                for m in c["members"]
            )
            verdict_raw = (c.get("verdict_en") or c.get("verdict")) if lang == "en" else c.get("verdict")
            verdict_html = f'<p class="verdict">{_esc(verdict_raw)}</p>' if verdict_raw else ""
            cross_parts.append(
                f'<div class="card filter-group" data-platforms="{_esc(plats)}" '
                f'data-search="{_esc(group_search)}"><div class="topic">{_esc(c["topic"])}</div>'
                f'{verdict_html}<div class="badges">{badges}</div><ul class="members">{members}</ul></div>'
            )
        cross_html = "".join(cross_parts)
    else:
        cross_html = '<p class="empty">' + bi("当日快照未发现同一话题出现在 ≥2 个平台。",
                                               "No topic appears on 2+ platforms in today's snapshots.") + "</p>"
    return cross_html, len(cross)


def _brief_changes_html(data: Dict[str, Any], lang: str, bi: Callable[[str, str], str],
                        base_slugs: set) -> str:
    """Per-platform collapsible new / dropped / moved cards."""
    # 2. changes
    change_parts = []
    for r in data["changes"]:
        if r["status"] != "ok" or not (r["new"] or r["dropped"] or r["moved"]):
            continue
        rows = []
        for it in r["new"]:
            rows.append(
                f'<li class="filter-item" data-search="{_esc(_search_text("新上榜", it["title"]))}"{_item_meta_attrs(it["title"])}>'
                f'<span class="tag">{bi("新上榜", "New")}</span>#{_esc(it["rank"])} {_html_link(it["title"], it.get("url"))}</li>'
            )
        for it in r["dropped"]:
            rows.append(
                f'<li class="filter-item" data-search="{_esc(_search_text("掉榜", it["title"]))}"{_item_meta_attrs(it["title"])}>'
                f'<span class="tag drop">{bi("掉榜", "Dropped")}</span>{bi("原", "was")} #{_esc(it["prev_rank"])} {_html_link(it["title"], it.get("url"))}</li>'
            )
        for it in r["moved"]:
            arrow = "↑" if it["delta"] > 0 else "↓"
            rows.append(
                f'<li class="filter-item" data-search="{_esc(_search_text(it["title"]))}"{_item_meta_attrs(it["title"])}>'
                f'<span class="tag move">{arrow}{abs(int(it["delta"]))}</span>'
                f'#{_esc(it["prev_rank"])} → #{_esc(it["rank"])} {_html_link(it["title"], it.get("url"))}</li>'
            )
        depth_badge = (f'<span class="badge plain">{bi(_esc(_depth_note(r)), _esc(_depth_note_en(r)))}</span>'
                       if r.get("truncated") else "")
        up_n = sum(1 for it in r["moved"] if it["delta"] > 0)
        down_n = len(r["moved"]) - up_n
        count_bits = []
        if r["new"]:
            count_bits.append(f"新上榜 {len(r['new'])}")
        if r["dropped"]:
            count_bits.append(f"掉榜 {len(r['dropped'])}")
        if up_n:
            count_bits.append(f"上升 {up_n}")
        if down_n:
            count_bits.append(f"下降 {down_n}")
        count_bits_en = []
        if r["new"]:
            count_bits_en.append(f"{len(r['new'])} new")
        if r["dropped"]:
            count_bits_en.append(f"{len(r['dropped'])} dropped")
        if up_n:
            count_bits_en.append(f"{up_n} up")
        if down_n:
            count_bits_en.append(f"{down_n} down")
        if lang == "en":
            counts_html = (f'<span class="change-counts">{" · ".join(count_bits_en)}</span>'
                           if count_bits_en else "")
        else:
            counts_html = (f'<span class="change-counts">{" · ".join(count_bits)}</span>'
                           if count_bits else "")
        # Long change lists start collapsed so they don't bury the rest of the page.
        default_open = len(rows) <= 8
        plat_name = platform_name(r["platform"], lang) or r["name"]
        change_parts.append(
            f'<details class="card change-group filter-group" data-platforms="{_esc(r["platform"])}" '
            f'data-search="{_esc(_search_text(r["name"], r["platform"]))}" '
            f'data-open="{1 if default_open else 0}"{" open" if default_open else ""}>'
            f'<summary class="change-title"><span class="chev" aria-hidden="true"></span>'
            f'{_esc(plat_name)} '
            f'{counts_html}{depth_badge}</summary>'
            f'<ul class="change-list">{"".join(rows)}</ul></details>'
        )
    if change_parts:
        toggle = ('<button type="button" class="change-toggle" data-change-toggle="1">'
                  + bi("全部展开", "Expand all") + "</button>")
        changes_html = toggle + "".join(change_parts)
    elif base_slugs:
        changes_html = ('<p class="empty">' + bi(
            "本轮为首次基线采集，下一轮采集后这里会显示新上榜、掉榜与排名变化。",
            "First-collection baseline — new entries, drops and rank moves will appear here after the next round.") + "</p>")
    else:
        changes_html = ('<p class="empty">' + bi(
            "各平台与上一份快照相比无变化，或仅有 1 份快照（暂无对比基线）。",
            "No changes vs. previous snapshots, or only one snapshot exists (no baseline yet).") + "</p>")
    return changes_html


def _brief_trend_html(data: Dict[str, Any], top: int, lang: str,
                      bi: Callable[[str, str], str]) -> Dict[str, Any]:
    """Diffusion, persistence and heat-growth sections plus their counts."""
    # 3. trend: diffusion / persistent / rising
    diffusion = data["trend"]["diffusion"][:top] if top else data["trend"]["diffusion"]
    if diffusion:
        diff_parts = []
        for c in diffusion:
            steps = []
            for i, o in enumerate(c["order"]):
                if i:
                    steps.append('<span class="arrow">→</span>')
                steps.append(
                    f'<span class="step"><b>{_esc(platform_name(o["platform"], lang) or o["name"])}</b> #{_esc(o["rank"])}'
                    f'<span class="t">{_esc(_short_time(o["first_seen"]))}</span></span>'
                )
            plats = ",".join(dict.fromkeys(o["platform"] for o in c["order"]))
            search = _search_text(c["topic"], *[f'{o["name"]} {o["title"]}' for o in c["order"]])
            all_text = " ".join([c["topic"]] + [o.get("title") or "" for o in c["order"]])
            verdict_raw = (c.get("verdict_en") or diffusion_verdict(c, "en")) if lang == "en" else c.get("verdict")
            verdict_html = f'<p class="verdict">{_esc(verdict_raw)}</p>' if verdict_raw else ""
            diff_meta_zh = _esc(f"{c['platform_count']} 平台 · 跨 {_fmt_span(c['span_minutes'])}")
            diff_meta_en = _esc(f"{c['platform_count']} platforms · span {_fmt_span(c['span_minutes'], 'en')}")
            diff_parts.append(
                f'<div class="card filter-item" data-platforms="{_esc(plats)}" data-search="{_esc(search)}"{_item_meta_attrs(all_text)}>'
                f'<div class="topic">{_esc(c["topic"])}</div>'
                f'<div class="meta">{bi(diff_meta_zh, diff_meta_en)}</div>'
                f'{verdict_html}<div class="steps">{"".join(steps)}</div></div>'
            )
        diffusion_html = "".join(diff_parts)
    else:
        diffusion_html = '<p class="empty">' + bi(
            "窗口内无跨平台扩散话题。",
            "No cross-platform diffusion topics in the window.") + "</p>"

    persistent_rows = []
    for r in data["trend"]["platforms"]:
        for p in r.get("persistent") or []:
            persistent_rows.append((r["platform"], platform_name(r["platform"], lang) or r["name"], p))
    persistent_rows.sort(key=lambda x: (-x[2]["streak"], x[2].get("rank") if isinstance(x[2].get("rank"), int) else 999))
    if persistent_rows:
        body_rows = []
        for pslug, pname, p in persistent_rows:
            delta = p.get("rank_delta")
            if delta:
                cls = "up" if delta > 0 else "down"
                arrow = "↑" if delta > 0 else "↓"
                delta_html = f'<span class="{cls}">{arrow}{abs(int(delta))}</span>'
            else:
                delta_html = '<span class="note">—</span>'
            streak_zh = f"连续 {_esc(p['streak'])} 次"
            streak_en = f"{_esc(p['streak'])} in a row"
            seen_zh = f"{_esc(p['appearances'])}/{_esc(p['snapshots_total'])} 份"
            seen_en = f"{_esc(p['appearances'])}/{_esc(p['snapshots_total'])}"
            row_search = _search_text(pname, p.get("title"), "持续在榜")
            body_rows.append(
                f'<tr class="filter-item" data-platforms="{_esc(pslug)}" data-search="{_esc(row_search)}"{_item_meta_attrs(p["title"])}>'
                f'<td>{_esc(pname)}</td><td>#{_esc(p["rank"])}</td>'
                f'<td>{_html_link(p["title"], p.get("url"))}</td>'
                f'<td>{bi(streak_zh, streak_en)}</td>'
                f'<td>{bi(seen_zh, seen_en)}</td>'
                f'<td>{delta_html}</td></tr>'
            )
        persistent_html = (
            '<div class="scroll filter-group"><table><thead><tr>'
            f'<th>{bi("平台", "Platform")}</th><th>{bi("排名", "Rank")}</th><th>{bi("话题", "Topic")}</th>'
            f'<th>{bi("连续在榜", "Streak")}</th><th>{bi("在榜份数", "Seen in")}</th><th>{bi("排名变化", "Rank change")}</th>'
            '</tr></thead><tbody>'
            + "".join(body_rows) + "</tbody></table></div>"
        )
    else:
        persistent_html = '<p class="empty">' + bi(
            "暂无连续在榜条目（需要至少 2 份快照）。",
            "No persistent entries yet (at least 2 snapshots are needed).") + "</p>"

    rising_rows = []
    for r in data["trend"]["platforms"]:
        for p in r.get("rising") or []:
            rising_rows.append((0 if p["basis"] == "heat" else 1,
                                p.get("heat_growth_pct") or 0.0, p.get("rank_delta") or 0,
                                r["platform"], platform_name(r["platform"], lang) or r["name"], p))
    rising_rows.sort(key=lambda x: (x[0], -x[1], -x[2]))
    if rising_rows:
        body_rows = []
        for basis, _pct, _delta, pslug, pname, p in rising_rows:
            if basis == 0:
                heat_zh = f"热度 +{_esc(p['heat_growth_pct'])}%"
                heat_en = f"Heat +{_esc(p['heat_growth_pct'])}%"
                change_html = f'<span class="up">{bi(heat_zh, heat_en)}</span>'
                detail_zh = f'{_fmt_num(p["first_heat"])} → {_fmt_num(p["heat"])}'
                detail_en = detail_zh
                if p.get("span_minutes") is not None:
                    detail_zh += f'（{_fmt_span(p["span_minutes"])}）'
                    detail_en += f' ({_fmt_span(p["span_minutes"], "en")})'
            else:
                rank_up_zh = f"排名 ↑{_esc(p['rank_delta'])}"
                rank_up_en = f"Rank ↑{_esc(p['rank_delta'])}"
                change_html = f'<span class="up">{bi(rank_up_zh, rank_up_en)}</span>'
                detail_zh = f'#{_esc(p["first_rank"])} → #{_esc(p["rank"])}（无热度值）'
                detail_en = f'#{_esc(p["first_rank"])} → #{_esc(p["rank"])} (no heat value)'
            row_search = _search_text(pname, p.get("title"), detail_zh)
            body_rows.append(
                f'<tr class="filter-item" data-platforms="{_esc(pslug)}" data-search="{_esc(row_search)}"{_item_meta_attrs(p["title"])}>'
                f'<td>{_esc(pname)}</td><td>{_html_link(p["title"], p.get("url"))}</td>'
                f'<td>{change_html}</td><td class="note">{bi(_esc(detail_zh), _esc(detail_en))}</td></tr>'
            )
        rising_html = (
            '<div class="scroll filter-group"><table><thead><tr>'
            f'<th>{bi("平台", "Platform")}</th><th>{bi("话题", "Topic")}</th><th>{bi("变化", "Change")}</th><th>{bi("详情", "Detail")}</th>'
            '</tr></thead><tbody>' + "".join(body_rows) + "</tbody></table></div>"
        )
    else:
        rising_html = '<p class="empty">' + bi("暂无上升条目。", "No rising entries yet.") + "</p>"
    return {
        "diffusion_html": diffusion_html, "diffusion_count": len(diffusion),
        "persistent_html": persistent_html, "persistent_count": len(persistent_rows),
        "rising_html": rising_html, "rising_count": len(rising_rows),
    }


def _brief_platforms_html(data: Dict[str, Any], top: int, lang: str,
                          bi: Callable[[str, str], str]) -> str:
    """Per-platform top-list cards (with rank sparklines and watch badges)."""
    # 4. per-platform top lists
    watch_keywords = list(data.get("watch") or [])
    plat_cards = []
    for r in data["platforms"]:
        items = r.get("items") or []
        items = items[:top] if top else items
        lis = []
        card_search = _search_text(r["name"], r["platform"])
        for it in items:
            heat = it.get("heat_label") or (f"heat {it['heat']}" if it.get("heat") is not None else "")
            spark = _sparkline(it.get("rank_history"))
            watched = bool(match_keywords(it.get("title"), watch_keywords))
            wl_badge = (f'<span class="wl-badge"{"" if watched else " hidden"}>{bi("关注", "Watch")}</span>')
            lis.append(
                f'<li class="filter-item" data-search="{_esc(_search_text(it.get("title"), heat))}"{_item_meta_attrs(it["title"])}>'
                f'{_html_link(it["title"], it.get("url"))} <span class="heat">{_esc(heat)}</span>{wl_badge}{spark}</li>'
            )
        plat_name = platform_name(r["platform"], lang) or r["name"]
        plat_cards.append(
            f'<div class="plat-card filter-group" data-platforms="{_esc(r["platform"])}" '
            f'data-search="{_esc(card_search)}"><div class="plat-head"><span class="plat-name">{_esc(plat_name)}</span>'
            f'<span class="plat-time">{_esc(_short_time(r.get("snapshot_at")))}</span></div>'
            f'<ol class="ranked">{"".join(lis)}</ol></div>'
        )
    platforms_html = f'<div class="grid">{"".join(plat_cards)}</div>' if plat_cards else '<p class="empty">' + bi("当日无平台快照。", "No platform snapshots for this date.") + "</p>"
    return platforms_html


def _brief_notes_html(data: Dict[str, Any], lang: str, bi: Callable[[str, str], str]) -> str:
    """Data-notes paragraphs at the bottom of the page."""
    # 5. notes
    notes = []
    if data["missing"]:
        missing_badges = "".join(
            f'<span class="badge plain">{_esc(platform_name(m["platform"], lang) or m["name"])} · {_esc(m["platform"])}</span>' for m in data["missing"]
        )
        notes.append('<p class="note">' + bi("当日无快照平台：", "Platforms without a snapshot today:") + "</p>"
                     f'<div class="badges">{missing_badges}</div>')
    notes.append('<p class="note">' + bi(
        "热度口径各平台不同（热度 / 播放 / 搜索人数 / 无热度值），不可跨平台比较数值。",
        "Heat is measured differently on each platform (heat / views / searches / none) — do not compare numbers across platforms.") + "</p>")
    notes.append('<p class="note">' + bi(
        "新上榜 / 掉榜按两次快照的共同深度截断后比较，避免榜单条数变化被误判为名次变化。",
        "New/dropped entries are compared at the shared rank depth of both snapshots, so list-length changes are not mistaken for rank moves.") + "</p>")
    notes.append('<p class="note">' + bi(
        "跨平台聚类、扩散顺序与趋势均为启发式结果，引用前请核对原始标题与链接。",
        "Cross-platform clustering, diffusion order and trends are heuristics — verify the original titles and links before citing.") + "</p>")
    notes.append('<p class="note">' + bi(
        "各平台榜单中的小折线为近 12 份快照的排名轨迹（越靠上排名越高；断点表示该份快照未上榜）。",
        "Little sparklines show the rank trajectory over the last 12 snapshots (higher = better rank; gaps mean absent from that snapshot).") + "</p>")
    notes.append('<p class="note">' + bi(
        "重点关注：支持自定义关注词/规则（!词 排除、+词1+词2 同时包含、/正则/）与预设词包（在浏览器中修改后保存在本机 localStorage，后续日期自动沿用，可点「恢复默认」重置为页面配置）。",
        "Watchlist: custom keywords/rules (!exclude, +term1+term2 all-of, /regex/) and preset packs are saved in this browser's localStorage, carried over to later dates, and can be reset with the reset button.") + "</p>")
    notes.append('<p class="note">' + bi(
        "标签为关键词规则自动归类（可多标签），仅供筛选参考；「批注」保存在本机浏览器 localStorage，点击「导出批注」可下载为 Markdown。",
        "Tags are rule-based keyword labels (multiple allowed) for filtering only. Notes are stored in this browser's localStorage and can be exported as Markdown.") + "</p>")
    notes.append('<p class="note">' + bi(
        "快捷键：<kbd>/</kbd> 聚焦搜索，<kbd>←</kbd> / <kbd>→</kbd> 切换上一期 / 下一期，<kbd>Esc</kbd> 清除搜索；「新上榜与排名变化」中条目较多的平台默认折叠，点击平台名展开。",
        "Shortcuts: <kbd>/</kbd> focus search, <kbd>←</kbd> / <kbd>→</kbd> previous / next date, <kbd>Esc</kbd> clear search; platforms with many changed entries start collapsed — click the platform name to expand.") + "</p>")
    return "".join(notes)


def render_brief_html(data: Dict[str, Any], refresh: int = 0, *,
                      dates: Optional[List[str]] = None, archive_mode: bool = False,
                      stale_after_hours: int = 12,
                      lang: Optional[str] = None,
                      now: Optional[datetime] = None) -> str:
    """Render the daily brief as a self-contained, regenerable HTML page.

    ``stale_after_hours`` controls the "data may be outdated" banner: the
    server-side check compares the newest snapshot time with ``now`` (defaults
    to the current time), and the same threshold is embedded into the inline
    script so a page that stops being regenerated flags itself as stale too.
    The page is assembled from the ``_brief_*_html`` section helpers above.
    """
    s = data["summary"]
    top = data.get("top") or 0
    lang = _lang_full(lang)
    bi = _brief_bi(lang)

    lang_toggle = (
        f'<button type="button" id="lang-toggle" class="lang-toggle" aria-pressed="{"true" if lang == "en" else "false"}" '
        f'title="切换语言 / Switch language">{_esc("中文" if lang == "en" else "EN")}</button>'
    )

    refresh_tag = f'<meta http-equiv="refresh" content="{int(refresh)}">' if refresh and refresh > 0 else ""
    data_at_raw = str(data.get("data_at") or "")
    stale_html, stale_hours = _brief_stale_html(
        data, lang, bi, archive_mode=archive_mode, stale_after_hours=stale_after_hours, now=now)
    baseline_html, base_slugs = _brief_baseline_html(data, bi)
    date_nav_html = _brief_date_nav_html(data, dates, archive_mode, bi)
    description, toolbar_html = _brief_toolbar_html(data, s, lang, bi)
    stat_html = _brief_stats_html(s, bi)
    cross_html, cross_shown = _brief_topics_html(data, top, lang, bi)
    changes_html = _brief_changes_html(data, lang, bi, base_slugs)
    trend = _brief_trend_html(data, top, lang, bi)
    diffusion_html = trend["diffusion_html"]
    persistent_html = trend["persistent_html"]
    rising_html = trend["rising_html"]
    platforms_html = _brief_platforms_html(data, top, lang, bi)
    notes_html = _brief_notes_html(data, lang, bi)

    refresh_note = (f" · 页面每 {int(refresh)} 秒自动刷新（保持筛选与滚动位置）"
                    if refresh and refresh > 0 else "")
    refresh_note_en = (f" · auto-refresh every {int(refresh)}s (keeps filters and scroll)"
                       if refresh and refresh > 0 else "")
    generated_raw = str(data["generated_at"])
    generated = _esc(generated_raw)
    gen_short = generated_raw[:16].replace("T", " ")
    data_at_html = f' · 数据时间 {_esc(_short_time(data_at_raw))}' if data_at_raw else ""
    data_at_html_en = f' · data at {_esc(_short_time(data_at_raw))}' if data_at_raw else ""
    title_text = str(data["title"])
    if lang == "en" and title_text.startswith("每日热点简报"):
        title_text = title_text.replace("每日热点简报", "Daily Hot Topics Brief", 1)
    title = _esc(title_text)
    watch_list = list(data.get("watch") or [])
    watch_section_html, watch_island_json = _render_watch_html(data, lang=lang)
    sentinel_html = _render_sentinel_html(data, lang=lang)
    initial_lang_attr = "zh-CN" if lang == "zh" else "en"
    script = (_BRIEF_JS
              .replace("__REFRESH__", str(int(refresh) if refresh and refresh > 0 else 0))
              .replace("__GENERATED__", _json_for_script(generated_raw))
              .replace("__DATE__", _json_for_script(str(data.get("date") or "")))
              .replace("__INITIAL_WATCH__", _json_for_script(watch_list))
              .replace("__TAG_NAMES__", _json_for_script(TAG_NAMES))
              .replace("__STALE_HOURS__", str(stale_hours))
              .replace("__ARCHIVE__", "true" if archive_mode else "false"))

    meta_head = (
        f'<meta name="description" content="{_esc(description)}">\n'
        f'<meta name="social-hot-generated" content="{generated}">\n'
        f'<meta property="og:title" content="{title}">\n'
        f'<meta property="og:description" content="{_esc(description)}">\n'
        '<meta property="og:type" content="website">\n'
    )
    cross_badge = _count_badge(cross_shown, len(data["cross_platform"]), "组", lang)
    change_total = s["new_items"] + s["dropped_items"] + s["moved_items"]
    diffusion_badge = _count_badge(trend["diffusion_count"], int(s.get("diffusion_topics", len(data["trend"]["diffusion"]))), "组", lang)
    persistent_badge = _count_badge(trend["persistent_count"], int(s.get("persistent_items", trend["persistent_count"])), "条", lang)
    rising_badge = _count_badge(trend["rising_count"], int(s.get("rising_items", trend["rising_count"])), "条", lang)

    header_meta_zh = _esc(f"日期 {data['date']}{data_at_html} · 生成于 {gen_short} · 收录 {s['platforms_included']}/{s['platforms_total']} 个平台 · 共 {s['items_total']} 条")
    header_meta_en = _esc(f"Date {data['date']}{data_at_html_en} · Generated {gen_short} · {s['platforms_included']}/{s['platforms_total']} platforms · {s['items_total']} items")
    footer_zh = _esc(f"由 social-hot v{__version__} 生成 · 快照目录 {data['dir']} · 生成于 {generated_raw}{refresh_note}")
    footer_en = _esc(f"Generated by social-hot v{__version__} · snapshot dir {data['dir']} · generated {generated_raw}{refresh_note_en}")
    footer_html = bi(footer_zh, footer_en)

    # HTML skeleton & bilingual labels
    return (
        "<!DOCTYPE html>\n"
        f'<html lang="{initial_lang_attr}" data-lang="{lang}">\n<head>\n<meta charset="utf-8">\n'
        '<meta name="viewport" content="width=device-width, initial-scale=1">\n'
        f"{refresh_tag}\n"
        f"{meta_head}"
        f"<title>{title}</title>\n<style>{_BRIEF_CSS}</style>\n</head>\n<body>\n"
        '<div class="wrap">\n'
        '<header class="top">\n'
        f'<p class="eyebrow">{bi("social-hot · 每日热点简报", "social-hot · Daily Hot Topics Brief")}</p>\n'
        f'<div class="head-row"><h1>{title}</h1>{lang_toggle}</div>\n'
        f'<p class="meta">{bi(header_meta_zh, header_meta_en)}</p>\n'
        '<nav class="toc" aria-label="Page navigation / 页面导航">'
        f'<a href="#watch">{bi("重点关注", "Watchlist")}</a><a href="#topics">{bi("跨平台热议", "Cross-platform")}</a>'
        f'<a href="#changes">{bi("新上榜与变化", "New & changes")}</a><a href="#trend">{bi("趋势亮点", "Trends")}</a>'
        f'<a href="#platforms">{bi("各平台榜单", "Platform lists")}</a>'
        f'<a href="#sentinel">{bi("数据哨兵", "Data sentinel")}</a><a href="#notes">{bi("数据说明", "Notes")}</a></nav>\n'
        f"{date_nav_html}"
        "</header>\n"
        f"{stale_html}"
        f"{toolbar_html}"
        f"{baseline_html}"
        f'<div class="stats">{stat_html}</div>\n'
        f"{watch_section_html}\n"
        f"{sentinel_html}"
        f'<section id="topics"><h2>{bi("跨平台热议话题", "Cross-platform topics")} {cross_badge}</h2>{cross_html}</section>\n'
        f'<section id="changes"><h2>{bi("新上榜与排名变化", "New entries & rank changes")} <span class="count">{bi(f"较上一份快照 · 共 {change_total} 条", f"vs. previous snapshot · {change_total} total")}</span></h2>{changes_html}</section>\n'
        '<section id="trend"><h2>' + bi("趋势亮点", "Trend highlights") + "</h2>\n"
        f'<h3 class="sub">{bi("跨平台扩散顺序", "Cross-platform diffusion order")} {diffusion_badge}</h3>{diffusion_html}\n'
        f'<h3 class="sub">{bi("持续在榜", "Persistent")} {persistent_badge}</h3>{persistent_html}\n'
        f'<h3 class="sub">{bi("热度增速", "Heat growth")} {rising_badge}</h3>{rising_html}\n'
        "</section>\n"
        f'<section id="platforms"><h2>{bi(f"各平台 Top {_esc(top)}", f"Top {_esc(top)} per platform")}</h2>{platforms_html}</section>\n'
        f'<section id="notes"><h2>{bi("数据说明", "Data notes")}</h2>{notes_html}</section>\n'
        f"<footer>{footer_html}</footer>\n"
        f'</div>\n<script type="application/json" id="watch-data">{watch_island_json}</script>\n'
        f"<script>{script}</script>\n</body>\n</html>\n"
    )



_ARCHIVE_MANIFEST = "manifest.json"


def _manifest_entry(data: Dict[str, Any]) -> Dict[str, Any]:
    s = data["summary"]
    return {
        "date": data["date"],
        "title": data["title"],
        "generated_at": data["generated_at"],
        "platforms_included": s["platforms_included"],
        "platforms_total": s["platforms_total"],
        "items_total": s["items_total"],
        "cross_platform_topics": s["cross_platform_topics"],
        "new_items": s["new_items"],
        "dropped_items": s["dropped_items"],
        "moved_items": s["moved_items"],
        "persistent_items": s["persistent_items"],
        "rising_items": s["rising_items"],
    }


def _load_archive_manifest(archive_dir: str) -> Dict[str, Dict[str, Any]]:
    path = os.path.join(archive_dir, _ARCHIVE_MANIFEST)
    try:
        with open(path, "r", encoding="utf-8") as fh:
            payload = json.load(fh)
    except (OSError, ValueError):
        return {}
    entries = payload.get("entries") if isinstance(payload, dict) else payload
    out: Dict[str, Dict[str, Any]] = {}
    if isinstance(entries, list):
        for entry in entries:
            if isinstance(entry, dict) and entry.get("date"):
                out[str(entry["date"])] = entry
    return out


def _save_archive_manifest(archive_dir: str, entries: Dict[str, Dict[str, Any]]) -> str:
    os.makedirs(archive_dir, exist_ok=True)
    path = os.path.join(archive_dir, _ARCHIVE_MANIFEST)
    payload = {"updated_at": now_iso(), "entries": [entries[k] for k in sorted(entries)]}
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(payload, fh, ensure_ascii=False, indent=2)
    os.replace(tmp, path)
    return path


_WEEKDAYS_CN = ("周一", "周二", "周三", "周四", "周五", "周六", "周日")


def _weekday_cn(date_text: str) -> str:
    try:
        return _WEEKDAYS_CN[datetime.strptime(date_text, "%Y-%m-%d").weekday()]
    except (TypeError, ValueError):
        return ""


def render_archive_index(entries: List[Dict[str, Any]], latest_date: Optional[str] = None) -> str:
    """Render the archive landing page: one card per brief date with key stats."""
    if _lang_full(None) == "en":
        return _render_archive_index_en(entries, latest_date)
    ordered = sorted(entries, key=lambda x: str(x.get("date") or ""), reverse=True)
    if latest_date is None and ordered:
        latest_date = str(ordered[0].get("date") or "")

    def _int(entry: Dict[str, Any], key: str) -> int:
        try:
            return int(entry.get(key) or 0)
        except (TypeError, ValueError):
            return 0

    changes_list = [_int(e, "new_items") + _int(e, "dropped_items") + _int(e, "moved_items") for e in ordered]
    max_changes = max(changes_list) if changes_list else 0
    cards = []
    for e, changes in zip(ordered, changes_list):
        date = str(e.get("date") or "")
        weekday = _weekday_cn(date)
        latest_badge = ' <span class="badge">最新</span>' if latest_date and date == latest_date else ""
        pct = int(round(100.0 * changes / max_changes)) if max_changes else 0
        if changes > 0:
            pct = max(pct, 4)
        gen_short = str(e.get("generated_at") or "")[:16].replace("T", " ") or "-"
        cards.append(
            f'<a class="arch-card" href="{_esc(date)}.html">'
            f'<div class="arch-head"><span class="arch-date">{_esc(date)}</span>'
            f'<span class="arch-week">{_esc(weekday)}</span>{latest_badge}'
            '<span class="arch-go">查看简报 →</span></div>'
            '<div class="arch-chips">'
            f'<span class="chip">平台 <b>{_esc(e.get("platforms_included", "-"))}/{_esc(e.get("platforms_total", "-"))}</b></span>'
            f'<span class="chip">收录 <b>{_esc(e.get("items_total", "-"))}</b> 条</span>'
            f'<span class="chip">跨平台热议 <b>{_esc(e.get("cross_platform_topics", "-"))}</b></span>'
            f'<span class="chip new">新上榜 <b>{_esc(e.get("new_items", "-"))}</b></span>'
            f'<span class="chip drop">掉榜 <b>{_esc(e.get("dropped_items", "-"))}</b></span>'
            f'<span class="chip">持续在榜 <b>{_esc(e.get("persistent_items", "-"))}</b></span>'
            f'<span class="chip">热度上升 <b>{_esc(e.get("rising_items", "-"))}</b></span>'
            '</div>'
            f'<div class="arch-bar" title="较上一份快照共 {changes} 条变化">'
            f'<i style="width:{pct}%"></i></div>'
            f'<div class="arch-foot">生成于 {_esc(gen_short)}</div></a>'
        )
    body = "".join(cards) or '<p class="empty">暂无归档。</p>'
    total_items = sum(_int(e, "items_total") for e in ordered)
    total_topics = sum(_int(e, "cross_platform_topics") for e in ordered)
    latest_text = f" · 最新一期 {latest_date}" if latest_date else ""
    desc = f"social-hot 每日热点简报历史归档，共 {len(ordered)} 期。"
    return (
        "<!DOCTYPE html>\n"
        '<html lang="zh-CN">\n<head>\n<meta charset="utf-8">\n'
        '<meta name="viewport" content="width=device-width, initial-scale=1">\n'
        f"<title>每日热点简报 · 历史归档</title>\n"
        f'<meta name="description" content="{_esc(desc)}">\n'
        f"<style>{_BRIEF_CSS}{_ARCHIVE_CSS}</style>\n</head>\n<body>\n<div class=\"wrap\">\n"
        '<header class="top"><p class="eyebrow">social-hot · 历史归档</p>\n'
        "<h1>每日热点简报 · 历史归档</h1>\n"
        f'<p class="meta">共 {len(ordered)} 期{latest_text} · 累计收录 {total_items} 条 · '
        f'累计跨平台热议 {total_topics} 组 · <a href="../index.html">查看最新一期 →</a></p></header>\n'
        f'<div class="arch-list">{body}</div>\n'
        f'<footer>由 social-hot v{_esc(__version__)} 生成 · 生成于 {_esc(now_iso())}</footer>\n'
        "</div>\n</body>\n</html>\n"
    )


def _render_archive_index_en(entries: List[Dict[str, Any]], latest_date: Optional[str] = None) -> str:
    ordered = sorted(entries, key=lambda x: str(x.get("date") or ""), reverse=True)
    if latest_date is None and ordered:
        latest_date = str(ordered[0].get("date") or "")

    def _int(entry: Dict[str, Any], key: str) -> int:
        try:
            return int(entry.get(key) or 0)
        except (TypeError, ValueError):
            return 0

    changes_list = [_int(e, "new_items") + _int(e, "dropped_items") + _int(e, "moved_items") for e in ordered]
    max_changes = max(changes_list) if changes_list else 0
    cards = []
    for e, changes in zip(ordered, changes_list):
        date = str(e.get("date") or "")
        try:
            weekday = datetime.strptime(date, "%Y-%m-%d").strftime("%a")
        except (TypeError, ValueError):
            weekday = ""
        latest_badge = ' <span class="badge">Latest</span>' if latest_date and date == latest_date else ""
        pct = int(round(100.0 * changes / max_changes)) if max_changes else 0
        if changes > 0:
            pct = max(pct, 4)
        gen_short = str(e.get("generated_at") or "")[:16].replace("T", " ") or "-"
        cards.append(
            f'<a class="arch-card" href="{_esc(date)}.html">'
            f'<div class="arch-head"><span class="arch-date">{_esc(date)}</span>'
            f'<span class="arch-week">{_esc(weekday)}</span>{latest_badge}'
            '<span class="arch-go">Open brief →</span></div>'
            '<div class="arch-chips">'
            f'<span class="chip">Platforms <b>{_esc(e.get("platforms_included", "-"))}/{_esc(e.get("platforms_total", "-"))}</b></span>'
            f'<span class="chip">Items <b>{_esc(e.get("items_total", "-"))}</b></span>'
            f'<span class="chip">Cross-platform <b>{_esc(e.get("cross_platform_topics", "-"))}</b></span>'
            f'<span class="chip new">New <b>{_esc(e.get("new_items", "-"))}</b></span>'
            f'<span class="chip drop">Dropped <b>{_esc(e.get("dropped_items", "-"))}</b></span>'
            f'<span class="chip">Persistent <b>{_esc(e.get("persistent_items", "-"))}</b></span>'
            f'<span class="chip">Rising <b>{_esc(e.get("rising_items", "-"))}</b></span>'
            '</div>'
            f'<div class="arch-bar" title="{changes} change(s) vs. the previous snapshot">'
            f'<i style="width:{pct}%"></i></div>'
            f'<div class="arch-foot">Generated {_esc(gen_short)}</div></a>'
        )
    body = "".join(cards) or '<p class="empty">No archive yet.</p>'
    total_items = sum(_int(e, "items_total") for e in ordered)
    total_topics = sum(_int(e, "cross_platform_topics") for e in ordered)
    latest_text = f" · latest {latest_date}" if latest_date else ""
    desc = f"social-hot daily hot topics brief archive — {len(ordered)} issue(s)."
    return (
        "<!DOCTYPE html>\n"
        '<html lang="en">\n<head>\n<meta charset="utf-8">\n'
        '<meta name="viewport" content="width=device-width, initial-scale=1">\n'
        f"<title>Daily Hot Topics Brief · Archive</title>\n"
        f'<meta name="description" content="{_esc(desc)}">\n'
        f"<style>{_BRIEF_CSS}{_ARCHIVE_CSS}</style>\n</head>\n<body>\n<div class=\"wrap\">\n"
        '<header class="top"><p class="eyebrow">social-hot · Archive</p>\n'
        "<h1>Daily Hot Topics Brief · Archive</h1>\n"
        f'<p class="meta">{len(ordered)} issue(s){latest_text} · {total_items} items in total · '
        f'{total_topics} cross-platform topic(s) in total · <a href="../index.html">Open latest →</a></p></header>\n'
        f'<div class="arch-list">{body}</div>\n'
        f'<footer>Generated by social-hot v{_esc(__version__)} · {_esc(now_iso())}</footer>\n'
        "</div>\n</body>\n</html>\n"
    )


def write_brief_html_bundle(out_dir: str, data: Dict[str, Any], *, refresh: int = 0,
                            archive_all: bool = False, directory: Optional[str] = None,
                            top: int = 5, platforms: Optional[List[str]] = None,
                            title: Optional[str] = None,
                            lang: str = "zh") -> Dict[str, Any]:
    """Write index.html plus archive/<date>.html, manifest.json and archive/index.html."""
    out_root = os.path.abspath(os.path.expanduser(out_dir))
    archive_dir = os.path.join(out_root, "archive")
    os.makedirs(archive_dir, exist_ok=True)
    manifest = _load_archive_manifest(archive_dir)

    datas: Dict[str, Dict[str, Any]] = {data["date"]: data}
    if archive_all and directory:
        for date_key in _snapshot_dates(directory, platforms):
            date_display = _format_date_key(date_key)
            if date_display in datas:
                continue
            try:
                datas[date_display] = brief_snapshots(
                    directory, date=date_display, top=top, platforms=platforms, title=title,
                    watch=data.get("watch"))
            except ValueError:
                continue
    for date_display, item_data in datas.items():
        manifest[date_display] = _manifest_entry(item_data)

    dates = sorted({d for d in manifest
                    if os.path.exists(os.path.join(archive_dir, f"{d}.html"))} | set(datas.keys()))
    written_archives: List[str] = []
    for date_display in sorted(datas.keys()):
        # Archive pages are static snapshots of a past date: never auto-refresh them.
        page = render_brief_html(datas[date_display], refresh=0, dates=dates, archive_mode=True, lang=lang)
        path = os.path.join(archive_dir, f"{date_display}.html")
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(page)
        written_archives.append(path)

    root_page = render_brief_html(data, refresh=refresh, dates=dates, archive_mode=False, lang=lang)
    index_path = os.path.join(out_root, "index.html")
    with open(index_path, "w", encoding="utf-8") as fh:
        fh.write(root_page)

    manifest_path = _save_archive_manifest(archive_dir, manifest)
    archive_index = os.path.join(archive_dir, "index.html")
    with open(archive_index, "w", encoding="utf-8") as fh:
        with _LangScope(lang):
            index_html_text = render_archive_index(list(manifest.values()), latest_date=data["date"])
        fh.write(index_html_text)
    return {
        "index": index_path,
        "archive": os.path.join(archive_dir, f"{data['date']}.html"),
        "archives": written_archives,
        "archive_index": archive_index,
        "manifest": manifest_path,
        "dates": dates,
        "html": root_page,
    }


# --------------------------------------------------------------------------- #
# Public API
# --------------------------------------------------------------------------- #

def _effective_workers(workers: Optional[int] = None) -> int:
    """Bound concurrent fetch workers to 1.._MAX_WORKERS (default _DEFAULT_WORKERS)."""
    if workers is None:
        return _DEFAULT_WORKERS
    return max(1, min(_MAX_WORKERS, int(workers)))


def _cache_path(slug: str, limit: int, region: str) -> str:
    base = f"{slug}-{limit}-{(region or 'US').upper()}"
    proxy = proxy_for(slug)
    if proxy:
        # Isolate caches by proxy so switching routes never serves stale results.
        base += "-" + hashlib.sha1(proxy.encode("utf-8")).hexdigest()[:8]
    return os.path.join(_CACHE_DIR, base + ".json")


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
        tmp = path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump(data, fh, ensure_ascii=False)
        os.replace(tmp, path)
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
        "region": region.upper() if slug in REGION_PLATFORMS else None,
        "limit": limit,
        "count": 0,
        "items": [],
        "error": None,
        "error_code": None,
    }
    # Hard per-platform budget: adapters cannot run past this, even when they
    # raise their own request timeout (e.g. xiaohongshu's 20s floor).
    live_probe = bool(getattr(_TLS, "live_probe", False))
    _TLS.deadline = time.monotonic() + max(0.5, float(timeout)) + (0.0 if live_probe else 5.0)
    t_start = time.monotonic()
    try:
        items, backend = ADAPTERS[slug](limit, region, timeout)
    except Exception as exc:  # noqa: BLE001 - report every failure as data
        result["status"] = "failed"
        result["error"] = str(exc)
        result["error_code"] = getattr(exc, "code", None) or "unexpected_error"
        result["latency_ms"] = int(round((time.monotonic() - t_start) * 1000))
        return result
    finally:
        _TLS.deadline = None
    result["latency_ms"] = int(round((time.monotonic() - t_start) * 1000))
    result["items"] = items[:limit]
    result["count"] = len(result["items"])
    result["backend"] = backend
    _write_cache(cache_path, result)
    return result


def fetch_all(*, limit: int = 10, region: str = "US", timeout: float = 15.0,
              platforms: Optional[List[str]] = None, cluster: bool = True,
              workers: Optional[int] = None) -> Dict[str, Any]:
    slugs = fetch_default_slugs() if platforms is None else platforms
    results: Dict[str, Dict[str, Any]] = {}
    if not slugs:
        return {
            "generated_at": now_iso(), "limit": limit,
            "summary": {"total": 0, "ok": 0, "failed": 0},
            "platforms": [],
            "cross_platform": [] if cluster else None,
        }
    max_workers = min(_effective_workers(workers), len(slugs))
    with concurrent.futures.ThreadPoolExecutor(max_workers=max_workers) as pool:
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
    name = platform_name(str(result.get("platform") or ""), None) if _lang_full(None) == "en" else result["name"]
    lines = [f"## {name} `{result['platform']}` — {result['status']} ({result['count']})"]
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
    en = _lang_full(None) == "en"
    s = data["summary"]
    if en:
        lines = [
            "# Social Hot Lists",
            "",
            f"- Generated: {data['generated_at']} | top {data['limit']} per platform | ok {s['ok']}/{s['total']}",
            "",
            "| Platform | Status | Items | Source | Note |",
            "|---|---|---|---|---|",
        ]
    else:
        lines = [
            "# 各平台热榜",
            "",
            f"- 生成时间：{data['generated_at']} | 每平台前 {data['limit']} 条 | 成功 {s['ok']}/{s['total']}",
            "",
            "| 平台 | 状态 | 条数 | 来源 | 说明 |",
            "|---|---|---|---|---|",
        ]
    for r in data["platforms"]:
        p_name = platform_name(r["platform"], "en") if en else r["name"]
        if r["status"] == "ok":
            if en:
                note = "OK (cached)" if r.get("cached") else "OK"
            else:
                note = "OK（缓存）" if r.get("cached") else "OK"
        else:
            note = r.get("error") or ""
            if r.get("error_code"):
                note = f"{r['error_code']}: {note}"
        lines.append(f"| {p_name} `{r['platform']}` | {r['status']} | {r['count']} | "
                     f"{r.get('backend') or '-'} | {note.replace('|', '/')} |")
    lines.append("")
    cross = data.get("cross_platform")
    if cross is not None:
        if cross:
            if en:
                lines.append(f"## Cross-platform topics ({len(cross)} groups — same topic on 2+ platforms)")
                lines.append("")
            else:
                lines.append(f"## 跨平台热议话题（{len(cross)} 组，同一话题出现在 ≥2 个平台）")
                lines.append("")
            for idx, c in enumerate(cross, 1):
                best: Dict[str, Dict[str, Any]] = {}
                for m in c["members"]:
                    best.setdefault(m["platform"], m)
                if en:
                    tags = ", ".join(f"{platform_name(m['platform'], 'en')} #{m['rank']}" for m in best.values())
                    lines.append(f"{idx}. **{c['topic']}** — {c['platform_count']} platforms: {tags}")
                else:
                    tags = "、".join(f"{m['name']} #{m['rank']}" for m in best.values())
                    lines.append(f"{idx}. **{c['topic']}** — {c['platform_count']} 平台：{tags}")
                for m in c["members"]:
                    m_name = platform_name(m["platform"], "en") if en else m["name"]
                    sep = ": " if en else "："
                    line = f"   - {m_name} #{m['rank']}{sep}{m['title']}"
                    if m.get("heat_label"):
                        line += f" ({m['heat_label']})" if en else f"（{m['heat_label']}）"
                    if m.get("url"):
                        line += f" <{m['url']}>"
                    lines.append(line)
        else:
            if en:
                lines.append("## Cross-platform topics")
                lines.append("")
                lines.append("- No topic appeared on 2+ platforms in this fetch.")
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
        lines.append("## Failed platforms" if en else "## 失败平台")
        for r in failed:
            p_name = platform_name(r["platform"], "en") if en else r["name"]
            code = r.get("error_code")
            lines.append(f"- **{p_name}** `{r['platform']}`: {code + ': ' if code else ''}{r.get('error')}")
    return "\n".join(lines).strip() + "\n"


def platforms_md() -> str:
    en = _lang_full(None) == "en"
    if en:
        lines = [
            "# social-hot supported platforms",
            "",
            "| Platform | slug | Path | Note | Credentials |",
            "|---|---|---|---|---|",
        ]
        needs = {
            "youtube": "YOUTUBE_API_KEY (official API; public fallback retired)",
            "reddit": "recommended REDDIT_CLIENT_ID / REDDIT_CLIENT_SECRET (public JSON often 403/429)",
            "threads": "required THREADS_ACCESS_TOKEN",
            "tiktok": "none (TikWM; may 403, proxy recommended)",
            "rss": "custom (--rss-feed / --rss-file / rss-feeds.txt)",
        }
        for slug, _name, kind, _note in PLATFORMS:
            lines.append(f"| {platform_name(slug, 'en')} | `{slug}` | {kind} | "
                         f"{PLATFORM_NOTES_EN.get(slug, '')} | {needs.get(slug, 'none')} |")
        return "\n".join(lines) + "\n"
    lines = [
        "# social-hot 支持平台",
        "",
        "| 平台 | slug | 路径 | 说明 | 所需凭据 |",
        "|---|---|---|---|---|",
    ]
    needs = {
        "youtube": "必需 YOUTUBE_API_KEY（公开 trending 页已下线）",
        "reddit": "推荐 REDDIT_CLIENT_ID/SECRET（公开 hot.json 常 403/429）",
        "threads": "必需 THREADS_ACCESS_TOKEN",
        "tiktok": "无（TikWM，可能 403，建议走代理）",
        "rss": "自定义（--rss-feed / --rss-file / rss-feeds.txt）",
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
            ready = env["YOUTUBE_API_KEY"]
            hint = "official API" if ready else "set YOUTUBE_API_KEY (public trending page retired)"
        elif slug == "reddit":
            ready = True
            hint = ("official OAuth" if (env["REDDIT_CLIENT_ID"] and env["REDDIT_CLIENT_SECRET"])
                    else "public JSON fallback (often 403/429)")
        elif slug == "rss":
            ready = rss_configured()
            hint = "ready" if ready else "set --rss-feed, --rss-file or rss-feeds.txt"
        else:
            ready = True
            hint = "free"
        rows.append({"platform": slug, "name": name, "kind": kind, "ready": bool(ready),
                     "mode": hint, "note": note})
    return {"version": __version__, "env": env, "proxy_rules": dict(_PROXY_RULES),
            "proxy_auto": dict(_PROXY_AUTO), "platforms": rows}


def doctor_live(timeout: float = 10.0, platforms: Optional[List[str]] = None,
                workers: Optional[int] = None) -> Dict[str, Any]:
    """Probe every platform with a real 1-item fetch (cache bypassed) and report latency."""
    slugs = fetch_default_slugs() if platforms is None else platforms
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
            max_workers = min(_effective_workers(workers), len(slugs))
            with concurrent.futures.ThreadPoolExecutor(max_workers=max_workers) as pool:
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
        "proxy_auto": dict(_PROXY_AUTO),
        "summary": {"total": len(ordered), "ok": ok, "failed": len(ordered) - ok},
        "platforms": ordered,
    }


def render_doctor_live_md(data: Dict[str, Any]) -> str:
    en = _lang_full(None) == "en"
    s = data["summary"]
    if en:
        lines = [
            "# social-hot doctor --live",
            "",
            f"- Generated: {data['generated_at']} | per-request timeout {data['timeout']}s | ok {s['ok']}/{s['total']}",
        ]
    else:
        lines = [
            "# social-hot doctor --live",
            "",
            f"- 生成时间：{data['generated_at']} | 单请求超时 {data['timeout']}s | 成功 {s['ok']}/{s['total']}",
        ]
    if data.get("proxy_rules"):
        rules = ", ".join(f"{k}={v or 'direct'}" for k, v in data["proxy_rules"].items())
        lines.append(f"- {'Proxy rules' if en else '代理规则'}：`{rules}`")
    auto = data.get("proxy_auto") or {}
    if auto.get("enabled"):
        detail = auto.get("resolved") or "not detected (direct)"
        if auto.get("source"):
            detail += f" via {auto['source']}"
        lines.append(f"- {'Auto proxy' if en else '自动代理'}：{detail}")
    lines += [
        "",
        "| Platform | Ready | Mode | Live | Latency | Items | Source / Error |" if en else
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
        p_name = platform_name(r["platform"], "en") if en else r["name"]
        lines.append(
            f"| {p_name} `{r['platform']}` | {'yes' if r['ready'] else 'no'} | {r['mode']} | "
            f"{r['status']} | {r['latency_ms']}ms | {r['count']} | {detail.replace('|', '/')} |"
        )
    failures = [r for r in data["platforms"] if r["status"] != "ok"]
    if failures:
        groups: Dict[str, List[str]] = {}
        for r in failures:
            groups.setdefault(r.get("error_code") or "unknown_error", []).append(r["platform"])
        breakdown = "; ".join(
            f"`{code}` ({len(slugs)}): {', '.join(slugs)}"
            for code, slugs in sorted(groups.items(), key=lambda kv: (-len(kv[1]), kv[0]))
        )
        lines += ["", f"- {'Failure breakdown' if en else '失败原因分组'}：{breakdown}"]
    return "\n".join(lines).strip() + "\n"


# --------------------------------------------------------------------------- #
# Scheduling (launchd on macOS, crontab elsewhere)
# --------------------------------------------------------------------------- #

_SCHED_LABELS = {"collect": "com.social-hot.collect", "brief": "com.social-hot.brief"}
_CRON_BEGIN = "# >>> social-hot schedule >>>"
_CRON_END = "# <<< social-hot schedule <<<"


def _parse_hhmm(text: str) -> Tuple[int, int]:
    m = re.match(r"^\s*(\d{1,2}):(\d{2})\s*$", str(text or ""))
    if not m:
        raise ValueError(f"invalid time '{text}', expected HH:MM")
    hour, minute = int(m.group(1)), int(m.group(2))
    if not (0 <= hour <= 23 and 0 <= minute <= 59):
        raise ValueError(f"invalid time '{text}', expected HH:MM (00:00-23:59)")
    return hour, minute


def _parse_times(text: str) -> List[Tuple[int, int]]:
    times: List[Tuple[int, int]] = []
    for part in str(text or "").split(","):
        part = part.strip()
        if not part:
            continue
        item = _parse_hhmm(part)
        if item not in times:
            times.append(item)
    if not times:
        raise ValueError("no fetch times given")
    return sorted(times)


def _cmd_str(cmd: List[str]) -> str:
    return " ".join(shlex.quote(x) for x in cmd)


def build_schedule_spec(*, skill_dir: str, snap_dir: str, brief_dir: str, log_path: str = "",
                        times: str = "09:00,14:00,21:00", brief_time: str = "21:05",
                        limit: int = 10, keep: int = 90, top: int = 5, refresh: int = 300,
                        python: Optional[str] = None, script: Optional[str] = None,
                        proxy: str = "", watch: str = "", watch_packs: Any = None,
                        lang: str = "zh", rss_file: str = "", notify: bool = False,
                        notify_file: str = "", notify_state: str = "",
                        notify_mode: str = "incremental") -> Dict[str, Any]:
    """Describe the recurring jobs: fetch + regenerate HTML page, plus a daily brief refresh."""
    skill = os.path.abspath(os.path.expanduser(skill_dir))
    snap = os.path.abspath(os.path.expanduser(snap_dir))
    brief_out = os.path.abspath(os.path.expanduser(brief_dir))
    log = os.path.abspath(os.path.expanduser(log_path)) if log_path else os.path.join(brief_out, "social-hot-schedule.log")
    py = python or sys.executable or "python3"
    entry = script or "scripts/hot.py"
    fetch_times = _parse_times(times)
    brief_at = _parse_hhmm(brief_time) if str(brief_time or "").strip() else None
    fetch_cmd = [py, "-IB", entry, "fetch", "all", "--limit", str(limit),
                 "--save-dir", snap, "--keep", str(keep), "--format", "markdown",
                 "--audit-log", os.path.join(brief_out, "audit.jsonl")]
    if proxy:
        fetch_cmd += ["--proxy", proxy]
    if rss_file:
        fetch_cmd += ["--rss-file", os.path.abspath(os.path.expanduser(rss_file))]
    watch_keywords = resolve_watch(watch, watch_packs)
    brief_cmd = [py, "-IB", entry, "brief", "--dir", snap, "--top", str(top),
                 "--format", "html", "--output-dir", brief_out]
    if refresh and refresh > 0:
        brief_cmd += ["--refresh", str(refresh)]
    if watch_keywords:
        brief_cmd += ["--watch", ",".join(watch_keywords)]
    if str(lang or "zh").strip().lower().startswith("en"):
        brief_cmd += ["--lang", "en"]
    notify_cmd: Optional[List[str]] = None
    notify_state_path = ""
    if notify:
        notify_state_path = (os.path.abspath(os.path.expanduser(notify_state)) if notify_state
                             else os.path.join(brief_out, ".notify-state.json"))
        notify_cmd = [py, "-IB", entry, "notify", "--dir", snap, "--top", str(top),
                      "--state", notify_state_path, "--mode", notify_mode or "incremental"]
        if watch_keywords:
            notify_cmd += ["--watch", ",".join(watch_keywords)]
        if notify_file:
            notify_cmd += ["--webhook-file", os.path.abspath(os.path.expanduser(notify_file))]
        if proxy:
            notify_cmd += ["--proxy", proxy]
        if str(lang or "zh").strip().lower().startswith("en"):
            notify_cmd += ["--lang", "en"]
    return {
        "skill_dir": skill, "snap_dir": snap, "brief_dir": brief_out, "log": log,
        "python": py, "fetch_times": fetch_times, "brief_time": brief_at,
        "limit": limit, "keep": keep, "top": top, "refresh": refresh, "proxy": proxy,
        "fetch_cmd": fetch_cmd, "brief_cmd": brief_cmd, "notify_cmd": notify_cmd,
        "notify_state": notify_state_path or None,
        "page": os.path.join(brief_out, "index.html"),
    }


def _fetch_shell(spec: Dict[str, Any]) -> str:
    return "cd " + shlex.quote(spec["skill_dir"]) + " && " + _cmd_str(spec["fetch_cmd"])


def _brief_shell(spec: Dict[str, Any]) -> str:
    return "cd " + shlex.quote(spec["skill_dir"]) + " && " + _cmd_str(spec["brief_cmd"])


def _collect_shell(spec: Dict[str, Any]) -> str:
    cmd = _fetch_shell(spec) + " && " + _cmd_str(spec["brief_cmd"])
    if spec.get("notify_cmd"):
        cmd += " && " + _cmd_str(spec["notify_cmd"])
    return cmd


def cron_block(spec: Dict[str, Any]) -> str:
    lines = [_CRON_BEGIN]
    by_minute: Dict[int, List[int]] = {}
    for hour, minute in spec["fetch_times"]:
        by_minute.setdefault(minute, []).append(hour)
    for minute in sorted(by_minute):
        hours = ",".join(str(h) for h in sorted(set(by_minute[minute])))
        lines.append(
            f"{minute} {hours} * * * {_collect_shell(spec)} >> {shlex.quote(spec['log'])} 2>&1"
        )
    if spec["brief_time"]:
        hour, minute = spec["brief_time"]
        lines.append(
            f"{minute} {hour} * * * {_brief_shell(spec)} >> {shlex.quote(spec['log'])} 2>&1"
        )
    lines.append(_CRON_END)
    return "\n".join(lines)


def _read_crontab() -> str:
    proc = subprocess.run(["crontab", "-l"], capture_output=True, text=True)
    if proc.returncode != 0:
        return ""
    return proc.stdout


def _write_crontab(text: str) -> None:
    proc = subprocess.run(["crontab", "-"], input=text, capture_output=True, text=True)
    if proc.returncode != 0:
        raise RuntimeError(proc.stderr.strip() or "crontab update failed")


def _strip_cron_block(text: str) -> str:
    kept: List[str] = []
    inside = False
    for line in text.splitlines():
        if line.strip() == _CRON_BEGIN:
            inside = True
            continue
        if line.strip() == _CRON_END:
            inside = False
            continue
        if not inside:
            kept.append(line)
    while kept and not kept[-1].strip():
        kept.pop()
    return "\n".join(kept)


def install_cron(spec: Dict[str, Any], dry_run: bool = False) -> Dict[str, Any]:
    block = cron_block(spec)
    if dry_run:
        return {"backend": "cron", "installed": False, "dry_run": True, "block": block,
                "page": spec["page"], "log": spec["log"]}
    current = _read_crontab()
    kept = _strip_cron_block(current)
    new_text = (kept + "\n\n" if kept else "") + block + "\n"
    _write_crontab(new_text)
    return {"backend": "cron", "installed": True, "dry_run": False, "block": block,
            "page": spec["page"], "log": spec["log"]}


def _launch_agents_dir() -> str:
    return os.path.expanduser("~/Library/LaunchAgents")


def launchd_plists(spec: Dict[str, Any]) -> Dict[str, Dict[str, Any]]:
    plists: Dict[str, Dict[str, Any]] = {
        "collect": {
            "Label": _SCHED_LABELS["collect"],
            "ProgramArguments": ["/bin/sh", "-c", _collect_shell(spec)],
            "WorkingDirectory": spec["skill_dir"],
            "StartCalendarInterval": [{"Hour": h, "Minute": m} for h, m in spec["fetch_times"]],
            "StandardOutPath": spec["log"],
            "StandardErrorPath": spec["log"],
            "RunAtLoad": False,
        }
    }
    if spec["brief_time"]:
        hour, minute = spec["brief_time"]
        plists["brief"] = {
            "Label": _SCHED_LABELS["brief"],
            "ProgramArguments": ["/bin/sh", "-c", _brief_shell(spec)],
            "WorkingDirectory": spec["skill_dir"],
            "StartCalendarInterval": [{"Hour": hour, "Minute": minute}],
            "StandardOutPath": spec["log"],
            "StandardErrorPath": spec["log"],
            "RunAtLoad": False,
        }
    return plists


def _launchd_target(label: str) -> str:
    return f"gui/{os.getuid()}/{label}"


def _launchd_loaded(label: str) -> bool:
    if not shutil.which("launchctl"):
        return False
    proc = subprocess.run(["launchctl", "print", _launchd_target(label)], capture_output=True, text=True)
    return proc.returncode == 0


def install_launchd(spec: Dict[str, Any], dry_run: bool = False) -> Dict[str, Any]:
    plists = launchd_plists(spec)
    folder = _launch_agents_dir()
    paths = {key: os.path.join(folder, _SCHED_LABELS[key] + ".plist") for key in plists}
    if dry_run:
        preview = {paths[key]: plistlib.dumps(plists[key]).decode("utf-8") for key in plists}
        return {"backend": "launchd", "installed": False, "dry_run": True, "plists": preview,
                "page": spec["page"], "log": spec["log"]}
    if not shutil.which("launchctl"):
        raise RuntimeError("launchctl not found (launchd backend requires macOS)")
    os.makedirs(folder, exist_ok=True)
    for key, data in plists.items():
        with open(paths[key], "wb") as fh:
            plistlib.dump(data, fh)
    loaded: List[str] = []
    for key, label in _SCHED_LABELS.items():
        if key not in plists:
            stale = os.path.join(folder, label + ".plist")
            subprocess.run(["launchctl", "bootout", _launchd_target(label)], capture_output=True)
            if os.path.exists(stale):
                os.remove(stale)
            continue
        subprocess.run(["launchctl", "bootout", _launchd_target(label)], capture_output=True)
        proc = subprocess.run(["launchctl", "bootstrap", f"gui/{os.getuid()}", paths[key]],
                              capture_output=True, text=True)
        if proc.returncode != 0 or not _launchd_loaded(label):
            subprocess.run(["launchctl", "load", "-w", paths[key]], capture_output=True, text=True)
        if not _launchd_loaded(label):
            raise RuntimeError(
                f"wrote {paths[key]} but launchctl could not load it "
                f"({proc.stderr.strip() or 'bootstrap failed'}). "
                f"Run this in a normal Terminal session: launchctl bootstrap gui/$(id -u) {shlex.quote(paths[key])}"
            )
        loaded.append(paths[key])
    return {"backend": "launchd", "installed": True, "dry_run": False, "plists": paths,
            "page": spec["page"], "log": spec["log"]}


def uninstall_launchd(dry_run: bool = False) -> Dict[str, Any]:
    folder = _launch_agents_dir()
    removed: List[str] = []
    if not dry_run:
        for label in _SCHED_LABELS.values():
            path = os.path.join(folder, label + ".plist")
            subprocess.run(["launchctl", "bootout", _launchd_target(label)], capture_output=True)
            if os.path.exists(path):
                os.remove(path)
                removed.append(path)
    return {"backend": "launchd", "removed": removed, "dry_run": dry_run}


def launchd_status() -> Dict[str, Any]:
    folder = _launch_agents_dir()
    rows = []
    for key, label in _SCHED_LABELS.items():
        path = os.path.join(folder, label + ".plist")
        rows.append({"job": key, "label": label, "plist": path,
                     "exists": os.path.exists(path), "loaded": _launchd_loaded(label)})
    return {"backend": "launchd", "jobs": rows}


def cron_status() -> Dict[str, Any]:
    text = _read_crontab()
    installed = _CRON_BEGIN in text
    lines: List[str] = []
    if installed:
        inside = False
        for line in text.splitlines():
            if line.strip() == _CRON_BEGIN:
                inside = True
                continue
            if line.strip() == _CRON_END:
                inside = False
                continue
            if inside and line.strip():
                lines.append(line)
    return {"backend": "cron", "installed": installed, "lines": lines}


def resolve_backend(name: str) -> str:
    name = (name or "auto").lower()
    if name in ("launchd", "cron"):
        return name
    if sys.platform == "darwin" and shutil.which("launchctl"):
        return "launchd"
    return "cron"


def run_schedule(action: str, *, skill_dir: str, snap_dir: str, brief_dir: str, log_path: str = "",
                 times: str = "09:00,14:00,21:00", brief_time: str = "21:05", limit: int = 10,
                 keep: int = 90, top: int = 5, refresh: int = 300, backend: str = "auto",
                 python: str = "", dry_run: bool = False, proxy: str = "",
                 watch: str = "", watch_packs: Any = None, lang: str = "zh",
                 rss_file: str = "", notify: bool = False, notify_file: str = "",
                 notify_mode: str = "incremental") -> Tuple[int, str]:
    chosen = resolve_backend(backend)
    try:
        if action == "status":
            if chosen == "launchd":
                st = launchd_status()
                lines = ["backend: launchd"]
                for row in st["jobs"]:
                    lines.append(f"- {row['label']}: plist={'yes' if row['exists'] else 'no'} "
                                 f"loaded={'yes' if row['loaded'] else 'no'} ({row['plist']})")
                return 0, "\n".join(lines) + "\n"
            st = cron_status()
            lines = ["backend: cron", f"installed: {'yes' if st['installed'] else 'no'}"]
            lines += ["  " + line for line in st["lines"]]
            return 0, "\n".join(lines) + "\n"

        if action == "uninstall":
            if chosen == "launchd":
                res = uninstall_launchd(dry_run=dry_run)
                return 0, f"launchd schedule removed: {len(res['removed'])} plist(s)\n"
            removed = False
            if not dry_run:
                text = _read_crontab()
                removed = _CRON_BEGIN in text
                if removed:
                    kept = _strip_cron_block(text)
                    _write_crontab(kept + ("\n" if kept else ""))
            return 0, f"cron schedule {'removed' if removed else 'not installed'}\n"

        skill_abs = os.path.abspath(os.path.expanduser(skill_dir))
        if notify:
            if notify_file:
                nf = os.path.abspath(os.path.expanduser(notify_file))
                if not os.path.isfile(nf):
                    return 2, f"schedule install failed: webhook file not found: {nf}\n"
            else:
                candidates = [os.path.join(skill_abs, "notify-webhooks.txt")] + [
                    os.path.abspath(os.path.expanduser(p)) for p in _NOTIFY_DEFAULT_FILES[1:]]
                if not any(os.path.isfile(p) for p in candidates):
                    return 2, ("schedule install --notify needs a webhook list: pass "
                               "--notify-webhook-file FILE or create "
                               "~/.config/social-hot/notify-webhooks.txt\n")
        script_arg = None
        if not os.path.exists(os.path.join(skill_abs, "scripts", "hot.py")):
            script_arg = os.path.abspath(__file__)
        spec = build_schedule_spec(skill_dir=skill_dir, snap_dir=snap_dir, brief_dir=brief_dir,
                                   log_path=log_path, times=times, brief_time=brief_time,
                                   limit=limit, keep=keep, top=top, refresh=refresh,
                                   python=python or None, script=script_arg, proxy=proxy,
                                   watch=watch, watch_packs=watch_packs, lang=lang,
                                   rss_file=rss_file, notify=notify, notify_file=notify_file,
                                   notify_mode=notify_mode)
        if chosen == "launchd":
            res = install_launchd(spec, dry_run=dry_run)
            lines = ["backend: launchd" + (" (dry-run)" if dry_run else "")]
            if dry_run:
                for path, content in res["plists"].items():
                    lines += ["", f"# {path}", content.rstrip()]
            else:
                for path in res["plists"].values():
                    lines.append(f"- loaded {path}")
            lines += ["", f"collect: {_collect_shell(spec)}", f"brief: {_brief_shell(spec)}"]
            if spec.get("notify_cmd"):
                lines.append(f"notify: {_cmd_str(spec['notify_cmd'])}")
            lines += [f"log: {spec['log']}", f"page: {spec['page']}"]
            return 0, "\n".join(lines) + "\n"
        res = install_cron(spec, dry_run=dry_run)
        lines = ["backend: cron" + (" (dry-run)" if dry_run else ""), res["block"]]
        if spec.get("notify_cmd"):
            lines.append(f"notify: {_cmd_str(spec['notify_cmd'])}")
        lines += [f"log: {spec['log']}", f"page: {spec['page']}"]
        return 0, "\n".join(lines) + "\n"
    except (ValueError, RuntimeError, OSError) as exc:
        return 2, f"schedule {action} failed: {exc}\n"


# --------------------------------------------------------------------------- #
# Webhook notifications (notify)
# --------------------------------------------------------------------------- #

_NOTIFY_DEFAULT_FILES = (
    os.path.join(".", "notify-webhooks.txt"),
    os.path.join(os.path.expanduser("~"), ".config", "social-hot", "notify-webhooks.txt"),
)
# Channel catalog: the single source of truth for kind detection, payload budgets,
# proxy scope, docs and `notify --channels`. Credentials / target ids are passed as
# query parameters of the webhook URL (token / access_token / to / roomId ...).
WEBHOOK_CHANNELS: List[Dict[str, Any]] = [
    # --- domestic group bots -------------------------------------------------
    {"kind": "wecom", "name": "企业微信群机器人", "name_en": "WeCom group bot", "group": "cn",
     "url": "https://qyapi.weixin.qq.com/cgi-bin/webhook/send?key=<KEY>",
     "note": "Markdown 消息，按域名自动识别", "note_en": "Markdown message, auto-detected",
     "proxy": "cn", "limit": 3800, "unit": "bytes", "dialect": "md"},
    {"kind": "feishu", "name": "飞书 / Lark 群机器人", "name_en": "Feishu / Lark group bot", "group": "cn",
     "url": "https://open.feishu.cn/open-apis/bot/v2/hook/<TOKEN>",
     "note": "富文本 post，长链接显示为可点击标题", "note_en": "Rich-text post with clickable titles",
     "proxy": "cn", "limit": 3800, "unit": "chars", "dialect": "post"},
    {"kind": "dingtalk", "name": "钉钉群机器人", "name_en": "DingTalk group bot", "group": "cn",
     "url": "https://oapi.dingtalk.com/robot/send?access_token=<TOKEN>",
     "note": "Markdown；开了自定义关键词时建议设为「热点」",
     "note_en": "Markdown; if keyword security is on, use 热点",
     "proxy": "cn", "limit": 16000, "unit": "chars", "dialect": "md"},
    {"kind": "bark", "name": "Bark（iOS）", "name_en": "Bark (iOS)", "group": "cn",
     "url": "https://api.day.app/<KEY>",
     "note": "JSON 推送，点击跳转简报页，900 字符", "note_en": "JSON push with click-through, 900 chars",
     "proxy": "cn", "limit": 900, "unit": "chars", "dialect": "plain"},
    # --- overseas IM & team chat --------------------------------------------
    {"kind": "slack", "name": "Slack", "name_en": "Slack", "group": "intl",
     "url": "https://hooks.slack.com/services/<T>/<B>/<X>",
     "note": "Incoming Webhook（mrkdwn）", "note_en": "Incoming webhook (mrkdwn)",
     "proxy": "intl", "limit": 3800, "unit": "chars", "dialect": "slack"},
    {"kind": "discord", "name": "Discord", "name_en": "Discord", "group": "intl",
     "url": "https://discord.com/api/webhooks/<ID>/<TOKEN>",
     "note": "Webhook，已关闭 @everyone 等提及，1900 字符", "note_en": "Webhook, mentions disabled, 1900 chars",
     "proxy": "intl", "limit": 1900, "unit": "chars", "dialect": "md"},
    {"kind": "telegram", "name": "Telegram", "name_en": "Telegram", "group": "intl",
     "url": "https://api.telegram.org/bot<TOKEN>/sendMessage?chat_id=<CHAT_ID>",
     "note": "Bot API，HTML 链接，URL 必须带 chat_id", "note_en": "Bot API, HTML links, chat_id required",
     "proxy": "intl", "limit": 3800, "unit": "chars", "dialect": "telegram"},
    {"kind": "whatsapp", "name": "WhatsApp（Cloud API）", "name_en": "WhatsApp (Cloud API)", "group": "intl",
     "url": "https://graph.facebook.com/v21.0/<PHONE_NUMBER_ID>/messages?access_token=<TOKEN>&to=<PHONE>",
     "note": "需 to 与 access_token；24 小时窗口内可发自由文本，否则需模板",
     "note_en": "Needs to + access_token; free-form text only inside the 24h window (templates otherwise)",
     "proxy": "intl", "limit": 3800, "unit": "chars", "dialect": "plain"},
    {"kind": "line", "name": "LINE（Messaging API）", "name_en": "LINE (Messaging API)", "group": "intl",
     "url": "https://api.line.me/v2/bot/message/push?to=<USER_OR_GROUP_ID>&token=<CHANNEL_TOKEN>",
     "note": "需 to 与 token（频道访问令牌）", "note_en": "Needs to + token (channel access token)",
     "proxy": "intl", "limit": 4500, "unit": "chars", "dialect": "plain"},
    {"kind": "viber", "name": "Viber（REST Bot）", "name_en": "Viber (REST Bot API)", "group": "intl",
     "url": "https://chatapi.viber.com/pa/send_message?token=<AUTH_TOKEN>&receiver=<USER_ID>",
     "note": "需 token 与 receiver", "note_en": "Needs token + receiver",
     "proxy": "intl", "limit": 3800, "unit": "chars", "dialect": "plain"},
    {"kind": "signal", "name": "Signal（signal-cli-rest-api）", "name_en": "Signal (signal-cli-rest-api)", "group": "intl",
     "url": "http://127.0.0.1:8080/v2/send?number=%2B15550001111&recipients=%2B16660002222",
     "note": "自建桥接服务，需显式写 kind；recipients 逗号分隔", "note_en": "Self-hosted bridge, explicit kind; recipients comma-separated",
     "proxy": "", "limit": 3800, "unit": "chars", "dialect": "plain"},
    {"kind": "matrix", "name": "Matrix / Element", "name_en": "Matrix / Element", "group": "intl",
     "url": "https://matrix.example.org/_matrix/client/v3/rooms/<ROOM_ID>/send/m.room.message?access_token=<TOKEN>",
     "note": "自动生成 txnId，HTML 渲染，按 /_matrix/ 路径自动识别", "note_en": "Auto txnId, HTML formatting, detected by /_matrix/ path",
     "proxy": "intl", "limit": 3800, "unit": "chars", "dialect": "telegram"},
    {"kind": "teams", "name": "Microsoft Teams", "name_en": "Microsoft Teams", "group": "intl",
     "url": "https://<env>.logic.azure.com/workflows/<ID>/triggers/manual/paths/invoke?...&sig=<SIG>",
     "note": "Workflows 传入 Webhook（Adaptive Card）；旧版 webhook.office.com 自动改用 MessageCard",
     "note_en": "Workflows incoming webhook (Adaptive Card); legacy webhook.office.com falls back to MessageCard",
     "proxy": "intl", "limit": 16000, "unit": "chars", "dialect": "md"},
    {"kind": "googlechat", "name": "Google Chat", "name_en": "Google Chat", "group": "intl",
     "url": "https://chat.googleapis.com/v1/spaces/<SPACE>/messages?key=<KEY>&token=<TOKEN>",
     "note": "卡片消息（HTML 文本），链接可点击", "note_en": "Card message with HTML text and clickable links",
     "proxy": "intl", "limit": 3600, "unit": "chars", "dialect": "telegram"},
    {"kind": "webex", "name": "Cisco Webex", "name_en": "Cisco Webex", "group": "intl",
     "url": "https://webexapis.com/v1/messages?roomId=<ROOM_ID>&token=<BOT_TOKEN>",
     "note": "需 roomId（或 toPersonEmail）与 token，Markdown", "note_en": "Needs roomId (or toPersonEmail) + token, Markdown",
     "proxy": "intl", "limit": 3800, "unit": "chars", "dialect": "md"},
    {"kind": "mattermost", "name": "Mattermost", "name_en": "Mattermost", "group": "intl",
     "url": "https://mattermost.example.com/hooks/<HOOK_ID>",
     "note": "Incoming Webhook，Markdown；自建域名需显式写 kind", "note_en": "Incoming webhook, Markdown; explicit kind for self-hosted hosts",
     "proxy": "", "limit": 16000, "unit": "chars", "dialect": "md"},
    {"kind": "rocketchat", "name": "Rocket.Chat", "name_en": "Rocket.Chat", "group": "intl",
     "url": "https://rocket.example.com/hooks/<HOOK_ID>",
     "note": "Incoming Webhook，Markdown；自建域名需显式写 kind", "note_en": "Incoming webhook, Markdown; explicit kind for self-hosted hosts",
     "proxy": "", "limit": 16000, "unit": "chars", "dialect": "md"},
    # --- self-hosted / personal push ----------------------------------------
    {"kind": "ntfy", "name": "ntfy", "name_en": "ntfy", "group": "push",
     "url": "https://ntfy.sh/<topic>",
     "note": "纯文本 + Click 头跳转简报页", "note_en": "Plain text with Click header",
     "proxy": "intl", "limit": 3500, "unit": "bytes", "dialect": "plain"},
    {"kind": "pushover", "name": "Pushover", "name_en": "Pushover", "group": "push",
     "url": "https://api.pushover.net/1/messages.json?token=<APP_TOKEN>&user=<USER_KEY>",
     "note": "个人推送（iOS / Android / 桌面），900 字符", "note_en": "Personal push (iOS/Android/desktop), 900 chars",
     "proxy": "intl", "limit": 900, "unit": "chars", "dialect": "plain"},
    {"kind": "gotify", "name": "Gotify", "name_en": "Gotify", "group": "push",
     "url": "https://gotify.example.com/message?token=<APP_TOKEN>",
     "note": "自建推送服务，Markdown；需显式写 kind", "note_en": "Self-hosted push, Markdown; explicit kind",
     "proxy": "", "limit": 16000, "unit": "chars", "dialect": "md"},
    # --- generic ------------------------------------------------------------
    {"kind": "json", "name": "通用 Webhook", "name_en": "Generic JSON webhook", "group": "generic",
     "url": "https://example.com/hook",
     "note": "POST JSON：source / version / title / text / date / generated_at",
     "note_en": "POST JSON with source / version / title / text / date / generated_at",
     "proxy": "", "limit": 20000, "unit": "chars", "dialect": "md"},
]
WEBHOOK_KINDS = tuple(c["kind"] for c in WEBHOOK_CHANNELS)
WEBHOOK_KIND_LABELS = {c["kind"]: c["name_en"] for c in WEBHOOK_CHANNELS}
_NOTIFY_GROUPS = (
    ("cn", "国内群机器人与推送", "China group bots & push"),
    ("intl", "海外 IM 与团队协作", "Overseas IM & team chat"),
    ("push", "自建 / 个人推送服务", "Self-hosted & personal push"),
    ("generic", "通用 Webhook", "Generic webhook"),
)
# Which proxy scope a channel follows under --proxy rules ("cn" / "intl" / all).
_NOTIFY_PROXY_SCOPE = {c["kind"]: c["proxy"] for c in WEBHOOK_CHANNELS if c.get("proxy")}
# Conservative payload budgets per channel: (limit, "bytes" | "chars").
_NOTIFY_LIMITS = {c["kind"]: (c["limit"], c["unit"]) for c in WEBHOOK_CHANNELS}
_NOTIFY_DIALECT = {c["kind"]: c["dialect"] for c in WEBHOOK_CHANNELS}
_NOTIFY_STATE_MAX_KEYS = 5000
# Channel kinds are valid scopes too, e.g. --proxy "slack=direct,matrix=http://127.0.0.1:7890".
_PROXY_SCOPES |= set(WEBHOOK_KINDS)


def _mask_url(url: str) -> str:
    """Hide webhook path/token so secrets never reach logs or terminal output."""
    try:
        parts = urllib.parse.urlsplit(str(url or ""))
        host = parts.hostname or "?"
        if parts.port:
            host = f"{host}:{parts.port}"
        return f"{parts.scheme}://{host}/***"
    except ValueError:
        return "***"


def _webhook_query(url: str) -> Dict[str, str]:
    """Query parameters of a webhook URL as a plain dict (last value wins)."""
    try:
        params = urllib.parse.parse_qs(urllib.parse.urlsplit(str(url or "")).query, keep_blank_values=True)
    except ValueError:
        return {}
    return {k: v[-1] for k, v in params.items() if v}


def _webhook_strip_query(url: str, *names: str) -> str:
    """Remove credential / target parameters from a URL (they move to headers or the body)."""
    parts = urllib.parse.urlsplit(str(url or ""))
    pairs = [(k, v) for k, v in urllib.parse.parse_qsl(parts.query, keep_blank_values=True) if k not in names]
    return urllib.parse.urlunsplit((parts.scheme, parts.netloc, parts.path, urllib.parse.urlencode(pairs), parts.fragment))


def detect_webhook_kind(url: str) -> str:
    """Guess the webhook provider from the URL host/path; unknown hosts use generic JSON."""
    try:
        parts = urllib.parse.urlsplit(str(url or ""))
        host = (parts.hostname or "").lower()
        path = parts.path or ""
    except ValueError:
        host, path = "", ""
    if host == "qyapi.weixin.qq.com":
        return "wecom"
    if host in ("open.feishu.cn", "open.larksuite.com"):
        return "feishu"
    if host == "oapi.dingtalk.com":
        return "dingtalk"
    if host == "hooks.slack.com" or host.endswith(".slack.com"):
        return "slack"
    if host in ("discord.com", "discordapp.com", "ptb.discord.com", "canary.discord.com"):
        return "discord"
    if host == "api.telegram.org":
        return "telegram"
    if host == "ntfy.sh" or host.endswith(".ntfy.sh"):
        return "ntfy"
    if host in ("api.day.app", "day.app"):
        return "bark"
    if host == "graph.facebook.com" and "/messages" in path:
        return "whatsapp"
    if host == "api.line.me":
        return "line"
    if host == "chatapi.viber.com":
        return "viber"
    if "/_matrix/client" in path:
        return "matrix"
    if host.endswith(".logic.azure.com") or host.endswith(".webhook.office.com") or (
            host == "outlook.office.com" and path.startswith("/webhook")):
        return "teams"
    if host == "chat.googleapis.com":
        return "googlechat"
    if host == "webexapis.com":
        return "webex"
    if host == "api.pushover.net":
        return "pushover"
    return "json"


def _validate_webhook_params(kind: str, url: str) -> None:
    """Fail early with a helpful message when a channel URL misses its required parameters."""
    q = _webhook_query(url)
    path = urllib.parse.urlsplit(url).path or ""
    token = q.get("token") or q.get("access_token")
    if kind == "telegram" and not q.get("chat_id"):
        raise ValueError("telegram webhook URL must include chat_id=<id> in the query string")
    if kind == "whatsapp" and not (q.get("to") and token):
        raise ValueError("whatsapp webhook URL must include to=<phone> and access_token=<token> in the query string")
    if kind == "line" and not (q.get("to") and token):
        raise ValueError("line webhook URL must include to=<user/group id> and token=<channel access token> in the query string")
    if kind == "viber" and not (q.get("receiver") and (q.get("token") or q.get("auth_token"))):
        raise ValueError("viber webhook URL must include receiver=<user id> and token=<auth token> in the query string")
    if kind == "signal" and not (q.get("number") and q.get("recipients")):
        raise ValueError("signal webhook URL must include number=<sender> and recipients=<phone[,phone]> in the query string")
    if kind == "matrix" and not ("/_matrix/" in path and "/rooms/" in path and token):
        raise ValueError("matrix webhook URL must look like https://<homeserver>/_matrix/client/v3/rooms/<roomId>/send/m.room.message?access_token=<token>")
    if kind == "webex" and not (token and any(q.get(k) for k in ("roomId", "toPersonEmail", "toPersonId"))):
        raise ValueError("webex webhook URL must include roomId=<id> (or toPersonEmail=) and token=<bot token> in the query string")
    if kind == "pushover" and not (q.get("token") and q.get("user")):
        raise ValueError("pushover webhook URL must include token=<app token> and user=<user key> in the query string")
    if kind == "gotify" and not q.get("token"):
        raise ValueError("gotify webhook URL must include token=<app token> in the query string")


def _parse_webhook_entry(line: Any) -> Optional[Tuple[str, str]]:
    """Parse one webhook spec: ``URL`` or ``kind | URL``. Returns (kind, url) or None."""
    text = str(line or "").strip()
    if not text or text.startswith("#"):
        return None
    kind = ""
    if "|" in text:
        left, right = text.split("|", 1)
        kind = left.strip().lower()
        url = right.strip()
    else:
        url = text
    if not url.lower().startswith(("http://", "https://")):
        raise ValueError("webhook must be an http(s) URL")
    if kind and kind not in WEBHOOK_KINDS:
        raise ValueError(f"unknown webhook kind '{kind}' (choose from: {', '.join(WEBHOOK_KINDS)})")
    kind = kind or detect_webhook_kind(url)
    _validate_webhook_params(kind, url)
    return kind, url


def _parse_webhook_lines(text: Any, raise_errors: bool = True) -> List[Tuple[str, str]]:
    out: List[Tuple[str, str]] = []
    for line in str(text or "").splitlines():
        try:
            entry = _parse_webhook_entry(line)
        except ValueError:
            if raise_errors:
                raise
            continue
        if entry:
            out.append(entry)
    return out


def resolve_webhooks(webhooks: Any = None, file_path: Optional[str] = None,
                     raise_errors: bool = True) -> List[Dict[str, str]]:
    """Resolve webhook targets: CLI specs -> file -> env -> default files.

    Each target is ``{"kind", "url", "target"}`` where ``target`` is the masked URL
    that is safe to print or log.
    """
    entries: List[Tuple[str, str]] = []
    specs = [str(x).strip() for x in (webhooks or []) if str(x).strip()]
    for raw in specs:
        try:
            entry = _parse_webhook_entry(raw)
        except ValueError:
            if raise_errors:
                raise
            entry = None
        if entry:
            entries.append(entry)
    file_path = str(file_path or "").strip()
    if file_path:
        path = os.path.abspath(os.path.expanduser(file_path))
        try:
            with open(path, "r", encoding="utf-8") as fh:
                entries.extend(_parse_webhook_lines(fh.read(), raise_errors=raise_errors))
        except OSError as exc:
            if raise_errors:
                raise ValueError(f"webhook file not found: {path}") from exc
    elif not specs:
        env_raw = (os.environ.get("SOCIAL_HOT_WEBHOOKS") or "").strip()
        if env_raw:
            entries.extend(_parse_webhook_lines(env_raw.replace(",", "\n"), raise_errors=raise_errors))
        else:
            for candidate in _NOTIFY_DEFAULT_FILES:
                path = os.path.abspath(os.path.expanduser(candidate))
                if os.path.isfile(path):
                    try:
                        with open(path, "r", encoding="utf-8") as fh:
                            entries.extend(_parse_webhook_lines(fh.read(), raise_errors=raise_errors))
                    except OSError:
                        pass
                    break
    out: List[Dict[str, str]] = []
    seen = set()
    for kind, url in entries:
        if (kind, url) in seen:
            continue
        seen.add((kind, url))
        out.append({"kind": kind, "url": url, "target": _mask_url(url)})
    return out


def _notify_proxy(kind: str) -> Optional[str]:
    """Proxy for a webhook channel: per-kind rule > its group rule (cn/intl) > the 'all' rule."""
    if not _PROXY_RULES:
        return None
    if kind in _PROXY_RULES:
        return _PROXY_RULES[kind]
    scope = _NOTIFY_PROXY_SCOPE.get(kind)
    if scope and scope in _PROXY_RULES:
        return _PROXY_RULES[scope]
    return _PROXY_RULES.get("all")


def _post_webhook(url: str, payload: Optional[Dict[str, Any]] = None, *,
                  method: str = "POST", headers: Optional[Dict[str, str]] = None,
                  raw_body: Optional[bytes] = None, proxy: Optional[str] = None,
                  timeout: float = 10.0) -> Tuple[int, str]:
    """Send one webhook request (POST, or PUT for Matrix). Returns (http_status, response_text);
    never logs the URL."""
    hdrs = {"User-Agent": UA}
    if headers:
        hdrs.update({k: v for k, v in headers.items() if v is not None})
    data = raw_body
    if payload is not None:
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        hdrs.setdefault("Content-Type", "application/json; charset=utf-8")
    req = urllib.request.Request(url, data=data, headers=hdrs, method=method or "POST")
    ctx = ssl.create_default_context()
    if proxy:
        handler = urllib.request.ProxyHandler({"http": proxy, "https": proxy})
    else:
        handler = urllib.request.ProxyHandler({})
    opener = urllib.request.build_opener(handler, urllib.request.HTTPSHandler(context=ctx))
    try:
        with opener.open(req, timeout=timeout) as resp:
            return int(resp.status), resp.read(4096).decode("utf-8", errors="replace")
    except urllib.error.HTTPError as exc:
        try:
            body = exc.read(2048).decode("utf-8", errors="replace")
        except Exception:
            body = ""
        return int(exc.code), body


def _webhook_outcome(kind: str, status: int, text: str) -> Tuple[bool, Optional[str]]:
    """Interpret a webhook HTTP response. Returns (ok, error_text_without_secrets)."""
    raw = (text or "").strip()
    body: Any = None
    if raw:
        try:
            body = json.loads(raw)
        except ValueError:
            body = None
    if not (200 <= status < 300):
        detail = ""
        if isinstance(body, dict):
            err = body.get("error")
            if isinstance(err, dict):
                detail = str(err.get("message") or err.get("code") or "")
            elif isinstance(err, str) and err:
                detail = err
            if not detail:
                detail = str(body.get("errmsg") or body.get("msg") or body.get("description")
                             or body.get("message") or body.get("errors") or "")
        elif raw:
            detail = raw
        detail = re.sub(r"https?://\S+", "[url]", detail).replace("\n", " ")[:120]
        return False, f"http_{status}" + (f": {detail}" if detail else "")
    if isinstance(body, dict):
        if kind in ("wecom", "dingtalk"):
            code = body.get("errcode")
            if code not in (None, 0):
                return False, f"errcode {code}: {str(body.get('errmsg') or '')[:120]}"
        elif kind == "feishu":
            code = body.get("code", body.get("StatusCode"))
            if code not in (None, 0):
                return False, f"code {code}: {str(body.get('msg') or body.get('StatusMessage') or '')[:120]}"
        elif kind == "telegram" and body.get("ok") is False:
            return False, f"telegram error: {str(body.get('description') or '')[:120]}"
        elif kind == "bark":
            code = body.get("code")
            if code not in (None, 200):
                return False, f"code {code}: {str(body.get('message') or '')[:120]}"
        elif kind == "viber":
            code = body.get("status")
            if code not in (None, 0):
                return False, f"status {code}: {str(body.get('status_message') or '')[:120]}"
        elif kind == "pushover":
            if body.get("status") == 0:
                errs = body.get("errors") or []
                detail = "; ".join(str(x) for x in errs) if isinstance(errs, list) else str(errs)
                return False, f"pushover error: {detail[:120]}"
        elif kind in ("whatsapp", "googlechat", "webex", "line"):
            err = body.get("error")
            if isinstance(err, dict):
                return False, f"error {err.get('code', '')}: {str(err.get('message') or '')[:120]}".strip()
            if isinstance(err, str) and err:
                return False, f"error: {err[:120]}"
        elif kind == "matrix" and body.get("errcode"):
            return False, f"{body.get('errcode')}: {str(body.get('error') or '')[:120]}"
        elif kind in ("gotify", "signal") and body.get("error"):
            return False, f"error: {str(body.get('error'))[:120]}"
    return True, None


def _notify_clip(text: Any, max_chars: int = 80) -> str:
    """Keep notification lines phone-friendly: clip overly long titles / notes."""
    s = re.sub(r"\s+", " ", str(text or "").strip())
    return s if len(s) <= max_chars else s[:max_chars - 1].rstrip() + "…"


def _slack_escape(text: Any) -> str:
    return str(text or "").replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def _tg_escape(text: Any) -> str:
    return str(text or "").replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def _md_link(title: Any, url: Any) -> str:
    """Markdown link that cannot be broken by brackets or parentheses in titles/URLs."""
    text = str(title or "").replace("[", "［").replace("]", "］")
    url = str(url or "").strip()
    if url and re.match(r"^https?://[^\s()<>]+$", url):
        return f"[{text}]({url})"
    return text + (f" {url}" if url else "")


def _slack_link(title: Any, url: Any) -> str:
    text = _slack_escape(title).replace("|", "｜")
    url = str(url or "").strip()
    if url and re.match(r"^https?://[^\s<>|]+$", url):
        return f"<{url}|{text}>"
    return text + (f" {url}" if url else "")


def _tg_link(title: Any, url: Any) -> str:
    text = _tg_escape(title)
    url = str(url or "").strip()
    if url and re.match(r"^https?://[^\s\"'<>]+$", url):
        href = _tg_escape(url).replace('"', "&quot;")
        return f'<a href="{href}">{text}</a>'
    return text + (f" {_tg_escape(url)}" if url else "")


def _render_notify_blocks(msg: Dict[str, Any], sections: List[Dict[str, Any]], dialect: str,
                          dropped: int = 0) -> str:
    """Render notification blocks in one channel dialect: md / slack / telegram / plain."""
    en = msg.get("lang") == "en"
    title = msg.get("title") or ""
    meta = msg.get("meta") or ""
    out: List[str] = []
    if dialect == "md":
        out.append(f"## {title}")
        if meta:
            out.append(f"> {meta}")
        for sec in sections:
            if not sec["items"]:
                continue
            out.append("")
            out.append(f"### {sec['name']}")
            for it in sec["items"]:
                t = _md_link(it["title"], it.get("url")) if it.get("url") else it["title"]
                line = f"- **{it['label']}** {t}" if it.get("label") else f"- {t}"
                if it.get("note"):
                    line += f" ({it['note']})" if en else f"（{it['note']}）"
                out.append(line)
    elif dialect == "slack":
        out.append(f"*{title}*")
        if meta:
            out.append(f"_{_slack_escape(meta)}_")
        for sec in sections:
            if not sec["items"]:
                continue
            out.append("")
            out.append(f"*{_slack_escape(sec['name'])}*")
            for it in sec["items"]:
                t = _slack_link(it["title"], it.get("url")) if it.get("url") else _slack_escape(it["title"])
                line = f"• *{_slack_escape(it['label'])}* {t}" if it.get("label") else f"• {t}"
                if it.get("note"):
                    line += f" ({_slack_escape(it['note'])})"
                out.append(line)
    elif dialect == "telegram":
        out.append(f"<b>{_tg_escape(title)}</b>")
        if meta:
            out.append(f"<i>{_tg_escape(meta)}</i>")
        for sec in sections:
            if not sec["items"]:
                continue
            out.append("")
            out.append(f"<b>{_tg_escape(sec['name'])}</b>")
            for it in sec["items"]:
                t = _tg_link(it["title"], it.get("url")) if it.get("url") else _tg_escape(it["title"])
                line = f"• <b>{_tg_escape(it['label'])}</b> {t}" if it.get("label") else f"• {t}"
                if it.get("note"):
                    line += f" ({_tg_escape(it['note'])})"
                out.append(line)
    else:  # plain text (ntfy, Bark) / post (Feishu: links are attached as rich-text nodes)
        out.append(title)
        if meta:
            out.append(meta)
        for sec in sections:
            if not sec["items"]:
                continue
            out.append("")
            out.append(f"【{sec['name']}】")
            for it in sec["items"]:
                line = f"- {it['label']} {it['title']}" if it.get("label") else f"- {it['title']}"
                if it.get("note"):
                    line += f" ({it['note']})" if en else f"（{it['note']}）"
                url = str(it.get("url") or "")
                # Plain-text channels keep short links; very long URLs (WeChat, Zhihu…) only add noise.
                if dialect == "plain" and url and len(url) <= 60:
                    line += f" {url}"
                out.append(line)
    if dropped > 0:
        out.append("")
        out.append(f"… {dropped} more not shown — open the full brief" if en
                   else f"… 还有 {dropped} 条未显示，详见完整简报")
    if msg.get("footer"):
        out.append("")
        out.append(str(msg["footer"]))
    return "\n".join(out).strip() + "\n"


def _trim_notify_sections(msg: Dict[str, Any], kind: str) -> Tuple[List[Dict[str, Any]], int]:
    """Drop items from the bottom until the channel's payload budget is met."""
    dialect = _NOTIFY_DIALECT.get(kind, "plain")
    limit, unit = _NOTIFY_LIMITS.get(kind, (3800, "chars"))
    sections = [{"name": s["name"], "items": list(s["items"])} for s in msg["sections"]]
    dropped = sum(int(s.get("hidden") or 0) for s in msg["sections"])

    def size(value: str) -> int:
        return len(value.encode("utf-8")) if unit == "bytes" else len(value)

    text = _render_notify_blocks(msg, sections, dialect, dropped=dropped)
    while size(text) > limit:
        target = None
        for sec in reversed(sections):
            if sec["items"]:
                target = sec
                break
        if target is None:
            break
        target["items"].pop()
        dropped += 1
        text = _render_notify_blocks(msg, sections, dialect, dropped=dropped)
    return sections, dropped


def render_webhook_text(msg: Dict[str, Any], kind: str) -> str:
    """Render the notification for one channel and trim it to that channel's payload budget."""
    dialect = _NOTIFY_DIALECT.get(kind, "plain")
    limit, unit = _NOTIFY_LIMITS.get(kind, (3800, "chars"))
    sections, dropped = _trim_notify_sections(msg, kind)
    text = _render_notify_blocks(msg, sections, dialect, dropped=dropped)
    size = len(text.encode("utf-8")) if unit == "bytes" else len(text)
    if size > limit:  # pathological title/meta: hard clip as a last resort
        if unit == "bytes":
            raw = text.encode("utf-8")[:max(1, limit - 4)]
            text = raw.decode("utf-8", errors="ignore").rstrip() + "…\n"
        else:
            text = text[:max(1, limit - 4)].rstrip() + "…\n"
    return text


def _feishu_post(msg: Dict[str, Any], sections: List[Dict[str, Any]], dropped: int) -> Dict[str, Any]:
    """Feishu rich-text ('post') payload so long URLs render as clickable titles."""
    en = msg.get("lang") == "en"
    locale = "en_us" if en else "zh_cn"
    content: List[List[Dict[str, Any]]] = []
    if msg.get("meta"):
        content.append([{"tag": "text", "text": msg["meta"]}])
    for sec in sections:
        if not sec["items"]:
            continue
        content.append([{"tag": "text", "text": sec["name"], "style": ["bold"]}])
        for it in sec["items"]:
            row: List[Dict[str, Any]] = [{"tag": "text", "text": "• "}]
            if it.get("label"):
                row.append({"tag": "text", "text": it["label"] + " ", "style": ["bold"]})
            url = str(it.get("url") or "").strip()
            if url and re.match(r"^https?://[^\s\"<>]+$", url):
                row.append({"tag": "a", "text": it["title"] or url, "href": url})
            else:
                row.append({"tag": "text", "text": it["title"] or ""})
            if it.get("note"):
                row.append({"tag": "text", "text": f" ({it['note']})" if en else f"（{it['note']}）"})
            content.append(row)
    if dropped > 0:
        content.append([{"tag": "text", "text": f"… {dropped} more not shown — open the full brief" if en
                        else f"… 还有 {dropped} 条未显示，详见完整简报"}])
    if msg.get("footer"):
        content.append([{"tag": "text", "text": str(msg["footer"])}])
    return {"msg_type": "post", "content": {"post": {locale: {
        "title": msg.get("title") or "", "content": content}}}}


def build_notify_message(data: Dict[str, Any], *, lang: Any = None, only: str = "all",
                         max_items: int = 5, title: str = "", page_url: str = "",
                         seen: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """Compose the push message from brief data.

    ``seen`` (dict of keys) drops already-notified items for incremental mode.
    Returns a structured message: title / meta / sections[{name, items, hidden}] /
    footer / keys (state keys of the items included in this message).
    """
    en = _lang_full(lang) == "en"
    seen_keys = set((seen or {}).keys())
    limit = max(0, int(max_items or 0))
    summary = data.get("summary") or {}
    date = str(data.get("date") or "")
    if not title:
        title = f"Daily Hot Brief · {date}" if en else f"每日热点简报 · {date}"
    title = _notify_clip(title, 100) or ("Daily Hot Brief" if en else "每日热点简报")
    meta_parts: List[str] = []
    if data.get("data_at"):
        meta_parts.append(("Data at " if en else "数据时间 ") + _short_time(data.get("data_at")))
    meta_parts.append(f"{summary.get('platforms_included', 0)}/{summary.get('platforms_total', 0)} "
                      + ("platforms" if en else "个平台"))
    meta_parts.append(f"{summary.get('items_total', 0)} " + ("items" if en else "条"))
    meta = " · ".join(meta_parts)

    sections: List[Dict[str, Any]] = []
    all_keys: List[str] = []
    state_keys: List[str] = []

    def add_section(name_zh: str, name_en: str, items: List[Dict[str, Any]]) -> None:
        fresh = [it for it in items if it["key"] not in seen_keys]
        if not fresh:
            return
        shown = fresh[:limit] if limit else fresh
        for it in shown:
            all_keys.append(it["key"])
        for it in fresh:
            state_keys.append(it["key"])
        sections.append({
            "name": name_en if en else name_zh,
            "items": shown,
            "hidden": len(fresh) - len(shown),
            "total": len(items),
        })

    def pname(slug: str) -> str:
        return platform_name(slug, "en" if en else "zh")

    watch = data.get("watch") or []
    if only in ("all", "watch") and watch:
        hits = collect_watch_items(data.get("platforms") or [], watch)
        items = []
        for h in hits:
            slug = h["platform"]
            note = ("match: " if en else "命中 ") + ", ".join(h.get("matched") or [])
            items.append({
                "key": f"w|{slug}|{_item_key(h)}",
                "label": f"{pname(slug)} #{h.get('rank')}",
                "title": _notify_clip(h.get("title"), 80),
                "url": h.get("url") or "",
                "note": _notify_clip(note, 120),
            })
        add_section("重点关注", "Watchlist", items)

    if only == "all":
        clusters = data.get("cross_platform") or []
        items = []
        for c in clusters:
            verdict = (c.get("verdict_en") if en else c.get("verdict")) or ""
            n = c.get("platform_count") or 0
            items.append({
                "key": f"c|{c.get('topic')}",
                "label": (f"{n} platforms" if en else f"{n} 个平台"),
                "title": _notify_clip(c.get("topic"), 60),
                "url": "",
                "note": _notify_clip(verdict, 120),
            })
        add_section("跨平台共振", "Cross-platform topics", items)

        new_items = []
        for row in data.get("changes") or []:
            if row.get("status") != "ok":
                continue
            slug = row["platform"]
            for it in row.get("new") or []:
                new_items.append({
                    "key": f"n|{slug}|{_item_key(it)}",
                    "label": f"{pname(slug)} #{it.get('rank')}",
                    "title": _notify_clip(it.get("title"), 80),
                    "url": it.get("url") or "",
                    "note": "",
                })
        add_section("新上榜", "New entries", new_items)

    if only in ("all", "alerts"):
        alert_items = []
        for a in data.get("alerts") or []:
            warn = a.get("level") == "warn"
            label = ("Alert" if warn else "Info") if en else ("预警" if warn else "提示")
            text = str(a.get("text") or "")
            digest = hashlib.sha1(f"{a.get('kind')}|{text}".encode("utf-8")).hexdigest()[:16]
            alert_items.append({
                "key": f"a|{digest}", "label": label, "title": _notify_clip(text, 160),
                "url": "", "note": "",
            })
        add_section("数据哨兵", "Sentinel alerts", alert_items)

    footer = ""
    if page_url:
        footer = ("Full brief: " if en else "完整简报：") + page_url
    return {
        "title": title, "meta": meta, "sections": sections, "footer": footer,
        "keys": all_keys, "state_keys": state_keys, "lang": "en" if en else "zh",
        "only": only, "date": date, "page_url": page_url or "",
    }


def _build_webhook_request(kind: str, url: str, msg: Dict[str, Any], text: str,
                           sections: Optional[List[Dict[str, Any]]] = None, dropped: int = 0
                           ) -> Tuple[str, str, Optional[Dict[str, Any]], Optional[Dict[str, str]], Optional[bytes]]:
    """Return (method, post_url, json_payload, headers, raw_body) for one channel.

    Credentials and target ids given as query parameters are moved into headers or the
    JSON/form body where the provider expects them; the URL keeps only what it needs.
    """
    title = str(msg.get("title") or "social-hot")[:120]
    page_url = str(msg.get("page_url") or "")
    q = _webhook_query(url)
    if kind == "wecom":
        return "POST", url, {"msgtype": "markdown", "markdown": {"content": text}}, None, None
    if kind == "feishu":
        if sections is None:
            sections = msg.get("sections") or []
        return "POST", url, _feishu_post(msg, sections, dropped), None, None
    if kind == "dingtalk":
        return "POST", url, {"msgtype": "markdown", "markdown": {"title": title, "text": text}}, None, None
    if kind == "slack":
        return "POST", url, {"text": text}, None, None
    if kind == "discord":
        return "POST", url, {"content": text, "allowed_mentions": {"parse": []}}, None, None
    if kind == "telegram":
        return "POST", url, {"text": text, "parse_mode": "HTML", "disable_web_page_preview": True}, None, None
    if kind == "ntfy":
        headers = {"Content-Type": "text/plain; charset=utf-8"}
        if page_url:
            headers["Click"] = page_url
        return "POST", url, None, headers, text.encode("utf-8")
    if kind == "bark":
        payload: Dict[str, Any] = {"title": title, "body": text, "group": "social-hot"}
        if page_url:
            payload["url"] = page_url
        return "POST", url, payload, None, None
    if kind == "whatsapp":
        token = q.get("access_token") or q.get("token") or ""
        payload = {"messaging_product": "whatsapp", "recipient_type": "individual",
                   "to": q.get("to") or "", "type": "text",
                   "text": {"preview_url": False, "body": text}}
        return ("POST", _webhook_strip_query(url, "access_token", "token", "to"), payload,
                {"Authorization": f"Bearer {token}"}, None)
    if kind == "line":
        token = q.get("token") or q.get("access_token") or ""
        payload = {"to": q.get("to") or "", "messages": [{"type": "text", "text": text}]}
        return ("POST", _webhook_strip_query(url, "token", "access_token", "to"), payload,
                {"Authorization": f"Bearer {token}"}, None)
    if kind == "viber":
        token = q.get("token") or q.get("auth_token") or ""
        payload = {"receiver": q.get("receiver") or "", "min_api_version": 1,
                   "type": "text", "text": text}
        return ("POST", _webhook_strip_query(url, "token", "auth_token", "receiver"), payload,
                {"X-Viber-Auth-Token": token}, None)
    if kind == "signal":
        recipients = [r.strip() for r in (q.get("recipients") or "").split(",") if r.strip()]
        payload = {"message": text, "number": q.get("number") or "", "recipients": recipients}
        return "POST", _webhook_strip_query(url, "number", "recipients"), payload, None, None
    if kind == "matrix":
        token = q.get("access_token") or q.get("token") or ""
        txn = f"socialhot{int(time.time() * 1000)}{random.randint(1000, 9999)}"
        parts = urllib.parse.urlsplit(_webhook_strip_query(url, "access_token", "token"))
        path = parts.path.rstrip("/")
        if path.endswith("/m.room.message"):
            new_path = f"{path}/{txn}"
        elif path.endswith("/send"):
            new_path = f"{path}/m.room.message/{txn}"
        else:
            new_path = f"{path}/{txn}"
        post_url = urllib.parse.urlunsplit((parts.scheme, parts.netloc, new_path, parts.query, ""))
        html_body = text.strip().replace("\n", "<br/>")
        plain_body = _render_notify_blocks(msg, sections or msg.get("sections") or [],
                                           "plain", dropped=dropped).strip()
        payload = {"msgtype": "m.text", "body": plain_body,
                   "format": "org.matrix.custom.html", "formatted_body": html_body}
        return "PUT", post_url, payload, {"Authorization": f"Bearer {token}"}, None
    if kind == "teams":
        host = (urllib.parse.urlsplit(url).hostname or "").lower()
        legacy = host.endswith(".webhook.office.com") or host == "outlook.office.com" or "webhookb2" in url
        if legacy:
            payload = {"@type": "MessageCard", "@context": "https://schema.org/extensions",
                       "summary": title, "themeColor": "2F6FED", "title": title, "text": text}
        else:
            payload = {"type": "message", "attachments": [{
                "contentType": "application/vnd.microsoft.card.adaptive",
                "contentUrl": None,
                "content": {"$schema": "http://adaptivecards.io/schemas/adaptive-card.json",
                            "type": "AdaptiveCard", "version": "1.4",
                            "body": [{"type": "TextBlock", "text": text, "wrap": True}]},
            }]}
        return "POST", url, payload, None, None
    if kind == "googlechat":
        html_body = text.strip().replace("\n", "<br>")
        payload = {"cardsV2": [{"cardId": "social-hot", "card": {
            "header": {"title": title},
            "sections": [{"widgets": [{"textParagraph": {"text": html_body}}]}],
        }}]}
        return "POST", url, payload, None, None
    if kind == "webex":
        token = q.get("token") or q.get("access_token") or ""
        payload = {"markdown": text}
        for key in ("roomId", "toPersonEmail", "toPersonId"):
            if q.get(key):
                payload[key] = q[key]
        return ("POST", _webhook_strip_query(url, "token", "access_token"), payload,
                {"Authorization": f"Bearer {token}"}, None)
    if kind == "mattermost":
        return "POST", url, {"text": text}, None, None
    if kind == "rocketchat":
        return "POST", url, {"text": text, "alias": "social-hot"}, None, None
    if kind == "pushover":
        form = {"token": q.get("token") or "", "user": q.get("user") or "",
                "title": title, "message": text}
        if page_url:
            form["url"] = page_url
            form["url_title"] = "Open brief" if msg.get("lang") == "en" else "查看完整简报"
        raw = urllib.parse.urlencode(form).encode("utf-8")
        return ("POST", _webhook_strip_query(url, "token", "user"), None,
                {"Content-Type": "application/x-www-form-urlencoded; charset=utf-8"}, raw)
    if kind == "gotify":
        return "POST", url, {"title": title, "message": text, "priority": 5}, None, None
    return "POST", url, {
        "source": "social-hot", "version": __version__, "title": title,
        "text": text, "date": msg.get("date") or "", "generated_at": now_iso(),
    }, None, None


def _load_notify_state(path: str) -> Dict[str, Any]:
    try:
        with open(path, "r", encoding="utf-8") as fh:
            data = json.load(fh)
        if isinstance(data, dict) and isinstance(data.get("seen"), dict):
            return data
    except (OSError, ValueError):
        pass
    return {"version": 1, "seen": {}}


def _save_notify_state(path: str, seen: Dict[str, Any]) -> None:
    folder = os.path.dirname(os.path.abspath(path))
    os.makedirs(folder, exist_ok=True)
    if len(seen) > _NOTIFY_STATE_MAX_KEYS:
        ordered = sorted(seen.items(), key=lambda kv: str(kv[1]))
        seen = dict(ordered[-_NOTIFY_STATE_MAX_KEYS:])
    payload = {"version": 1, "updated_at": now_iso(), "seen": seen}
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(payload, fh, ensure_ascii=False, indent=1)
    os.replace(tmp, path)


_NOTIFY_MAX_WORKERS = 8


def _deliver_one_target(target: Dict[str, str], msg: Dict[str, Any], timeout: float) -> Dict[str, Any]:
    """Build and send one webhook payload; returns a sanitized result entry."""
    kind = target["kind"]
    sections, dropped = _trim_notify_sections(msg, kind)
    text = _render_notify_blocks(msg, sections, _NOTIFY_DIALECT.get(kind, "plain"), dropped=dropped)
    started = time.monotonic()
    entry: Dict[str, Any] = {"kind": kind, "target": target["target"], "ok": False,
                             "error": None, "error_code": None, "latency_ms": None}
    try:
        method, post_url, payload, headers, raw_body = _build_webhook_request(
            kind, target["url"], msg, text, sections, dropped)
        status, body = _post_webhook(post_url, payload, method=method, headers=headers,
                                     raw_body=raw_body, proxy=_notify_proxy(kind), timeout=timeout)
        ok, err = _webhook_outcome(kind, status, body)
        entry["http_status"] = status
        entry["ok"] = ok
        if not ok:
            entry["error"] = err
            entry["error_code"] = (err or "error").split(":", 1)[0].strip().replace(" ", "_")
    except (FetchError, urllib.error.URLError, OSError, ssl.SSLError, TimeoutError, ValueError) as exc:
        timed_out = isinstance(exc, (TimeoutError, socket.timeout)) or "timed out" in str(exc).lower()
        code = "timeout" if timed_out else "network_error"
        detail = re.sub(r"https?://\S+", "[url]", str(exc)).replace("\n", " ")[:120]
        entry["error"] = f"{code}: {type(exc).__name__}" + (f" ({detail})" if detail else "")
        entry["error_code"] = code
    entry["latency_ms"] = int(round((time.monotonic() - started) * 1000))
    return entry


def notify_deliver(data: Dict[str, Any], *, lang: Any = None, webhooks: Optional[List[Dict[str, str]]] = None,
                   state_path: str = "", mode: str = "incremental", only: str = "all",
                   max_items: int = 5, title: str = "", page_url: str = "",
                   dry_run: bool = False, timeout: float = 10.0,
                   workers: int = 1) -> Dict[str, Any]:
    """Push the brief to webhook targets.
 Returns a result dict (also used by --format json).

    incremental mode only includes items not present in the state file and skips sending
    when nothing is new; state is updated only after at least one channel succeeds, so a
    failed delivery is retried on the next run. Secrets (webhook URLs) never appear in
    the result: targets are masked and error texts are sanitized.
    """
    lang_code = _lang_full(lang)
    targets = list(webhooks or [])
    state = _load_notify_state(state_path) if state_path else {"seen": {}}
    msg = build_notify_message(data, lang=lang_code, only=only, max_items=max_items,
                               title=title, page_url=page_url,
                               seen=state.get("seen") if mode == "incremental" else None)
    result: Dict[str, Any] = {
        "status": "", "mode": mode, "only": only, "lang": lang_code,
        "date": msg.get("date"), "data_at": data.get("data_at"),
        "title": msg["title"], "keys": msg["keys"],
        "sections": [{"name": s["name"], "shown": len(s["items"]), "hidden": s.get("hidden", 0)}
                     for s in msg["sections"]],
        "targets": [], "sent": 0, "failed": 0, "state": state_path or None,
    }
    if not msg["sections"]:
        result["status"] = "no_changes"
        result["message"] = ""
        return result
    if dry_run:
        if targets:
            previews = []
            for t in targets:
                text = render_webhook_text(msg, t["kind"])
                if t["kind"] in ("matrix", "googlechat"):
                    text = _html_to_preview(text)
                previews.append({"kind": t["kind"], "target": t["target"], "text": text})
            result["previews"] = previews
            result["message"] = previews[0]["text"]
        else:
            result["message"] = render_webhook_text(msg, "json")
        result["status"] = "dry_run"
        return result
    if not targets:
        raise ValueError("no webhook configured: pass --webhook URL, set SOCIAL_HOT_WEBHOOKS, "
                         "or create ~/.config/social-hot/notify-webhooks.txt")
    max_workers = min(_effective_workers(workers), len(targets), _NOTIFY_MAX_WORKERS) if workers and workers > 1 else 1
    if max_workers > 1:
        with concurrent.futures.ThreadPoolExecutor(max_workers=max_workers) as pool:
            entries = list(pool.map(lambda t: _deliver_one_target(t, msg, timeout), targets))
    else:
        entries = [_deliver_one_target(t, msg, timeout) for t in targets]
    result["targets"] = entries
    any_ok = any(e["ok"] for e in entries)
    sent = sum(1 for t in result["targets"] if t["ok"])
    result["sent"] = sent
    result["failed"] = len(result["targets"]) - sent
    if any_ok and state_path:
        seen = dict(state.get("seen") or {})
        ts = now_iso()
        # Advance the state for every fresh item of the sections that were sent — including
        # items hidden by --max-items / channel trimming — so old entries never drip back
        # on later incremental runs. Only items actually shown are counted in "keys".
        state_keys = msg.get("state_keys") or msg["keys"]
        added = 0
        for key in state_keys:
            if key not in seen:
                added += 1
            seen[key] = ts
        try:
            _save_notify_state(state_path, seen)
            result["state_updated"] = True
            result["state_advanced"] = added
        except OSError as exc:
            result["state_updated"] = False
            result["state_error"] = str(exc)
    result["status"] = "sent" if sent == len(result["targets"]) else ("partial" if sent else "failed")
    return result


def notify_channels_payload() -> Dict[str, Any]:
    """Machine-readable channel catalog for `notify --channels --format json`."""
    return {
        "version": __version__,
        "groups": [{"key": k, "name": zh, "name_en": en} for k, zh, en in _NOTIFY_GROUPS],
        "channels": [{
            "kind": c["kind"], "name": c["name"], "name_en": c["name_en"], "group": c["group"],
            "url": c["url"], "note": c["note"], "note_en": c["note_en"],
            "proxy": c.get("proxy") or "direct", "limit": c["limit"], "unit": c["unit"],
        } for c in WEBHOOK_CHANNELS],
    }


def _html_to_preview(text: str) -> str:
    """Human-readable preview for HTML-formatted channels (Matrix, Google Chat)."""
    out = re.sub(r"<br\s*/?>", "\n", str(text or ""))
    out = re.sub(r'<a href="([^"]*)">(.*?)</a>',
                 lambda m: f"{m.group(2)} ({html_lib.unescape(m.group(1))})", out)
    out = re.sub(r"</?[bi]>", "", out)
    return html_lib.unescape(out)


def render_notify_channels_md(lang: Any = None) -> str:
    en = _lang_full(lang) == "en"
    lines = ["# Webhook push channels" if en else "# 推送通道一览", ""]
    lines.append(
        "Use `--webhook \"kind | URL\"` (repeatable) or one `kind | URL` line per webhook in "
        "`--webhook-file`. The kind is auto-detected for the listed domains; self-hosted "
        "services with unknown hosts need the explicit `kind |` prefix." if en else
        "用法：`--webhook \"kind | URL\"`（可重复），或在 `--webhook-file` 里每行写一条 "
        "`kind | URL`（`#` 开头为注释）。下表域名可自动识别 kind；自建服务或未知域名请在 URL 前显式写 `kind |`。")
    lines.append("")
    for gkey, gzh, gen in _NOTIFY_GROUPS:
        rows = [c for c in WEBHOOK_CHANNELS if c["group"] == gkey]
        if not rows:
            continue
        lines.append(f"## {gen if en else gzh}")
        lines.append("")
        lines.append("| kind | channel | URL format | notes |" if en else "| kind | 通道 | URL 写法 | 说明 |")
        lines.append("|---|---|---|---|")
        for c in rows:
            name = c["name_en"] if en else c["name"]
            note = c["note_en"] if en else c["note"]
            lines.append(f"| `{c['kind']}` | {name} | `{c['url']}` | {note} |")
        lines.append("")
    lines.append(
        "Proxy: with `--proxy auto`, channels marked intl (Slack, Discord, Telegram, WhatsApp, LINE, "
        "Viber, Matrix, Teams, Google Chat, Webex, ntfy, Pushover) use the detected proxy and cn ones "
        "(WeCom, Feishu, DingTalk, Bark) stay direct; override per channel with e.g. "
        "`--proxy slack=direct,matrix=http://127.0.0.1:7890`." if en else
        "代理：`--proxy auto` 时海外通道（Slack、Discord、Telegram、WhatsApp、LINE、Viber、Matrix、Teams、"
        "Google Chat、Webex、ntfy、Pushover）走探测到的代理，国内通道（企业微信、飞书、钉钉、Bark）直连；"
        "可用 `--proxy 通道=URL` 单独覆盖，例如 `--proxy slack=direct,matrix=http://127.0.0.1:7890`。")
    lines.append(
        "Secrets: every URL is treated as a secret and only shown as `scheme://host/***` in output. "
        "Preview first with `--dry-run`." if en else
        "安全：Webhook 地址视为密钥，输出中只显示 `scheme://host/***`；建议先 `--dry-run` 预览消息。")
    return "\n".join(lines).strip() + "\n"


def render_notify_md(result: Dict[str, Any]) -> str:
    en = _lang_full(None) == "en"
    status = result.get("status")
    if status == "no_changes":
        return ("notify: nothing new since the last push (state unchanged)\n" if en
                else "notify: 自上次推送以来没有新内容（未推送，状态不变）\n")
    lines: List[str] = []
    if status == "dry_run":
        previews = result.get("previews") or []
        head = f"notify: dry-run · {len(previews)} target(s)" if previews else "notify: dry-run"
        lines.append(head + (" · nothing sent" if en else " · 未发送"))
        if previews:
            for p in previews:
                lines += ["", f"--- [{p['kind']}] {p['target']} ---", str(p["text"]).rstrip()]
        else:
            lines += ["", "--- preview ---", str(result.get("message") or "").rstrip()]
        return "\n".join(lines) + "\n"
    sent, failed = int(result.get("sent") or 0), int(result.get("failed") or 0)
    total = sent + failed
    n_items = len(result.get("keys") or [])
    if status == "sent":
        head = (f"notify: sent {sent}/{total} target(s) · {n_items} item(s)" if en
                else f"notify: 已推送 {sent}/{total} 个通道 · {n_items} 条内容")
    elif status == "partial":
        head = (f"notify: partially sent {sent}/{total} target(s) · {n_items} item(s)" if en
                else f"notify: 部分推送成功 {sent}/{total} 个通道 · {n_items} 条内容")
    else:
        head = (f"notify: failed — 0/{total} target(s) delivered" if en
                else f"notify: 推送失败 — 0/{total} 个通道送达")
    lines.append(head)
    for t in result.get("targets") or []:
        mark = "ok" if t.get("ok") else "failed"
        line = f"- [{mark}] {t['kind']} ({t['target']}) {t.get('latency_ms')}ms"
        if t.get("error"):
            line += f": {t['error']}"
        lines.append(line)
    if result.get("state") and result.get("state_updated"):
        lines.append(("state: " if en else "状态文件：") + str(result["state"]))
    return "\n".join(lines) + "\n"


# --------------------------------------------------------------------------- #
# CLI
# --------------------------------------------------------------------------- #



def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="social-hot",
        description=("Fetch public hot lists / trending topics across 20 social platforms plus "
                     "custom RSS/Atom feeds, and push briefs to webhook channels."),
    )
    proxy_help = (
        "Proxy URL (applies to all), 'auto' (detect the system proxy for overseas "
        "platforms, domestic direct), or comma-separated rules scope=URL with scope in "
        "all, intl, cn or a platform slug; value 'direct' forces a direct connection, "
        "'auto' resolves at runtime. Example: intl=http://127.0.0.1:7890,cn=direct. "
        "May be given before or after the subcommand."
    )
    parser.add_argument("--version", action="version", version=f"social-hot {__version__}")
    lang_help = "Output language for human-readable output: zh (default) or en. Also accepted as -L / en before the subcommand."
    parser.add_argument("--lang", "-L", default=os.environ.get("SOCIAL_HOT_LANG") or "zh",
                        choices=["zh", "en"], help=lang_help)
    parser.add_argument("--proxy", default=os.environ.get("SOCIAL_HOT_PROXY") or None, help=proxy_help)
    parser.add_argument("--cache-minutes", type=int, default=0,
                        help="Cache successful results in ~/.cache/social-hot for N minutes (0 = off)")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_platforms = sub.add_parser("platforms", help="List supported platforms")
    p_platforms.add_argument("--format", choices=["markdown", "json"], default="markdown")
    _add_sub_common(p_platforms, proxy_help)

    p_doctor = sub.add_parser("doctor", help="Show credential / route readiness (use --live to probe)")
    p_doctor.add_argument("--live", action="store_true", help="Probe every platform with a real 1-item fetch")
    p_doctor.add_argument("--platform", default="all", help="With --live: platform slug or 'all'")
    p_doctor.add_argument("--timeout", type=float, default=10.0, help="With --live: per-request timeout seconds")
    p_doctor.add_argument("--workers", type=int, default=_DEFAULT_WORKERS,
                          help=f"With --live: max concurrent probes (1-{_MAX_WORKERS}, default {_DEFAULT_WORKERS})")
    p_doctor.add_argument("--format", choices=["markdown", "json"], default="markdown")
    p_doctor.add_argument("--lang", "-L", default=argparse.SUPPRESS, choices=["zh", "en"], help="Output language: zh or en")
    p_doctor.add_argument("--rss-feed", action="append", default=[], metavar="URL",
                          help="Custom RSS/Atom feed URL (repeatable); used by --live for the rss platform")
    p_doctor.add_argument("--rss-file", default="",
                          help="File with RSS/Atom feeds (one URL per line, optional 'Name | URL')")
    p_doctor.add_argument("--proxy", default=argparse.SUPPRESS, help=proxy_help)

    p_fetch = sub.add_parser("fetch", help="Fetch hot list for one platform or all")
    p_fetch.add_argument("platform", help="Platform slug, or 'all'")
    p_fetch.add_argument("--limit", type=int, default=10)
    p_fetch.add_argument("--region", default="US", help="Region for x/tiktok/youtube/threads/google_trends/appstore/steam (default US)")
    p_fetch.add_argument("--timeout", type=float, default=15.0)
    p_fetch.add_argument("--workers", type=int, default=_DEFAULT_WORKERS,
                         help=f"With 'all': max concurrent platform fetches (1-{_MAX_WORKERS}, default {_DEFAULT_WORKERS})")
    p_fetch.add_argument("--format", choices=["markdown", "json"], default="markdown")
    p_fetch.add_argument("--lang", "-L", default=argparse.SUPPRESS, choices=["zh", "en"], help="Output language: zh or en")
    p_fetch.add_argument("--platforms", default="",
                         help="With 'all': comma-separated slugs to limit the set, e.g. bilibili,weibo")
    p_fetch.add_argument("--rss-feed", action="append", default=[], metavar="URL",
                         help="Custom RSS/Atom feed URL for the rss platform (repeatable)")
    p_fetch.add_argument("--rss-file", default="",
                         help="File with RSS/Atom feeds (one URL per line, optional 'Name | URL')")
    p_fetch.add_argument("--proxy", default=argparse.SUPPRESS, help=proxy_help)
    p_fetch.add_argument("--cache-minutes", type=int, default=argparse.SUPPRESS,
                         help="Cache successful results for N minutes (0 = off)")
    p_fetch.add_argument("--no-cluster", action="store_true",
                         help="With 'all': skip cross-platform topic clustering")
    p_fetch.add_argument("--save-dir", default="",
                         help="Save successful results as snapshots under this directory (for 'diff')")
    p_fetch.add_argument("--keep", type=int, default=0,
                         help="With --save-dir: keep only the newest N snapshots per platform (0 = keep all)")
    p_fetch.add_argument("--audit-log", default="",
                         help="Append per-platform JSONL audit records (no URLs or credentials) to this file")

    p_diff = sub.add_parser("diff", help="Compare snapshots per platform")
    p_diff.add_argument("--dir", required=True, help="Snapshot directory written by fetch --save-dir")
    p_diff.add_argument("--platform", default="all", help="Platform slug, or 'all'")
    p_diff.add_argument("--compare-to", choices=["prev", "first"], default="prev",
                        help="prev: latest two snapshots (default); first: earliest snapshot vs latest")
    p_diff.add_argument("--as-of", default="",
                        help="Only use snapshots on or before this date (YYYY-MM-DD)")
    p_diff.add_argument("--format", choices=["markdown", "json"], default="markdown")
    _add_sub_common(p_diff, proxy_help)

    p_prune = sub.add_parser("prune", help="Delete old snapshots, keeping the newest N per platform")
    p_prune.add_argument("--dir", required=True, help="Snapshot directory written by fetch --save-dir")
    p_prune.add_argument("--keep", type=int, required=True, help="Number of newest snapshots to keep per platform")
    p_prune.add_argument("--format", choices=["markdown", "json"], default="markdown")
    p_prune.add_argument("--proxy", default=argparse.SUPPRESS, help=proxy_help)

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
    _add_sub_common(p_trend, proxy_help)

    p_brief = sub.add_parser("brief", help="Render a daily hot-topic brief from snapshots")
    p_brief.add_argument("--dir", required=True, help="Snapshot directory written by fetch --save-dir")
    p_brief.add_argument("--date", default="", help="Snapshot date YYYY-MM-DD (default: latest available)")
    p_brief.add_argument("--platform", default="all", help="Platform slug, or 'all'")
    p_brief.add_argument("--top", type=int, default=5, help="Items per platform / list (default 5)")
    p_brief.add_argument("--title", default="", help="Custom brief title")
    p_brief.add_argument("--output", default="", help="Also write the rendered brief to this file")
    p_brief.add_argument("--output-dir", default="",
                         help="Write the brief into this directory: index.html for html, "
                              "social-hot-每日简报-<date>.md/.json otherwise")
    p_brief.add_argument("--refresh", type=int, default=0,
                         help="With --format html: auto-refresh the page every N seconds (0 = off)")
    p_brief.add_argument("--archive-all", action="store_true",
                         help="With --format html --output-dir: also render archive pages for every snapshot date")
    p_brief.add_argument("--watch", default="",
                         help="Custom watch keywords/rules (comma-separated): '!term' excludes, "
                              "'+a+b' requires all, '/regex/' matches a pattern")
    p_brief.add_argument("--watch-pack", action="append", default=[], metavar="NAME",
                         help=f"Watch preset pack(s) ({', '.join(list(WATCH_PRESETS) + ['all'])}); repeatable or comma-separated")
    p_brief.add_argument("--format", choices=["markdown", "json", "html"], default="markdown")
    _add_sub_common(p_brief, proxy_help)

    p_notify = sub.add_parser("notify", help="Push the brief / watchlist hits / alerts to webhook channels "
                                               "(WeCom, Feishu, DingTalk, Slack, Discord, Telegram, WhatsApp, LINE, "
                                               "Viber, Signal, Matrix, Teams, Google Chat, Webex, Mattermost, "
                                               "Rocket.Chat, ntfy, Pushover, Gotify, Bark, generic JSON)")
    p_notify.add_argument("--dir", default="", help="Snapshot directory written by fetch --save-dir")
    p_notify.add_argument("--channels", action="store_true",
                          help="List all supported webhook channels (kind, URL format, notes) and exit")
    p_notify.add_argument("--date", default="", help="Snapshot date YYYY-MM-DD (default: latest available)")
    p_notify.add_argument("--platform", default="all", help="Platform slug, or 'all'")
    p_notify.add_argument("--top", type=int, default=5, help="Items per platform / list when building the brief data")
    p_notify.add_argument("--max-items", type=int, default=5, help="Max items per section in the message (0 = all, default 5)")
    p_notify.add_argument("--watch", default="",
                          help="Watch keywords/rules (comma-separated): '!term' excludes, '+a+b' requires all, '/regex/' matches")
    p_notify.add_argument("--watch-pack", action="append", default=[], metavar="NAME",
                          help=f"Watch preset pack(s) ({', '.join(list(WATCH_PRESETS) + ['all'])}); repeatable or comma-separated")
    p_notify.add_argument("--only", choices=["all", "watch", "alerts"], default="all",
                          help="Which sections to push: all (default), watch hits only, or sentinel alerts only")
    p_notify.add_argument("--mode", choices=["incremental", "digest"], default="incremental",
                          help="incremental: only items not pushed before (default, skips when nothing is new); "
                               "digest: full message every run")
    p_notify.add_argument("--webhook", action="append", default=[], metavar="SPEC",
                          help="Webhook URL or 'kind | URL' (repeatable); the kind is auto-detected from the host")
    p_notify.add_argument("--webhook-file", default="",
                          help="File with webhook URLs (one per line, optional 'kind | URL', # comments)")
    p_notify.add_argument("--state", default="",
                          help="State file for incremental mode (default <dir>/.notify-state.json)")
    p_notify.add_argument("--no-state", action="store_true",
                          help="Do not read or write the incremental state file (always send everything)")
    p_notify.add_argument("--title", default="", help="Custom message title")
    p_notify.add_argument("--page-url", default="",
                          help="Optional http(s) link to the full brief page included in the message")
    p_notify.add_argument("--timeout", type=float, default=10.0, help="Per-webhook request timeout seconds")
    p_notify.add_argument("--workers", type=int, default=1,
                         help=f"Max concurrent webhook deliveries (1-{_NOTIFY_MAX_WORKERS}, default 1 = sequential)")
    p_notify.add_argument("--dry-run", action="store_true",
                          help="Render the message(s) without sending or updating the state file")
    p_notify.add_argument("--format", choices=["markdown", "json"], default="markdown")
    _add_sub_common(p_notify, proxy_help)

    p_sched = sub.add_parser("schedule", help="Install/remove the built-in OS schedule "
                                              "(launchd on macOS, crontab on Linux)")
    p_sched.add_argument("action", choices=["install", "uninstall", "status"])
    p_sched.add_argument("--backend", choices=["auto", "launchd", "cron"], default="auto")
    p_sched.add_argument("--times", default="09:00,14:00,21:00",
                         help="Comma-separated fetch times HH:MM (default 09:00,14:00,21:00)")
    p_sched.add_argument("--brief-time", default="21:05",
                         help="Daily brief refresh time HH:MM (empty string to disable)")
    p_sched.add_argument("--snap-dir", default="./social-hot-snapshots",
                         help="Snapshot directory (default ./social-hot-snapshots)")
    p_sched.add_argument("--brief-dir", default=".",
                         help="Directory for the regenerated index.html page and log (default .)")
    p_sched.add_argument("--log", default="", help="Log file (default <brief-dir>/social-hot-schedule.log)")
    p_sched.add_argument("--limit", type=int, default=10, help="Items per platform for scheduled fetches")
    p_sched.add_argument("--keep", type=int, default=90, help="Snapshots kept per platform (default 90)")
    p_sched.add_argument("--top", type=int, default=5, help="Items per platform / list on the page")
    p_sched.add_argument("--refresh", type=int, default=300,
                         help="Auto-refresh seconds embedded in the HTML page (0 = off, default 300)")
    p_sched.add_argument("--python", default="",
                         help="Python interpreter used by scheduled jobs (default: current interpreter)")
    p_sched.add_argument("--dry-run", action="store_true",
                         help="Print the generated schedule without installing it")
    p_sched.add_argument("--proxy", default=argparse.SUPPRESS,
                         help=proxy_help + " For 'install', the value is embedded into the scheduled fetch command.")
    p_sched.add_argument("--watch", default="",
                         help="For 'install': default watch keywords embedded into scheduled brief regeneration")
    p_sched.add_argument("--watch-pack", action="append", default=[], metavar="NAME",
                         help="For 'install': default watch preset pack(s) embedded into scheduled brief")
    p_sched.add_argument("--rss-file", default="",
                         help="For 'install': RSS/Atom feed list embedded into scheduled fetch (resolved to an absolute path)")
    p_sched.add_argument("--notify", action="store_true",
                         help="For 'install': also push new watchlist hits / alerts to webhooks after each refresh")
    p_sched.add_argument("--notify-webhook-file", default="",
                         help="For 'install --notify': webhook list file (resolved to an absolute path)")
    p_sched.add_argument("--notify-mode", choices=["incremental", "digest"], default="incremental",
                         help="For 'install --notify': incremental (only new items, default) or digest (full message every run)")
    p_sched.add_argument("--lang", "-L", default=argparse.SUPPRESS, choices=["zh", "en"],
                         help="For 'install': language of the regenerated brief page (zh default, en)")

    return parser


def main(argv: Optional[List[str]] = None) -> int:
    parser = _build_parser()
    args = parser.parse_args(argv)
    try:
        set_proxy(args.proxy)
    except ValueError as exc:
        print(f"Invalid --proxy: {exc}", file=sys.stderr)
        return 2
    set_rss_config(getattr(args, "rss_feed", None), getattr(args, "rss_file", ""))
    set_cache(args.cache_minutes)
    set_lang(args.lang)

    handler = _COMMANDS.get(args.cmd)
    return handler(args) if handler else 1



def _cmd_platforms(args: argparse.Namespace) -> int:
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


def _cmd_doctor(args: argparse.Namespace) -> int:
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
            live = doctor_live(timeout=args.timeout, platforms=slugs,
                                workers=getattr(args, "workers", None))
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
            auto = data.get("proxy_auto") or {}
            if auto.get("enabled"):
                detail = auto.get("resolved") or "not detected (direct)"
                if auto.get("source"):
                    detail += f" via {auto['source']}"
                print(f"proxy auto: {detail}")
            for row in data["platforms"]:
                print(f"- {row['name']:<10} {row['platform']:<12} ready={str(row['ready']):<5} mode={row['mode']}")
        return 0


def _cmd_prune(args: argparse.Namespace) -> int:
    if args.cmd == "prune":
        data = prune_snapshots(args.dir, args.keep)
        if args.format == "json":
            print(json.dumps(data, ensure_ascii=False, indent=2))
        else:
            print(f"prune {data['dir']}: keep {data['keep']} per platform, removed {data['removed_count']} snapshot(s)")
            for rel in data["removed"]:
                print(f"- removed {rel}")
        return 0


def _cmd_diff(args: argparse.Namespace) -> int:
    if args.cmd == "diff":
        try:
            slugs = _resolve_platform_filter(args.platform)
        except ValueError as exc:
            print(str(exc), file=sys.stderr)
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


def _cmd_trend(args: argparse.Namespace) -> int:
    if args.cmd == "trend":
        try:
            slugs = _resolve_platform_filter(args.platform)
        except ValueError as exc:
            print(str(exc), file=sys.stderr)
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


def _cmd_brief(args: argparse.Namespace) -> int:
    if args.cmd == "brief":
        try:
            slugs = _resolve_platform_filter(args.platform)
        except ValueError as exc:
            print(str(exc), file=sys.stderr)
            return 2
        try:
            watch_kw = resolve_watch(args.watch, args.watch_pack)
            data = brief_snapshots(args.dir, date=args.date or None, top=args.top,
                                   platforms=slugs, title=args.title or None,
                                   watch=watch_kw)
        except ValueError as exc:
            print(f"brief: {exc}", file=sys.stderr)
            return 2
        if args.format == "html" and args.output_dir and not args.output:
            try:
                bundle = write_brief_html_bundle(
                    args.output_dir, data, refresh=args.refresh, archive_all=args.archive_all,
                    directory=args.dir, top=args.top, platforms=slugs, title=args.title or None,
                    lang=args.lang)
            except OSError as exc:
                print(f"brief: cannot write {args.output_dir}: {exc}", file=sys.stderr)
                return 2
            print(f"[social-hot] wrote brief to {bundle['index']} "
                  f"(archive: {bundle['archive_index']})", file=sys.stderr)
            html_text = bundle["html"]
            sys.stdout.write(html_text if html_text.endswith("\n") else html_text + "\n")
            return 0
        if args.format == "json":
            text = json.dumps(data, ensure_ascii=False, indent=2) + "\n"
        elif args.format == "html":
            text = render_brief_html(data, refresh=args.refresh, lang=args.lang)
        else:
            text = render_brief_md(data)
        out_path = args.output
        if not out_path and args.output_dir:
            out_dir = os.path.expanduser(args.output_dir)
            if args.format == "html":
                out_path = os.path.join(out_dir, "index.html")
            else:
                ext = "json" if args.format == "json" else "md"
                out_path = os.path.join(out_dir, f"social-hot-每日简报-{data['date']}.{ext}")
        if out_path:
            out_path = os.path.expanduser(out_path)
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


def _cmd_notify(args: argparse.Namespace) -> int:
    if args.cmd == "notify":
        if args.channels:
            if args.format == "json":
                print(json.dumps(notify_channels_payload(), ensure_ascii=False, indent=2))
            else:
                sys.stdout.write(render_notify_channels_md(args.lang))
            return 0
        if not args.dir:
            print("notify: --dir is required (or use --channels to list supported webhook channels)",
                  file=sys.stderr)
            return 2
        try:
            slugs = _resolve_platform_filter(args.platform)
        except ValueError as exc:
            print(str(exc), file=sys.stderr)
            return 2
        try:
            watch_kw = resolve_watch(args.watch, args.watch_pack)
        except ValueError as exc:
            print(f"notify: {exc}", file=sys.stderr)
            return 2
        if args.only == "watch" and not watch_kw:
            print("notify: --only watch requires watch keywords (pass --watch or --watch-pack)", file=sys.stderr)
            return 2
        try:
            data = brief_snapshots(args.dir, date=args.date or None, top=args.top,
                                   platforms=slugs, title=args.title or None, watch=watch_kw)
        except ValueError as exc:
            print(f"notify: {exc}", file=sys.stderr)
            return 2
        try:
            webhooks = resolve_webhooks(args.webhook, args.webhook_file or None)
        except ValueError as exc:
            print(f"notify: {exc}", file=sys.stderr)
            return 2
        page_url = str(args.page_url or "").strip()
        if page_url and not page_url.lower().startswith(("http://", "https://")):
            print("notify: --page-url must be an http(s) URL", file=sys.stderr)
            return 2
        if not args.dry_run and not webhooks:
            print("notify: no webhook configured — pass --webhook URL, set SOCIAL_HOT_WEBHOOKS, "
                  "or create ~/.config/social-hot/notify-webhooks.txt", file=sys.stderr)
            return 2
        state_path = ""
        if not args.no_state:
            state_path = (os.path.abspath(os.path.expanduser(args.state)) if args.state
                          else os.path.join(os.path.abspath(os.path.expanduser(args.dir)), ".notify-state.json"))
        result = notify_deliver(data, lang=args.lang, webhooks=webhooks, state_path=state_path,
                                mode=args.mode, only=args.only, max_items=args.max_items,
                                title=args.title or "", page_url=page_url,
                                dry_run=args.dry_run, timeout=args.timeout,
                                workers=getattr(args, "workers", 1))
        if args.format == "json":
            print(json.dumps(result, ensure_ascii=False, indent=2))
        else:
            sys.stdout.write(render_notify_md(result))
        return 0 if result["status"] in ("sent", "partial", "no_changes", "dry_run") else 2


def _cmd_schedule(args: argparse.Namespace) -> int:
    if args.cmd == "schedule":
        rc, text = run_schedule(
            args.action,
            skill_dir=os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
            snap_dir=args.snap_dir, brief_dir=args.brief_dir, log_path=args.log,
            times=args.times, brief_time=args.brief_time, limit=args.limit, keep=args.keep,
            top=args.top, refresh=args.refresh, backend=args.backend, python=args.python,
            dry_run=args.dry_run, proxy=args.proxy or "",
            watch=getattr(args, "watch", "") or "",
            watch_packs=getattr(args, "watch_pack", None) or None,
            lang=getattr(args, "lang", None) or "zh",
            rss_file=getattr(args, "rss_file", "") or "",
            notify=bool(getattr(args, "notify", False)),
            notify_file=getattr(args, "notify_webhook_file", "") or "",
            notify_mode=getattr(args, "notify_mode", "incremental") or "incremental",
        )
        (sys.stdout if rc == 0 else sys.stderr).write(text)
        return rc


def _cmd_fetch(args: argparse.Namespace) -> int:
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
                             platforms=selected, cluster=not args.no_cluster,
                             workers=getattr(args, "workers", None))
            if getattr(args, "audit_log", ""):
                append_audit_log(args.audit_log, data["platforms"])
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
        if getattr(args, "audit_log", ""):
            append_audit_log(args.audit_log, [result])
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


def _add_sub_common(parser: argparse.ArgumentParser, proxy_help: str) -> None:
    """Attach the shared --lang / --proxy flags accepted after any subcommand."""
    parser.add_argument("--lang", "-L", default=argparse.SUPPRESS, choices=["zh", "en"],
                        help="Output language: zh or en")
    parser.add_argument("--proxy", default=argparse.SUPPRESS, help=proxy_help)


def _resolve_platform_filter(value: Optional[str]) -> Optional[List[str]]:
    """Resolve --platform: 'all' -> None, a valid slug -> [slug]; otherwise raise ValueError."""
    target = str(value or "all").strip().lower()
    if target == "all":
        return None
    if target in ADAPTERS:
        return [target]
    raise ValueError(f"Unknown platform '{value}'. Try: {', '.join(PLATFORM_ORDER)}, all")


_COMMANDS = {
    "platforms": _cmd_platforms,
    "doctor": _cmd_doctor,
    "prune": _cmd_prune,
    "diff": _cmd_diff,
    "trend": _cmd_trend,
    "brief": _cmd_brief,
    "notify": _cmd_notify,
    "schedule": _cmd_schedule,
    "fetch": _cmd_fetch,
}




if __name__ == "__main__":
    raise SystemExit(main())