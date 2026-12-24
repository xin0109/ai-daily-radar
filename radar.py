#!/usr/bin/env python3
"""
AI 一手前沿商机雷达 (AI Daily Radar)
====================================
零第三方依赖（纯 Python 标准库），每天自动从第 0~1 层一手信息源抓取：
1. GitHub 近 7 天新创建就快速飙星的 AI / 开发者黑马仓库
2. Hacker News 极客第一现场（Show HN 新品 + 48 小时高热 AI/独立开发讨论）
3. Hugging Face 每日热门新模型 & 每日精选论文
4. 顶级 AI 实验室与核心工具官方更新 / Changelog / 一手技术博客（RSS/Atom）

默认纯零配置抓取 + 结构化精排 HTML 简报邮件推送；
未来如果想升级为“大模型自动中文总结 + 商机拆解”，只需在 GitHub Secrets 里填入
LLM_API_KEY（支持 DeepSeek / Gemini / OpenAI 兼容接口）即可自动开启，无需改代码。
"""

from __future__ import annotations

import argparse
import datetime as dt
import email.utils
import html
import json
import os
import re
import smtplib
import ssl
import sys
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from email.header import Header
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText
from pathlib import Path
from typing import Any

# ============================
# 1. 可自定义配置区
# ============================

USER_AGENT = "AI-Daily-Radar/1.0 (+https://github.com)"
HTTP_TIMEOUT = 15

# GitHub 新仓库雷达参数
GITHUB_LOOKBACK_DAYS = 7
GITHUB_AI_MIN_STARS = 30
GITHUB_ALL_MIN_STARS = 80
GITHUB_MAX_ITEMS = 10

# Hacker News 参数
HN_LOOKBACK_HOURS = 48
HN_SHOW_MIN_POINTS = 15
HN_STORY_MIN_POINTS = 60
HN_MAX_SHOW_ITEMS = 6
HN_MAX_AI_ITEMS = 6

# Hugging Face 参数
HF_MAX_MODELS = 8
HF_MAX_PAPERS = 6

# 官方博客 & Changelog RSS 源（过去 72 小时优先，无更新则标明最新一条日期）
OFFICIAL_LOOKBACK_HOURS = 72
RSS_FEEDS: list[dict[str, str]] = [
    {"name": "OpenAI News", "url": "https://openai.com/news/rss.xml", "tag": "官方"},
    {"name": "Google AI Blog", "url": "https://blog.google/technology/ai/rss/", "tag": "官方"},
    {"name": "Anthropic News", "url": "https://raw.githubusercontent.com/Olshansk/rss-feeds/main/feeds/feed_anthropic_news.xml", "tag": "官方"},
    {"name": "Anthropic Engineering", "url": "https://raw.githubusercontent.com/Olshansk/rss-feeds/main/feeds/feed_anthropic_engineering.xml", "tag": "官方工程"},
    {"name": "Hugging Face Blog", "url": "https://huggingface.co/blog/feed.xml", "tag": "开源生态"},
    {"name": "GitHub Changelog", "url": "https://github.blog/changelog/feed/", "tag": "开发平台"},
    {"name": "Vercel Changelog", "url": "https://vercel.com/changelog/rss", "tag": "开发平台"},
    {"name": "Simon Willison", "url": "https://simonwillison.net/atom/everything/", "tag": "一线实测"},
]

# Hacker News AI / 独立开发关键词过滤器
AI_DEV_KEYWORDS = (
    "ai", "llm", "gpt", "claude", "gemini", "openai", "anthropic", "deepseek",
    "qwen", "llama", "mistral", "agent", "mcp", "cursor", "copilot", "coding",
    "vibe coding", "rag", "embedding", "whisper", "tts", "ocr", "vision",
    "diffusion", "comfyui", "video", "voice", "hugging face", "huggingface",
    "model", "inference", "prompt", "workflow", "n8n", "dify", "saas",
    "indie", "extension", "chrome", "shopify", "plugin", "api", "browser",
    "automation", "scrape", "scraper", "local", "ollama", "open source",
)

# 常用邮箱 SMTP 自动识别
SMTP_PRESETS: dict[str, tuple[str, int, bool]] = {
    "qq.com": ("smtp.qq.com", 465, True),
    "foxmail.com": ("smtp.qq.com", 465, True),
    "gmail.com": ("smtp.gmail.com", 465, True),
    "163.com": ("smtp.163.com", 465, True),
    "126.com": ("smtp.126.com", 465, True),
    "sina.com": ("smtp.sina.com", 465, True),
    "outlook.com": ("smtp.office365.com", 587, False),
    "hotmail.com": ("smtp.office365.com", 587, False),
    "live.com": ("smtp.office365.com", 587, False),
}


# ============================
# 2. 通用工具函数
# ============================

def beijing_now() -> dt.datetime:
    return dt.datetime.now(dt.timezone(dt.timedelta(hours=8)))


def utc_now() -> dt.datetime:
    return dt.datetime.now(dt.timezone.utc)


def http_get_bytes(url: str, headers: dict[str, str] | None = None) -> bytes:
    req_headers = {"User-Agent": USER_AGENT}
    if headers:
        req_headers.update(headers)
    req = urllib.request.Request(url, headers=req_headers, method="GET")
    with urllib.request.urlopen(req, timeout=HTTP_TIMEOUT) as resp:
        return resp.read()


def http_get_json(url: str, headers: dict[str, str] | None = None) -> Any:
    raw = http_get_bytes(url, headers=headers)
    return json.loads(raw.decode("utf-8", errors="replace"))


def clean_text(text: str | None, max_len: int = 180) -> str:
    if not text:
        return ""
    stripped = re.sub(r"<[^>]+>", " ", text)
    stripped = html.unescape(stripped)
    stripped = re.sub(r"\s+", " ", stripped).strip()
    if len(stripped) > max_len:
        return stripped[: max_len - 1].rstrip() + "…"
    return stripped


def parse_datetime_any(value: str | None) -> dt.datetime | None:
    if not value:
        return None
    value = value.strip()
    # RFC 2822 (RSS pubDate)
    try:
        parsed = email.utils.parsedate_to_datetime(value)
        if parsed is not None:
            if parsed.tzinfo is None:
                parsed = parsed.replace(tzinfo=dt.timezone.utc)
            return parsed.astimezone(dt.timezone.utc)
    except (TypeError, ValueError):
        pass
    # ISO 8601 (Atom / JSON)
    try:
        iso = value.replace("Z", "+00:00")
        parsed = dt.datetime.fromisoformat(iso)
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=dt.timezone.utc)
        return parsed.astimezone(dt.timezone.utc)
    except ValueError:
        return None


def format_relative_date(ts: dt.datetime | None) -> str:
    if ts is None:
        return ""
    bj = ts.astimezone(dt.timezone(dt.timedelta(hours=8)))
    return bj.strftime("%m-%d %H:%M")


def matches_ai_keywords(text: str) -> bool:
    lowered = f" {text.lower()} "
    for kw in AI_DEV_KEYWORDS:
        if len(kw) <= 3:
            if re.search(rf"\b{re.escape(kw)}\b", lowered):
                return True
        elif kw in lowered:
            return True
    return False


# ============================
# 3. 四大一手源抓取模块
# ============================

