# social-hot

> 12 个社媒平台的公开热榜 / 热门话题抓取 Skill 与 CLI，纯 Python 标准库实现，零依赖。

支持平台：**B站、抖音、微博、知乎、小红书、快手、微信公众号、X、TikTok、YouTube、Reddit、Threads**。

输出结构化数据（Markdown / JSON）：排名、标题、链接、作者、热度、互动指标、采集时间与来源。

---

## 特性

- **零依赖**：只用 Python 3.9+ 标准库，单文件 `scripts/hot.py`
- **并发抓取**：`fetch all` 并发请求 12 个平台，单个平台失败不影响整体
- **两级数据源**：8 个平台免凭据直连；YouTube / Reddit 支持官方 API（公开兜底页已不可靠）；Threads 走官方 API
- **结构化输出**：Markdown 表格 + 每条链接；JSON 便于二次处理与入库
- **结构化错误码**：失败结果带 `error_code`（`http_403` / `http_429` / `network_error` / `timeout` / `missing_token` / `parse_error` 等），便于区分网络问题与接口改版
- **跨平台话题聚类**：`fetch all` 自动把同一话题在多平台同时上榜的条目归为一组（支持 `#话题#` 标签、短词合并、同平台多条）
- **快照与变化对比**：`--save-dir` 保存每次抓取（含 `limit`），`--keep N` 自动保留最新 N 份；`diff` 对比相邻两次或首次→最新，列出新上榜 / 掉榜 / 排名变化；对比自动截断到两份快照的共同深度（如 5 条 vs 10 条只比前 5），避免榜单变长被误判为新上榜
- **趋势分析**：`trend` 基于多份快照计算持续在榜（连续在榜轮次）、热度增速（热度值变化百分比，无热度值时按排名上升）、跨平台扩散顺序（同一话题在各平台首次出现的时间先后）；窗口内深度不一致时按最浅快照的共同深度计算
- **每日热点简报**：`brief` 从快照目录生成日报（跨平台热议、新上榜/掉榜/排名变化、趋势亮点、各平台 Top N、数据说明），支持 Markdown / JSON / 自包含 HTML 网页（搜索与平台筛选、排名 sparkline、变化列表折叠、刷新保持筛选与滚动位置、数据过期提醒、键盘快捷键、历史归档卡片与日期切换）
- **内置定时调度**：`schedule install` 直接写入系统级计划任务（macOS launchd / Linux crontab，不依赖任何外部调度平台）：每天定时抓取快照并重新生成同一份 `index.html`；`--proxy` 会写入定时抓取命令（推荐 `--proxy auto`）；`schedule status` / `schedule uninstall` 查看与卸载
- **可控网络**：默认直连（忽略环境变量代理）；`--proxy auto` 自动读取系统代理（macOS `scutil --proxy` → `HTTPS_PROXY`/`HTTP_PROXY` → 探测本地 7897/7890/1087/10809），海外平台走代理、国内直连；也可用单 URL 或 `scope=URL` 分流规则；`--proxy` 可放在子命令前或后；429 尊重 `Retry-After` 退避
- **可诊断**：`doctor` 查看凭据与路由就绪状态，`doctor --live` 逐平台真实探测并给出耗时与错误码（单次请求、严格超时、不重试）

## 安装

```bash
git clone https://github.com/Axel-Labhub/social-hot.git
cd social-hot
python3 -IB scripts/hot.py platforms
```

也可以作为命令行工具安装（任选其一，零运行时依赖）：

```bash
pipx install git+https://github.com/Axel-Labhub/social-hot.git
# 或
uv tool install git+https://github.com/Axel-Labhub/social-hot.git
# 或本地构建
pip install .
social-hot fetch all --limit 5
```

作为 Agent Skill 使用：把整个 `social-hot/` 目录放进 skills 目录（如 `~/.workbuddy-ai/skills/` 或项目的 `.workbuddy-ai/skills/`），新开对话即可被识别。也可通过 `npx skills add Axel-Labhub/social-hot` 分发（仓库根目录含 `SKILL.md`）。

## 用法

