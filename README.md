# deals-radar · 每日免费算力情报雷达

每天 08:30（北京）拉一遍免费 GPU / 免费 API / 推理引擎更新，跟上次快照对比，
输出 `DIGEST.md` 并提交；有变化就开一条 issue。

## 目录

```
.github/workflows/deals-radar.yml   # 定时任务（调度 + 提交 + 开 issue）
scripts/deals_radar.py             # 主脚本（零依赖，只用标准库）
sources.json                       # 数据源（主脚本在仓库根读它）
DIGEST.md                          # 输出，每日覆盖（脚本生成）
data/state.json                    # 快照，必须提交，否则没法做 diff
data/new.md                        # 当次新增/变更，用作 issue 正文
```

## 安装（3 分钟）

1. 新建仓库，把本目录四个文件摆成上面的结构。
2. （可选）Settings → Secrets and variables → Actions，加：
   - `LLM_BASE_URL` = `https://api.agnes-ai.cn/v1`（或 `https://apihub.agnes-ai.com/v1`、任何 OpenAI 兼容端点）
   - `LLM_API_KEY` = 你的 Agnes 免费 Key
   - 变量（可选）`LLM_MODEL` = `agnes-3.0-flash`
   不配也能跑，只是没有「摘要」段，走纯模板输出。
3. Actions 页手动跑一次，**勾上 bootstrap**。这次只建基线，不会报一堆“新增”。
4. 之后每天自动跑。

## 本地先验一遍

```bash
python scripts/deals_radar.py --dry-run    # 只抓，不调模型，不写文件
python scripts/deals_radar.py --bootstrap  # 建基线
```

`--dry-run` 时 stderr 会逐源打 `ok / FAIL`，先看哪个源不通，再调 `sources.json`。

## 数据源现状（实测 2026-12-08）

| 源 | 状态 | 说明 |
| --- | --- | --- |
| `taofai.com/data.json` | ✅ JSON | 主源，373 资源 + 73 优惠，含 quota/condition/verified |
| `modelscope.cn/events` | ⚠️ HTML 正则 | 魔搭没公开活动 API（试了 5 个 `/api/v1/...` 变体全 404），靠正则提链接；结构一变就空 |
| `huggingface.co/api/models` | ✅ JSON | 追 strata-engine / unsloth 新仓库 |
| `openrouter.ai/api/v1/models` | ✅ JSON | 筛 `pricing.prompt==0 && completion==0` = 当前免费模型清单 |
| `api.github.com/repos/*/releases` | ✅ JSON | 追引擎更新；不传 token 是 60 次/小时 |
| 阿里云 / 腾讯云 / 华为云 | ⚠️ HTML 关键词 | 只提“含关键词的可见文本行”，不是结构化数据 |
| 火山引擎 | ❌ | 整页 JS 渲染，纯 HTTP 拿到的是页脚。要嘛上 Playwright，要嘛删了 |

## 设计上的几个约定

- **失败不清空**：某源抓取失败时沿用上次条目，避免误报“全部失效”。
- **全挂才失败**：所有源都失败才 `exit 1`，不让单源拖死 workflow。
- **HTML 源用行哈希当 id**：文案变了 = 删一条 + 加一条，这正是你要的“页面新冒出来的免费信息”。
- **一天只调一次模型**：免费档只有 10 RPM；429 退避 20s/40s 重试。
- **无变化不调模型**：省额度。

## 想加源

在 `sources.json` 里加一项，`type` 只能是已实现的六种：
`taofai` / `modelscope_events` / `hf_models` / `openrouter_free` / `github_releases` / `html_keywords`。

要新类型，在 `scripts/deals_radar.py` 写 `def src_xxx(cfg) -> dict`，返回
`{id: {"title", "detail", "url", "sig"}}`，再注册到 `ADAPTERS`。
`sig` 变了就算“变更”，所以它要能代表“这条到底变没变”。

## 已知边界

- 大厂（阿里/腾讯/字节/华为/AWS/GCP/Azure）都没有优惠活动的公开 API，只能扒页面。
- Reddit 的 `.rss` 会被拦（实测 `r/LocalLLaMA` 返回 `blocked`），要 RSS 自建 RSSHub。
- 关键词源会有噪声，定期看 `DIGEST.md` 调 `keywords`。