def fetch_github_rising(errors: list[str]) -> list[dict[str, Any]]:
    """抓取最近 7 天刚创建、但迅速飙星的新项目（AI 专项 + 全站黑马去重合并）"""
    since = (utc_now() - dt.timedelta(days=GITHUB_LOOKBACK_DAYS)).strftime("%Y-%m-%d")
    headers = {"Accept": "application/vnd.github+json"}
    gh_token = os.getenv("GITHUB_TOKEN", "").strip()
    if gh_token:
        headers["Authorization"] = f"Bearer {gh_token}"

    # 注意：GitHub Search API 单条查询最多允许 5 个 OR 运算符，超出报 HTTP 422
    queries = [
        (
            "AI/Agent 黑马",
            f"created:>{since} stars:>={GITHUB_AI_MIN_STARS} (ai OR llm OR agent OR mcp OR coding)",
        ),
        (
            "热门大模型生态",
            f"created:>{since} stars:>={GITHUB_AI_MIN_STARS} (claude OR gemini OR openai OR comfyui)",
        ),
        (
            "全站新黑马",
            f"created:>{since} stars:>={GITHUB_ALL_MIN_STARS}",
        ),
    ]

    seen: dict[str, dict[str, Any]] = {}
    for bucket, query in queries:
        url = (
            "https://api.github.com/search/repositories?"
            + urllib.parse.urlencode(
                {"q": query, "sort": "stars", "order": "desc", "per_page": 12}
            )
        )
        try:
            data = http_get_json(url, headers=headers)
            for repo in data.get("items", []):
                full_name = repo.get("full_name", "")
                if not full_name or full_name in seen:
                    continue
                created_dt = parse_datetime_any(repo.get("created_at"))
                seen[full_name] = {
                    "name": full_name,
                    "url": repo.get("html_url", ""),
                    "stars": int(repo.get("stargazers_count", 0)),
                    "language": repo.get("language") or "Multi",
                    "description": clean_text(repo.get("description") or "（作者未填写简介，点击直达仓库查看）", 150),
                    "topics": (repo.get("topics") or [])[:4],
                    "created": created_dt.strftime("%m-%d") if created_dt else "",
                    "bucket": bucket,
                }
        except Exception as exc:  # noqa: BLE001
            errors.append(f"GitHub ({bucket}) 抓取失败: {exc}")

    items = sorted(seen.values(), key=lambda x: x["stars"], reverse=True)
    return items[:GITHUB_MAX_ITEMS]


def fetch_hacker_news(errors: list[str]) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """抓取过去 48 小时 Show HN 新品 + 高热 AI/独立开发讨论"""
    cutoff = int((utc_now() - dt.timedelta(hours=HN_LOOKBACK_HOURS)).timestamp())

    show_items: list[dict[str, Any]] = []
    ai_items: list[dict[str, Any]] = []

    # 1) Show HN 新品（最容易挖到独立开发者刚做出来的 MVP 灵感）
    try:
        url = (
            "https://hn.algolia.com/api/v1/search?"
            + urllib.parse.urlencode(
                {
                    "tags": "show_hn",
                    "numericFilters": f"created_at_i>{cutoff},points>={HN_SHOW_MIN_POINTS}",
                    "hitsPerPage": 15,
                }
            )
        )
        data = http_get_json(url)
        hits = sorted(data.get("hits", []), key=lambda h: int(h.get("points") or 0), reverse=True)
        for h in hits[:HN_MAX_SHOW_ITEMS]:
            oid = h.get("objectID", "")
            hn_url = f"https://news.ycombinator.com/item?id={oid}"
            show_items.append(
                {
                    "title": clean_text(h.get("title", ""), 120),
                    "url": h.get("url") or hn_url,
                    "hn_url": hn_url,
                    "points": int(h.get("points") or 0),
                    "comments": int(h.get("num_comments") or 0),
                }
            )
    except Exception as exc:  # noqa: BLE001
        errors.append(f"Hacker News (Show HN) 抓取失败: {exc}")

    # 2) 全站高热 AI / 软件 / 工具讨论
    try:
        url = (
            "https://hn.algolia.com/api/v1/search?"
            + urllib.parse.urlencode(
                {
                    "tags": "story",
                    "numericFilters": f"created_at_i>{cutoff},points>={HN_STORY_MIN_POINTS}",
                    "hitsPerPage": 50,
                }
            )
        )
        data = http_get_json(url)
        show_ids = {item["hn_url"] for item in show_items}
        hits = sorted(data.get("hits", []), key=lambda h: int(h.get("points") or 0), reverse=True)
        for h in hits:
            title = clean_text(h.get("title", ""), 130)
            oid = h.get("objectID", "")
            hn_url = f"https://news.ycombinator.com/item?id={oid}"
            if hn_url in show_ids:
                continue
            if not matches_ai_keywords(title):
                continue
            ai_items.append(
                {
                    "title": title,
                    "url": h.get("url") or hn_url,
                    "hn_url": hn_url,
                    "points": int(h.get("points") or 0),
                    "comments": int(h.get("num_comments") or 0),
                }
            )
            if len(ai_items) >= HN_MAX_AI_ITEMS:
                break
    except Exception as exc:  # noqa: BLE001
        errors.append(f"Hacker News (AI 热帖) 抓取失败: {exc}")

    return show_items, ai_items


def fetch_huggingface(errors: list[str]) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """抓取 Hugging Face 热门新模型与每日前沿论文"""
    models: list[dict[str, Any]] = []
    papers: list[dict[str, Any]] = []

    try:
        url = f"https://huggingface.co/api/models?sort=trendingScore&direction=-1&limit={HF_MAX_MODELS}"
        data = http_get_json(url)
        for m in data if isinstance(data, list) else []:
            model_id = m.get("id", "")
            if not model_id:
                continue
            models.append(
                {
                    "id": model_id,
                    "url": f"https://huggingface.co/{model_id}",
                    "task": m.get("pipeline_tag") or "general",
                    "likes": int(m.get("likes") or 0),
                    "downloads": int(m.get("downloads") or 0),
                }
            )
    except Exception as exc:  # noqa: BLE001
        errors.append(f"Hugging Face 热门模型抓取失败: {exc}")

    try:
        url = f"https://huggingface.co/api/daily_papers?limit={HF_MAX_PAPERS}"
        data = http_get_json(url)
        for item in data if isinstance(data, list) else []:
            paper = item.get("paper") or {}
            pid = paper.get("id", "")
            title = clean_text(paper.get("title") or item.get("title"), 130)
            if not title:
                continue
            summary = clean_text(paper.get("summary") or item.get("summary"), 160)
            upvotes = int(paper.get("upvotes") or item.get("upvotes") or 0)
            papers.append(
                {
                    "title": title,
                    "url": f"https://huggingface.co/papers/{pid}" if pid else "https://huggingface.co/papers",
                    "upvotes": upvotes,
                    "summary": summary,
                }
            )
        papers.sort(key=lambda p: p["upvotes"], reverse=True)
    except Exception as exc:  # noqa: BLE001
        errors.append(f"Hugging Face Daily Papers 抓取失败: {exc}")

    return models, papers


def _local_name(tag: str) -> str:
    return tag.rsplit("}", 1)[-1] if "}" in tag else tag


