# Changelog

## 0.17.0 (2026-12-31)

- **Brief performance**: scoped raw-text snapshot cache shared across the latest / rank-history / diff / trend stages of a single `brief_snapshots` call. On a 20-platform × 30-round dataset, snapshot file opens drop from 1100 to 400 (−64%) and generation time from 0.209s to 0.107s (−49%), with byte-identical brief data and rendered output
- **Notify concurrency & structure**: extracted `_deliver_one_target()` for a single webhook and added `notify --workers N` (1–8, default 1 = sequential for backward compatibility). With 4 channels the wall-clock delivery drops from 0.808s to 0.213s (−74%); result order, incremental state and secret masking are unchanged
- **Diagnostics**: `doctor --live` Markdown output now appends a bilingual failure breakdown grouped by `error_code` (e.g. `http_403`, `missing_token`, `timeout`), making connectivity issues quicker to triage; JSON output is unchanged
- Offline tests grow to 181 and pass on Python 3.9+

## 0.16.0 (2026-12-31)

- **Fetch reliability**: cached urllib openers and a shared SSL context per proxy route (`_opener_for`) instead of rebuilding both on every request; gzip/deflate decompression errors now surface as `parse_error` and raw deflate payloads are accepted; `http_request` only retries when the remaining deadline leaves room for backoff plus a real attempt; `hot_x` fallback wait respects the hard deadline and is skipped during `doctor --live`
- **Concurrency & caching**: raised the default concurrent fetch/probe limit from 8 to 12 and added `--workers N` (1–32) to `fetch` and `doctor --live`; 21 platforms now complete in 2 waves instead of 3. Cache writes are atomic (`os.replace`) and cache keys are namespaced by proxy fingerprint when a proxy is active (direct-cache paths unchanged)
- **Maintainability**: split the 493-line `main()` into `_build_parser()` and nine `_cmd_*` handlers dispatched via `_COMMANDS`; extracted `_resolve_platform_filter()` to remove four duplicated `--platform` validation blocks
- **HTML brief interaction**: added a bilingual 「全部展开 / 全部收起」 (Expand all / Collapse all) toggle for the collapsible change cards
- Offline tests grow to 174 and pass on Python 3.9+; rendered HTML, CLI output and snapshot formats remain backward compatible

## 0.15.1 (2026-12-24)

- Refactored `render_brief_html` (515 lines) into 11 cohesive `_brief_*_html` helpers (bilingual spans, stale banner, baseline hint, date navigator, toolbar, stat cards, cross-platform topics, change cards, trend tables, platform cards, data notes); `render_brief_html` is now a 124-line orchestrator. The rendered HTML is byte-identical to 0.15.0 (checked across 14 datasets: zh/en, `--top` 0/1/5, refresh, stale banner, archive mode, date navigation, baseline-only, minimal)
- Refreshed the stale module docstring in `scripts/hot.py` (still described a "12-platform" fetcher) to list all 21 sources and 21 webhook channels; the CLI `--help` description now mentions custom RSS/Atom feeds and webhook push
- Added `DocConsistencyTests` (version badge / CHANGELOG sync, module docstring & CLI help freshness, README/SKILL platform and channel coverage): offline tests grow to 160 and pass on Python 3.9 and 3.13

## 0.15.0 (2026-12-24)

