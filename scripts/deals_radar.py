#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""deals_radar.py — 每日免费算力 / 免费 API / 引擎更新雷达（零依赖，只用标准库）

用法:
    python scripts/deals_radar.py              # 正常跑
    python scripts/deals_radar.py --bootstrap  # 只建基线，不报"新增"
    python scripts/deals_radar.py --dry-run    # 只抓，不调模型，不写文件

可选环境变量（缺了就走纯模板输出，不会失败）:
    LLM_BASE_URL=https://api.agnes-ai.cn/v1
    LLM_API_KEY=...
    LLM_MODEL=agnes-3.0-flash
    GITHUB_TOKEN=...        # 抬高 GitHub API 限额（60/h -> 5000/h）
"""
from __future__ import annotations

import hashlib
import html as htmlmod
import json
import os
import re
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DATA_DIR = ROOT / "data"
STATE_FILE = DATA_DIR / "state.json"
DIGEST_FILE = ROOT / "DIGEST.md"
NEW_FILE = DATA_DIR / "new.md"
RAW_JSON = DATA_DIR / "raw.json"
RAW_MD = ROOT / "RAW.md"
CONFIG_FILE = ROOT / "sources.json"

UA = "deals-radar/1.0 (+https://github.com)"
TIMEOUT = 40
MAX_PER_SOURCE = 40
MAX_LLM_CHARS = 12000
NOW = datetime.now(timezone(timedelta(hours=8)))
STAMP = NOW.strftime("%Y-%m-%d %H:%M")


def log(msg: str) -> None:
    print(msg, file=sys.stderr, flush=True)


def http_get(url: str, tries: int = 3) -> str:
    last = None
    for i in range(tries):
        try:
            headers = {"User-Agent": UA, "Accept": "*/*"}
            token = os.environ.get("GITHUB_TOKEN")
            if token and "api.github.com" in url:
                headers["Authorization"] = "Bearer " + token
            req = urllib.request.Request(url, headers=headers)
            with urllib.request.urlopen(req, timeout=TIMEOUT) as resp:
                raw = resp.read()
            for enc in ("utf-8", "gb18030"):
                try:
                    return raw.decode(enc)
                except UnicodeDecodeError:
                    continue
            return raw.decode("utf-8", "replace")
        except Exception as exc:  # noqa: BLE001
            last = exc
            time.sleep(2 ** i)
    raise RuntimeError(f"GET {url} -> {last}")


def squash(text, n: int = 200) -> str:
    text = re.sub(r"\s+", " ", str(text or "")).strip()
    return text[:n]


def sig(*parts: str) -> str:
    h = hashlib.sha256()
    for p in parts:
        h.update((p or "").encode("utf-8"))
    return h.hexdigest()[:16]


# ---------------------------------------------------------------- adapters --
def src_taofai(cfg: dict) -> dict:
    payload = json.loads(http_get(cfg["url"]))
    keep = set(cfg.get("categories") or [])
    out = {}
    for row in payload.get("resources", []):
        if keep and row.get("category") not in keep:
            continue
        rid = row.get("id") or row.get("name")
        if not rid:
            continue
        detail = " · ".join(
            x for x in (
                row.get("quota", ""),
                row.get("condition", ""),
                row.get("validity", ""),
                ("核实 " + row["verified"]) if row.get("verified") else "",
                row.get("status", ""),
            ) if x
        )
        out[f"taofai:{rid}"] = {
            "title": row.get("name") or row.get("nameEn") or rid,
            "detail": squash(detail, 220),
            "url": row.get("url") or cfg["url"],
            "sig": sig(detail, row.get("status", "")),
        }
    return out


def src_modelscope_events(cfg: dict) -> dict:
    page = http_get(cfg["url"])
    out = {}
    pattern = re.compile(r'href="(/events/(\d+)[^"]*)"[^>]*>(.{0,300}?)</a>', re.S)
    for m in pattern.finditer(page):
        href, eid, inner = m.group(1), m.group(2), m.group(3)
        title = squash(htmlmod.unescape(re.sub(r"<[^>]+>", " ", inner)), 120)
        if len(title) < 4:
            continue
        out[f"ms-event:{eid}"] = {
            "title": title,
            "detail": "魔搭活动页",
            "url": "https://modelscope.cn" + href,
            "sig": sig(title),
        }
    return out


def src_hf_models(cfg: dict) -> dict:
    out = {}
    for url in cfg["urls"]:
        for row in json.loads(http_get(url)):
            mid = row.get("id")
            if not mid:
                continue
            out[f"hf:{mid}"] = {
                "title": mid,
                "detail": squash(
                    f"likes {row.get('likes')} · downloads {row.get('downloads')} "
                    f"· created {row.get('createdAt', '')} · {row.get('pipeline_tag', '')}", 200
                ),
                "url": "https://huggingface.co/" + mid,
                "sig": sig(str(row.get("likes")), str(row.get("downloads")), str(row.get("createdAt"))),
            }
    return out


def src_openrouter_free(cfg: dict) -> dict:
    payload = json.loads(http_get(cfg["url"]))
    out = {}
    for row in payload.get("data", []):
        pricing = row.get("pricing") or {}
        def is_zero(key: str) -> bool:
            try:
                return float(pricing.get(key)) == 0.0
            except (TypeError, ValueError):
                return False
        if not (is_zero("prompt") and is_zero("completion")):
            continue
        mid = row.get("id")
        if not mid:
            continue
        ctx = row.get("context_length")
        out[f"or:{mid}"] = {
            "title": mid,
            "detail": squash(f"$0/M token · ctx {ctx} · {row.get('name', '')}", 180),
            "url": "https://openrouter.ai/" + mid,
            "sig": sig(str(ctx)),
        }
    return out


def src_github_releases(cfg: dict) -> dict:
    out = {}
    for repo in cfg.get("repos", []):
        try:
            row = json.loads(http_get(f"https://api.github.com/repos/{repo}/releases/latest"))
        except Exception as exc:  # noqa: BLE001
            out[f"gh:{repo}"] = {
                "title": f"{repo}（抓取失败）",
                "detail": squash(exc, 140),
                "url": f"https://github.com/{repo}/releases",
                "sig": "error",
            }
            continue
        tag = row.get("tag_name") or row.get("name") or "?"
        out[f"gh:{repo}"] = {
            "title": f"{repo} {tag}",
            "detail": squash(f"{row.get('published_at', '')} {(row.get('name') or '')}", 160),
            "url": row.get("html_url") or f"https://github.com/{repo}/releases",
            "sig": sig(tag, str(row.get("published_at"))),
        }
    return out


_BLOCK = re.compile(r"<(script|style|noscript)\b[^>]*>.*?</\1>", re.S | re.I)
_TAG = re.compile(r"<[^>]+>")


def visible_lines(page: str) -> list:
    page = _BLOCK.sub(" ", page)
    text = htmlmod.unescape(_TAG.sub("\n", page))
    lines = []
    for raw in text.splitlines():
        line = squash(raw, 200)
        if len(line) >= 6:
            lines.append(line)
    return lines


def src_html_keywords(cfg: dict) -> dict:
    page = http_get(cfg["url"])
    keywords = [k.lower() for k in cfg.get("keywords") or ["免费", "试用"]]
    out = {}
    for line in visible_lines(page):
        low = line.lower()
        if not any(k in low for k in keywords):
            continue
        out[f"{cfg['id']}:{sig(line)}"] = {
            "title": line,
            "detail": "命中关键词 · " + cfg["id"],
            "url": cfg["url"],
            "sig": sig(line),
        }
    return out


def _field(obj, key):
    cur = obj
    for part in str(key).split("."):
        if isinstance(cur, dict):
            cur = cur.get(part)
        else:
            return None
    return cur


def _flat(value) -> str:
    if value is None:
        return ""
    if isinstance(value, bool):
        return "是" if value else "否"
    if isinstance(value, (int, float)):
        return str(value)
    if isinstance(value, dict):
        for k in ("zh", "en", "name", "title", "label", "text"):
            if k in value:
                return _flat(value[k])
        return ""
    if isinstance(value, (list, tuple)):
        return "、".join(t for t in (_flat(v) for v in value) if t)[:160]
    return squash(str(value), 200)


def _walk(data, path):
    cur = data
    for part in [q for q in str(path or "").split(".") if q]:
        if isinstance(cur, dict):
            cur = cur.get(part)
        else:
            return []
    return cur if isinstance(cur, list) else []


def src_json_items(cfg: dict) -> dict:
    """通用 JSON 列表适配器：path 定位数组，title/detail/url 字段映射；keywords 过滤。"""
    data = json.loads(http_get(cfg["url"]))
    rows = _walk(data, cfg.get("path"))
    title_keys = cfg.get("title") or ["title", "name"]
    detail_keys = cfg.get("detail") or []
    keywords = [k.lower() for k in cfg.get("keywords") or []]
    limit = int(cfg.get("max") or MAX_PER_SOURCE)
    out = {}
    for row in rows[:2000]:
        if not isinstance(row, dict):
            continue
        title = " · ".join(t for t in (_flat(_field(row, k)) for k in title_keys) if t)
        if not title:
            continue
        detail = " · ".join(t for t in (_flat(_field(row, k)) for k in detail_keys) if t)
        if cfg.get("strip_html"):
            detail = squash(htmlmod.unescape(_TAG.sub(" ", detail)), 300)
        blob = (title + " " + detail).lower()
        if keywords and not any(k in blob for k in keywords):
            continue
        url = _flat(_field(row, cfg.get("url_field") or "url"))
        if not url and cfg.get("url_template"):
            vals = {k: _flat(_field(row, k)) for k in (cfg.get("url_fields") or [])}
            try:
                url = cfg["url_template"].format(**vals)
            except Exception:  # noqa: BLE001
                url = ""
        rid = _flat(_field(row, cfg.get("id", "id"))) or sig(title)
        out[f"{cfg.get('id_prefix', '')}{rid}"] = {
            "title": title,
            "detail": detail[:300],
            "url": url,
            "sig": sig(title + "|" + detail),
        }
        if len(out) >= limit:
            break
    return out


def src_rss_items(cfg: dict) -> dict:
    """RSS/Atom 适配器：按 keywords 过滤（空=全收）。"""
    raw = http_get(cfg["url"])
    keywords = [k.lower() for k in cfg.get("keywords") or []]
    limit = int(cfg.get("max") or MAX_PER_SOURCE)

    def tag(block: str, *names: str) -> str:
        for name in names:
            m = re.search(r"<%s\b[^>]*>(.*?)</%s>" % (name, name), block, re.S | re.I)
            if not m:
                continue
            body = m.group(1)
            cdata = re.search(r"<!\[CDATA\[(.*?)\]\]>", body, re.S)
            text = cdata.group(1) if cdata else _TAG.sub(" ", body)
            text = squash(htmlmod.unescape(text), 300)
            if text:
                return text
        return ""

    out = {}
    for m in re.finditer(r"<(item|entry)\b.*?</\1>", raw, re.S | re.I):
        block = m.group(0)
        title = tag(block, "title")
        if not title:
            continue
        link = tag(block, "link") or tag(block, "guid", "id")
        desc = tag(block, "description", "summary", "content:encoded", "content")
        blob = (title + " " + desc).lower()
        if keywords and not any(k in blob for k in keywords):
            continue
        out[f"{cfg.get('id_prefix', '')}{sig(link or title)}"] = {
            "title": title,
            "detail": desc[:260],
            "url": link,
            "sig": sig(title + "|" + desc),
        }
        if len(out) >= limit:
            break
    return out


def src_freecloud(cfg: dict) -> dict:
    """FreeCloud（AIPMAndy）：国内大厂优惠结构化数据，offers + sources 关联出链接。"""
    data = json.loads(http_get(cfg['url']))
    pages = {}
    for src in data.get('sources') or []:
        if isinstance(src, dict):
            pages[src.get('id')] = src.get('url') or src.get('resolvedUrl') or ''
    out = {}
    for offer in data.get('offers') or []:
        if not isinstance(offer, dict):
            continue
        title = ' · '.join(t for t in (_flat(offer.get('provider')), _flat(offer.get('title'))) if t)
        if not title:
            continue
        bits = [_flat(offer.get('priceLabel')), _flat(offer.get('description')), _flat(offer.get('detail'))]
        status = _flat(offer.get('status'))
        if status:
            bits.append('状态 ' + status)
        verified = _flat(offer.get('verifiedAt'))
        if verified:
            bits.append('核验 ' + verified[:10])
        detail = ' · '.join(b for b in bits if b)
        key = 'fc:' + str(offer.get('id') or sig(title))
        out[key] = {
            'title': title,
            'detail': detail[:300],
            'url': pages.get(offer.get('sourceId')) or '',
            'sig': sig(title + '|' + detail + '|' + _flat(offer.get('amount'))),
        }
    return out


ADAPTERS = {
    "taofai": src_taofai,
    "modelscope_events": src_modelscope_events,
    "hf_models": src_hf_models,
    "openrouter_free": src_openrouter_free,
    "github_releases": src_github_releases,
    "html_keywords": src_html_keywords,
    "json_items": src_json_items,
    "rss_items": src_rss_items,
    "freecloud": src_freecloud,
}


# ------------------------------------------------------------------- diff ---
def diff_state(old: dict, new: dict):
    added, removed, changed = [], [], []
    for key in sorted(new):
        if key not in old:
            added.append((key, new[key]))
        elif old[key].get("sig") != new[key].get("sig"):
            changed.append((key, old[key], new[key]))
    for key in sorted(old):
        if key not in new:
            removed.append((key, old[key]))
    return added, removed, changed


# -------------------------------------------------------------------- llm ---
def call_llm(new_items: list, changed_items: list, gone_items: list, sample_items: list | None = None) -> str:
    base = (os.environ.get("LLM_BASE_URL") or "").rstrip("/")
    key = os.environ.get("LLM_API_KEY") or ""
    model = os.environ.get("LLM_MODEL") or "agnes-3.0-flash"
    if not base or not key:
        return ""

    chunks = []
    had_changes = bool(new_items or changed_items or gone_items)
    if new_items:
        chunks.append("## 新增\n" + "\n".join(
            f"- [{r['source']}] {r['title']} — {r['detail']} — {r.get('url', '')}" for r in new_items))
    if changed_items:
        chunks.append("## 变更\n" + "\n".join(
            f"- [{r['source']}] {r['title']}: {r['detail']}" for r in changed_items))
    if gone_items:
        chunks.append("## 消失\n" + "\n".join(f"- [{r['source']}] {r['title']}" for r in gone_items))
    if not had_changes and os.environ.get("SUMMARY_ALWAYS") != "1":
        return ""  # 无变化不调模型，省额度
    if sample_items:
        by_source = {}
        for item in sample_items:
            by_source.setdefault(item.get("source", "?"), []).append(item)
        picks = []
        for name in sorted(by_source):
            picks += by_source[name][:4]
        if picks:
            chunks.append("## 当前在架重点条目（全量快照抽样，作背景参考）\n" + "\n".join(
                f"- [{it.get('source')}] {it.get('title')} — {(it.get('detail') or '')[:90]}" for it in picks[:80]))
    prompt = "\n\n".join(chunks)[:MAX_LLM_CHARS]
    if not prompt:
        return ""

    body = json.dumps({
        "model": model,
        "temperature": 0.2,
        "messages": [
            {"role": "system", "content": (
                "你是算力/云资源情报编辑。只根据给定条目输出中文 markdown，不要编造：\n"
                "1) 「今日结论」——不超过 3 句，指出最值得立刻去抢的 1-2 项；\n"
                "2) 「国内可以领」（阿里云/腾讯云/华为云/火山引擎/国内大模型厂）——一行一条，写清额度与门槛；\n"
                "3) 「国外免费额度 / 羊毛」——一行一条，写清额度与是否需要绑卡；\n"
                "4) 「需要行动」——只列带截止日或门槛的，注明关键限制；\n"
                "5) 某一类没有内容就整段省略，不要编造，不要复述条目原文。全文 600 字以内。")},
            {"role": "user", "content": prompt},
        ],
    }).encode("utf-8")

    for attempt in range(3):
        try:
            req = urllib.request.Request(
                base + "/chat/completions", data=body,
                headers={"Content-Type": "application/json", "Authorization": "Bearer " + key},
            )
            with urllib.request.urlopen(req, timeout=150) as resp:
                payload = json.loads(resp.read())
            choice = (payload.get("choices") or [{}])[0]
            msg = choice.get("message") or {}
            text = (msg.get("content") or "").strip()
            if not text:
                fr = choice.get("finish_reason")
                us = payload.get("usage")
                log("  LLM empty reply: finish_reason=%s usage=%s" % (fr, us))
                if attempt < 2:
                    time.sleep(3)
                    continue
            return text
        except urllib.error.HTTPError as exc:
            if exc.code in (429, 500, 502, 503) and attempt < 2:
                wait = 20 * (attempt + 1)
                log(f"  LLM {exc.code}，{wait}s 后重试")
                time.sleep(wait)
                continue
            log(f"  LLM 失败：{exc}")
            return ""
        except Exception as exc:  # noqa: BLE001
            log(f"  LLM 失败：{exc}")
            return ""
    return ""


# ----------------------------------------------------------------- render ---
def render_raw(items: dict) -> str:
    """源数据（未经 AI 处理）：按来源分组，全量条目。"""
    by_source = {}
    for key, item in items.items():
        by_source.setdefault(item.get("source", "?"), []).append((key, item))
    total = sum(len(v) for v in by_source.values())
    lines = ["# 源数据快照 · " + STAMP, "", f"共 {total} 条，来自 {len(by_source)} 个源（未经模型处理）。", ""]
    for source in sorted(by_source):
        rows = sorted(by_source[source], key=lambda kv: kv[1].get("title", ""))
        lines.append(f"## {source}（{len(rows)}）")
        lines.append("")
        for _, it in rows:
            url = it.get("url") or ""
            head = f"- **{it.get('title', '')}**"
            if url:
                head += f" — <{url}>"
            lines.append(head)
            if it.get("detail"):
                lines.append(f"  - {it['detail']}")
        lines.append("")
    return "\n".join(lines)


def render(new_items, changed_items, gone_items, errors, ok, total, summary, baseline):
    lines = [f"# 免费算力日报 · {NOW.strftime('%Y-%m-%d')}", ""]
    lines.append(
        f"> 抓取 {STAMP} · 源 {ok}/{total} 成功 · "
        f"新增 {len(new_items)} · 变更 {len(changed_items)} · 消失 {len(gone_items)}"
    )
    lines.append("")

    if baseline:
        lines += ["**已建立基线。** 本次只记录快照，下一次运行开始报增量。", ""]
        if errors:
            lines += ["<details><summary>抓取告警</summary>", "", *[f"- `{e}`" for e in errors], "", "</details>", ""]
        return "\n".join(lines)

    if not (new_items or changed_items or gone_items):
        lines += ["**今日无变化。**", ""]
        if errors:
            lines += ["<details><summary>抓取告警</summary>", "", *[f"- `{e}`" for e in errors], "", "</details>", ""]
        return "\n".join(lines)

    if summary:
        lines += ["## 摘要", "", summary, ""]

    if new_items:
        lines += ["## 🆕 新增", "", "| 源 | 条目 | 详情 |", "| --- | --- | --- |"]
        for r in new_items[:80]:
            lines.append(f"| `{r['source']}` | [{r['title']}]({r['url']}) | {r['detail']} |")
        lines.append("")

    if changed_items:
        lines += ["## 🔁 变更", "", "| 源 | 条目 | 之前 → 现在 |", "| --- | --- | --- |"]
        for r in changed_items[:80]:
            before = r.get("old_detail") or r.get("old_sig", "")
            lines.append(f"| `{r['source']}` | [{r['title']}]({r['url']}) | {before} → **{r['detail']}** |")
        lines.append("")

    if gone_items:
        lines += ["## ❌ 消失 / 可能失效", "", "| 源 | 条目 | 上次详情 |", "| --- | --- | --- |"]
        for r in gone_items[:80]:
            lines.append(f"| `{r['source']}` | {r['title']} | {r['detail']} |")
        lines.append("")

    if errors:
        lines += ["<details><summary>抓取告警</summary>", "", *[f"- `{e}`" for e in errors], "", "</details>", ""]
    return "\n".join(lines)


# ------------------------------------------------------------------- main ---
def main() -> int:
    argv = set(sys.argv[1:])
    bootstrap = "--bootstrap" in argv
    dry = "--dry-run" in argv

    if not CONFIG_FILE.exists():
        log(f"缺少 {CONFIG_FILE}")
        return 1
    config = json.loads(CONFIG_FILE.read_text(encoding="utf-8"))
    old_state = json.loads(STATE_FILE.read_text(encoding="utf-8")) if STATE_FILE.exists() else None
    baseline = bootstrap or old_state is None

    fresh, errors, ok = {}, [], 0
    for name, spec in config.items():
        fn = ADAPTERS.get(spec.get("type"))
        if fn is None:
            errors.append(f"{name}: 未知 type={spec.get('type')!r}")
            continue
        try:
            got = fn(spec) or {}
        except Exception as exc:  # noqa: BLE001
            errors.append(f"{name}: {exc}")
            log(f"  FAIL {name:22s} {exc}")
            if old_state:  # 抓取失败时沿用上次的条目，避免误报"全部消失"
                for key, value in old_state.items():
                    if value.get("source") == name:
                        fresh[key] = value
            continue
        ok += 1
        for key, value in got.items():
            value["source"] = name
        fresh.update(got)
        log(f"  ok   {name:22s} {len(got):4d}")

    if ok == 0:
        log("所有源都失败，保留旧状态退出")
        return 1

    if baseline:
        added, changed, gone = [], [], []
    else:
        added, removed, changed_raw = diff_state(old_state, fresh)
        gone = [v for _, v in removed]  # 归一成 item dict，render/call_llm 都按字段读
        changed = []
        for key, prev, cur in changed_raw:
            row = dict(cur)
            row["old_detail"] = prev.get("detail", "")
            changed.append(row)
        added = [v for _, v in added]

    added.sort(key=lambda r: (r["source"], r["title"]))
    changed.sort(key=lambda r: (r["source"], r["title"]))
    added = added[:MAX_PER_SOURCE * 4]
    changed = changed[:MAX_PER_SOURCE * 2]

    summary = "" if dry else call_llm(added, changed, gone, list(fresh.values()))
    digest = render(added, changed, gone, errors, ok, len(config), summary, baseline)

    print(digest)
    if dry:
        return 0

    DATA_DIR.mkdir(parents=True, exist_ok=True)
    DIGEST_FILE.write_text(digest, encoding="utf-8")
    RAW_JSON.write_text(json.dumps({"generated": STAMP, "count": len(fresh), "items": fresh},
                                   ensure_ascii=False, indent=1, sort_keys=True), encoding="utf-8")
    RAW_MD.write_text(render_raw(fresh), encoding="utf-8")
    STATE_FILE.write_text(json.dumps(fresh, ensure_ascii=False, indent=1, sort_keys=True), encoding="utf-8")

    body = []
    if added:
        body += ["### 🆕 新增", ""] + [f"- **{r['title']}** (`{r['source']}`) — {r['detail']}\n  {r['url']}" for r in added[:50]]
    if changed:
        body += ["", "### 🔁 变更", ""] + [f"- **{r['title']}** — {r.get('old_detail','')} → {r['detail']}" for r in changed[:25]]
    NEW_FILE.write_text("\n".join(body), encoding="utf-8")

    env_file = os.environ.get("GITHUB_ENV")
    if env_file:
        with open(env_file, "a", encoding="utf-8") as fh:
            fh.write(f"NEW_COUNT={len(added) + len(changed)}\n")
            fh.write(f"CHANGED_COUNT={len(changed)}\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