def parse_feed_entries(xml_bytes: bytes) -> list[dict[str, Any]]:
    """兼容解析 RSS 2.0 与 Atom 格式"""
    root = ET.fromstring(xml_bytes)
    entries: list[dict[str, Any]] = []

    root_name = _local_name(root.tag).lower()
    if root_name == "feed":
        # Atom
        for node in root:
            if _local_name(node.tag).lower() != "entry":
                continue
            title = ""
            link = ""
            summary = ""
            published = None
            for child in node:
                cname = _local_name(child.tag).lower()
                if cname == "title" and child.text:
                    title = child.text
                elif cname == "link":
                    href = child.attrib.get("href", "")
                    rel = child.attrib.get("rel", "alternate")
                    if href and (not link or rel == "alternate"):
                        link = href
                elif cname in ("summary", "content") and not summary and child.text:
                    summary = child.text
                elif cname in ("published", "updated") and published is None and child.text:
                    published = parse_datetime_any(child.text)
            if title and link:
                entries.append(
                    {
                        "title": clean_text(title, 130),
                        "url": link.strip(),
                        "summary": clean_text(summary, 150),
                        "published": published,
                    }
                )
    else:
        # RSS 2.0 / RDF
        for item in root.iter():
            if _local_name(item.tag).lower() != "item":
                continue
            title = ""
            link = ""
            summary = ""
            published = None
            for child in item:
                cname = _local_name(child.tag).lower()
                if cname == "title" and child.text:
                    title = child.text
                elif cname == "link" and child.text:
                    link = child.text
                elif cname in ("description", "encoded") and not summary and child.text:
                    summary = child.text
                elif cname in ("pubdate", "date", "published", "updated") and published is None and child.text:
                    published = parse_datetime_any(child.text)
            if title and link:
                entries.append(
                    {
                        "title": clean_text(title, 130),
                        "url": link.strip(),
                        "summary": clean_text(summary, 150),
                        "published": published,
                    }
                )
    return entries


def fetch_official_feeds(errors: list[str]) -> list[dict[str, Any]]:
    """抓取顶级 AI 实验室、开发平台 Changelog 与一线技术博客（近 72 小时更新）"""
    cutoff = utc_now() - dt.timedelta(hours=OFFICIAL_LOOKBACK_HOURS)
    recent_items: list[dict[str, Any]] = []
    fallback_items: list[dict[str, Any]] = []

    for feed in RSS_FEEDS:
        name = feed["name"]
        url = feed["url"]
        tag = feed["tag"]
        try:
            raw = http_get_bytes(url)
            parsed = parse_feed_entries(raw)
            count_for_source = 0
            for idx, entry in enumerate(parsed[:6]):
                pub = entry["published"]
                record = {
                    "source": name,
                    "tag": tag,
                    "title": entry["title"],
                    "url": entry["url"],
                    "summary": entry["summary"],
                    "published": pub,
                    "date_str": format_relative_date(pub) or "近期",
                }
                if pub is not None and pub >= cutoff:
                    if count_for_source < 3:
                        recent_items.append(record)
                        count_for_source += 1
                elif idx == 0:
                    fallback_items.append(record)
        except Exception as exc:  # noqa: BLE001
            errors.append(f"RSS ({name}) 抓取失败: {exc}")

    # 按发布时间倒序排列
    epoch = dt.datetime(1970, 1, 1, tzinfo=dt.timezone.utc)
    recent_items.sort(key=lambda x: x["published"] or epoch, reverse=True)
    if recent_items:
        return recent_items[:12]

    # 如果最近 72 小时所有官方源都刚好没发文，退回展示各源最新 1 条，避免板块空白
    fallback_items.sort(key=lambda x: x["published"] or epoch, reverse=True)
    return fallback_items[:6]


# ============================
# 4. AI 自动拆解“每日 3 个赚钱问题”
# ============================

def normalize_api_key(raw: str) -> str:
    """清理常见误粘贴：前后空格、引号，或类似 GEMINI_API_KEY=AQ.A... 的前缀"""
    key = raw.strip().strip('"').strip("'").strip()
    if "=" in key and not key.startswith(("AIza", "AQ.", "sk-", "gsk_")):
        maybe_val = key.split("=", 1)[1].strip().strip('"').strip("'")
        if maybe_val:
            key = maybe_val
    return key


def resolve_llm_config(api_key: str) -> tuple[str, str, list[str]]:
    """
    自动识别常见的免费/低成本大模型 Key，实现只需填 1 个 LLM_API_KEY 就能跑：
    - Google AI Studio (Gemini 免费额度，兼容新版 AQ. 开头及旧版 AIza 开头)
    - OpenAI (Key 以 sk-proj- 开头)
    - OpenRouter (Key 以 sk-or- 开头)
    - Groq (免费超快，Key 以 gsk_ 开头)
    - DeepSeek (国内直连超低价，北京时间 08:15 刚好处于半价闲时)
    - 也支持通过 LLM_BASE_URL + LLM_MODEL 手动指定任意 OpenAI 兼容接口
    """
    custom_base = os.getenv("LLM_BASE_URL", "").strip().rstrip("/")
    custom_model = os.getenv("LLM_MODEL", "").strip()

    if custom_base:
        models = [custom_model] if custom_model else ["deepseek-flash"]
        return "Custom", custom_base, models

    if api_key.startswith(("AQ.", "AIza")):
        base = "https://generativelanguage.googleapis.com/v1beta"
        models = [custom_model] if custom_model else [
            "gemini-3.8-flash",
            "gemini-3.6-flash",
            "gemini-3.5-flash-lite",
            "gemini-2.5-flash",
            "gemini-2.0-flash",
        ]
        return "Google Gemini", base, models

    if api_key.startswith("sk-or-"):
        base = "https://openrouter.ai/api/v1"
        models = [custom_model] if custom_model else [
            "google/gemini-2.5-flash:free",
            "deepseek/deepseek-chat",
        ]
        return "OpenRouter", base, models

    if api_key.startswith(("sk-proj-", "sk-svcacct-")):
        base = "https://api.openai.com/v1"
        models = [custom_model] if custom_model else ["gpt-4.1-mini", "gpt-4o-mini"]
        return "OpenAI", base, models

    if api_key.startswith("gsk_"):
        base = "https://api.groq.com/openai/v1"
        models = [custom_model] if custom_model else ["llama-3.3-70b-versatile"]
        return "Groq", base, models

    # 默认走 DeepSeek（兼容 sk- 开发者 Key）
    base = "https://api.deepseek.com"
    models = [custom_model] if custom_model else ["deepseek-flash", "deepseek-chat"]
    return "DeepSeek", base, models


def discover_gemini_flash_models(api_key: str) -> list[str]:
    """当预设模型名不可用时，动态查询该 Key 当前可用的 Gemini Flash 模型列表"""
    url = "https://generativelanguage.googleapis.com/v1beta/models"
    req = urllib.request.Request(
        url,
        headers={"x-goog-api-key": api_key, "User-Agent": USER_AGENT},
        method="GET",
    )
    try:
        with urllib.request.urlopen(req, timeout=20) as resp:
            data = json.loads(resp.read().decode("utf-8", errors="replace"))
        found: list[str] = []
        for m in data.get("models", []):
            name = str(m.get("name") or "")
            methods = m.get("supportedGenerationMethods") or []
            if "generateContent" not in methods:
                continue
            short = name.removeprefix("models/")
            if "flash" in short.lower() and "image" not in short.lower() and "audio" not in short.lower():
                found.append(short)
        # 优先排版本号靠后的稳定 Flash 模型
        found.sort(reverse=True)
        return found[:5]
    except Exception:  # noqa: BLE001
        return []