```bash
python3 -IB scripts/hot.py platforms            # 查看支持平台
python3 -IB scripts/hot.py doctor               # 检查凭据与路由
python3 -IB scripts/hot.py doctor --live        # 真实探测 12 平台（并发、绕过缓存、带耗时）
python3 -IB scripts/hot.py fetch bilibili --limit 10
python3 -IB scripts/hot.py fetch all --limit 5 --format markdown
python3 -IB scripts/hot.py fetch all --limit 5 --format json > hot.json

# 国内直连、海外平台走代理（规则：all / intl / cn / 平台 slug）
python3 -IB scripts/hot.py fetch all --limit 5 --proxy "intl=http://127.0.0.1:7890,cn=direct"
# 自动探测系统代理：海外平台走代理、国内直连（也可放在子命令后面）
python3 -IB scripts/hot.py fetch all --limit 5 --proxy auto
python3 -IB scripts/hot.py doctor --live --proxy auto

# 保存快照并只保留每个平台最新 10 份，随后对比
python3 -IB scripts/hot.py fetch all --limit 10 --save-dir snapshots --keep 10
python3 -IB scripts/hot.py diff --dir snapshots --platform all --format markdown
python3 -IB scripts/hot.py diff --dir snapshots --compare-to first   # 首次快照 → 最新
python3 -IB scripts/hot.py prune --dir snapshots --keep 10           # 单独清理旧快照

# 趋势分析（持续在榜 / 热度增速 / 跨平台扩散顺序）
python3 -IB scripts/hot.py trend --dir snapshots --top 5
python3 -IB scripts/hot.py trend --dir snapshots --platform bilibili --window 10 --format json

# 每日热点简报（Markdown / JSON / HTML 网页）
python3 -IB scripts/hot.py brief --dir snapshots --top 5
python3 -IB scripts/hot.py brief --dir snapshots --date 2026-12-19 --output brief-20261219.md
python3 -IB scripts/hot.py brief --dir snapshots --top 5 --format html --output-dir web --refresh 300
python3 -IB scripts/hot.py brief --dir snapshots --top 5 --format html --output-dir web --refresh 300 --archive-all  # 回填所有快照日期的归档页

# 内置定时任务：每天 09:00/14:00/21:00 抓取并更新网页，21:05 再刷新一次简报
python3 -IB scripts/hot.py schedule install --snap-dir snapshots --brief-dir web --proxy auto
python3 -IB scripts/hot.py schedule status
python3 -IB scripts/hot.py schedule uninstall
```

参数：

| 参数 | 说明 |
|---|---|
| `--limit N` | 每平台条数，默认 10，上限 100 |
| `--region US` | 仅对 tiktok / youtube / threads 生效 |
| `--timeout 15` | 单请求超时（秒）；每个平台另有硬性总预算（普通抓取 `timeout + 5s`，`doctor --live` 严格等于 `timeout`），小红书适配器超时下限 20s 但受总预算约束 |
| `--proxy RULES` | 单 URL 应用于全部平台；`auto` 自动探测系统代理并设为 `intl=代理,cn=direct`；或逗号分隔 `scope=URL` 规则，scope 为 `all` / `intl`（X、TikTok、YouTube、Reddit、Threads）/ `cn`（其余）/ 平台 slug，`direct` 强制直连，`auto` 在运行时解析。优先级：平台 > 分组 > all > 直连。默认直连并忽略环境代理；也可用环境变量 `SOCIAL_HOT_PROXY`；`--proxy` 可放在子命令前或后 |
| `--cache-minutes N` | 成功结果缓存 N 分钟（`~/.cache/social-hot`），0 为关闭 |
| `--platforms a,b,c` | 仅 `fetch all` 生效，限定抓取的平台子集 |
| `--no-cluster` | 仅 `fetch all` 生效，关闭跨平台话题聚类（JSON 中 `cross_platform` 为 `null`） |
| `--save-dir DIR` | `fetch` 生效：把成功结果按 `<DIR>/<platform>/<时间戳>.json` 存为快照 |
| `--keep N` | 配合 `--save-dir`：每个平台只保留最新 N 份快照（0 = 全部保留，默认 0） |
| `--format` | `markdown`（默认）或 `json` |

`diff` 子命令参数：

| 参数 | 说明 |
|---|---|
| `--dir DIR` | 必填，`--save-dir` 写入的快照目录 |
| `--platform SLUG` | 平台 slug 或 `all`（默认 `all`） |
| `--compare-to prev\|first` | `prev`（默认）对比最近两份快照；`first` 对比最早与最新快照 |
| `--as-of YYYY-MM-DD` | 只使用该日期及之前的快照（可选） |
| `--format` | `markdown`（默认）或 `json` |

`prune` 子命令：`--dir DIR --keep N [--format json]`，只删除符合时间戳命名规则的快照文件，保留每个平台最新 N 份。

