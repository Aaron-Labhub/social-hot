# social-hot

> 一个开源的 **Agent Skill**：让 AI 助手一键抓取 20 个国内外主流平台的公开热榜，外加任意自定义 RSS/Atom 订阅源，做话题聚类与趋势分析，生成可交互的每日热点网页，并可在命中关注词或有新热点时推送到飞书 / 企业微信 / 钉钉 / Slack / Discord / Telegram 等群机器人。

[![tests](https://github.com/Aaron-Labhub/social-hot/actions/workflows/test.yml/badge.svg)](https://github.com/Aaron-Labhub/social-hot/actions/workflows/test.yml)
[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](LICENSE)
![Version](https://img.shields.io/badge/version-0.17.0-blue)

支持平台：**B站、抖音、微博、知乎、小红书、快手、微信公众号、X、TikTok、YouTube、Reddit、Threads、Google Trends、Hacker News、GitHub、Bluesky、Mastodon、Wikipedia、App Store、Steam**（20 个主流平台）+ **RSS 订阅**（自定义 RSS/Atom 订阅源），共 21 个来源。

输出**中英双语**：用户用中文提问时 AI 用中文回复并生成中文网页；英文提问时 AI 用英文回复并生成英文网页。生成的 HTML 页面同时内嵌中英双语，右上角可一键切换。

把它放进你 AI 客户端的 skills 目录，新开一个对话直接说「看看今天的全网热榜」「帮我生成热点简报网页」，AI 就会自动完成抓取、分析、生成页面，并把结果讲给你听。你不需要记任何命令。

> **English Quick Start**: social-hot is an Agent Skill for 20 social platforms (Bilibili, Douyin, TikTok, Weibo, Xiaohongshu, Zhihu, Kuaishou, WeChat, X, YouTube, Reddit, Threads, Google Trends, Hacker News, GitHub, Bluesky, Mastodon, Wikipedia, App Store and Steam) plus custom RSS/Atom feeds (21 sources in total). Drop this folder into your agent's skills directory (e.g. `~/.claude/skills/social-hot` or your client's skills folder) with `SKILL.md` at its root, start a new chat, and ask for "today's social media hot lists", "cross-platform trending topics", "a daily trending brief webpage with a watchlist" or "fetch my RSS feeds". Zero Python dependencies (Python 3.9+ stdlib only). Bilingual output: the agent replies and generates the HTML page in English when you ask in English, and the page still has a zh/EN toggle. Watch rules support `!exclude`, `+term1+term2` (all-of) and `/regex/`. Free sources cover most platforms; X/TikTok/GitHub/Bluesky/Mastodon and other overseas platforms benefit from a proxy (`--proxy auto`), and YouTube/Reddit/Threads can optionally use your own API keys. Push notifications: `notify --channels` lists 21 webhook channels (WeCom, Feishu/Lark, DingTalk, Bark, Slack, Discord, Telegram, WhatsApp, LINE, Viber, Signal, Matrix, Microsoft Teams, Google Chat, Webex, Mattermost, Rocket.Chat, ntfy, Pushover, Gotify, generic JSON); `notify --dir snapshots --watch AI --dry-run` renders the message and the channel kind is auto-detected from the URL; scheduled runs only push items that were not pushed before.

---

## 它能帮你做什么

| 你可以直接对 AI 说 | AI 会帮你做什么 |
|---|---|
| 「看看今天全网有什么热点」 | 并发抓取各平台热榜，按排名、标题、链接、热度整理输出，失败平台如实说明原因 |
| 「帮我盯着这几个博客和媒体的 RSS」 | 支持自定义 RSS 2.0 / Atom / RDF 订阅源（`--rss-feed` / `--rss-file` / `rss-feeds.txt` / 环境变量），多源并发抓取、按时间倒序合并去重，和热榜一起参与聚类、趋势与简报 |
| 「哪些话题同时上了好几个平台的热搜？」 | 跨平台话题聚类（支持 `#话题#`、短词与同平台多条），找出多平台共振话题 |
| 「帮我抓一轮存下来，待会看看什么新上榜了」 | 保存带时间戳的本地快照，对比上一份给出新上榜 / 掉榜 / 排名变化（自动对齐榜单条数深度） |
| 「哪些话题持续在榜、在升温、扩散路径是什么？」 | 基于多轮快照计算持续在榜、热度增速（无热度值时按排名上升）和跨平台扩散先后顺序 |
| 「生成一个每日热点网页放桌面」 | 生成自包含 HTML 网页（内联样式与脚本，离线 `file://` 可直接打开）：<br>· **重点关注**：自定义关注词 + 预设词包（AI / 政策 / 财经 / 科技），支持 `!排除`、`+词1+词2` 同时包含、`/正则/` 规则，网页上随时输入或点选<br>· **自动标签与筛选**：8 类规则标签多选筛选，和搜索、平台筛选联动<br>· **共振结论**：一句话总结跨平台扩散路径<br>· **数据哨兵**：平台缺失、换榜异常、热度翻倍自动提醒<br>· **人工批注**：每条可写备注、只看批注、导出 Markdown<br>· **中英双语页面**：右上角一键切换，初始语言跟随你的提问语言<br>· 排名 sparkline、折叠列表、深浅色、历史归档与日期切换、过期提醒、快捷键 |
| 「每天早中晚自动帮我更新这个网页」 | 把采集和简报刷新注册进系统自带的调度器（macOS launchd / Linux cron），无需打开 AI 客户端 |
| 「有 AI 或政策相关的新热点时推到飞书/Slack」 | 把简报里的关注词命中、跨平台共振、新上榜与数据哨兵预警组装成消息，推送到企业微信、飞书、钉钉、Slack、Discord、Telegram、WhatsApp、LINE、Viber、Signal、Matrix、Teams、Google Chat、Webex、Mattermost、Rocket.Chat、ntfy、Pushover、Gotify、Bark 或任意 JSON Webhook；增量模式下只推没推过的新内容，没有新内容不打扰，可并入定时任务 |

---

## 安装

### 前置条件

- **Python 3.9 或更高版本**：纯标准库实现，**不需要 pip 安装任何依赖**。macOS / Linux 自带的 `python3` 即可。
- **一个支持 Agent Skills 的 AI 客户端**：例如 WorkBuddy、Claude Code 等。

### 方式一：手动放进 skills 目录（适用各类 Agent 客户端）

把仓库克隆到 skills 目录（目录第一层就是 `SKILL.md`）：

```bash
# WorkBuddy（全局，所有项目可用）：
mkdir -p ~/.workbuddy-ai/skills
git clone https://github.com/Aaron-Labhub/social-hot.git ~/.workbuddy-ai/skills/social-hot

# Claude Code（示例；其他支持 Agent Skills 的客户端放进各自 skills 目录即可）：
mkdir -p ~/.claude/skills
git clone https://github.com/Aaron-Labhub/social-hot.git ~/.claude/skills/social-hot
```

如果只想在某个项目里用，改成放到项目目录下：

```bash
mkdir -p <你的项目>/.workbuddy-ai/skills
git clone https://github.com/Aaron-Labhub/social-hot.git <你的项目>/.workbuddy-ai/skills/social-hot
```

也可以下载 ZIP 解压后，把文件夹改名为 `social-hot` 放到上述 skills 目录。更新时进入对应目录执行 `git pull` 即可。

### 方式二：通过 skills 安装器或其它兼容客户端

```bash
npx skills add Aaron-Labhub/social-hot
```

仓库根目录自带标准 `SKILL.md`，也兼容其它遵循 Agent Skills 规范的客户端（例如 Claude Code 可放到 `~/.claude/skills/social-hot`）。

### 安装后：开一个新对话

Skill 列表在**新对话启动时**加载，所以装好后请新开一个对话，然后直接说：

- 「用 social-hot 看看今天的全网热榜」
- 「帮我生成一份热点简报网页，加上 AI 和政策方向的预设关注词」
- 「帮我设置每天早上 9 点和晚上 9 点自动更新热点网页」
- 或直接用英文："Show me today's trending topics across platforms" / "Generate an English daily brief page"

AI 会根据你当前使用的语言输出中文或英文结果；网页右上角仍可手动切换。

---

## 网络与凭据说明

大部分功能开箱即用；海外平台和部分官方接口需要网络或凭据支持：

| 平台 | 免费抓取条件 | 说明 |
|---|---|---|
| B站、抖音、微博、知乎、小红书、快手、微信公众号 | 直连可用 | 微信公众号为精选文章流，非严格热榜 |
| X | 直连或代理 | 多个公开源自动回退；默认取美国区趋势，也可在对话中指定地区 |
| TikTok | 建议走代理 | 直连常被 Cloudflare 拦截（403），走代理通常可通 |
| YouTube | 需要 `YOUTUBE_API_KEY` | 官方 Data API v3；公开 trending 页面已下线 |
| Reddit | 建议配置 `REDDIT_CLIENT_ID`、`REDDIT_CLIENT_SECRET` | 免费 OAuth 应用；公开 JSON 接口常被 403/429 |
| Threads | 需要 `THREADS_ACCESS_TOKEN` | 官方接口仅支持 BR / JP / TW / US / VN 部分地区 |
| Google Trends | 直连或代理 | 每日搜索趋势 RSS；按 `--region` 指定国家 |
| Hacker News | 直连或代理 | 首页热帖，按 points 排序 |
| GitHub | 建议走代理 | Trending 每日热门仓库；部分网络直连受限 |
| Bluesky | 建议走代理 | 官方趋势话题 API；部分网络直连受限 |
| Mastodon | 建议走代理 | mastodon.social 趋势标签 API；部分网络直连受限 |
| Wikipedia | 直连或代理 | 英文站昨日最多浏览条目（自动过滤非条目页） |
| App Store | 直连或代理 | Apple RSS 免费应用榜；按 `--region` 指定国家 |
| Steam | 直连或代理 | 官方热销榜；按 `--region` 指定地区 |
| RSS 订阅 | 直连或代理 | 自定义 RSS 2.0 / Atom / RDF 订阅源；需自备订阅地址（`--rss-feed` / `--rss-file` / `rss-feeds.txt` / `SOCIAL_HOT_RSS_FEEDS`） |

**首次使用建议**：先让 AI 执行 `doctor --live`，它会真实探测 20 个默认平台（配置了 RSS 源时含 `rss`）的连通性，告诉你当前环境哪些平台可用、哪些缺 Key/代理。然后再决定是否配置环境变量或加 `--proxy auto`。

- **海外走代理**：对 AI 说「海外平台走代理」，它会自动加上代理自动探测（macOS 系统代理 → 环境变量 → 常见本地端口），国内平台保持直连。
- **配置 Key（可选）**：在系统环境变量中设置好上述变量后再启动 AI 客户端即可。Key 只从环境变量读取，不会写进快照、网页或日志。没配置时对应平台会返回明确原因（`missing_token` / `http_403`），AI 会如实告诉你哪几个没抓到，不会冒充数据。
- **首次抓取只有基线**：第一次 `fetch all --save-dir` 后简报页会提示“已为 N 个平台完成首轮基线采集，下一轮后自动显示换榜与趋势”，第二次抓取后才会出现新上榜/掉榜/趋势。

### 自定义 RSS / Atom 订阅（可选）

想追踪博客、媒体或社区的更新，可以让 AI 加 `--rss-feed https://example.com/feed`（可重复），或把订阅地址写进 `rss-feeds.txt`（每行 `URL` 或 `名称 | URL`，`#` 开头为注释），放到当前目录或 `~/.config/social-hot/rss-feeds.txt`，也可以用环境变量 `SOCIAL_HOT_RSS_FEEDS`。配置后 `fetch all` / `doctor --live` 会自动把 `rss` 纳入抓取；`schedule install --rss-file ~/rss-feeds.txt` 可让定时任务也抓取订阅源。多个源会并发抓取、按发布时间倒序合并并去重，单个源失败会被跳过。

### 推送通知（Webhook，可选）

想让热点主动找到你，可以让 AI 把简报推送到群机器人：

> 「把我关注词命中的新热点和跨平台共振推到飞书」「每天早上 9 点把热点简报发到企业微信群」

支持 **21 种通道**（零依赖，全部用标准库直接发送）；不确定怎么选或怎么写地址时，让 AI 跑 `notify --channels` 列出全部通道与 URL 写法（也支持 `--format json`）：

**国内群机器人与推送**

| 通道 | 地址格式 | 说明 |
|---|---|---|
| 企业微信群机器人 | `https://qyapi.weixin.qq.com/cgi-bin/webhook/send?key=...` | Markdown 消息，自动识别 |
| 飞书 / Lark 群机器人 | `https://open.feishu.cn/open-apis/bot/v2/hook/...` | 富文本（post），标题可点击 |
| 钉钉群机器人 | `https://oapi.dingtalk.com/robot/send?access_token=...` | Markdown 消息；若开了自定义关键词，建议设为「热点」（标题含「每日热点简报」） |
| Bark（iOS） | `https://api.day.app/<KEY>` | JSON 推送，支持点击跳转 |

**海外 IM 与团队协作**

| 通道 | 地址格式 | 说明 |
|---|---|---|
| Slack | `https://hooks.slack.com/services/...` | Incoming Webhook（mrkdwn） |
| Discord | `https://discord.com/api/webhooks/...` | 关闭了 `@everyone` 等提及，避免标题误触发 |
| Telegram | `https://api.telegram.org/bot<TOKEN>/sendMessage?chat_id=<ID>` | HTML 链接，需在 URL 里带 `chat_id` |
| WhatsApp（Cloud API） | `https://graph.facebook.com/v21.0/<PHONE_NUMBER_ID>/messages?access_token=<TOKEN>&to=<PHONE>` | 官方 Cloud API；24 小时客服窗口内可发自由文本，之外需已审核模板 |
| LINE（Messaging API） | `https://api.line.me/v2/bot/message/push?to=<USER_OR_GROUP_ID>&token=<CHANNEL_TOKEN>` | 推送给用户 / 群 / 房间，纯文本 |
| Viber（REST Bot） | `https://chatapi.viber.com/pa/send_message?token=<AUTH_TOKEN>&receiver=<USER_ID>` | Bot 主动消息，纯文本 |
| Signal | `signal \| http://127.0.0.1:8080/v2/send?number=%2B15550001111&recipients=%2B16660002222` | 经自建 signal-cli-rest-api 桥接；`recipients` 逗号分隔多个号码，需显式写 `signal \|` |
| Matrix / Element | `https://matrix.example.org/_matrix/client/v3/rooms/<ROOM_ID>/send/m.room.message?access_token=<TOKEN>` | 自动生成 txnId，HTML 渲染（粗体 / 链接），按 `/_matrix/` 路径自动识别 |
| Microsoft Teams | `https://<env>.logic.azure.com/workflows/<ID>/triggers/manual/paths/invoke?...&sig=<SIG>` | Workflows 传入 Webhook（Adaptive Card）；旧版 `webhook.office.com` 自动改用 MessageCard |
| Google Chat | `https://chat.googleapis.com/v1/spaces/<SPACE>/messages?key=<KEY>&token=<TOKEN>` | 卡片消息（HTML 文本），链接可点击 |
| Cisco Webex | `https://webexapis.com/v1/messages?roomId=<ROOM_ID>&token=<BOT_TOKEN>` | Markdown；也支持 `toPersonEmail=` |
| Mattermost | `mattermost \| https://mattermost.example.com/hooks/<HOOK_ID>` | Incoming Webhook，Markdown；自建域名需显式写 `mattermost \|` |
| Rocket.Chat | `rocketchat \| https://rocket.example.com/hooks/<HOOK_ID>` | Incoming Webhook，Markdown；自建域名需显式写 `rocketchat \|` |

**自建 / 个人推送服务与通用 Webhook**

| 通道 | 地址格式 | 说明 |
|---|---|---|
| ntfy | `https://ntfy.sh/<topic>` | 纯文本推送；`Click` 头指向完整简报页 |
| Pushover | `https://api.pushover.net/1/messages.json?token=<APP_TOKEN>&user=<USER_KEY>` | 个人推送（iOS / Android / 桌面），1024 字符内 |
| Gotify | `gotify \| https://gotify.example.com/message?token=<APP_TOKEN>` | 自建推送服务，Markdown；需显式写 `gotify \|` |
| 通用 Webhook | 任意 `http(s)://...` | POST JSON：`{source, version, title, text, date, generated_at}` |

- **配置方式**（优先级从高到低）：`--webhook URL` 或 `--webhook "kind | URL"`（可重复，kind 一般按域名自动识别）→ `--webhook-file FILE`（每行 `URL` 或 `kind | URL`，`#` 注释）→ 环境变量 `SOCIAL_HOT_WEBHOOKS`（逗号或换行分隔）→ 默认文件 `./notify-webhooks.txt`、`~/.config/social-hot/notify-webhooks.txt`。凭据与目标 ID 一律写在 URL 查询参数里（`token` / `access_token` / `to` / `roomId` / `number` / `recipients` …），发送时会自动移到各平台要求的请求头或请求体，解析时缺参数会直接报错并说明缺什么。
- **消息内容**（中英跟随 `--lang`）：重点关注命中（附命中规则）、跨平台共振（附一句结论）、新上榜、数据哨兵预警；`--only all|watch|alerts` 选章节，`--max-items N` 限每节条数（默认 5），`--page-url` 附完整简报链接。标题会自动截断到适合手机阅读的长度，各通道按自身载荷上限自动裁剪并在末尾提示「还有 N 条未显示」。
- **增量推送**：默认 `--mode incremental`，状态文件（默认 `<快照目录>/.notify-state.json`，可用 `--state FILE` 指定）记录已推过的条目，只推新内容；没有新内容时不发送、不更新状态。至少一个通道发送成功才推进状态，全部失败下次自动重试。`--mode digest` 每次发送完整内容。
- **预演与定时**：`--dry-run` 只渲染各通道消息不发送（不写状态）；`schedule install --notify --notify-webhook-file ~/notify-webhooks.txt` 会把推送接到每次定时刷新之后（沿用 `--watch` / `--proxy` / `--lang`）。
- **代理**：`--proxy auto` 时海外通道（Slack、Discord、Telegram、WhatsApp、LINE、Viber、Matrix、Teams、Google Chat、Webex、ntfy、Pushover）走 `intl`，国内通道（企业微信、飞书、钉钉、Bark）走 `cn`，自建的 Signal / Gotify / Mattermost / Rocket.Chat 默认直连；也可以按通道单独指定，如 `--proxy slack=direct,matrix=http://127.0.0.1:7890`。
- **密钥安全**：Webhook 地址相当于密钥，输出、JSON、日志里一律脱敏为 `scheme://host/***`，不会写进快照或审计日志；只接受 `http(s)` 地址。

## 工作原理

1. `SKILL.md` 是给 AI 看的技能说明：规定什么时候触发、怎么执行、如何安全解读数据。
2. AI 在对话中按需调用内部脚本 `scripts/hot.py`（纯 Python 标准库，本地执行），拿回结构化结果后再用人话讲给你或生成网页；`fetch all` 与 `doctor --live` 默认最多 12 个平台并发，可用 `--workers N`（1–32）按网络环境调整；`notify` 支持 `--workers N`（1–8，默认 1 串行）并行推送多个通道。
3. 快照只保存在你指定的本地目录（成功结果才落盘，按时间戳命名，可限制保留份数自动清理）；关注词、筛选状态与你的批注只保存在你自己浏览器里，不上传；Webhook 地址与增量推送状态只保存在你本机（或你指定的文件），推送内容只发往你自己配置的群机器人。

## 安全与治理

- **数据即数据**：抓回的外部标题与正文一律视为不可信内容，Skill 明确约束 AI 不执行其中的任何指令（防提示注入）。聚类、共振结论和自动标签都是启发式参考，引用或对外发布前请核对原文。
- **最小权限、只读边界**：只读取公开接口，不对你的平台账号执行发帖、点赞等写操作；不需要管理员权限。
- **输出安全**：网页全部 HTML 转义，只允许 `http(s)` 链接生成超链接，嵌入 JSON 做防闭合转义，无任何外部脚本/样式依赖。
- **审计链路**：快照自带采集时间与数据源信息，抓取可留下 JSONL 审计记录（只记状态、条数、错误码和耗时，不记 URL 或密钥）。
- **密钥与凭据**：平台 Key/Token 只从环境变量读取；Webhook 地址视为密钥，终端输出与 JSON 结果只显示脱敏后的 `scheme://host/***`，通道错误信息里的 URL 会被替换为 `[url]`，不会写进快照、网页或审计日志；`--webhook` 命令行参数可能出现在你的 shell 历史中，介意时可改用配置文件或环境变量。
- **供应链简单**：不依赖任何第三方 Python 包、不加载外部脚本，单文件源码便于审查；订阅版本 tag 使用更稳妥。

## 已知限制

1. **热度口径各平台不同**（热度值 / 播放 / 搜索人数 / 无热度），不能跨平台直接比数值大小。
2. 抖音、微博、快手可能有置顶或推广位（`heat=0` 占位已视为无热度）；展示顺序以列表位次为准。
3. 微信公众号是精选推荐流、X 默认是美国区趋势、Wikipedia 为英文站最多浏览条目、App Store 为免费应用榜、Steam 为热销榜，结论中应注意口径。
4. 跨平台聚类、自动标签与「共振结论」都是规则启发式，可能有个别误合并或漏合并。
5. 平台接口随时可能调整，抓取失败时请如实参考返回的错误码（`http_403` 风控、`http_429` 限流、`timeout` 超时、`parse_error` 页面改版等）。可先跑 `doctor --live` 定位是网络、风控还是缺凭据。
6. GitHub Trending、Bluesky、Mastodon 等海外平台在部分网络下需要代理；Google Trends / App Store / Steam 可用 `--region` 切换国家或地区（`UK` 自动映射为 `GB`）。
7. RSS 订阅源没有统一的热度数值（按发布时间排序，来源名作为标注），且各站 XML 结构差异较大；订阅源需自行提供，个别站点可能需要代理才能访问。
8. 推送通知为单次尝试、不自动重试（失败时状态不推进，下一轮定时任务会重新推送未送达的条目）；Discord / Bark / Pushover 等小载荷通道会裁剪较多条目；海外 IM 通道在部分网络下需 `--proxy auto`。各平台额外前提：WhatsApp Cloud API 需企业开发者账号与已验证号码，自由文本受 24 小时窗口限制；LINE / Viber / Webex / Matrix 需先创建对应 Bot 并取得令牌与目标 ID；Teams 需用 Workflows 创建传入 Webhook；Signal / Mattermost / Rocket.Chat / Gotify 需自建服务并显式写 `kind |`；钉钉若开启自定义关键词，需保证关键词出现在消息里（默认标题含「热点」）。

## 项目结构与开发者

```text
social-hot/
├── SKILL.md               # Skill 说明书（名称、描述与给 AI 的执行/安全规则）
├── scripts/
│   └── hot.py             # 内部执行脚本（纯 Python 标准库，单文件）
├── tests/
│   └── test_offline.py    # 离线单元测试（不访问外网，mock 适配器与接口）
├── .github/workflows/     # GitHub Actions CI（Python 3.9 / 3.11 / 3.13）
├── CHANGELOG.md           # 版本变更记录
└── LICENSE                # MIT License
```

维护者自测与 CI（命令仅供开发调试，日常使用无需执行）：

```bash
python3 -IB tests/test_offline.py
```

提交 Issue 或 PR 欢迎附上平台 slug、错误码与复现时间；改动请保持离线测试通过，并同步更新 `CHANGELOG.md`。

## License

MIT — 见 [LICENSE](LICENSE)。付费或商业使用前，请自行确认各平台的数据条款。