def call_gemini_native(api_key: str, model: str, system_prompt: str, user_prompt: str) -> str:
    """调用 Google Gemini 原生 REST API（完整支持新版 AQ. 密钥与原生 JSON 输出）"""
    url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
    payload = json.dumps(
        {
            "systemInstruction": {"parts": [{"text": system_prompt}]},
            "contents": [{"role": "user", "parts": [{"text": user_prompt}]}],
            "generationConfig": {
                "temperature": 0.4,
                "responseMimeType": "application/json",
            },
        }
    ).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=payload,
        headers={
            "x-goog-api-key": api_key,
            "Content-Type": "application/json",
            "User-Agent": USER_AGENT,
        },
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=60) as resp:
        data = json.loads(resp.read().decode("utf-8", errors="replace"))
    candidates = data.get("candidates") or []
    parts = ((candidates[0].get("content") or {}).get("parts") or []) if candidates else []
    text_chunks = [str(p.get("text") or "") for p in parts if isinstance(p, dict) and p.get("text")]
    if not text_chunks:
        raise ValueError(f"Gemini 返回空内容: {str(data)[:220]}")
    return "\n".join(text_chunks).strip()


def parse_llm_json(raw_text: str) -> dict[str, Any] | None:
    """稳健提取大模型返回的 JSON（兼容 ```json 代码块包裹）"""
    text = raw_text.strip()
    fence = re.search(r"```(?:json)?\s*(\{.*\})\s*```", text, flags=re.DOTALL)
    if fence:
        text = fence.group(1).strip()
    else:
        start = text.find("{")
        end = text.rfind("}")
        if start != -1 and end != -1 and end > start:
            text = text[start : end + 1]
    try:
        obj = json.loads(text)
    except json.JSONDecodeError:
        return None
    if not isinstance(obj, dict) or not isinstance(obj.get("opportunities"), list):
        return None
    cleaned_opps: list[dict[str, str]] = []
    for item in obj["opportunities"][:4]:
        if not isinstance(item, dict):
            continue
        cleaned_opps.append(
            {
                "title": str(item.get("title") or "前沿商机信号").strip(),
                "source": str(item.get("source") or "").strip(),
                "cheaper_faster": str(item.get("cheaper_faster") or "").strip(),
                "painful_industry": str(item.get("painful_industry") or "").strip(),
                "mvp_48h": str(item.get("mvp_48h") or "").strip(),
            }
        )
    if not cleaned_opps:
        return None
    return {
        "one_line_takeaway": str(obj.get("one_line_takeaway") or "").strip(),
        "opportunities": cleaned_opps,
    }


def maybe_generate_llm_analysis(markdown_body: str, errors: list[str]) -> dict[str, Any] | None:
    """
    从当天抓到的全部一手动态中，精选 3 个最值得做的商机信号，
    严格逐条回答 3 个赚钱问题：
      1. 什么变便宜/变快了？
      2. 哪个有钱的行业正痛苦地手动做它？
      3. 48 小时最小交付是什么？
    """
    api_key = normalize_api_key(os.getenv("LLM_API_KEY", ""))
    if not api_key:
        return None

    provider, base_url, candidate_models = resolve_llm_config(api_key)
    print(f"🤖 已识别大模型渠道: {provider} ({base_url})，候选模型: {', '.join(candidate_models)}")
    endpoint = base_url if base_url.endswith("/chat/completions") else f"{base_url}/chat/completions"

    system_prompt = (
        "你是一位实战派 AI 独立开发者、产品经理与信息差变现顾问。"
        "你最擅长把第 0~1 层一手英文技术动态，翻译成普通人 48 小时内能动手试水的真实赚钱机会。"
        "要求：说人话、极度具体、拒绝假大空和泛泛而谈；必须严格基于输入的一手动态提炼，不得凭空捏造。"
    )
    user_prompt = (
        "请阅读下面今天抓取的 AI 一手情报，挑选出**最具备产品化/变现潜力的 Top 3 机会**（优先选出现新能力、成本骤降、或刚冒头的实用新工具），"
        "严格输出如下合法 JSON（不要输出 JSON 以外的任何多余文字）：\n"
        "{\n"
        '  "one_line_takeaway": "用一句话（30字内）概括今天最核心的变化",\n'
        '  "opportunities": [\n'
        "    {\n"
        '      "title": "机会短标题（15字以内，直白抓人）",\n'
        '      "source": "对应的一手信号来源名称（如仓库名/官方动态/HN标题）",\n'
        '      "cheaper_faster": "【什么变便宜/变快了】对比过去多贵/多慢/做不到，现在变成几秒钟/几毛钱（50~90字）",\n'
        '      "painful_industry": "【哪个有钱行业正痛苦手动做它】点名1~2个具体愿意付钱的行业与高频痛点场景，如跨境电商/外贸/设计/自媒体/求职/法务/本地商家（50~90字）",\n'
        '      "mvp_48h": "【48小时最小交付】给出一个48小时能做出来的具体交付物（Chrome插件/单页工具/工作流模板/Apify脚本/先替5个客户手动跑通的服务），并写明参考定价和去哪测需求（60~100字）"\n'
        "    }\n"
        "  ]\n"
        "}\n\n"
        "以下是今日一手情报原文：\n"
        + markdown_body[:10000]
    )

    last_error = ""
    tried_discovery = False
    model_queue = list(candidate_models)
    seen_models: set[str] = set()

    while model_queue:
        model = model_queue.pop(0)
        if model in seen_models:
            continue
        seen_models.add(model)

        try:
            if provider == "Google Gemini":
                content = call_gemini_native(api_key, model, system_prompt, user_prompt)
            else:
                payload = json.dumps(
                    {
                        "model": model,
                        "messages": [
                            {"role": "system", "content": system_prompt},
                            {"role": "user", "content": user_prompt},
                        ],
                        "temperature": 0.4,
                    }
                ).encode("utf-8")

                req = urllib.request.Request(
                    endpoint,
                    data=payload,
                    headers={
                        "Authorization": f"Bearer {api_key}",
                        "Content-Type": "application/json",
                        "User-Agent": USER_AGENT,
                    },
                    method="POST",
                )
                with urllib.request.urlopen(req, timeout=60) as resp:
                    data = json.loads(resp.read().decode("utf-8", errors="replace"))
                content = data["choices"][0]["message"]["content"].strip()

            parsed = parse_llm_json(content)
            if parsed:
                print(f"✨ AI 三问商机拆解成功（{provider} / {model}，提炼 {len(parsed['opportunities'])} 条机会）")
                return parsed
            print(f"✨ AI 返回非结构化文本（{provider} / {model}），自动启用文本卡片渲染")
            return {"raw_text": content, "one_line_takeaway": "", "opportunities": []}
        except urllib.error.HTTPError as exc:
            detail = exc.read().decode("utf-8", errors="replace")[:260]
            last_error = f"模型 {model} 返回 HTTP {exc.code}: {detail}"
            print(f"⚠️ {last_error}")
            # 若 Gemini 预设模型名返回 404，自动实时探测该账号当前可用的 Flash 模型
            if provider == "Google Gemini" and exc.code == 404 and not tried_discovery:
                tried_discovery = True
                discovered = discover_gemini_flash_models(api_key)
                if discovered:
                    print(f"🔎 自动探测到当前可用 Gemini Flash 模型: {', '.join(discovered)}")
                    model_queue = discovered + model_queue
        except Exception as exc:  # noqa: BLE001
            last_error = f"模型 {model} 调用失败: {exc}"
            print(f"⚠️ {last_error}")

    if last_error:
        errors.append(f"AI 三问总结调用失败（不影响原始简报发送）: {last_error}")
    return None