`trend` 子命令参数：

| 参数 | 说明 |
|---|---|
| `--dir DIR` | 必填，快照目录 |
| `--platform SLUG` | 平台 slug 或 `all`（默认 `all`） |
| `--window N` | 每个平台最多分析最近 N 份快照（默认 20，`0` 为全部） |
| `--top N` | 每个列表最多输出 N 条（默认 5，`0` 为全部；`*_total` 字段仍为完整计数） |
| `--min-streak N` | 「持续在榜」所需的最少连续在榜轮次（默认 2） |
| `--as-of YYYY-MM-DD` | 只使用该日期及之前的快照（可选） |
| `--format` | `markdown`（默认）或 `json` |

`brief` 子命令参数：

| 参数 | 说明 |
|---|---|
| `--dir DIR` | 必填，快照目录 |
| `--date YYYY-MM-DD` | 简报日期，取当日各平台最新快照（默认：目录中最新有快照的日期） |
| `--platform SLUG` | 平台 slug 或 `all`（默认 `all`） |
| `--top N` | 各平台 Top N 与各榜单条数（默认 5） |
| `--title TEXT` | 自定义简报标题（默认「每日热点简报 · 日期」） |
| `--output FILE` | 同时把渲染结果写入文件（Markdown / JSON / HTML，随 `--format`） |
| `--output-dir DIR` | 写入目录：`--format html` 写 `DIR/index.html`，同时写 `DIR/archive/<日期>.html`、`DIR/archive/manifest.json` 和 `DIR/archive/index.html`；Markdown/JSON 写 `DIR/social-hot-每日简报-<日期>.md/.json` |
| `--refresh N` | 仅 `--format html`：页面每 N 秒检查更新（无 JS 时回退为 `meta refresh`；有 JS 时保持筛选与滚动位置，输入框聚焦/标签页隐藏时跳过）；默认 0 关闭 |
| `--archive-all` | 仅 `--format html --output-dir`：额外为快照目录中的每个日期生成归档页（一次性回填；日常运行自动归档当日） |
| `--format` | `markdown`（默认）、`json` 或 `html` |

`schedule` 子命令（内置定时调度，写入系统计划任务）：

| 参数 | 说明 |
|---|---|
| `install\|uninstall\|status` | 位置参数：安装（覆盖旧配置）、卸载、查看状态 |
| `--backend auto\|launchd\|cron` | 默认 `auto`：macOS 用 launchd（`~/Library/LaunchAgents/com.social-hot.collect.plist`、`com.social-hot.brief.plist`），其余用 crontab（带 `# >>> social-hot schedule >>>` 标记块，不影响其他条目） |
| `--times 09:00,14:00,21:00` | 每天抓取快照并重新生成网页的时间点（逗号分隔 HH:MM） |
| `--brief-time 21:05` | 每天额外刷新一次简报页面的时间（传空字符串禁用） |
| `--snap-dir DIR` | 快照目录（默认 `./social-hot-snapshots`） |
| `--brief-dir DIR` | 网页 `index.html` 与日志所在目录（默认 `.`） |
| `--log FILE` | 任务日志（默认 `<brief-dir>/social-hot-schedule.log`） |
| `--limit / --keep / --top` | 定时抓取条数（10）、每平台保留快照数（90）、页面每平台条数（5） |
| `--refresh N` | 写入页面的自动刷新秒数（默认 300，0 关闭） |
| `--proxy RULES` | 写入定时抓取命令的代理参数（推荐 `--proxy auto`；定时任务环境没有 shell 代理变量，需显式写入） |
| `--python PATH` | 定时任务使用的 Python 解释器（默认当前解释器；建议显式指定稳定的系统 Python，如 `/usr/bin/python3`） |
| `--dry-run` | 只打印将生成的 cron 块 / launchd plist，不实际安装 |

`doctor --live` 参数：`--platform slug[,slug...]|all`（默认 `all`）、`--timeout 10`、`--format markdown|json`、`--proxy`。live 探测为单次请求（不重试、无退避），每个平台有严格的总时间预算（等于 `--timeout`），因此慢平台不会拖长整轮探测。

退出码：`0` 成功（`diff` 为至少一个平台有基线或对比结果，`trend` 为至少一个平台有 ≥2 份快照，`brief` 为成功生成，`doctor --live` 为至少一个平台探测成功）；`2` 该平台失败 / 全部失败 / 目录无快照或指定日期无快照 / 非法日期或代理规则。

