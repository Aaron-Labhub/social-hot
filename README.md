# social-hot

> 12 个社媒平台的公开热榜 / 热门话题抓取 Skill 与 CLI，纯 Python 标准库实现，零依赖。

支持平台：**B站、抖音、微博、知乎、小红书、快手、微信公众号、X、TikTok、YouTube、Reddit、Threads**。

输出结构化数据（Markdown / JSON）：排名、标题、链接、作者、热度、互动指标、采集时间与来源。

---

## 特性

- **零依赖**：只用 Python 3.9+ 标准库，单文件 `scripts/hot.py`
- **并发抓取**：`fetch all` 并发请求 12 个平台，单个平台失败不影响整体
- **两级数据源**：8 个平台免凭据直连；YouTube / Reddit 支持官方 API + 公开页兜底；Threads 走官方 API
- **结构化输出**：Markdown 表格 + 每条链接；JSON 便于二次处理与入库
- **可控网络**：默认直连（忽略环境变量代理），可用 `--proxy` 显式指定
- **可诊断**：`doctor` 查看凭据与路由就绪状态；失败平台带明确原因

## 安装

```bash
git clone https://github.com/<your-name>/social-hot.git
cd social-hot
python3 -IB scripts/hot.py platforms
```

作为 Agent Skill 使用：把整个 `social-hot/` 目录放进 skills 目录（如 `~/.workbuddy-ai/skills/` 或项目的 `.workbuddy-ai/skills/`），新开对话即可被识别。也可通过 `npx skills add <your-name>/social-hot` 分发（仓库根目录含 `SKILL.md`）。

## 用法

```bash
python3 -IB scripts/hot.py platforms            # 查看支持平台
python3 -IB scripts/hot.py doctor               # 检查凭据与路由
python3 -IB scripts/hot.py fetch bilibili --limit 10
python3 -IB scripts/hot.py fetch all --limit 5 --format markdown
python3 -IB scripts/hot.py fetch all --limit 5 --format json > hot.json
```

参数：

| 参数 | 说明 |
|---|---|
| `--limit N` | 每平台条数，默认 10，上限 100 |
| `--region US` | 仅对 tiktok / youtube / threads 生效 |
| `--timeout 15` | 单请求超时（秒） |
| `--proxy URL` | 显式代理，如 `http://127.0.0.1:7890`；默认直连 |
| `--cache-minutes N` | 成功结果缓存 N 分钟（`~/.cache/social-hot`），0 为关闭 |
| `--platforms a,b,c` | 仅 `fetch all` 生效，限定抓取的平台子集 |
| `--format` | `markdown`（默认）或 `json` |

退出码：`0` 成功；`2` 该平台失败（或全部失败）。

## 平台与数据源

| 平台 | slug | 数据源 | 凭据 | 实测（2026-12-18） |
|---|---|---|---|---|
| B站 | `bilibili` | `api.bilibili.com` 热门 API | 无 | ✅ |
| 抖音 | `douyin` | 抖音 web 热榜 API | 无 | ✅ |
| 微博 | `weibo` | `weibo.com/ajax/statuses/hot_band` | 无 | ✅ |
| 知乎 | `zhihu` | `api.zhihu.com/topstory/hot-list` | 无 | ✅ |
| 小红书 | `xiaohongshu` | `rednote.com/en/trends` SSR 状态 | 无 | ✅ |
| 快手 | `kuaishou` | GraphQL `visionHotRank` | 无 | ✅ |
| 微信公众号 | `wechat` | `qnmlgb.tech` 精选文章 | 无 | ✅（非严格热榜） |
| X | `x` | FxTwitter → trends24.in → getdaytrends.com（美国区） | 无 | ✅（限流时自动回退） |
| TikTok | `tiktok` | TikWM `/api/feed/list` | 无 | ⚠️ 易被 Cloudflare 403 |
| YouTube | `youtube` | 官方 API v3 / trending 页 HTML | 可选 `YOUTUBE_API_KEY` | ⚠️ 需可访问 Google |
| Reddit | `reddit` | 官方 OAuth / `r/all/hot.json` | 可选 `REDDIT_CLIENT_ID`、`REDDIT_CLIENT_SECRET` | ⚠️ 需可访问 Reddit |
| Threads | `threads` | `graph.threads.com/v1.0/trending_topics` | 必需 `THREADS_ACCESS_TOKEN` | ⚠️ 仅 BR/JP/TW/US/VN |

> 「实测」列为本次开发环境（中国大陆网络、无任何 API Key）下的结果：8/12 成功；其余 4 个的失败来自网络不可达、源站 403 或缺少凭据，代码路径均已实现。

## 配置官方凭据（可选）

```bash
# YouTube（Google Cloud → 启用 YouTube Data API v3 → 创建 API Key）
export YOUTUBE_API_KEY="..."

# Reddit（reddit.com/prefs/apps 创建 script 类型应用）
export REDDIT_CLIENT_ID="..."
export REDDIT_CLIENT_SECRET="..."
export REDDIT_USER_AGENT="social-hot/0.1 by u/<you>"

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
  "error": null
}
```

`fetch all` 输出 `{generated_at, limit, summary:{total, ok, failed}, platforms:[...]}`。

## 已知限制

1. **热度口径不统一**：抖音/快手为热度值，微博为热度，知乎为「万热度」，小红书为搜索人数，X/公众号无热度。**不可跨平台比较数值**。
2. **置顶/推广位**：抖音、微博、快手榜单可能返回重复的 `platform_rank`（置顶条目热度为 0），`rank` 字段为顺序位次。
3. **X 为美国区趋势**，非全球榜；FxTwitter 接口可能限流返回空数组，此时依次回退 trends24.in（常 403）与 getdaytrends.com；**微信公众号**为精选文章推荐流，不是严格热榜。
4. **TikTok** 免费源 TikWM 可能被 Cloudflare 拦截（HTTP 403），需稍后重试或更换出口 IP。
5. **YouTube / Reddit** 的公开兜底页在部分网络环境（如中国大陆直连）不可达，建议配置官方 Key 或使用 `--proxy`。
6. **Threads** 无免费公开热榜，必须官方 Token，且仅支持 BR/JP/TW/US/VN。
7. 热榜是实时快照，平台随时可能调整接口；适配器集中在 `scripts/hot.py` 的 `hot_*` 函数，便于单独修复。

## English

A zero-dependency Python CLI / Agent Skill that fetches public hot lists and trending
topics from 12 platforms: Bilibili, Douyin, Weibo, Zhihu, Xiaohongshu, Kuaishou,
WeChat Official Accounts, X, TikTok, YouTube, Reddit and Threads.

```bash
python3 -IB scripts/hot.py fetch all --limit 5 --format markdown
python3 -IB scripts/hot.py fetch bilibili --limit 10 --format json
```

Output items include rank, title, url, author, heat, metrics, published_at and
source backend. Official API credentials are optional for YouTube and Reddit, and
required for Threads (see `doctor`). Use `--proxy` on networks that cannot reach
some platforms directly.

## 测试

```bash
python3 -IB tests/test_offline.py   # 24 项离线单测，不联网（12 平台适配器均有 fixture 覆盖）
```

## 开源发布清单

- [x] `LICENSE`（MIT）
- [x] `README.md` / `SKILL.md`
- [x] `.gitignore`
- [ ] 修改 `README.md` 与 `LICENSE` 中的 `<your-name>`
- [ ] `git init && git add . && git commit -m "feat: social-hot v0.1.0"`
- [ ] 在 GitHub 新建仓库后 `git remote add origin ... && git push -u origin main`

## License

MIT