def build_mock_analysis() -> dict[str, Any]:
    return {
        "one_line_takeaway": "实时视觉 API 降价 50% + 轻量化 MCP 浏览器自动化工具爆发，适合切入跨境电商与穿搭工具。",
        "opportunities": [
            {
                "title": "一拍出穿搭高级感色卡工具",
                "source": "OpenAI Realtime Vision 更新 + Show HN 穿搭配色新品",
                "cheaper_faster": "过去手机拍照识色严重受商场灯光偏色影响，且调用多模态视觉接口贵又慢；现在实时视觉 API 延迟更低、成本腰斩 50%，几分钱就能结合光线校正和时尚审美给出穿搭方案。",
                "painful_industry": "全球穿搭纠结人群、不擅长配色的海外直男群体，以及小红书/TikTok 服装买手与独立女装店老板，每天都要花大量时间配图和回答顾客“这件衣服配啥裤子”。",
                "mvp_48h": "48 小时做一个极简 Web 单页工具或 iOS 原型：拍一件单品→自动出 4 套不同风格色卡与上下装比例图；先去 Reddit (r/malefashionadvice) 和小红书发对比贴免费测需求，验证后上 $2.99 买断或订阅。",
            },
            {
                "title": "跨境独立站竞品巡检自动化",
                "source": "GitHub 新黑马 example/mcp-browser-pilot",
                "cheaper_faster": "以前监控竞品独立站改价、上新和缺货，要么靠人工每天挨个点网页，要么花几千块找人写容易失效的爬虫；现在轻量 MCP 浏览器操控开源出来，几分钟就能搭出稳定巡检流。",
                "painful_industry": "Shopify / 亚马逊中小跨境卖家、外贸选品团队，每天要盯几十个对手 SKU 的价格和爆款评论变化，人工盯极耗精力且经常漏掉调价时机。",
                "mvp_48h": "48 小时内打包成“竞品每日价格异动早报”工作流模板或代做服务，先去跨境卖家群/Reddit 找 5 个卖家按 $29/月 替他们每天自动跑并推送表格，收完第一笔钱再做成插件。",
            },
        ],
    }


# ============================
# 5. 模拟数据（用于 --dry-run 本地离线测试排版）
# ============================

def build_mock_dataset() -> dict[str, Any]:
    return {
        "official": [
            {
                "source": "OpenAI News",
                "tag": "官方",
                "title": "Introducing Realtime Vision API updates for low-latency mobile apps",
                "url": "https://openai.com/news/",
                "summary": "Lower latency and 50% cost reduction for live camera frame analysis.",
                "date_str": "12-24 09:30",
            },
            {
                "source": "GitHub Changelog",
                "tag": "开发平台",
                "title": "GitHub Actions adds faster ARM runners for public repositories",
                "url": "https://github.blog/changelog/",
                "summary": "Faster CI/CD and scheduled automation workflows at zero cost.",
                "date_str": "12-24 06:15",
            },
        ],
        "github": [
            {
                "name": "example/mcp-browser-pilot",
                "url": "https://github.com",
                "stars": 412,
                "language": "TypeScript",
                "description": "Lightweight MCP server that automates repetitive e-commerce catalog checks in Chrome.",
                "topics": ["mcp", "agent", "automation"],
                "created": "12-21",
                "bucket": "AI/Agent 黑马",
            },
            {
                "name": "example/local-color-stylist",
                "url": "https://github.com",
                "stars": 198,
                "language": "Python",
                "description": "Zero-cloud lighting-corrected garment color extraction and palette matching.",
                "topics": ["vision", "fashion", "mobile"],
                "created": "12-22",
                "bucket": "AI/Agent 黑马",
            },
        ],
        "hn_show": [
            {
                "title": "Show HN: Snap a clothing item, get 4 wearable outfit palettes in 3 seconds",
                "url": "https://news.ycombinator.com",
                "hn_url": "https://news.ycombinator.com",
                "points": 146,
                "comments": 58,
            }
        ],
        "hn_ai": [
            {
                "title": "Why 90% of AI Chrome extensions fail—and the 3 niches still printing MRR",
                "url": "https://news.ycombinator.com",
                "hn_url": "https://news.ycombinator.com",
                "points": 284,
                "comments": 132,
            }
        ],
        "hf_models": [
            {
                "id": "Qwen/Qwen-Vision-Fast-Demo",
                "url": "https://huggingface.co",
                "task": "image-text-to-text",
                "likes": 620,
                "downloads": 85400,
            }
        ],
        "hf_papers": [
            {
                "title": "On-Device Multimodal Agents with Sub-Second Latency",
                "url": "https://huggingface.co/papers",
                "upvotes": 94,
                "summary": "A compact architecture enabling real-time visual reasoning directly on smartphones.",
            }
        ],
    }


# ============================
# 6. 渲染 Markdown 与高颜值 HTML 邮件
# ============================

