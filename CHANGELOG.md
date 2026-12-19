# Changelog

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
