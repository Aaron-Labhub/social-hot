# Changelog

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