def render_markdown(
    date_str: str,
    data: dict[str, Any],
    analysis: dict[str, Any] | None,
    errors: list[str],
) -> str:
    lines: list[str] = [f"# 📡 AI 一手商机雷达 · {date_str}", ""]

    if analysis:
        lines += ["## 💡 今日 AI 商机三问自动拆解", ""]
        if analysis.get("one_line_takeaway"):
            lines += [f"> **今日核心结论**：{analysis['one_line_takeaway']}", ""]
        if analysis.get("opportunities"):
            for idx, opp in enumerate(analysis["opportunities"], start=1):
                lines.append(f"### Top {idx} · {opp['title']}")
                if opp.get("source"):
                    lines.append(f"- **一手信号来源**：{opp['source']}")
                lines.append(f"- **1. 什么变便宜/变快了？** {opp['cheaper_faster']}")
                lines.append(f"- **2. 哪个有钱行业正痛苦手动做它？** {opp['painful_industry']}")
                lines.append(f"- **3. 48 小时最小交付是什么？** {opp['mvp_48h']}")
                lines.append("")
        elif analysis.get("raw_text"):
            lines += [analysis["raw_text"], ""]

    lines += ["## 🏛️ 1. 顶级大厂与开发平台一手动态（近 72h）", ""]
    if data["official"]:
        for item in data["official"]:
            lines.append(f"- **[{item['source']}]** [{item['title']}]({item['url']}) `({item['date_str']})`")
            if item["summary"]:
                lines.append(f"  - {item['summary']}")
    else:
        lines.append("- 今日暂无新动态。")
    lines.append("")

    lines += [f"## 🔥 2. GitHub 近 {GITHUB_LOOKBACK_DAYS} 天新创建飙星黑马", ""]
    if data["github"]:
        for repo in data["github"]:
            topics = " ".join(f"`{t}`" for t in repo["topics"])
            lines.append(
                f"- **[{repo['name']}]({repo['url']})** — ⭐ {repo['stars']} · {repo['language']} · 创建于 {repo['created']} {topics}"
            )
            lines.append(f"  - {repo['description']}")
    else:
        lines.append("- 今日暂无符合阈值的新项目。")
    lines.append("")

    lines += ["## ⚡ 3. Hacker News 极客第一现场（48h）", ""]
    lines.append("### Show HN 新品首发")
    if data["hn_show"]:
        for h in data["hn_show"]:
            lines.append(f"- [{h['title']}]({h['url']}) — ▲ {h['points']} | [{h['comments']} 评论]({h['hn_url']})")
    else:
        lines.append("- 暂无高分 Show HN。")
    lines.append("")
    lines.append("### 高热 AI / 独立开发讨论")
    if data["hn_ai"]:
        for h in data["hn_ai"]:
            lines.append(f"- [{h['title']}]({h['url']}) — ▲ {h['points']} | [{h['comments']} 评论]({h['hn_url']})")
    else:
        lines.append("- 暂无高热讨论。")
    lines.append("")

    lines += ["## 🧬 4. Hugging Face 开源模型 & 每日论文", ""]
    lines.append("### Trending 新模型")
    for m in data["hf_models"]:
        lines.append(f"- [{m['id']}]({m['url']}) · `{m['task']}` · ♥ {m['likes']} · ↓ {m['downloads']:,}")
    lines.append("")
    lines.append("### Daily Papers 精选")
    for p in data["hf_papers"]:
        lines.append(f"- [{p['title']}]({p['url']}) — ▲ {p['upvotes']}")
        if p["summary"]:
            lines.append(f"  - {p['summary']}")
    lines.append("")

    if errors:
        lines += ["---", "### ⚠️ 部分源抓取提醒"]
        for err in errors:
            lines.append(f"- {err}")

    return "\n".join(lines)