- **More webhook channels — 21 in total, with overseas IM & team chat**: added **WhatsApp** (Cloud API), **LINE** (Messaging API push), **Viber** (REST Bot), **Signal** (signal-cli-rest-api bridge), **Matrix / Element** (Client-Server API), **Microsoft Teams** (Workflows incoming webhook → Adaptive Card; legacy `webhook.office.com` → MessageCard), **Google Chat** (card with HTML text), **Cisco Webex** (markdown), **Mattermost**, **Rocket.Chat**, **Pushover** (form-encoded) and **Gotify** — alongside WeCom, Feishu/Lark, DingTalk, Bark, Slack, Discord, Telegram, ntfy and generic JSON
- **Channel catalog (`notify --channels`)**: lists every channel grouped as 国内群机器人与推送 / 海外 IM 与团队协作 / 自建推送服务 / 通用 Webhook with kind, display name, URL format and notes (zh/en, plus `--format json` for agents), so users can pick which platforms to connect to
- Credentials and target ids are passed as query parameters of the webhook URL and moved where each provider expects them: `access_token`/`token` → `Authorization: Bearer` header (WhatsApp, LINE, Matrix, Webex), `X-Viber-Auth-Token` (Viber), form body (Pushover), JSON body (Signal `number`/`recipients`, Webex `roomId`, WhatsApp `to`); the stored URL is stripped of them. Each channel validates its required parameters at parse time with an actionable error
- Provider-specific request shapes: Matrix uses `PUT` with a fresh `txnId` and `formatted_body` HTML; Google Chat sends `cardsV2` with HTML text; Teams picks Adaptive Card or MessageCard by host; Rocket.Chat adds an `alias`; Pushover is `application/x-www-form-urlencoded`; Gotify keeps its token in the query
- Auto-detection extended to `graph.facebook.com/.../messages` (WhatsApp), `api.line.me`, `chatapi.viber.com`, `/_matrix/client` paths, `*.logic.azure.com` / `*.webhook.office.com` (Teams), `chat.googleapis.com`, `webexapis.com` and `api.pushover.net`; self-hosted services with unknown hosts (Signal, Mattermost, Rocket.Chat, Gotify) use the explicit `kind | URL` prefix
- Response handling for the new channels: Viber `status != 0`, Pushover `status == 0` with `errors`, WhatsApp/Google Chat/Webex/Line `error` objects (e.g. WhatsApp 24h-window errors), Matrix `errcode`, Gotify/Signal `error`; non-2xx details now also read nested `error.message` and strip URLs
- `--dry-run` previews for Matrix / Google Chat show a readable HTML-stripped text (links become `title (url)`), while the real payload keeps the HTML formatting
- Proxy scoping for all 21 channels under `--proxy auto` (overseas channels → `intl`, WeCom/Feishu/DingTalk/Bark → `cn`, self-hosted Signal/Gotify/Mattermost/Rocket.Chat direct) and **per-channel proxy overrides** such as `--proxy slack=direct,matrix=http://127.0.0.1:7890`
- Docs: README / SKILL.md channel tables grouped by region with URL conventions and caveats (WhatsApp 24h window, Teams Workflows vs legacy, LINE/Viber tokens); offline tests grow to 157 (+3: overseas IM payloads, channel catalog & validation, proxy scopes; existing payload tests updated for the new request tuple) and pass on Python 3.9 and 3.13

## 0.14.0 (2026-12-24)

- **Webhook push notifications (`notify`)**: new subcommand `notify --dir SNAPSHOT_DIR` pushes the brief to 9 channel types with zero dependencies — **WeCom** group bot (企业微信群机器人), **Feishu / Lark** group bot (rich-text `post` with clickable titles), **DingTalk** group bot, **Slack** incoming webhook, **Discord** webhook (mentions disabled), **Telegram** bot (HTML links, `chat_id` in the URL query), **ntfy** topic, **Bark** (iOS) and a **generic JSON** webhook. The kind is auto-detected from the URL host and can be forced with `kind | URL`
- Message sections (zh/en, follow `--lang`): watchlist hits (with matched rule), cross-platform topics (with resonance verdict), new entries, and sentinel alerts; `--only all|watch|alerts` selects sections, `--max-items N` caps each section (default 5), optional `--page-url` appends a link to the full brief page. Titles are clipped for phone readability, long URLs become clickable titles on markdown/rich-text channels, and each channel is trimmed to its payload budget (WeCom 3800 bytes, Discord 1900 chars, Bark 900 chars, …) with a "还有 N 条未显示" tail
- **Incremental delivery with a state file**: `--mode incremental` (default) pushes only items never pushed before and skips sending entirely when nothing is new (`status=no_changes`); the state file defaults to `<dir>/.notify-state.json` (`--state FILE`, `--no-state` to disable) and is only advanced after at least one channel succeeds, so a failed delivery is retried on the next run. `--mode digest` sends the full message every time
- Webhook configuration: `--webhook URL` / `--webhook "kind | URL"` (repeatable) → `--webhook-file FILE` (one per line, `URL` or `kind | URL`, `#` comments) → `SOCIAL_HOT_WEBHOOKS` (comma/newline separated) → default files `./notify-webhooks.txt` and `~/.config/social-hot/notify-webhooks.txt`. `--dry-run` renders the exact per-channel message (or a Markdown preview when no target is configured) without sending or touching the state file
- **Secrets hygiene**: webhook URLs are never printed, logged, stored in snapshots or returned in JSON — targets are masked as `scheme://host/***`, channel error details are sanitized (URLs replaced by `[url]`), and only `http(s)` webhook / page URLs are accepted
- **Schedule integration**: `schedule install --notify [--notify-webhook-file FILE] [--notify-mode incremental|digest]` appends `notify` to the scheduled collect job (after `fetch` + `brief`, with the same `--watch` rules, `--proxy` and `--lang`), validates that a webhook list exists and reports the notify command in `--dry-run`
- Proxy support for webhooks: `--proxy auto` routes Slack/Discord/Telegram/ntfy through the `intl` scope and WeCom/Feishu/DingTalk/Bark through `cn` (generic webhooks follow the `all` rule)
- Docs updated (README / SKILL.md: channel table, config priority, modes, scheduling, security); offline tests grow to 154 (+9 `NotifyTests`: kind detection & config parsing, zh/en message sections, per-channel payloads, trimming & markup escaping, response interpretation, incremental state/failure retry, CLI, schedule `--notify`) and pass on Python 3.9 and 3.13

