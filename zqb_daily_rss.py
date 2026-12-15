#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
中国青年报 电子版（每日全部版面） -> RSS 2.0

数据来源（静态 HTML，无需登录/JS）：
  版面页  https://zqb.cyol.com/pc/layout/YYYYMM/DD/node_NN.html
  文章页  https://zqb.cyol.com/pc/content/YYYYMM/DD/content_<id>.html

用法：
  python zqb_daily_rss.py                  # 最近 7 天，输出 zqb-daily.xml
  python zqb_daily_rss.py --days 3
  python zqb_daily_rss.py --no-full        # 只放标题+链接，不抓正文
  python zqb_daily_rss.py --refresh        # 忽略本地缓存
"""

import argparse
import email.utils
import hashlib
import html
import http.client
import os
import re
import ssl
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from pathlib import Path

BASE = "https://zqb.cyol.com"
LAYOUT_FMT = BASE + "/pc/layout/{ym}/{dd}/node_{nn}.html"
FEED_URL = "https://h3ddt42.github.io/waytoagi-rss/zqb-daily.xml"
UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) zqb-daily-rss/1.0"
CN_TZ = timezone(timedelta(hours=8))

CACHE_DIR = Path(__file__).resolve().parent / ".cache" / "zqb"


# ---------------------------------------------------------------- 抓取

def fetch(url: str, use_cache: bool = True, retries: int = 3, max_age: float = 3600) -> str:
    """抓取页面，带本地缓存与重试；失败时回退到 curl。"""
    CACHE_DIR.mkdir(parents=True, exist_ok=True)
    key = hashlib.sha1(url.encode("utf-8")).hexdigest() + ".html"
    cache_file = CACHE_DIR / key
    if use_cache and max_age > 0 and cache_file.exists():
        age = time.time() - cache_file.stat().st_mtime
        if age <= max_age:
            return cache_file.read_text(encoding="utf-8")

    last_err = None
    for attempt in range(retries):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": UA})
            ctx = ssl.create_default_context()
            with urllib.request.urlopen(req, timeout=20, context=ctx) as resp:
                raw = resp.read()
            text = raw.decode("utf-8", errors="replace")
            cache_file.write_text(text, encoding="utf-8")
            return text
        except (urllib.error.URLError, ssl.SSLError, TimeoutError,
                OSError, http.client.HTTPException) as e:
            last_err = e
            time.sleep(1.2 * (attempt + 1))

    text = _fetch_via_curl(url, cache_file)
    if text is not None:
        return text
    raise RuntimeError(f"抓取失败 {url}: {last_err}")


def _fetch_via_curl(url: str, cache_file: Path) -> str | None:
    fd, tmp_name = tempfile.mkstemp(prefix="zqb-", dir=str(CACHE_DIR))
    os.close(fd)
    tmp = Path(tmp_name)
    cmd = ["curl", "-sSL", "--retry", "3", "--retry-all-errors",
           "--connect-timeout", "15", "--max-time", "40", "-A", UA]
    if sys.platform == "win32":
        cmd.append("--ssl-no-revoke")
    cmd += ["-o", str(tmp), url]
    try:
        cp = subprocess.run(cmd, stdout=subprocess.DEVNULL,
                            stderr=subprocess.DEVNULL, timeout=90)
        if cp.returncode == 0 and tmp.exists() and tmp.stat().st_size > 500:
            text = tmp.read_text(encoding="utf-8", errors="replace")
            cache_file.write_text(text, encoding="utf-8")
            return text
    except (OSError, subprocess.SubprocessError):
        pass
    finally:
        tmp.unlink(missing_ok=True)
    return None


# ---------------------------------------------------------------- 解析

TAG_RE = re.compile(r"<[^>]+>")


def strip_tags(s: str) -> str:
    return html.unescape(TAG_RE.sub("", s)).strip()


def clean_spaces(s: str) -> str:
    return re.sub(r"\s+", " ", s).strip()


def absolutize(fragment: str, base: str) -> str:
    """把片段里的相对链接/图片地址转成绝对地址。"""
    def repl(m):
        attr, val = m.group(1), m.group(2)
        if val.startswith(("http://", "https://", "data:", "#")):
            return m.group(0)
        return f'{attr}="{urllib.parse.urljoin(base, val)}"'
    return re.sub(r'\b(href|src)="([^"]*)"', repl, fragment)


def clean_body(body: str, base_url: str) -> str:
    """去掉脚本/样式/注释，剥掉无关属性，只留可读正文。"""
    for tag in ("script", "style", "svg", "noscript"):
        body = re.sub(rf"<{tag}\b.*?</{tag}>", "", body, flags=re.S | re.I)
    body = re.sub(r"<!--.*?-->", "", body, flags=re.S)
    # 文章页正文外面还包了一层 <html><head></head><body>…</body></html>
    body = re.sub(r"<head\b.*?</head>", "", body, flags=re.S | re.I)
    body = re.sub(r"</?(?:html|body)\b[^>]*>", "", body, flags=re.I)

    def strip_attrs(m: re.Match) -> str:
        tag = m.group(1).lower()
        attrs = m.group(2) or ""
        keep = []
        if tag in ("a", "img"):
            for name, val in re.findall(r'([\w-]+)\s*=\s*"([^"]*)"', attrs):
                if (tag == "a" and name in ("href", "title")) or \
                   (tag == "img" and name in ("src", "alt")):
                    keep.append(f'{name}="{html.escape(val, quote=True)}"')
        end = " />" if tag in ("img", "br", "hr") else ">"
        return "<" + tag + (" " + " ".join(keep) if keep else "") + end

    body = re.sub(r"<([A-Za-z][\w-]*)([^>]*?)/?>", strip_attrs, body)
    body = re.sub(r"[ \t]{2,}", " ", body)
    body = re.sub(r"\n{3,}", "\n\n", body)
    return absolutize(body, base_url).strip()


def parse_layout_links(page: str, page_url: str) -> list[tuple[str, str]]:
    """版面页 -> [(文章绝对URL, 标题)]，按出现顺序去重。"""
    out, seen = [], set()
    for m in re.finditer(r'<a\b[^>]*href="([^"]*content_(\d+)\.html)"[^>]*>(.*?)</a>', page, re.S | re.I):
        url = urllib.parse.urljoin(page_url, m.group(1))
        if url in seen:
            continue
        title = clean_spaces(strip_tags(m.group(3)))
        if not title:
            continue
        seen.add(url)
        out.append((url, title))
    return out


def parse_edition(page: str) -> str:
    m = re.search(r"<title>[^<]*?(\d{2}版[：:][^<\s]+)", page)
    if m:
        return m.group(1)
    m = re.search(r"第(\d{2})版[：:]\s*([^<\s]+)", page)
    return f"{m.group(1)}版：{m.group(2)}" if m else ""


def _hidden_div(page: str, element_id: str) -> str:
    m = re.search(rf'<div[^>]+id="{element_id}"[^>]*>(.*?)</div>', page, re.S | re.I)
    return clean_spaces(strip_tags(m.group(1))) if m else ""


def parse_article(page: str, url: str) -> dict:
    """文章页 -> 标题/作者/版面/日期/正文 HTML。"""
    out = {
        "title": _hidden_div(page, "NewsArticleTitle"),
        "author": _hidden_div(page, "NewsArticleAuthor"),
        "edition": _hidden_div(page, "NewsEditionName"),
        "pubday": _hidden_div(page, "NewsArticlePubDay"),
        "content": "",
    }
    if not out["title"]:
        m = re.search(r"<title>(.*?)</title>", page, re.S | re.I)
        out["title"] = clean_spaces(strip_tags(m.group(1))) if m else ""

    m = re.search(r"<!--enpcontent-->(.*?)<!--/enpcontent-->", page, re.S)
    if not m:
        m = re.search(r'<div[^>]+id="articleContent"[^>]*>(.*?)</div>', page, re.S | re.I)
    if m:
        out["content"] = clean_body(m.group(1), url)
    return out


# ---------------------------------------------------------------- 生成

def rfc822(dt: datetime) -> str:
    return email.utils.format_datetime(dt)


def cdata(s: str) -> str:
    return "<![CDATA[" + s.replace("]]>", "]]]]><![CDATA[>") + "]]>"


def collect_day(day, use_cache: bool, full: bool, stats: dict) -> list[dict]:
    """抓取某一天的全部版面文章。"""
    ym, dd, ymd = day.strftime("%Y%m"), day.strftime("%d"), day.strftime("%Y%m%d")
    node1_url = LAYOUT_FMT.format(ym=ym, dd=dd, nn="01")
    try:
        node1 = fetch(node1_url, use_cache=use_cache, max_age=6 * 3600)
    except RuntimeError:
        return []
    if "中国青年报" not in node1:
        return []

    # 版面列表：从 01 版页里找出所有 node_XX.html
    nums = sorted({int(n) for n in re.findall(r"node_(\d{2})\.html", node1)} | {1})

    articles = []  # (url, title, edition)
    seen = set()
    for n in nums:
        nurl = LAYOUT_FMT.format(ym=ym, dd=dd, nn=f"{n:02d}")
        try:
            npage = node1 if n == 1 else fetch(nurl, use_cache=use_cache, max_age=6 * 3600)
        except RuntimeError as e:
            print(f"  ! 版面抓取失败 {nurl}: {e}", file=sys.stderr)
            continue
        edition = parse_edition(npage)
        for url, title in parse_layout_links(npage, nurl):
            if url in seen:
                continue
            seen.add(url)
            articles.append((url, title, edition))

    if not articles:
        return []

    def work(item):
        url, title, edition = item
        art = {"title": title, "author": "", "edition": edition, "content": ""}
        if full:
            try:
                page = fetch(url, use_cache=use_cache, max_age=7 * 24 * 3600)
                parsed = parse_article(page, url)
                for k in ("title", "author", "edition", "content"):
                    if parsed.get(k):
                        art[k] = parsed[k]
                if art["content"]:
                    stats["full"] += 1
            except RuntimeError as e:
                print(f"  ! 正文抓取失败 {url}: {e}", file=sys.stderr)
        return url, art

    with ThreadPoolExecutor(max_workers=6) as pool:
        results = list(pool.map(work, articles))

    day_start = datetime(day.year, day.month, day.day, tzinfo=CN_TZ)
    entries = []
    for idx, (url, art) in enumerate(results):
        # 让同一版内前面的文章 pubDate 略晚，倒序排序后仍保持版面顺序
        pub = day_start + timedelta(days=1) - timedelta(minutes=idx + 1)
        entries.append({
            "url": url,
            "title": art["title"],
            "author": art["author"],
            "edition": art["edition"],
            "content": art["content"],
            "pub": pub,
            "date": ymd,
        })
    stats["days"] += 1
    stats["items"] += len(entries)
    return entries


def build_feed(days: int, full: bool, use_cache: bool) -> tuple[str, dict]:
    stats = {"days": 0, "items": 0, "full": 0}
    entries = []
    today = datetime.now(CN_TZ).date()
    for back in range(days):
        day = today - timedelta(days=back)
        try:
            entries.extend(collect_day(day, use_cache, full, stats))
        except Exception as e:  # 单日异常不影响整体
            print(f"  ! 跳过 {day}: {e}", file=sys.stderr)

    entries.sort(key=lambda e: e["pub"], reverse=True)
    now = datetime.now(timezone.utc)

    parts = [
        '<?xml version="1.0" encoding="UTF-8"?>',
        '<rss version="2.0" '
        'xmlns:atom="http://www.w3.org/2005/Atom" '
        'xmlns:dc="http://purl.org/dc/elements/1.1/">',
        "  <channel>",
        "    <title>中国青年报 · 每日电子版</title>",
        f"    <link>{BASE}/</link>",
        f'    <atom:link href="{FEED_URL}" rel="self" type="application/rss+xml" />',
        "    <description>中国青年报电子版每日全部版面文章（标题、作者、版面与正文）。</description>",
        "    <language>zh-CN</language>",
        f"    <lastBuildDate>{rfc822(now)}</lastBuildDate>",
        "    <generator>zqb_daily_rss.py</generator>",
    ]

    for e in entries:
        desc = []
        if e["content"]:
            desc.append(e["content"])
        desc.append(f'<p><a href="{html.escape(e["url"])}">📖 原文链接</a></p>')
        parts.append("    <item>")
        parts.append(f"      <title>{html.escape(e['title'])}</title>")
        parts.append(f"      <link>{html.escape(e['url'])}</link>")
        parts.append(f'      <guid isPermaLink="true">{html.escape(e["url"])}</guid>')
        parts.append(f"      <pubDate>{rfc822(e['pub'])}</pubDate>")
        if e["author"]:
            parts.append(f"      <dc:creator>{html.escape(e['author'])}</dc:creator>")
        if e["edition"]:
            parts.append(f"      <category>{html.escape(e['edition'])}</category>")
        parts.append(f"      <description>{cdata(''.join(desc))}</description>")
        parts.append("    </item>")

    parts.append("  </channel>")
    parts.append("</rss>")
    return "\n".join(parts) + "\n", stats


# ---------------------------------------------------------------- 入口

def main():
    ap = argparse.ArgumentParser(description="生成中国青年报电子版 RSS")
    ap.add_argument("--days", type=int, default=7, help="回溯天数（默认 7）")
    ap.add_argument("--out", default="zqb-daily.xml", help="输出文件路径")
    ap.add_argument("--no-full", action="store_true", help="不抓正文，只放标题/链接")
    ap.add_argument("--refresh", action="store_true", help="忽略本地缓存重新抓取")
    args = ap.parse_args()

    xml, stats = build_feed(days=max(1, args.days), full=not args.no_full, use_cache=not args.refresh)

    out = Path(args.out)
    out.write_text(xml, encoding="utf-8")
    print(f"已生成 {out.resolve()} ({out.stat().st_size} bytes)")
    print(f"  天数 {stats['days']} · 条目 {stats['items']} · 含正文 {stats['full']}")


if __name__ == "__main__":
    main()
