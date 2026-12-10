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


ADAPTERS = {
    "taofai": src_taofai,
    "modelscope_events": src_modelscope_events,
    "hf_models": src_hf_models,
    "openrouter_free": src_openrouter_free,
    "github_releases": src_github_releases,
    "html_keywords": src_html_keywords,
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
def call_llm(new_items: list, changed_items: list, gone_items: list) -> str:
    base = (os.environ.get("LLM_BASE_URL") or "").rstrip("/")
    key = os.environ.get("LLM_API_KEY") or ""
    model = os.environ.get("LLM_MODEL") or "agnes-3.0-flash"
    if not base or not key:
        return ""

    chunks = []
    if new_items:
        chunks.append("## 新增\n" + "\n".join(f"- [{r['source']}] {r['title']} — {r['detail']}" for r in new_items))
    if changed_items:
        chunks.append("## 变更\n" + "\n".join(f"- [{r['source']}] {r['title']}: {r['detail']}" for r in changed_items))
    if gone_items:
        chunks.append("## 消失\n" + "\n".join(f"- [{r['source']}] {r['title']}" for r in gone_items))
    prompt = "\n\n".join(chunks)[:MAX_LLM_CHARS]
    if not prompt:
        # 无变化时默认不调模型（省额度）；CI 里设 SUMMARY_ALWAYS=1 则仍出一句汇总
        if os.environ.get("SUMMARY_ALWAYS") != "1":
            return ""
        prompt = "## 今日无新增、无变更（快照与上次一致）"

    body = json.dumps({
        "model": model,
        "temperature": 0.2,
        "messages": [
            {"role": "system", "content": (
                "你是算力情报编辑。只根据给定条目输出中文 markdown，不要编造：\n"
                "1) 「今日结论」——不超过 3 句，指出最值得立刻去抢的 1-2 项；\n"
                "2) 「需要行动」——列出带门槛/截止日的条目，一行一条，注明关键限制；\n"
                "3) 其余条目不要复述。全文 400 字以内。")},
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
            return (payload["choices"][0]["message"]["content"] or "").strip()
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
        gone = removed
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

    summary = "" if (dry or baseline or not (added or changed or gone)) else call_llm(added, changed, gone)
    digest = render(added, changed, gone, errors, ok, len(config), summary, baseline)

    print(digest)
    if dry:
        return 0

    DATA_DIR.mkdir(parents=True, exist_ok=True)
    DIGEST_FILE.write_text(digest, encoding="utf-8")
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