## 平台与数据源

| 平台 | slug | 数据源 | 凭据 | 实测（2026-12-19） |
|---|---|---|---|---|
| B站 | `bilibili` | `api.bilibili.com` 热门 API | 无 | ✅ |
| 抖音 | `douyin` | 抖音 web 热榜 API | 无 | ✅ |
| 微博 | `weibo` | `weibo.com/ajax/statuses/hot_band` | 无 | ✅ |
| 知乎 | `zhihu` | `api.zhihu.com/topstory/hot-list` | 无 | ✅ |
| 小红书 | `xiaohongshu` | `rednote.com/en/trends` SSR 状态 | 无 | ✅ |
| 快手 | `kuaishou` | GraphQL `visionHotRank` | 无 | ✅ |
| 微信公众号 | `wechat` | `qnmlgb.tech` 精选文章 | 无 | ✅（非严格热榜） |
| X | `x` | FxTwitter → trends24.in → getdaytrends.com（按 `--region` 指定国家页） | 无 | ✅（限流时自动回退） |
| TikTok | `tiktok` | TikWM `/api/feed/list` | 无 | ⚠️ 直连易 403，走代理可通 |
| YouTube | `youtube` | 官方 API v3（`mostPopular`）；公开 trending 页已下线 | 必需 `YOUTUBE_API_KEY` | ⚠️ 需 Key |
| Reddit | `reddit` | 官方 OAuth / `r/all/hot.json`（公开 JSON 常被 403/429） | 推荐 `REDDIT_CLIENT_ID`、`REDDIT_CLIENT_SECRET` | ⚠️ 需 OAuth |
| Threads | `threads` | `graph.threads.com/v1.0/trending_topics` | 必需 `THREADS_ACCESS_TOKEN` | ⚠️ 仅 BR/JP/TW/US/VN |

> 「实测」为开发环境（中国大陆网络 + 系统代理）下 `doctor --live` 的结果：免 Key 可通 9/12（国内 7 平台 + X + 走代理的 TikTok）；YouTube / Reddit / Threads 需配置官方凭据后可达 12/12。

## 配置官方凭据（可选）

```bash
# YouTube（Google Cloud → 启用 YouTube Data API v3 → 创建 API Key）
export YOUTUBE_API_KEY="..."

# Reddit（reddit.com/prefs/apps 创建 script 类型应用）
export REDDIT_CLIENT_ID="..."
export REDDIT_CLIENT_SECRET="..."
export REDDIT_USER_AGENT="social-hot/0.4 by u/<your-reddit-username>"

# Threads（Meta 开发者应用，需 trending_topics 权限）
export THREADS_ACCESS_TOKEN="..."
```

配置后无需改代码，`doctor` 会显示切换为 `official API` / `official OAuth` 模式。

## 输出格式

单个平台 JSON：

```json
{
  "platform": "bilibili",
  "name": "B站",
  "status": "ok",
  "backend": "bilibili_popular_api",
  "retrieved_at": "2026-12-18T22:05:00+08:00",
  "limit": 5,
  "count": 5,
  "items": [
    {
      "rank": 1,
      "title": "……",
      "url": "https://www.bilibili.com/video/BV.../",
      "author": "……",
      "heat": 1160637,
      "heat_label": "播放 1160637",
      "metrics": {"views": 1160637, "likes": 1, "comments": 1, "shares": 1, "bookmarks": 1},
      "published_at": "2026-12-17T15:10:23+00:00",
      "platform_rank": 1
    }
  ],
  "error": null,
  "error_code": null
}
```

失败时 `status` 为 `failed`，`error` 为可读原因，`error_code` 为稳定的机器可读错误码：

| error_code | 含义 |
|---|---|
| `http_403` / `http_404` / `http_429` / `http_5xx` | 源站返回对应 HTTP 状态 |
| `network_error` | DNS、连接重置、TLS 等网络错误（已重试后仍失败） |
| `timeout` | 请求超时 |
| `non_json` | 期望 JSON 但响应不是合法 JSON |
| `parse_error` | 页面/响应结构变化导致解析不出条目 |
| `empty_result` | 响应正常但没有条目 |
| `api_error` | 接口返回业务错误码 |
| `auth_error` | OAuth 换取 token 失败 |
| `missing_token` | 缺少必需的凭据（如 Threads） |
| `sources_exhausted` | 多级回退源全部失败（如 X） |
| `unexpected_error` | 适配器抛出未分类异常 |

