# Changelog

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