## 0.13.0 (2026-12-23)

- Added the **`rss`** platform for custom RSS 2.0 / Atom / RDF feeds: `fetch rss --rss-feed URL` (repeatable), `fetch rss --rss-file FILE`, `SOCIAL_HOT_RSS_FEEDS` (comma/newline separated), or a default `rss-feeds.txt` in the working directory / `~/.config/social-hot/rss-feeds.txt`; lines are `URL` or `Name | URL`, `#` starts a comment
- Multiple feeds are fetched concurrently, merged, sorted newest-first by publish time and de-duplicated by normalized URL; each item keeps its source name as the heat label plus author, summary and categories; a broken feed is skipped, and only an all-failed run raises an error (first feed's `error_code`)
- `fetch all` and `doctor --live` include `rss` automatically only when feeds are configured (or passed via `--rss-feed` / `--rss-file`); `diff` / `trend` / `brief` include it when the snapshot directory has an `rss/` subdirectory; `platforms` and explicit `--platform all` list all 21 sources; `--proxy auto` routes `rss` through the `intl` scope
- `schedule install --rss-file FILE` embeds the absolute `--rss-file` path into the scheduled fetch command (and `--rss-file` / `--rss-feed` are also accepted by `fetch` and `doctor --live`)
- **Advanced watch-rule syntax** (inspired by TrendRadar): `!term` excludes globally, `+term1+term2` requires all terms, `/regex/` matches a regular expression; rules combine (e.g. `+AI+芯片+!招聘`), commas inside `/.../` are preserved, and the per-rule length cap is raised from 40 to 80 chars
- The same rule engine is implemented in the HTML page's inline JavaScript, so keywords and rules typed in the browser behave exactly like `--watch`; the watch input placeholder and data notes explain the syntax in both languages
- Docs updated for 21 sources (16 key-free + 1 custom RSS + 4 advanced) and the rule syntax; offline tests grow to 145 (+4 `RssAndRuleTests`) and pass on Python 3.9 and 3.13

## 0.12.0 (2026-12-23)

- Added 8 more international mainstream platforms (total 20): **Google Trends** (daily search trends by `--region`), **Hacker News** (front-page stories ranked by points), **GitHub Trending** (daily repositories), **Bluesky** (trending topics), **Mastodon** (trending tags on mastodon.social), **Wikipedia** (most-viewed articles yesterday on English Wikipedia, non-article pages filtered), **App Store** (top free apps by `--region`) and **Steam** (top sellers by `--region`)
- Platform mix is now 16 key-free + 4 key/advanced; all overseas platforms (including the 8 new ones) are routed through the `intl` proxy scope with `--proxy auto`
- `--region` now also applies to `google_trends` / `appstore` / `steam` (with `UK` mapped to `GB`); `fetch` results record the region for all region-aware platforms
- Docs/CLI updated for 20 platforms; offline tests grow to 141 (8 new adapter fixture tests) and pass on Python 3.9 and 3.13

## 0.11.0 (2026-12-23)

- **中英双语输出与网页语言切换**：CLI、Markdown、JSON 和 HTML 全面支持 `--lang zh|en` / `-L`（默认读取 `SOCIAL_HOT_LANG`）；HTML 页面内嵌中英双语 DOM，右上角一键切换；`schedule install --lang en` 把语言参数写入定时任务
- **首次基线体验优化**：首次 `fetch --save-dir` 只有单份快照时，简报页给出友好提示“已为 N 个平台完成首轮基线采集，下一轮后自动显示换榜与趋势”，第二轮抓取后提示自动消失
- **同步/扩散判定**：同一轮（<10 分钟）多平台话题显示“同步上榜 / at the same time”；真实跨时段扩散（≥10 分钟）才显示“扩散 / spread over”，中英一致
- 英文渲染器补齐：diff / trend / archive index 均支持英文输出；平台名、标签、统计卡、关注预设按钮、下拉选项、数据说明等全部本地化
- 新增离线测试覆盖双语、基线提示、同步/扩散、归档页语言传递等场景：133 个测试全部通过（Python 3.9 / 3.13）
- SKILL.md 增加首次使用 `doctor --live` 引导、8+4 平台能力分层、语言切换说明与失败/调度排查指引；README 同步更新

## 0.10.2 (2026-12-23)

- Marketplace / cross-client readiness: SKILL.md `description` is now English-first with Chinese trigger terms; execution instructions explicitly require absolute paths to `scripts/hot.py` (works when agents like Claude Code / Cursor / Copilot run from a different working directory)
- README adds an English quick start and client-neutral skill folder install examples (WorkBuddy and Claude Code)

## 0.10.1 (2026-12-23)

- Position as a pure Agent Skill open-source project: removed `pyproject.toml` and the `social-hot` pip/console-script entry point (no more pip/pipx/uv CLI installation)
- Rewrote README for Skill users: CI / license / version badges, conversation examples, WorkBuddy global/project skill folder installation (`npx skills add` and other Agent Skills clients), credential/proxy guidance, and a short developer-only test section
- Tests: skill-only packaging check (verifies no `pyproject.toml`, `SKILL.md` frontmatter and CHANGELOG version match, works on Python 3.9 without `tomllib`); README consistency check

## 0.10.0 (2026-12-23)

- Watchlist (关注词) with both custom input and presets: `brief --watch "政策,芯片"` and `brief --watch-pack ai|policy|finance|tech|all` (repeatable or comma-separated, combined and de-duplicated, capped at 30 keywords); ASCII keywords use word-boundary matching so `AI` does not match `said`, while CJK keywords match substrings
- Interactive watchlist panel on the HTML page ("重点关注"): type custom keywords (comma-separated supported, Enter to add), click preset pack buttons to add them, remove individual chips, clear, or reset to page defaults; edits persist in `localStorage` across dates/reloads and matching items also get a "关注" badge in the per-platform lists (hits are not truncated by `--top`)
- Automatic tags (`tags` on items) via keyword rules into 8 categories (政策监管 / 财经商业 / 科技AI / 汽车出行 / 国际局势 / 社会民生 / 文体娱乐 / 生活消费, up to 3 per item) with a multi-select tag filter bar in HTML (`data-tags` on filter items), linked with search, platform filter and result counter
- Resonance conclusions: cross-platform clusters and diffusion cards now carry a one-sentence `verdict` (earliest platform/rank/time, spread span to the last platform) shown in HTML and Markdown
- Data sentinel alerts (`alerts` on brief data + a `#sentinel` section in HTML and Markdown): uncovered platforms, abnormal list churn (≥50% overall or ≥80% per platform), and heat surges (≥100% growth)
- Human annotations on the webpage (JS + `localStorage`): per-item "批注" editor on lists and table rows, "只看批注" filter and "导出批注" Markdown download
- Audit log & security docs: `fetch --audit-log FILE` appends credential-free JSONL records (platform/status/count/backend/error_code/latency_ms/proxied/version); scheduled fetch embeds `--audit-log <brief-dir>/audit.jsonl`; `schedule install` accepts `--watch` / `--watch-pack` for default page keywords; README/SKILL gain a Security & Governance section
- Safety: embedded JSON escapes `</` to prevent `</script>` breakout; client-side watch links only render `http(s)` URLs; fixed stale `Axel-Labhub` links in README/pyproject to `Aaron-Labhub`
- Tests: 124 offline tests (+8 for watchlist/word boundaries/tags/verdicts/alerts/island escaping/CLI/audit/schedule flags)
- Docs: README / SKILL.md updated

## 0.9.0 (2026-12-23)

- Brief page readability: each platform group in "新上榜与排名变化" is now a collapsible `<details>` card whose summary shows new / dropped / up / down counts plus the depth note; groups with more than 8 rows start collapsed, the inline script expands groups with matches while filtering and restores the default state afterwards
- Section counts now make `--top` truncation explicit ("显示 5 / 共 6 组") for cross-platform topics, diffusion order, persistent and rising lists; the change section header shows the total number of changes; stat cards are anchor links into `#topics` / `#changes` / `#trend`
- Data freshness: `brief` records `data_at` (newest snapshot time) and the page header shows 数据时间; an outdated-data banner appears when the newest snapshot is older than 12h (server-side check, `stale_after_hours`) or when the page itself has not been regenerated for 12h (client-side check, so a scheduler that silently stopped is still visible), and archive pages never show it
- Keyboard shortcuts: `/` focuses the search box, `←` / `→` jump to the previous / next date, `Esc` clears the search
- Archive landing page redesigned as date cards (weekday, latest badge, stat chips, relative change bar, generated time) with totals in the header; archive pages no longer embed the auto-refresh meta tag — only the latest page refreshes
- Legacy snapshots carrying placeholder heat (`heat=0` / "热度 0") are normalized when loaded, so older archive pages no longer render "热度 0"
- Tests: 116 offline tests (+6: collapsible change groups & count badges, `data_at`/stale banner, shortcut/details script, legacy heat cleanup, archive cards & no-refresh archives)
- Docs: README / SKILL.md updated

## 0.8.0 (2026-12-22)

- HTML page interactions (all inline, no external dependencies): search box (`#q`), platform filter (`#platform`), result counter and clear button; filters apply across cross-platform topics, change lists, diffusion cards, persistent/rising tables and per-platform Top lists
- Rank sparklines: `brief` attaches `rank_history` (last 12 snapshots, missing snapshots as `null`, depth-aligned) to each item and the HTML renders a tiny inline SVG sparkline with a "排名轨迹：1 → 2 → 1" tooltip
- Refresh without losing context: the static page still carries `<meta http-equiv="refresh">` for no-JS clients; with JS the page removes it, saves search/platform/scroll state in `sessionStorage`, restores filters and scroll position, skips refreshing while an input is focused or the tab is hidden, and reloads only when the embedded `social-hot-generated` version changed (falls back to reload when `fetch` is unavailable, e.g. `file://`)
- History archive: `brief --format html --output-dir DIR` now writes `DIR/index.html` plus `DIR/archive/<date>.html`, `DIR/archive/manifest.json` and a generated `DIR/archive/index.html`; every page has a date switcher (previous/next date, "历史归档", and "最新一期" on archive pages)
- Added `brief --archive-all`: when writing the HTML bundle, also render archive pages for every snapshot date (one-time backfill; daily runs archive the current date automatically)
- SEO/share/accessibility: description + Open Graph meta tags, `aria-label` on navigation/filters, `aria-live` result counter, `:focus-visible` outlines, mobile toolbar layout
- Tests: 110 offline tests (sparkline/rank history, filter attributes, refresh state script, archive bundle/date switcher/backfill, archive index)
- Docs: README / SKILL.md updated

## 0.7.0 (2026-12-22)

- Snapshot depth alignment: snapshots now record `limit`; `diff` compares only ranks both snapshots could observe (`depth` / `truncated` in JSON, "按共同深度 #1–N 对比" notes in Markdown/HTML), and `trend` / `topic_diffusion` cap each platform's window to its shallowest snapshot. Fixes the 5→10 item artifact where ranks 6–10 were reported as new entries (49 → 10 in the 2026-12-21 sample data)
- Added `--proxy auto`: resolves the system proxy (macOS `scutil --proxy` → `HTTPS_PROXY`/`HTTP_PROXY` → probe local ports 7897/7890/1087/10809) and applies `intl=<proxy>,cn=direct`; rule values may also be `auto` (e.g. `intl=auto`); `doctor` and `doctor --live` show the resolved proxy and its source
- `--proxy` is now accepted after every subcommand (previously only before the subcommand and after `fetch`)
- `schedule install --proxy RULES` embeds the proxy flag into the scheduled fetch command (launchd plist / crontab block); scheduled jobs do not inherit shell proxy variables
- Hard per-platform time budget: requests run in a daemon worker with a strict wall-clock limit (normal fetch `timeout + 5s`, `doctor --live` exactly `timeout`), so a slow/trickling server cannot stall the batch; Xiaohongshu's adapter floor lowered from 25s to 20s and still bounded by the budget
- YouTube: detects that the public `/feed/trending` page now redirects to Home and returns a clear `missing_token` error pointing to `YOUTUBE_API_KEY` (official `mostPopular` API) instead of `parse_error`
- Reddit: public `hot.json` 403/429 errors now include a hint to configure `REDDIT_CLIENT_ID` / `REDDIT_CLIENT_SECRET` (free script app) for OAuth
- X: getdaytrends fallback now requests the country-specific page for `--region` (e.g. `/united-states/`), supports the 2026 ranking markup, and no longer leaks another region's trends
- Data quality: `heat=0` placeholders (pinned/promoted entries) are treated as missing instead of rendering "热度 0"; `_fmt_span` formats hours/days instead of raw minutes (e.g. "跨 2 小时", "跨 1 天 1 小时")
- Tests: 107 offline tests (depth alignment, proxy auto, hard deadline, heat zero, getdaytrends markup, YouTube/Reddit hints, schedule proxy, CLI)
- Docs: README / SKILL.md updated

## 0.6.0 (2026-12-22)

- Added `brief --format html [--output-dir DIR] [--refresh N]`: renders the daily brief as a self-contained, regenerable HTML page (`DIR/index.html`, inline CSS, light/dark themes, all dynamic text HTML-escaped, non-http(s) URLs never become `href`); the same file is overwritten on every run so it can serve as an always-current dashboard; `--refresh N` embeds a meta refresh
- Added `brief --output-dir DIR`: html writes `index.html`, markdown/json write `DIR/social-hot-每日简报-<date>.md/.json`
- Added built-in scheduling via `schedule install|status|uninstall`: writes OS-level jobs (launchd user agents `com.social-hot.collect` / `com.social-hot.brief` on macOS, crontab marker block elsewhere) that fetch snapshots and regenerate the HTML page at 09:00/14:00/21:00 plus a 21:05 brief refresh; options `--times`, `--brief-time`, `--snap-dir`, `--brief-dir`, `--log`, `--limit`, `--keep`, `--top`, `--refresh`, `--python`, `--backend`, `--dry-run`; launchd loading is verified via `launchctl print` and fails loudly with a manual bootstrap hint when the caller environment blocks `launchctl`
- No external automation platform is required; scheduling lives inside the skill itself
- Tests: 88 offline tests (HTML rendering/escaping, brief output dirs, schedule spec/cron block/launchd plists/CLI dry-run)
- Docs: README / SKILL.md updated

## 0.5.0 (2026-12-21)

- Added `trend --dir DIR [--platform slug|all] [--window N] [--top N] [--min-streak N] [--as-of YYYY-MM-DD]`: snapshot-based trend analysis with persistent streaks (consecutive appearances ending at the latest snapshot), heat growth (numeric heat delta/percent within the same platform and item, falling back to rank gain when heat is unavailable or flat) and cross-platform diffusion order (earliest appearance per platform for topics seen on ≥2 platforms)
- Added `brief --dir DIR [--date YYYY-MM-DD] [--platform slug|all] [--top N] [--title TEXT] [--output FILE]`: renders a daily Markdown brief (cross-platform topics, new/dropped/moved vs previous snapshot, diffusion order, persistent items, heat risers, per-platform Top N, data notes) from the latest snapshot of each platform on that date; JSON output also available
- Added `--as-of YYYY-MM-DD` to `diff` and trend/brief internals so comparisons can be cut off at a given date (snapshot filename dates, UTC+8)
- `doctor --live`: probes are now single attempts with a strict `--timeout` (no retry/backoff, no 25s floor for Xiaohongshu), so slow platforms no longer stall the run
- Fixed: `item()` drops heat labels that rendered a missing value as text (e.g. "热度 None")
- CI: Python 3.9 pinned to ubuntu-24.04 (no 3.9 build for ubuntu-26.04), actions upgraded to checkout@v7 / setup-python@v7
- Tests: 80 offline tests (trend persistence/heat growth/diffusion, window & as-of, brief data & Markdown, CLI, live-probe policy)
- Docs: README / SKILL.md updated

## 0.4.0 (2026-12-19)

- Structured error codes: failed results now carry `error_code` (`http_403`, `http_429`, `network_error`, `timeout`, `non_json`, `parse_error`, `empty_result`, `api_error`, `auth_error`, `missing_token`, `sources_exhausted`, `unexpected_error`)
- Added `doctor --live [--platform slug,slug|all] [--timeout N]`: concurrent real 1-item probes with latency, backend and error codes (cache bypassed)
- Proxy routing rules: `--proxy` accepts a URL or comma-separated `scope=URL` rules with scopes `all`, `intl` (x/tiktok/youtube/reddit/threads), `cn`, or a platform slug; `direct` forces direct; most specific scope wins
- HTTP retries: 429 now retried once and honours `Retry-After` (capped at 8s); 5xx retried once; backoff adds jitter; 403 not retried
- Clustering recall: shared `#topic#` hashtags match; a 2-char CJK topic word joins longer titles containing it (e.g. 考研 → 2027考研开考); a platform may contribute several members to one cluster (tags line still shows best rank per platform)
- Snapshots: `fetch --save-dir DIR --keep N` prunes to newest N per platform; new `prune --dir DIR --keep N` command; `diff --compare-to first` compares earliest vs latest snapshot
- Packaging: added `pyproject.toml` and `social-hot` console entry point (`pip install .`, `pipx`, `uv tool`); README links updated to `Axel-Labhub/social-hot`
- Fixed: `doctor --live --platform` accepts comma-separated slugs
- Tests: 68 offline tests (error codes/retries, proxy rules, clustering recall, doctor live, snapshot governance, packaging)
- Docs: README / SKILL.md updated

## 0.3.0 (2026-12-19)

- `fetch all`: added cross-platform topic clustering (`cross_platform` in JSON, "跨平台热议话题" section in Markdown); `--no-cluster` to opt out
- Added snapshots: `fetch --save-dir DIR` stores successful results per platform; new `diff --dir DIR [--platform slug|all]` command lists new / dropped / moved entries between the latest two snapshots
- Fixed: `hot_x` now tolerates non-dict FxTwitter payloads and falls through to HTML fallbacks
- Fixed: `fetch all --platforms` with an empty selection no longer falls back to fetching all platforms
- Markdown summary marks cached results (`OK（缓存）`)
- Tests: 41 offline tests (clustering, snapshot diff, CLI smoke tests)
- Docs: README / SKILL.md updated

## 0.2.0 (2026-12-18)

- X trends: added third fallback source (getdaytrends.com) after FxTwitter and trends24.in
- Added optional result cache: `--cache-minutes N` (stored in `~/.cache/social-hot`)
- Added `--platforms a,b,c` filter for `fetch all`
- `--proxy` and `--cache-minutes` now also accepted after the `fetch` subcommand
- Added fixture-based offline tests for all 12 platform adapters (24 tests total)
- Added GitHub Actions workflow for offline tests
- Docs: README / SKILL.md updated

## 0.1.0 (2026-12-18)

- Initial release: 12-platform public hot-list fetcher (stdlib only)
- 8 platforms with zero-config free sources; YouTube/Reddit with optional official APIs;
  Threads via official API; TikTok via TikWM
- Markdown and JSON output, concurrent `fetch all`, `platforms` and `doctor` commands