`fetch all` 输出 `{generated_at, limit, summary:{total, ok, failed}, platforms:[...], cross_platform:[...]}`。

`cross_platform` 为跨平台聚类结果（至少出现在 2 个平台）：

```json
[
  {
    "topic": "某品牌新机发布",
    "platform_count": 2,
    "platforms": ["weibo", "zhihu"],
    "members": [
      {"platform": "weibo", "name": "微博", "rank": 1, "title": "某品牌新机发布",
       "url": "https://s.weibo.com/weibo?q=...", "heat_label": "热度 13632778"},
      {"platform": "zhihu", "name": "知乎", "rank": 3, "title": "如何评价某品牌新机发布？",
       "url": "https://www.zhihu.com/question/...", "heat_label": "6681 万热度"}
    ]
  }
]
```

`diff` 输出 `{generated_at, dir, compare_to, platforms:[...]}`，每个平台：

```json
{
  "platform": "bilibili", "name": "B站", "status": "ok",
  "previous_at": "2026-12-19T09:51:47+08:00", "current_at": "2026-12-19T09:52:22+08:00",
  "depth": {"previous": 5, "current": 10, "compared": 5}, "truncated": true,
  "new": [{"rank": 2, "title": "新话题", "url": "https://..."}],
  "dropped": [{"prev_rank": 4, "title": "掉榜话题", "url": "https://..."}],
  "moved": [{"title": "上升话题", "url": "https://...", "prev_rank": 3, "rank": 1, "delta": 2}],
  "message": null
}
```

`status` 取值：`ok`（有对比）、`baseline`（仅 1 份快照）、`no_snapshot`（无快照）、`error`（快照不可读）。`delta` 为正表示排名上升。`depth` 记录两次快照各自可观测的榜单深度与本次比较使用的共同深度（旧快照无 `limit` 时按连续排名 1..N 推断；排名不连续的旧快照视为深度未知、不截断）；`truncated=true` 表示本次已按共同深度截断。

`trend` 输出 `{generated_at, dir, window, as_of, min_streak, top, summary, platforms:[...], diffusion:[...]}`：

```json
{
  "summary": {"platforms_total": 12, "platforms_with_trend": 8, "persistent_items": 12,
              "rising_items": 4, "diffusion_topics": 2},
  "platforms": [{
    "platform": "bilibili", "name": "B站", "status": "ok",
    "snapshot_count": 6, "first_at": "2026-12-19T09:00:00+08:00", "last_at": "2026-12-19T12:00:00+08:00",
    "depth": 5, "truncated": true,
    "persistent_total": 3, "rising_total": 2,
    "persistent": [{"rank": 1, "title": "……", "url": "https://…", "streak": 4, "appearances": 5,
                    "snapshots_total": 6, "first_seen": "2026-12-19T10:00:00+08:00",
                    "last_seen": "2026-12-19T12:00:00+08:00", "rank_delta": 2, "heat": 2000}],
    "rising": [{"title": "……", "url": "https://…", "basis": "heat", "rank": 1, "first_rank": 3,
                "rank_delta": 2, "heat": 2000, "first_heat": 1000, "heat_delta": 1000,
                "heat_growth_pct": 100.0, "span_minutes": 120, "streak": 4, "appearances": 5,
                "first_seen": "2026-12-19T10:00:00+08:00", "last_seen": "2026-12-19T12:00:00+08:00"}]
  }],
  "diffusion": [{
    "topic": "某品牌发布新机", "platform_count": 3, "platforms": ["weibo", "zhihu", "douyin"],
    "first_seen": "2026-12-19T09:00:00+08:00", "last_seen": "2026-12-19T11:00:00+08:00", "span_minutes": 120,
    "order": [{"platform": "weibo", "name": "微博", "first_seen": "2026-12-19T09:00:00+08:00",
               "rank": 1, "title": "某品牌发布新机", "url": "https://…"}]
  }]
}
```