def render_html(
    date_str: str,
    data: dict[str, Any],
    analysis: dict[str, Any] | None,
    errors: list[str],
) -> str:
    esc = html.escape

    def section_card(icon: str, title: str, subtitle: str, body_html: str) -> str:
        return f"""
        <div style="background:#ffffff;border:1px solid #e5e7eb;border-radius:12px;padding:20px 22px;margin-bottom:16px;">
          <div style="font-size:17px;font-weight:700;color:#111827;margin-bottom:4px;">{icon} {esc(title)}</div>
          <div style="font-size:12px;color:#6b7280;margin-bottom:14px;">{esc(subtitle)}</div>
          {body_html}
        </div>
        """

    # AI 每日三问商机拆解卡片（置顶核心板块）
    llm_block = ""
    if analysis:
        takeaway_html = (
            f'<div style="background:#dbeafe;color:#1e3a8a;font-size:13px;font-weight:600;padding:10px 12px;border-radius:8px;margin-bottom:14px;line-height:1.6;">🎯 今日一句话结论：{esc(analysis["one_line_takeaway"])}</div>'
            if analysis.get("one_line_takeaway")
            else ""
        )
        if analysis.get("opportunities"):
            opp_cards = []
            for idx, opp in enumerate(analysis["opportunities"], start=1):
                src_html = (
                    f'<div style="font-size:12px;color:#64748b;margin-bottom:10px;">📌 信号来源：{esc(opp["source"])}</div>'
                    if opp.get("source")
                    else ""
                )
                opp_cards.append(
                    f"""
                    <div style="background:#ffffff;border:1px solid #bfdbfe;border-radius:10px;padding:15px 16px;margin-bottom:12px;">
                      <div style="font-size:15px;font-weight:800;color:#0f172a;margin-bottom:4px;">
                        <span style="display:inline-block;background:#1d4ed8;color:#ffffff;font-size:11px;padding:2px 8px;border-radius:999px;margin-right:6px;vertical-align:middle;">TOP {idx}</span>
                        {esc(opp['title'])}
                      </div>
                      {src_html}
                      <div style="font-size:13px;line-height:1.65;color:#1f2937;margin-bottom:8px;">
                        <span style="display:inline-block;background:#dcfce7;color:#166534;font-weight:700;font-size:12px;padding:1px 7px;border-radius:6px;margin-right:6px;">1. 什么变便宜/变快了</span>
                        {esc(opp['cheaper_faster'])}
                      </div>
                      <div style="font-size:13px;line-height:1.65;color:#1f2937;margin-bottom:8px;">
                        <span style="display:inline-block;background:#ffedd5;color:#9a3412;font-weight:700;font-size:12px;padding:1px 7px;border-radius:6px;margin-right:6px;">2. 哪个有钱行业正痛苦手动做</span>
                        {esc(opp['painful_industry'])}
                      </div>
                      <div style="font-size:13px;line-height:1.65;color:#1f2937;">
                        <span style="display:inline-block;background:#e0e7ff;color:#3730a3;font-weight:700;font-size:12px;padding:1px 7px;border-radius:6px;margin-right:6px;">3. 48小时最小交付</span>
                        {esc(opp['mvp_48h'])}
                      </div>
                    </div>
                    """
                )
            inner_html = takeaway_html + "".join(opp_cards)
        else:
            raw_html = "<br>".join(esc(line) for line in str(analysis.get("raw_text", "")).splitlines())
            inner_html = takeaway_html + f'<div style="font-size:14px;line-height:1.7;color:#1e3a8a;">{raw_html}</div>'

        llm_block = f"""
        <div style="background:#eff6ff;border:1px solid #93c5fd;border-radius:14px;padding:20px 20px 10px;margin-bottom:16px;">
          <div style="font-size:17px;font-weight:800;color:#1d4ed8;margin-bottom:4px;">💡 今日 AI 赚钱三问自动拆解</div>
          <div style="font-size:12px;color:#3b82f6;margin-bottom:12px;">已基于下方全部一手情报，为你筛选最值得试水的 Top 3 信息差机会</div>
          {inner_html}
        </div>
        """

    # 1. 官方动态
    if data["official"]:
        rows = []
        for item in data["official"]:
            summary_html = (
                f'<div style="font-size:13px;color:#4b5563;margin-top:4px;line-height:1.55;">{esc(item["summary"])}</div>'
                if item["summary"]
                else ""
            )
            rows.append(
                f"""
                <div style="padding:10px 0;border-top:1px solid #f3f4f6;">
                  <div style="margin-bottom:4px;">
                    <span style="display:inline-block;background:#f3f4f6;color:#374151;font-size:11px;font-weight:600;padding:2px 7px;border-radius:999px;margin-right:6px;">{esc(item['source'])}</span>
                    <span style="font-size:11px;color:#9ca3af;">{esc(item['date_str'])}</span>
                  </div>
                  <a href="{esc(item['url'])}" style="font-size:14px;font-weight:600;color:#111827;text-decoration:none;line-height:1.45;">{esc(item['title'])}</a>
                  {summary_html}
                </div>
                """
            )
        official_html = "".join(rows)
    else:
        official_html = '<div style="font-size:13px;color:#9ca3af;">最近 72 小时暂无新动态。</div>'

    # 2. GitHub 新黑马
    if data["github"]:
        rows = []
        for repo in data["github"]:
            topic_badges = "".join(
                f'<span style="display:inline-block;background:#eef2ff;color:#4338ca;font-size:11px;padding:1px 7px;border-radius:999px;margin-right:4px;margin-top:4px;">#{esc(t)}</span>'
                for t in repo["topics"]
            )
            rows.append(
                f"""
                <div style="padding:11px 0;border-top:1px solid #f3f4f6;">
                  <div style="display:flex;justify-content:space-between;align-items:baseline;gap:8px;flex-wrap:wrap;">
                    <a href="{esc(repo['url'])}" style="font-size:14px;font-weight:700;color:#0969da;text-decoration:none;">{esc(repo['name'])}</a>
                    <span style="font-size:12px;color:#b45309;font-weight:600;">⭐ {repo['stars']:,} · {esc(repo['language'])} · 建于 {esc(repo['created'])}</span>
                  </div>
                  <div style="font-size:13px;color:#4b5563;margin-top:4px;line-height:1.55;">{esc(repo['description'])}</div>
                  <div>{topic_badges}</div>
                </div>
                """
            )
        github_html = "".join(rows)
    else:
        github_html = '<div style="font-size:13px;color:#9ca3af;">今日暂无新飙星仓库。</div>'

    # 3. Hacker News
    def render_hn_list(label: str, items: list[dict[str, Any]]) -> str:
        if not items:
            return f'<div style="font-size:12px;font-weight:700;color:#6b7280;margin:8px 0 4px;">{esc(label)}</div><div style="font-size:13px;color:#9ca3af;">暂无</div>'
        lis = []
        for h in items:
            lis.append(
                f"""
                <div style="padding:8px 0;border-top:1px solid #f3f4f6;">
                  <a href="{esc(h['url'])}" style="font-size:14px;font-weight:600;color:#111827;text-decoration:none;line-height:1.45;">{esc(h['title'])}</a>
                  <div style="font-size:12px;color:#6b7280;margin-top:3px;">
                    ▲ {h['points']} 分 · <a href="{esc(h['hn_url'])}" style="color:#ea580c;text-decoration:none;">{h['comments']} 条极客讨论 →</a>
                  </div>
                </div>
                """
            )
        return f'<div style="font-size:12px;font-weight:700;color:#ea580c;margin:10px 0 4px;letter-spacing:0.3px;">{esc(label)}</div>' + "".join(lis)

    hn_html = render_hn_list("🚀 Show HN 新品首发（挖 MVP 灵感）", data["hn_show"]) + render_hn_list(
        "💬 48h 高热 AI / 工具讨论", data["hn_ai"]
    )

    # 4. Hugging Face
    hf_model_rows = []
    for m in data["hf_models"]:
        hf_model_rows.append(
            f"""
            <div style="padding:7px 0;border-top:1px solid #f3f4f6;">
              <a href="{esc(m['url'])}" style="font-size:13px;font-weight:700;color:#111827;text-decoration:none;">{esc(m['id'])}</a>
              <span style="display:inline-block;background:#fef3c7;color:#92400e;font-size:11px;padding:1px 6px;border-radius:6px;margin-left:6px;">{esc(m['task'])}</span>
              <span style="font-size:12px;color:#6b7280;margin-left:6px;">♥ {m['likes']} · ↓ {m['downloads']:,}</span>
            </div>
            """
        )

    hf_paper_rows = []
    for p in data["hf_papers"]:
        summary_html = (
            f'<div style="font-size:12px;color:#6b7280;margin-top:3px;line-height:1.5;">{esc(p["summary"])}</div>'
            if p["summary"]
            else ""
        )
        hf_paper_rows.append(
            f"""
            <div style="padding:8px 0;border-top:1px solid #f3f4f6;">
              <a href="{esc(p['url'])}" style="font-size:13px;font-weight:600;color:#111827;text-decoration:none;">{esc(p['title'])}</a>
              <span style="font-size:12px;color:#7c3aed;font-weight:600;margin-left:6px;">▲ {p['upvotes']}</span>
              {summary_html}
            </div>
            """
        )

    hf_html = (
        '<div style="font-size:12px;font-weight:700;color:#d97706;margin:4px 0;">🔥 Trending 新模型（看新能力落地）</div>'
        + ("".join(hf_model_rows) or '<div style="font-size:13px;color:#9ca3af;">暂无</div>')
        + '<div style="font-size:12px;font-weight:700;color:#7c3aed;margin:14px 0 4px;">📄 Daily Papers 精选</div>'
        + ("".join(hf_paper_rows) or '<div style="font-size:13px;color:#9ca3af;">暂无</div>')
    )

    # 底部状态提醒
    err_html = ""
    if errors:
        err_items = "".join(f"<li>{esc(e)}</li>" for e in errors)
        err_html = f"""
        <div style="background:#fef2f2;border:1px solid #fecaca;border-radius:10px;padding:12px 16px;margin-top:14px;font-size:12px;color:#991b1b;">
          <strong>⚠️ 部分源今日抓取异常（其余板块正常）：</strong>
          <ul style="margin:6px 0 0 18px;padding:0;">{err_items}</ul>
        </div>
        """

    # 底部提示（已启用 AI 拆解时简化为提示，未启用时展示自检清单）
    footer_guide_html = (
        """
    <div style="background:#f8fafc;border:1px dashed #cbd5e1;border-radius:12px;padding:14px 18px;margin-top:16px;font-size:12px;color:#475569;line-height:1.6;">
      ✅ <strong>今日 3 个赚钱问题已由 AI 自动拆解置顶。</strong>看到心动的机会，直接点击上方对应的一手源链接验证真实代码与讨论区。
    </div>
        """
        if analysis
        else """
    <div style="background:#f8fafc;border:1px dashed #cbd5e1;border-radius:12px;padding:16px 20px;margin-top:16px;">
      <div style="font-size:14px;font-weight:700;color:#0f172a;margin-bottom:8px;">💡 每天扫完简报，只问这 3 个赚钱问题（在 GitHub Secrets 配上 LLM_API_KEY 即可让 AI 自动替你答）：</div>
      <ol style="margin:0;padding-left:18px;font-size:13px;line-height:1.75;color:#334155;">
        <li><strong>什么变便宜/变快了？</strong> 哪件事原本很贵或做不到，今天突然变成 10 秒钟、几毛钱？</li>
        <li><strong>哪个有钱的行业正痛苦地手动做它？</strong> 跨境电商、外贸、设计、自媒体、求职、法务、本地商家？</li>
        <li><strong>48 小时最小交付是什么？</strong> 一个 Chrome 插件、单页工具、工作流模板，还是先替 5 个客户手动跑通？</li>
      </ol>
    </div>
        """
    )

    return f"""<!DOCTYPE html>
<html lang="zh-CN">
<head>
  <meta charset="UTF-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1.0" />
  <title>AI 一手商机雷达 · {esc(date_str)}</title>
</head>
<body style="margin:0;padding:0;background:#f3f4f6;font-family:-apple-system,BlinkMacSystemFont,'Segoe UI',Roboto,'PingFang SC','Microsoft YaHei',sans-serif;color:#111827;">
  <div style="max-width:680px;margin:0 auto;padding:24px 14px 40px;">
    <!-- 顶部横幅 -->
    <div style="background:linear-gradient(135deg,#0f172a 0%,#1e3a8a 100%);border-radius:14px;padding:24px 24px 20px;color:#ffffff;margin-bottom:16px;">
      <div style="font-size:12px;letter-spacing:1px;text-transform:uppercase;color:#93c5fd;margin-bottom:6px;">LAYER 0-1 INTELLIGENCE RADAR</div>
      <div style="font-size:22px;font-weight:800;margin-bottom:6px;">📡 AI 一手商机雷达</div>
      <div style="font-size:13px;color:#dbeafe;">{esc(date_str)} · 抢在教程博主前 3~14 天，直达源头新能力与极客新品</div>
    </div>

    {llm_block}

    {section_card("🏛️", "顶级大厂与核心工具一手动态", "OpenAI / Google / Anthropic / Hugging Face / GitHub / Vercel / Simon Willison（近 72h）", official_html)}
    {section_card("🔥", f"GitHub 近 {GITHUB_LOOKBACK_DAYS} 天新创建飙星黑马", "按“刚刚新建 + 迅速获星”筛出，比推特爆文更早发现新轮子与新风口", github_html)}
    {section_card("⚡", "Hacker News 极客第一现场", "看全球独立开发者正在 Show 什么新品、工程师正在热议什么痛点（48h）", hn_html)}
    {section_card("🧬", "Hugging Face 热门开源模型 & 论文", "视觉 / 语音 / 视频 / Agent 开源新能力的最早落地窗口", hf_html)}

    {footer_guide_html}

    {err_html}

    <div style="text-align:center;font-size:11px;color:#9ca3af;margin-top:20px;">
      由 GitHub Actions 每日免费自动生成 · 零服务器成本
    </div>
  </div>
</body>
</html>
"""


