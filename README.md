# deals-radar · 每日免费算力 / 优惠情报雷达

每天 08:30（北京）拉一遍免费 GPU / 免费 API / 云厂商优惠活动 / 国外羊毛，跟上次快照对比，产出两份文件：

| 文件 | 是什么 |
| --- | --- |
| `RAW.md` | **源数据**：全部条目，按来源分组，未经模型处理 |
| `data/raw.json` | **源数据（机器读）**：同上，JSON |
| `DIGEST.md` | **AI 精炼**：今日结论 / 国内可领 / 国外免费额度 / 需要行动 |
| `data/state.json` | 快照，必须提交，否则没法做 diff |
| `data/new.md` | 当次新增/变更，用作 issue 正文 |

每次运行都会发布一个 Release（`daily-YYYY-MM-DD`），把这几个文件作为资产挂上去；有变化会同时开一条 issue。

## 数据源（26 个，实测均可用）

### 国内优惠活动

| 源 | 形式 | 说明 |
| --- | --- | --- |
| `taofai.com/data.json` | JSON | 主源：373 资源 + 73 优惠，含 quota/condition/verified |
| `free.aliyun.com` | HTML 关键词 | 阿里云免费试用页 |
| `cloud.tencent.com/act/pro/free` | HTML 关键词 | 腾讯云免费/试用 |
| `activity.huaweicloud.com` | HTML 关键词 | 华为云活动（昇腾/ModelArts） |
| `volcengine.com/activity` | HTML 关键词 | 火山引擎（整页 JS，经常抓空） |
| `v2ex.com` node `deals` | JSON API | V2EX 优惠节点，中文羊毛讨论 |
| `KJAI123/free-ai-tokens` | JSON | AI 免费额度数据集（358 条，带核验状态） |
| `ithome.com/rss` | RSS + 关键词 | IT之家：免费/限免/送会员类公告 |
| `qbitai.com/feed` | RSS + 关键词 | 量子位：免费/开源/降价 |
| `modelscope.cn/events` | HTML 正则 | 魔搭活动（无公开 API，结构会变） |

### 国外免费额度 / 羊毛

| 源 | 形式 | 说明 |
| --- | --- | --- |
| `that.promo/offers.json` | JSON | 285 条 live 优惠，含额度/资格/到期日 |
| `perq.sh/api/offers.json` | JSON | 480 条，含官方原文引用与核验时间 |
| `aifree.dev/data/offers.json` | JSON | 407 条，带 theCatch / 绑卡规则 |
| `aiymao.com/data/offers.json` | JSON | 1314 条，中英双语，带 card_required |
| `eggx.wehuman.top/api/v1/offers.json` | JSON | 中英双语羊毛，带可信度标签 |
| `openperks.fru.dev/api/offers` | JSON | 开源项目可申请的额度/福利 |
| `freellmapihub.com/api/v1/*` | JSON | 95 家免费 LLM API + 免费 GPU + 创业额度项目 |
| `lowendbox.com/feed` | RSS | VPS 优惠 |
| `slickdeals.net` RSS | RSS | GPU / 云 / AI credits 折扣 |
| `producthunt.com/feed` | RSS + 关键词 | 新产品免费额度 |
| `hn.algolia.com/api/v1/...` | JSON API | Hacker News：free tier / free credits 讨论 |

### 模型 / 引擎状态

| 源 | 形式 | 说明 |
| --- | --- | --- |
| `huggingface.co/api/models` | JSON | 追 strata-engine / unsloth 新仓库 |
| `openrouter.ai/api/v1/models` | JSON | 筛 `pricing.prompt==0` = 当前免费模型清单 |
| `api.github.com/repos/*/releases` | JSON | 引擎更新；不传 token 是 60 次/小时 |

## 抓取器类型

在 `sources.json` 里加一项即可，`type` 只能是：

- `json_items` — 通用 JSON 列表：`path` 定位数组，`title`/`detail` 是字段名列表，`url_field` 取链接，`keywords` 过滤，`max` 限条数
- `rss_items` — RSS/Atom，按 `keywords` 过滤（空=全收）
- `html_keywords` — 页面可见文本行命中关键词
- `taofai` / `modelscope_events` / `hf_models` / `openrouter_free` / `github_releases` — 专用适配器

新类型：写 `def src_xxx(cfg) -> dict`，返回 `{id: {"title", "detail", "url", "sig"}}`，注册到 `ADAPTERS`。
`sig` 变了就算“变更”，要能代表“这条到底变没变”。

## 用法

```bash
python scripts/deals_radar.py              # 正常跑
python scripts/deals_radar.py --bootstrap  # 只建基线，不报新增
python scripts/deals_radar.py --dry-run    # 只抓，不调模型，不写文件
```

环境变量：`LLM_BASE_URL` / `LLM_API_KEY` / `LLM_MODEL`（任意 OpenAI 兼容端点）、`GITHUB_TOKEN`、
`SUMMARY_ALWAYS=1`（无变化也出一段 AI 汇总，CI 默认开）。

## 设计约定

- **失败不清空**：某源抓取失败时沿用上次条目，避免误报“全部失效”。
- **全挂才失败**：所有源都失败才 `exit 1`。
- **HTML 源用行哈希当 id**：文案变了 = 删一条 + 加一条，这正是“页面新冒出来的免费信息”。
- **无变化不调模型**：省额度（CI 里用 `SUMMARY_ALWAYS=1` 覆盖）。
- **零依赖**：只用标准库，Actions 里不用装包。

## 已知边界

- 大厂（阿里/腾讯/字节/华为）没有优惠活动的公开 API，只能扒页面，关键词源会有噪声。
- 火山引擎整页 JS 渲染，纯 HTTP 经常抓不到正文。
- Reddit `.rss` 会被拦，需要 RSSHub。
- `aiymao` / `perq` / `aifree` / `that_promo` 之间内容有重叠，靠 `id_prefix` 分开两条记录，不合并。