- `persistent`：最新快照中仍在榜且连续在榜次数 ≥ `min_streak` 的条目（`streak` 为截至最新快照的连续次数，`appearances` 为窗口内出现份数，`rank_delta` 为正表示较连续在榜起点排名上升）。
- `rising`：最新快照中的上升条目。`basis="heat"` 表示有可比数值热度且热度上涨（`heat_growth_pct`、`first_heat`→`heat`、`span_minutes`）；`basis="rank"` 表示无热度值或热度未涨、按排名上升（`rank_delta`）。`rising_total` / `persistent_total` 为截断前总数。
- `diffusion`：把窗口内所有快照的条目按同一套聚类规则归组后，取 ≥2 个平台的话题，`order` 为各平台**首次出现**的时间顺序（同平台只取最早一条），`span_minutes` 为最晚与最早首次出现的时间差。
- 深度对齐：`diff` 只比较两份快照都能观测到的排名（`min(depth)`）；`trend` / `diffusion` 只使用窗口内最浅快照的深度（平台级 `depth` / `truncated`），因此榜单从 5 条扩到 10 条不会产生假的新上榜、假持续在榜或假扩散。
- 平台 `status`：`ok`（≥2 份快照）、`baseline`（仅 1 份）、`no_snapshot`（无快照）。

`brief` 输出 `{generated_at, title, date, data_at, dir, top, summary, missing, cross_platform, changes, trend:{platforms, diffusion}, platforms}`：`data_at` 为当日收录平台中最新的快照时间，`platforms` 为当日各平台最新快照（每个 item 额外带 `rank_history`：近 12 份快照的排名序列，未上榜为 `null`），`cross_platform` 为当日跨平台聚类，`changes` 为 `diff` 的每平台结果（截至当日），`trend` 复用 `trend` 的分析结果，`missing` 为当日无快照的平台。旧快照里的占位热度（`heat=0` / `热度 0`）在读取时统一清洗为无热度值。

`--format html` 渲染同一份数据的自包含网页（内联 CSS 与 JS，无外部依赖，支持浅色/深色主题）：包含可点击跳转的统计卡片、搜索框与平台筛选、跨平台热议、新上榜与排名变化、跨平台扩散顺序、持续在榜与热度增速表格、各平台 Top N 卡片（含近 12 份快照的排名 sparkline）、数据说明；页头有数据时间与日期切换（上一期/下一期/历史归档），页脚显示生成时间。章节计数会标明截断（如「显示 5 / 共 6 组」）；「新上榜与排名变化」按平台渲染为可折叠卡片（摘要行显示新上榜/掉榜/上升/下降数量），超过 8 条的组默认折叠，筛选时自动展开命中项；统计卡片可点击跳到对应章节；快捷键 `/` 聚焦搜索、`←` / `→` 切换上/下一期、`Esc` 清除搜索。数据过期提醒：最新快照超过 12 小时（或页面超过 12 小时未被重新生成）时显示提示横幅，归档页不显示。默认写入 `--output-dir` 下的 `index.html`，并同时归档到 `archive/<日期>.html`（附 `archive/manifest.json` 与卡片式 `archive/index.html` 索引页：星期、最新标记、统计标签、变化量条）；定时任务每次运行覆盖更新 `index.html` 并新增当日归档。`--refresh N` 只写入最新页的 `<meta http-equiv="refresh">`（归档页不自动刷新）供无 JS 客户端使用；有 JS 时由脚本接管，定时检查 `social-hot-generated` 版本，只在数据变化时重载，并在 `sessionStorage` 保存/恢复搜索词、平台筛选与滚动位置。所有动态文本做 HTML 转义，非 `http(s)` 链接不会生成 `href`。

`doctor --live` 输出 `{version, generated_at, timeout, proxy_rules, proxy_auto, summary:{total, ok, failed}, platforms:[...]}`，每个平台含 `ready`、`mode`、`status`、`latency_ms`、`count`、`backend`、`error_code`、`error`；`proxy_auto` 记录 `auto` 是否启用、解析出的代理与来源（`scutil` / 环境变量 / `port-probe`）。

## 已知限制