# ============================
# 7. SMTP 邮件发送模块
# ============================

def resolve_smtp_config(sender: str) -> tuple[str, int, bool]:
    custom_host = os.getenv("SMTP_HOST", "").strip()
    custom_port = os.getenv("SMTP_PORT", "").strip()
    if custom_host:
        port = int(custom_port) if custom_port else 465
        use_ssl = port == 465
        return custom_host, port, use_ssl

    domain = sender.split("@")[-1].lower().strip()
    if domain in SMTP_PRESETS:
        return SMTP_PRESETS[domain]
    raise ValueError(f"无法自动识别发件邮箱 {sender} 的 SMTP 服务器，请在 Secrets 中手动配置 SMTP_HOST 与 SMTP_PORT。")


def send_email(subject: str, html_body: str, plain_body: str) -> bool:
    sender = os.getenv("EMAIL_FROM", "").strip()
    password = os.getenv("EMAIL_PASSWORD", "").strip()
    recipient_raw = os.getenv("EMAIL_TO", "").strip() or sender

    if not sender or not password:
        print("ℹ️ 未检测到 EMAIL_FROM 或 EMAIL_PASSWORD，跳过邮件发送（仅在 output/ 生成本地简报文件）。")
        return False

    recipients = [r.strip() for r in recipient_raw.split(",") if r.strip()]
    host, port, use_ssl = resolve_smtp_config(sender)

    msg = MIMEMultipart("alternative")
    msg["Subject"] = Header(subject, "utf-8")
    msg["From"] = f"AI Daily Radar <{sender}>"
    msg["To"] = ", ".join(recipients)

    msg.attach(MIMEText(plain_body, "plain", "utf-8"))
    msg.attach(MIMEText(html_body, "html", "utf-8"))

    context = ssl.create_default_context()
    if use_ssl:
        with smtplib.SMTP_SSL(host, port, context=context, timeout=30) as server:
            server.login(sender, password)
            server.sendmail(sender, recipients, msg.as_string())
    else:
        with smtplib.SMTP(host, port, timeout=30) as server:
            server.ehlo()
            server.starttls(context=context)
            server.ehlo()
            server.login(sender, password)
            server.sendmail(sender, recipients, msg.as_string())

    print(f"✅ 邮件发送成功！发件箱: {sender} -> 收件箱: {', '.join(recipients)} ({host}:{port})")
    return True


# ============================
# 8. 主流程入口
# ============================

def main() -> int:
    parser = argparse.ArgumentParser(description="AI 一手商机雷达：每日自动抓取并发送简报邮件")
    parser.add_argument("--dry-run", action="store_true", help="使用本地模拟数据测试渲染与排版（不联网、不发邮件）")
    parser.add_argument("--no-email", action="store_true", help="只抓取并生成本地 HTML/MD，不发邮件")
    args = parser.parse_args()

    now = beijing_now()
    date_str = now.strftime("%Y-%m-%d")
    errors: list[str] = []

    if args.dry_run:
        print("🧪 运行 --dry-run 本地排版测试模式...")
        dataset = build_mock_dataset()
    else:
        print(f"📡 [{date_str}] 开始抓取第 0~1 层一手 AI 信息源...")
        official = fetch_official_feeds(errors)
        print(f"  - 官方/一线动态: {len(official)} 条")
        github = fetch_github_rising(errors)
        print(f"  - GitHub 新飙星仓库: {len(github)} 条")
        hn_show, hn_ai = fetch_hacker_news(errors)
        print(f"  - Hacker News: Show HN {len(hn_show)} 条 / AI 热帖 {len(hn_ai)} 条")
        hf_models, hf_papers = fetch_huggingface(errors)
        print(f"  - Hugging Face: 热门模型 {len(hf_models)} 条 / 论文 {len(hf_papers)} 条")
        dataset = {
            "official": official,
            "github": github,
            "hn_show": hn_show,
            "hn_ai": hn_ai,
            "hf_models": hf_models,
            "hf_papers": hf_papers,
        }

    # 先渲染原始 Markdown（既用于纯文本邮件回退，也直接喂给 AI 做三大赚钱问题拆解）
    md_without_llm = render_markdown(date_str, dataset, None, errors)
    analysis = build_mock_analysis() if args.dry_run else maybe_generate_llm_analysis(md_without_llm, errors)

    final_md = render_markdown(date_str, dataset, analysis, errors)
    final_html = render_html(date_str, dataset, analysis, errors)

    out_dir = Path(__file__).resolve().parent / "output"
    out_dir.mkdir(parents=True, exist_ok=True)
    html_path = out_dir / "latest_digest.html"
    md_path = out_dir / "latest_digest.md"
    html_path.write_text(final_html, encoding="utf-8")
    md_path.write_text(final_md, encoding="utf-8")
    print(f"💾 已生成简报文件:\n  - {html_path}\n  - {md_path}")

    if not args.dry_run and not args.no_email:
        total_signals = (
            len(dataset["official"])
            + len(dataset["github"])
            + len(dataset["hn_show"])
            + len(dataset["hn_ai"])
            + len(dataset["hf_models"])
            + len(dataset["hf_papers"])
        )
        subject = f"📡 AI 一手商机雷达 ({date_str}) · 今日 {total_signals} 条前沿信号"
        send_email(subject, final_html, final_md)

    if errors:
        print("⚠️ 本次运行有部分非致命警告：")
        for e in errors:
            print("  -", e)

    return 0


if __name__ == "__main__":
    sys.exit(main())
