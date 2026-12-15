#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
WaytoAGI 每日知识库更新 -> RSS 2.0

只抓「每日知识库更新」这一份内容（飞书文档 WaytoAGI每日知识库更新 的官网镜像），
不包含活动/赛事/公众号推文。

数据来源：
  索引页   https://www.waytoagi.com/picks
  单日页   https://www.waytoagi.com/picks/daily-YYYYMMDD
  站内全文 https://www.waytoagi.com/kb/<分类>/<slug>

用法：
  python waytoagi_picks_rss.py                 # 最近 14 天，输出 waytoagi-picks.xml
  python waytoagi_picks_rss.py --days 30
  python waytoagi_picks_rss.py --no-full       # 只放标题+摘要+封面，不抓正文（更快）
  python waytoagi_picks_rss.py --refresh       # 忽略本地缓存，全部重新抓
"""

import argparse
import email.utils
import hashlib
import html
import http.client
import json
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
from datetime import datetime, timedelta, timezone
from pathlib import Path

BASE = "https://www.waytoagi.com"
INDEX_URL = f"{BASE}/picks"
FEED_URL = "https://h3ddt42.github.io/waytoagi-rss/waytoagi-picks.xml"
UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) waytoagi-picks-rss/1.0"
CN_TZ = timezone(timedelta(hours=8))

CACHE_DIR = Path(__file__).resolve().parent / ".cache" / "waytoagi"
MAX_BODY_BYTES = 4800  # 每篇正文上限，107 篇约 1MB，Inoreader 可稳定拉取


# ---------------------------------------------------------------- 抓取

def fetch(url: str, use_cache: bool = True, retries: int = 3, max_age: float = 3600) -> str:
    """抓取页面，带本地缓存与重试。

    max_age: 缓存有效秒数。0 表示强制重新抓；默认 1 小时。
    注意：索引页必须传 max_age=0，否则永远发现不了新日期。
    """
    CACHE_DIR.mkdir(parents=True, exist_ok=True)
    key = hashlib.sha1(url.encode("utf-8")).hexdigest() + ".html"
    cache_file = CACHE_DIR / key
    if use_cache and max_age > 0 and cache_file.exists():
        age = time.time() - cache_file.stat().st_mtime
        if age <= max_age:
            return cache_file.read_text(encoding="utf-8")

    last_err = None
    partial = None
    for attempt in range(retries):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": UA})
            ctx = ssl.create_default_context()
            with urllib.request.urlopen(req, timeout=20, context=ctx) as resp:
                raw = resp.read()
            text = raw.decode("utf-8", errors="replace")
            cache_file.write_text(text, encoding="utf-8")
            return text
        except http.client.IncompleteRead as e:
            # 首页在 GitHub Actions 出口 IP 上偶发被截断，保留已收到的部分
            if e.partial and (partial is None or len(e.partial) > len(partial)):
                partial = e.partial
            last_err = e
            time.sleep(1.5 * (attempt + 1))
        except (urllib.error.URLError, ssl.SSLError, TimeoutError,
                OSError, http.client.HTTPException) as e:
            last_err = e
            time.sleep(1.5 * (attempt + 1))

    # 兜底 1：改用 curl（GitHub Actions 上 urllib 会截断，curl 往往正常）
    text = _fetch_via_curl(url, cache_file)
    if text is not None:
        return text

    # 兜底 2：残缺数据里通常已经包含最新日期，宁可少几天也不要整次失败
    if partial:
        text = partial.decode("utf-8", errors="replace")
        if len(text) > 1000:
            print(f"  ! 使用残缺响应 {url} ({len(text)} 字符)", file=sys.stderr)
            return text  # 不完整，故意不写缓存

    raise RuntimeError(f"抓取失败 {url}: {last_err}")


def _fetch_via_curl(url: str, cache_file: Path) -> str | None:
    """urllib 失败后的备用抓取方式。"""
    fd, tmp_name = tempfile.mkstemp(prefix="waytoagi-", dir=str(CACHE_DIR))
    os.close(fd)
    tmp = Path(tmp_name)
    cmd = ["curl", "-sSL", "--retry", "4", "--retry-all-errors",
           "--connect-timeout", "15", "--max-time", "60", "-A", UA]
    if sys.platform == "win32":
        cmd.append("--ssl-no-revoke")  # 本机证书吊销服务器脱机
    cmd += ["-o", str(tmp), url]
    try:
        cp = subprocess.run(cmd, stdout=subprocess.DEVNULL,
                            stderr=subprocess.DEVNULL, timeout=120)
        if cp.returncode == 0 and tmp.exists() and tmp.stat().st_size > 1000:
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
SCRIPT_RE = re.compile(r"<(script|style)\b.*?</\1>", re.S | re.I)


def strip_tags(s: str) -> str:
    return html.unescape(TAG_RE.sub("", s)).strip()


def clean_spaces(s: str) -> str:
    return re.sub(r"[ \t\r\f\v]+", " ", s).strip()


def absolutize(fragment: str, base: str = BASE) -> str:
    """把片段里的相对链接/图片地址转成绝对地址。"""
    def repl(m):
        attr, val = m.group(1), m.group(2)
        if val.startswith(("http://", "https://", "data:", "mailto:", "#")):
            return m.group(0)
        return f'{attr}="{urllib.parse.urljoin(base, val)}"'
    return re.sub(r'\b(href|src)="([^"]*)"', repl, fragment)


def parse_index(page: str) -> list[tuple[str, str]]:
    """从 /picks 提取单日页列表，返回 [(YYYYMMDD, url)]，按日期倒序。"""
    found = {}
    for m in re.finditer(r'href="(/picks/daily-(\d{8}))"', page):
        found[m.group(2)] = urllib.parse.urljoin(BASE, m.group(1))
    return sorted(found.items(), key=lambda x: x[0], reverse=True)


def parse_daily(page: str) -> list[dict]:
    """解析单日页的推荐条目。"""
    items = []
    for card in re.findall(r'<li class="pick-card">(.*?)</li>', page, re.S):
        tm = re.search(r'<h3 class="pick-title"><a href="([^"]+)"[^>]*>(.*?)</a></h3>', card, re.S)
        if not tm:
            continue
        title = clean_spaces(strip_tags(tm.group(2)))
        raw_link = tm.group(1)
        link = urllib.parse.urljoin(BASE, raw_link)

        actions = re.search(r'<div class="pick-actions">(.*?)</div>', card, re.S)
        action_html = actions.group(1) if actions else ""
        # 注意：动作区里的 <use href="#pi-feishu"> 是图标引用，不是文章链接，必须排除
        hrefs = [
            urllib.parse.urljoin(BASE, h)
            for h in re.findall(r'href="([^"]+)"', action_html)
            if not h.startswith("#")
        ]

        site_url = next((h for h in hrefs if h.startswith(f"{BASE}/kb/")), None)
        feishu_url = next((h for h in hrefs if "feishu.cn" in h), None)
        if site_url is None and raw_link.startswith("/kb/"):
            site_url = link

        img = re.search(r'<img[^>]+src="([^"]+)"', card)
        cover = urllib.parse.urljoin(BASE, img.group(1)) if img else None

        items.append({
            "title": title,
            "link": link,
            "site_url": site_url,
            "feishu_url": feishu_url,
            "cover": cover,
        })
    return items


def parse_article(page: str) -> dict:
    """解析站内全文页：正文 HTML、摘要、分类。"""
    out = {"content": "", "summary": "", "category": ""}

    for block in re.findall(r'<script type="application/ld\+json">(.*?)</script>', page, re.S):
        try:
            data = json.loads(block)
        except (json.JSONDecodeError, ValueError):
            continue
        if not isinstance(data, dict):
            continue
        if data.get("@type") == "Article":
            out["summary"] = clean_spaces(str(data.get("description") or ""))
        elif data.get("@type") == "BreadcrumbList":
            els = data.get("itemListElement") or []
            # 面包屑形如 [知识库, 分类, 文章标题]，分类取第 2 项
            if len(els) >= 2:
                out["category"] = str(els[1].get("name") or "")

    i = page.find("<article")
    j = page.find("</article>", i) if i != -1 else -1
    if i != -1 and j != -1:
        body = page[i:j]
        body = SCRIPT_RE.sub("", body)
        body = re.sub(r"<nav\b.*?</nav>", "", body, flags=re.S | re.I)
        # 用户要在阅读器内读全文：保留完整正文，不再按字节截断。
        # 渲染垃圾（SVG/style/属性）已在 clean_body 里剥掉，体积可控。
        out["content"] = clean_body(body)

    return out


def clean_body(body: str) -> str:
    """剥掉站内全文页的渲染垃圾（SVG / style / 属性），只留可读正文。

    站内页是飞书文档的 SSR 渲染，单篇 HTML 可达 600KB，其中 80% 是
    SVG 图标和 data-* / class 属性；真正文字很小。Inoreader 拉不动
    13MB 的 feed，就是这些垃圾撑起来的。
    """
    for tag in ("script", "style", "svg", "nav", "noscript"):
        body = re.sub(rf"<{tag}\b.*?</{tag}>", "", body, flags=re.S | re.I)
    body = re.sub(r"<!--.*?-->", "", body, flags=re.S)
    # 去掉文章页自带的 header（标题+摘要已在 description 里，避免重复）
    body = re.sub(r"<header\b.*?</header>", "", body, flags=re.S | re.I)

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
    return absolutize(body).strip()


def truncate_html(s: str, max_bytes: int) -> str:
    """按 UTF-8 字节数截断，尽量落在完整标签边界，避免半个汉字。"""
    if len(s.encode("utf-8")) <= max_bytes:
        return s
    total, idx = 0, 0
    for i, ch in enumerate(s):
        total += len(ch.encode("utf-8"))
        if total > max_bytes:
            idx = i
            break
    head = s[:idx]
    best = 0
    for pat in (r"</p>", r"</li>", r"</h[1-6]>", r"</div>", r"</span>"):
        found = list(re.finditer(pat, head, re.I))
        if found:
            best = max(best, found[-1].end())
    if best > len(head) * 0.7:
        head = head[:best]
    elif "<" in head:
        head = head[:head.rfind("<")]
    return head + "\n<p><em>… 本文较长，点上方「原文链接」看完整版。</em></p>"


# ---------------------------------------------------------------- 生成

def rfc822(dt: datetime) -> str:
    return email.utils.format_datetime(dt)


def cdata(s: str) -> str:
    return "<![CDATA[" + s.replace("]]>", "]]]]><![CDATA[>") + "]]>"


def build_feed(days: list[tuple[str, str]], full: bool, use_cache: bool) -> tuple[str, dict]:
    entries = []
    stats = {"days": 0, "items": 0, "full": 0}

    for date_str, day_url in days:
        try:
            day_page = fetch(day_url, use_cache=use_cache, max_age=12 * 3600)
        except RuntimeError as e:
            print(f"  ! 跳过 {date_str}: {e}", file=sys.stderr)
            continue

        picks = parse_daily(day_page)
        if not picks:
            continue
        stats["days"] += 1

        day = datetime.strptime(date_str, "%Y%m%d").replace(tzinfo=CN_TZ)

        for idx, p in enumerate(picks):
            art = {"content": "", "summary": "", "category": ""}
            if full and p["site_url"]:
                try:
                    art = parse_article(fetch(p["site_url"], use_cache=use_cache, max_age=7 * 24 * 3600))
                    if art["content"]:
                        stats["full"] += 1
                except RuntimeError as e:
                    print(f"  ! 正文抓取失败 {p['site_url']}: {e}", file=sys.stderr)

            md, dd = int(date_str[4:6]), int(date_str[6:8])
            entries.append({
                "title": f"[{md}月{dd}日] {p['title']}",
                "link": p["site_url"] or p["feishu_url"] or p["link"],
                "guid": f"waytoagi-pick-{date_str}-{idx}",
                "pub": day + timedelta(minutes=idx),
                "cover": p["cover"],
                "summary": art["summary"],
                "category": art["category"],
                "content": art["content"],
                "feishu": p["feishu_url"],
                "has_site": bool(p["site_url"]),
            })
            stats["items"] += 1

    entries.sort(key=lambda e: e["pub"], reverse=True)
    now = datetime.now(timezone.utc)

    parts = [
        '<?xml version="1.0" encoding="UTF-8"?>',
        '<rss version="2.0" '
        'xmlns:atom="http://www.w3.org/2005/Atom" '
        'xmlns:content="http://purl.org/rss/1.0/modules/content/" '
        'xmlns:dc="http://purl.org/dc/elements/1.1/">',
        "  <channel>",
        "    <title>WaytoAGI 每日知识库更新</title>",
        f"    <link>{INDEX_URL}</link>",
        f'    <atom:link href="{FEED_URL}" rel="self" type="application/rss+xml" />',
        "    <description>通往 AGI 之路 · 每日知识库更新（官网 picks 镜像）。"
        "仅含每日知识库更新，不含活动与赛事。</description>",
        "    <language>zh-CN</language>",
        f"    <lastBuildDate>{rfc822(now)}</lastBuildDate>",
        "    <generator>waytoagi_picks_rss.py</generator>",
    ]

    for e in entries:
        desc = []
        if e["cover"]:
            desc.append(f'<p><img src="{html.escape(e["cover"])}" alt="" /></p>')
        # 正文直接进 description —— FeedMe 等阅读器显示的就是它。
        # 有正文时不再重复放 summary（正文开头已含同样内容），避免冗余。
        if e["content"]:
            desc.append(e["content"])
        else:
            if e["summary"]:
                desc.append(f"<p>{html.escape(e['summary'])}</p>")
            if not e["has_site"]:
                desc.append("<p><em>该条目仅在飞书发布，正文请点标题查看。</em></p>")
        desc.append(f'<p><a href="{html.escape(e["link"])}">📖 阅读原文</a></p>')
        if e["feishu"]:
            desc.append(f'<p><a href="{html.escape(e["feishu"])}">飞书原文 ↗</a></p>')

        # 正文只写一份：description 不放 content:encoded，否则体积翻倍到 9MB
        body = ""

        parts.append("    <item>")
        parts.append(f"      <title>{html.escape(e['title'])}</title>")
        parts.append(f"      <link>{html.escape(e['link'])}</link>")
        parts.append(f'      <guid isPermaLink="false">{e["guid"]}</guid>')
        parts.append(f"      <pubDate>{rfc822(e['pub'])}</pubDate>")
        if e["category"]:
            parts.append(f"      <category>{html.escape(e['category'])}</category>")
        parts.append(f"      <description>{cdata(''.join(desc))}</description>")
        # 不再输出 content:encoded：正文已在 description 里，重复会让体积翻倍。
        parts.append("    </item>")

    parts.append("  </channel>")
    parts.append("</rss>")
    return "\n".join(parts) + "\n", stats


# ---------------------------------------------------------------- 入口

def main():
    ap = argparse.ArgumentParser(description="生成 WaytoAGI 每日知识库更新 RSS")
    ap.add_argument("--days", type=int, default=14, help="回溯天数（默认 14）")
    ap.add_argument("--out", default="waytoagi-picks.xml", help="输出文件路径")
    ap.add_argument("--no-full", action="store_true", help="不抓站内正文，只放标题/摘要/封面")
    ap.add_argument("--refresh", action="store_true", help="忽略本地缓存重新抓取")
    args = ap.parse_args()

    use_cache = not args.refresh

    print("抓取索引页 …")
    days = parse_index(fetch(INDEX_URL, use_cache=use_cache, max_age=0))
    if not days:
        print("未找到任何单日页，站点结构可能已变化。", file=sys.stderr)
        sys.exit(1)
    days = days[: max(1, args.days)]
    print(f"共 {len(days)} 天：{days[-1][0]} ~ {days[0][0]}")

    xml, stats = build_feed(days, full=not args.no_full, use_cache=use_cache)

    out = Path(args.out)
    out.write_text(xml, encoding="utf-8")
    print(f"已生成 {out.resolve()}")
    print(f"  天数 {stats['days']} · 条目 {stats['items']} · 含站内全文 {stats['full']}")


if __name__ == "__main__":
    main()