1. **热度口径不统一**：抖音/快手为热度值，微博为热度，知乎为「万热度」，小红书为搜索人数，X/公众号无热度。**不可跨平台比较数值**。
2. **置顶/推广位**：抖音、微博、快手榜单可能返回重复的 `platform_rank`；置顶条目的占位热度（`heat=0`）会被视为无热度值，不再显示「热度 0」；旧版本写下的快照在读取时也会按同一规则清洗。
3. **X 为美国区趋势**，非全球榜；FxTwitter 接口可能限流返回空数组，此时依次回退 trends24.in（常 403）与 getdaytrends.com（按 `--region` 请求对应国家页，如 `/united-states/`）；**微信公众号**为精选文章推荐流，不是严格热榜。
4. **TikTok** 免费源 TikWM 直连可能被 Cloudflare 拦截（HTTP 403），使用 `--proxy auto` 或代理规则通常可恢复。
5. **YouTube** 已下线公开 trending 页（现在会重定向到首页），免费 HTML 兜底不再可用；请在 Google Cloud 启用 YouTube Data API v3 并设置 `YOUTUBE_API_KEY`，否则返回 `missing_token`。**Reddit** 公开 `hot.json` 对云/代理 IP 常返回 403/429，推荐在 reddit.com/prefs/apps 创建免费 script 应用并设置 `REDDIT_CLIENT_ID` / `REDDIT_CLIENT_SECRET`；未配置时会返回带配置提示的 `http_403`。
6. **Threads** 无免费公开热榜，必须官方 Token，且仅支持 BR/JP/TW/US/VN。
7. 热榜是实时快照，平台随时可能调整接口；适配器集中在 `scripts/hot.py` 的 `hot_*` 函数，便于单独修复。
8. **跨平台聚类是启发式**：中文按二元组、英文按单词做词元；以下任一条件归组：共享任一 `#话题#` 标签；共享 ≥2 个词元且包含度 ≥0.5；共享 1 个 ≥5 字符英文强词元且包含度 ≥0.6；或一方仅由该 2 字中文词构成（如「考研」并入「2027考研开考」）。只输出 ≥2 个平台的组；每组可含同平台多条（按平台顺序与排名排序），`platform_count` 按去重平台数计算。短词规则可能带来少量误合并，结论前请人工核对原文。
9. **快照只保存成功结果**：`--save-dir` 不写入失败平台；`diff` 按标题归一化（忽略大小写、标点、`#`）匹配条目；`--keep N` / `prune` 只删除符合 `YYYYMMDDTHHMMSSffffff.json` 命名规则的文件，不会动目录内其他文件。
10. **代理与重试**：默认忽略环境变量代理直连；`--proxy auto` 会依次读取 macOS `scutil --proxy`、`HTTPS_PROXY`/`HTTP_PROXY`、探测本地 7897/7890/1087/10809，并设为 `intl=代理,cn=direct`；按平台分流规则只对显式配置的 scope 生效。429 与 5xx 会重试一次并尊重 `Retry-After`（上限 8 秒）；403 不重试。每个平台的抓取有硬性总预算（普通抓取 `--timeout + 5s`，`doctor --live` 严格等于 `--timeout`），由后台线程强制执行；小红书适配器超时下限 20 秒但受总预算约束，慢平台不会拖长整批。
11. **趋势分析依赖快照历史**：`trend` / `brief` 只读取 `--save-dir` 保存的成功快照（按文件名时间戳排序）；至少 2 份快照才能计算持续在榜与热度增速，跨平台扩散需要话题在 ≥2 个平台出现。`--window` 截断后 `streak` / `appearances` 只在窗口内计算；`--as-of` / `--date` 按快照文件名的本地日期（UTC+8）过滤。热度增速仅在同平台、同一条目的数值热度之间比较（置顶/无热度值的条目不参与，改按排名上升）；条目跨快照按归一化标题匹配，标题大改会被视为新条目。窗口内快照深度不一致时按最浅快照的共同深度计算（`depth` / `truncated`），避免榜单扩条带来的假趋势。
12. **每日简报是模板化汇总**：`brief` 不含实时抓取，内容取决于当日快照覆盖的平台；无快照平台会在「数据说明」列出。`cross_platform` / `diffusion` 均为启发式聚类结果，可能存在误合并或漏合并，引用前请核对原始标题与链接。
13. **内置定时任务依赖系统调度器**：macOS 用 launchd（`gui/<uid>` 用户级，登录后生效；可用 `launchctl print gui/$(id -u)/com.social-hot.collect` 排查），Linux 用 crontab（需 cron 服务运行）。任务使用安装时解析出的绝对路径（Python 解释器、快照目录、页面目录），移动仓库或更换 Python 后请重新 `schedule install`；卸载请用 `schedule uninstall`（不要手工删一半）。定时任务抓取后覆盖 `index.html` 并把当日页面归档到 `archive/<日期>.html`（同时更新 `archive/manifest.json` 与 `archive/index.html`），不依赖网络服务或第三方平台。
14. **受限环境需在系统终端执行安装**：在应用沙箱内（如某些桌面 Agent 的运行环境）`launchctl bootstrap` 可能返回 `Input/output error`、`crontab` 可能提示 `operation not permitted`，此时 plist/页面配置已写出但任务未加载（`schedule status` 显示 `plist=yes loaded=no`）。请在系统「终端」里重新执行同一条 `schedule install` 命令（或按提示执行 `launchctl bootstrap gui/$(id -u) ~/Library/LaunchAgents/com.social-hot.collect.plist`）。
15. **快照深度对齐**：0.7.0 起快照写入 `limit`；旧快照无 `limit` 时按连续排名 1..N 推断深度。`diff` / `brief` 的「新上榜 / 掉榜 / 排名变化」只在两次快照共同可观测的排名内比较（页面与 Markdown 会标注「按共同深度 #1–N 对比」），`trend` / `diffusion` 按窗口内最浅快照的深度计算；需要完整 10 条趋势时请保持所有快照使用相同 `--limit`。
16. **历史归档**：`--format html --output-dir` 每次运行都会把当日页面写入 `archive/<日期>.html` 并更新 `archive/manifest.json` 与 `archive/index.html`；历史归档页是生成时的静态副本，不会随新数据重算（需要重算可用 `--archive-all` 重新生成）。页头日期切换只列出已有归档文件的日期；`archive/` 目录可整体拷走或部署到静态托管。

## English

A zero-dependency Python CLI / Agent Skill that fetches public hot lists and trending
topics from 12 platforms: Bilibili, Douyin, Weibo, Zhihu, Xiaohongshu, Kuaishou,
WeChat Official Accounts, X, TikTok, YouTube, Reddit and Threads.

```bash
python3 -IB scripts/hot.py fetch all --limit 5 --format markdown
python3 -IB scripts/hot.py fetch bilibili --limit 10 --format json
```

Output items include rank, title, url, author, heat, metrics, published_at and
source backend; failed platforms carry a stable `error_code`. `fetch all` also
returns `cross_platform` clusters (topics trending on two or more platforms,
hashtag-aware). Use `fetch --save-dir DIR [--keep N]` plus `diff --dir DIR
[--compare-to first]` to track new, dropped and moved entries; `prune --dir DIR
--keep N` trims old snapshots. `trend --dir DIR` adds persistence streaks, heat
growth and cross-platform diffusion order, and `brief --dir DIR [--date D]
[--output FILE] [--format html --output-dir DIR [--refresh N]]` renders a daily
Markdown/JSON brief or a self-contained, regenerable `index.html` page with
in-page search, platform filter, rank sparklines, date switcher and a
`archive/<date>.html` history (use `--archive-all` to backfill every snapshot
date). The page keeps filters and scroll position across refreshes and only
reloads when the embedded data version changes.
`schedule install|status|uninstall` wires the built-in OS scheduler (launchd on
macOS, crontab on Linux) to fetch snapshots and refresh that page on a daily
schedule, with no external automation service. `doctor --live` probes every
platform with latency and error codes (single attempt, strict timeout).
`--proxy` accepts a URL, `auto` (detect the system proxy for overseas platforms,
domestic direct), or scope rules such as `intl=http://127.0.0.1:7890,cn=direct`;
it may be placed before or after the subcommand, and `schedule install --proxy auto`
embeds it into the scheduled fetch. Snapshots record `limit`, and `diff` / `trend` /
`brief` align comparisons to the shallowest common depth so a 5→10 item list change
never shows up as fake new entries. YouTube now requires `YOUTUBE_API_KEY` (the
public trending page was retired); Reddit public JSON is usually blocked, so OAuth
credentials are recommended; Threads requires `THREADS_ACCESS_TOKEN` (see `doctor`).

## 测试

```bash
python3 -IB tests/test_offline.py   # 110 项离线单测，不联网（适配器 + 错误码/重试 + 代理规则与 auto + 硬超时 + 聚类 + 快照 diff/深度对齐/清理 + 趋势/扩散 + 每日简报 + HTML 交互/sparkline/归档 + 定时调度 + live 探测策略 + CLI + 打包）
```

## 开源发布清单

- [x] `LICENSE`（MIT）
- [x] `README.md` / `SKILL.md`
- [x] `.gitignore`
- [x] 修改 `README.md` 与 `LICENSE` 中的 `<your-name>`（已替换为 `Axel-Labhub`）
- [x] `git init && git add . && git commit`（v0.1.0 → v0.8.0，含 tag）
- [x] `pyproject.toml` + `social-hot` 命令入口（`pip install .` 可用）
- [x] 在 GitHub 新建仓库并推送：https://github.com/Axel-Labhub/social-hot （公开，含全部分支、提交与 tag）

## License

MIT
