#!/usr/bin/env python3
"""Zero-model-search fetcher for the morning finance hotboard.

Reads columns_config.json (single source of truth for the columns, per-column
candidate limits and feed list), pulls public RSS / JSON sources concurrently,
pre-cleans them and writes a compact candidate file
(default data/raw_candidates.json) atomically.

Stdlib only. Columns with "enabled": false are skipped entirely (not fetched,
not marked needs_supplement). x_ai uses source_mode x_public_read and is never
fetched here even when re-enabled, until it is given RSS/API feeds.

Usage:
  python3 fetch_sources.py [--hours 36] [--max-per-col N] [--output PATH]
                           [--config PATH] [--timeout 9] [--workers 16] [--quiet]
"""
from __future__ import annotations

import argparse
import concurrent.futures as cf
import datetime as dt
import email.utils
import gzip
import html
import json
import math
import os
import re
import sys
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
import zlib
from pathlib import Path

ROOT = Path(__file__).resolve().parent
DEFAULT_CONFIG = ROOT / "columns_config.json"
DEFAULT_OUTPUT = ROOT / "data" / "raw_candidates.json"
BJ = dt.timezone(dt.timedelta(hours=8))
UTC = dt.timezone.utc
UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/131.0 Safari/537.36")
X_NOTE = "Handled by routine via X public read tool; do not scrape x.com"


# ----------------------------------------------------------------- http
def http_get(url: str, timeout: float, retries: int = 1, deadline: float | None = None) -> bytes:
    last = None
    for attempt in range(retries + 1):
        req = urllib.request.Request(url, headers={
            "User-Agent": UA,
            "Accept": "application/rss+xml, application/xml, application/json, text/xml, */*;q=0.8",
            "Accept-Encoding": "gzip, deflate",
            "Accept-Language": "en-US,en;q=0.9,zh-CN;q=0.8",
        })
        try:
            with urllib.request.urlopen(req, timeout=timeout) as r:
                data = r.read()
                enc = (r.headers.get("Content-Encoding") or "").lower()
                if enc == "gzip" or data[:2] == b"\x1f\x8b":
                    data = gzip.decompress(data)
                elif enc == "deflate":
                    data = zlib.decompress(data)
                return data
        except urllib.error.HTTPError as e:
            last = f"HTTP {e.code}"
            if e.code in (400, 401, 403, 410):
                break
        except Exception as e:  # timeout, ssl, dns ...
            reason = getattr(e, "reason", e)
            last = f"{type(reason).__name__}: {str(reason)[:80]}" if reason is not e else f"{type(e).__name__}: {str(e)[:80]}"
        if attempt < retries:
            if deadline is not None and time.time() + 0.4 + 3 > deadline:
                break
            time.sleep(0.4)
    raise RuntimeError(last or "unknown error")


# ----------------------------------------------------------------- text helpers
_TAG_RE = re.compile(r"<[^>]+>")
_WS_RE = re.compile(r"\s+")


def clean_text(s) -> str:
    if s is None:
        return ""
    s = str(s)
    if "<" in s or "&" in s:
        s = html.unescape(s)
        s = _TAG_RE.sub(" ", s)
        s = html.unescape(s)
    s = s.replace("\u200b", "").replace("\ufeff", "")
    return _WS_RE.sub(" ", s).strip()


def truncate(s: str, n: int) -> str:
    s = s.strip()
    if len(s) <= n:
        return s
    cut = s[: n - 1]
    sp = cut.rfind(" ")
    if sp >= n * 0.6 and not re.search(r"[\u4e00-\u9fff]", cut):
        cut = cut[:sp]
    return cut.rstrip(" ,;:，；：、") + "…"


def norm_url(u: str) -> str:
    u = (u or "").strip()
    if u.startswith("http://"):
        u = "https://" + u[7:]
    try:
        p = urllib.parse.urlsplit(u)
    except Exception:
        return ""
    q = [(k, v) for k, v in urllib.parse.parse_qsl(p.query, keep_blank_values=True)
         if not k.lower().startswith("utm_") and k.lower() not in ("fbclid", "gclid", "cmpid", "mod", "ref", "mc_cid", "mc_eid")
         and not (k.lower().startswith("at_") and "bbc." in p.netloc)]
    host = p.netloc.lower()
    path = re.sub(r"/{2,}", "/", p.path)
    return urllib.parse.urlunsplit(("https", host, path, urllib.parse.urlencode(q), ""))


def valid_https(u: str) -> bool:
    if not u or not u.startswith("https://") or re.search(r"\s", u):
        return False
    try:
        p = urllib.parse.urlsplit(u)
    except Exception:
        return False
    return bool(p.netloc) and "." in p.netloc


def title_key(t: str) -> str:
    t = t.lower()
    t = re.sub(r"^\((lead|update\s*\d*|exclusive|breaking)\)\s*", "", t)
    return re.sub(r"[\W_]+", "", t)


def similar(a: str, b: str) -> bool:
    if not a or not b:
        return False
    if a == b:
        return True
    if len(a) >= 8 and len(b) >= 8 and (a in b or b in a) and min(len(a), len(b)) / max(len(a), len(b)) > 0.6:
        return True
    # bigram Jaccard for near-duplicates
    ga = {a[i:i + 2] for i in range(len(a) - 1)}
    gb = {b[i:i + 2] for i in range(len(b) - 1)}
    if not ga or not gb:
        return False
    return len(ga & gb) / len(ga | gb) >= 0.72


# ----------------------------------------------------------------- dates
def parse_date(s, default_tz=BJ):
    if s is None:
        return None
    if isinstance(s, (int, float)):
        try:
            return dt.datetime.fromtimestamp(float(s), UTC)
        except Exception:
            return None
    s = str(s).strip()
    if not s:
        return None
    if re.fullmatch(r"\d{10}(\.\d+)?", s):
        return dt.datetime.fromtimestamp(float(s), UTC)
    s2 = re.sub(r"([+-]\d{2}):(\d{2})$", r"\1\2", s)  # +09:00 -> +0900 (RFC822 parser drops colon form)
    try:
        d = email.utils.parsedate_to_datetime(s2)
        if d is not None:
            if d.tzinfo is None:
                d = d.replace(tzinfo=default_tz)
            return d
    except Exception:
        pass
    iso = s.replace("Z", "+00:00")
    iso = re.sub(r"(\.\d{6})\d+", r"\1", iso)
    try:
        d = dt.datetime.fromisoformat(iso)
        if d.tzinfo is None:
            d = d.replace(tzinfo=default_tz)
        return d
    except Exception:
        pass
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M", "%b %d, %Y %H:%M", "%Y-%m-%d"):
        try:
            return dt.datetime.strptime(s, fmt).replace(tzinfo=default_tz)
        except Exception:
            continue
    return None


def tz_of(name):
    if not name or name == "Asia/Shanghai":
        return BJ
    if name.upper() in ("UTC", "GMT"):
        return UTC
    return BJ


def iso_bj(d) -> str:
    return d.astimezone(BJ).replace(microsecond=0).isoformat() if d else ""


# ----------------------------------------------------------------- parsers
def _local(tag: str) -> str:
    return tag.rsplit("}", 1)[-1] if "}" in tag else tag


def _child_text(el, names):
    for ch in el:
        if _local(ch.tag) in names and (ch.text or "").strip():
            return ch.text
    return None


def parse_rss(data: bytes, feed: dict) -> list[dict]:
    text = data.decode("utf-8", "replace")
    text = re.sub(r"^[\s\ufeff]+", "", text)
    try:
        root = ET.fromstring(text.encode("utf-8"))
    except ET.ParseError:
        # drop illegal control chars and retry
        text = re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f]", "", text)
        root = ET.fromstring(text.encode("utf-8"))
    out = []
    default_tz = tz_of(feed.get("tz"))
    for el in root.iter():
        if _local(el.tag) not in ("item", "entry"):
            continue
        title = clean_text(_child_text(el, ("title",)))
        link = (_child_text(el, ("link",)) or "").strip()
        if not link:
            for ch in el:
                if _local(ch.tag) == "link" and ch.get("href"):
                    if ch.get("rel") in (None, "alternate"):
                        link = ch.get("href").strip()
                        break
        if not link:
            link = (el.get("{http://www.w3.org/1999/02/22-rdf-syntax-ns#}about") or "").strip()
        desc = _child_text(el, ("description", "summary", "encoded", "content")) or ""
        date_s = _child_text(el, ("pubDate", "published", "updated", "date", "issued"))
        src = feed["name"]
        if feed.get("google"):
            m = re.search(r"\s[-|–]\s([^\-|–]{2,40})$", title)
            if m:
                src = m.group(1).strip()
                title = title[: m.start()].strip()
            title = re.sub(r"\s*提供者\s+.*$", "", title).strip()
            title = re.sub(r"(_[^_\s]{1,8}){1,3}$", "", title).strip()
            title = re.sub(r"^[\u200b\ufeff]+", "", title).strip()
            desc = ""  # Google News descriptions are just link lists
        if not title or not link:
            continue
        out.append({
            "title": title, "url": link, "source": src,
            "dt": parse_date(date_s, default_tz) if date_s else None,
            "snippet": clean_text(desc),
        })
    return out


def parse_eastmoney_fast(data: bytes, feed: dict) -> list[dict]:
    d = json.loads(data.decode("utf-8", "replace"))
    out = []
    for x in (d.get("data") or {}).get("fastNewsList") or []:
        code = str(x.get("code") or "")
        title = clean_text(x.get("title"))
        if not code or not title:
            continue
        snip = clean_text(x.get("summary"))
        snip = re.sub(r"^【[^】]*】", "", snip).strip()
        out.append({"title": title, "url": f"https://finance.eastmoney.com/a/{code}.html",
                    "source": feed["name"], "dt": parse_date(x.get("showTime"), BJ), "snippet": snip})
    return out


def parse_wscn_lives(data: bytes, feed: dict) -> list[dict]:
    d = json.loads(data.decode("utf-8", "replace"))
    out = []
    for x in (d.get("data") or {}).get("items") or []:
        lid = x.get("id")
        body = clean_text(x.get("content_text") or x.get("content"))
        title = clean_text(x.get("title"))
        snip = body
        if not title:
            m = re.match(r"^【([^】]+)】", body)
            if m:
                title = m.group(1).strip()
                snip = body[m.end():].strip()
            else:
                title = truncate(body, 60).rstrip("…")
                if len(body) > 60:
                    title = body[:58]
        elif snip.startswith(title):
            snip = snip[len(title):].lstrip("：: ，,")
        if not lid or not title:
            continue
        out.append({"title": title, "url": f"https://wallstreetcn.com/livenews/{lid}",
                    "source": feed["name"], "dt": parse_date(x.get("display_time")), "snippet": snip})
    return out


def parse_sina_roll(data: bytes, feed: dict) -> list[dict]:
    d = json.loads(data.decode("utf-8", "replace"))
    out = []
    for x in (d.get("result") or {}).get("data") or []:
        title = clean_text(x.get("title"))
        url = (x.get("url") or "").strip()
        if not title or not url:
            continue
        out.append({"title": title, "url": url, "source": feed["name"],
                    "dt": parse_date(x.get("ctime") or x.get("intime")),
                    "snippet": clean_text(x.get("summary") or x.get("intro") or "")})
    return out


def _fmt_usd(v: float) -> str:
    if v >= 1e6:
        return f"${v / 1e6:.1f}M"
    if v >= 1e3:
        return f"${v / 1e3:.0f}K"
    return f"${v:.0f}"


def _pct(p: float) -> str:
    v = p * 100
    return f"{v:.1f}%" if v < 10 else f"{v:.0f}%"


def parse_polymarket(data: bytes, feed: dict) -> list[dict]:
    d = json.loads(data.decode("utf-8", "replace"))
    if isinstance(d, dict):
        d = d.get("events") or d.get("data") or []
    out = []
    for e in d:
        slug = e.get("slug")
        title = clean_text(e.get("title"))
        if not slug or not title or e.get("closed") or not e.get("active", True):
            continue
        tags = [clean_text(t.get("label")) for t in e.get("tags") or [] if isinstance(t, dict)]
        probs = []
        for m in e.get("markets") or []:
            if m.get("closed") or not m.get("active", True):
                continue
            try:
                outcomes = json.loads(m.get("outcomes") or "[]")
                prices = [float(p) for p in json.loads(m.get("outcomePrices") or "[]")]
            except Exception:
                continue
            if not prices:
                continue
            label = clean_text(m.get("groupItemTitle")) or clean_text(m.get("question"))
            if len(outcomes) == 2 and str(outcomes[0]).lower() == "yes":
                probs.append((label, prices[0]))
            else:
                for o, p in zip(outcomes, prices):
                    probs.append((clean_text(o), p))
        probs.sort(key=lambda t: t[1], reverse=True)
        vol = float(e.get("volume24hr") or 0)
        parts = []
        for lab, p in probs[:3]:
            if not lab:
                continue
            if title_key(lab) == title_key(title) or title_key(lab).startswith(title_key(title)):
                parts.append(f"Yes {_pct(p)}")
            else:
                parts.append(f"{lab} {_pct(p)}")
        snip = "；".join(parts)
        snip = (snip + "；" if snip else "") + f"24h成交 {_fmt_usd(vol)}"
        out.append({"title": title, "url": f"https://polymarket.com/event/{slug}", "source": "Polymarket",
                    "dt": None, "snippet": snip, "volume24hr": vol, "tags": tags})
    return out


PARSERS = {
    "rss": parse_rss,
    "eastmoney_fast": parse_eastmoney_fast,
    "wscn_lives": parse_wscn_lives,
    "sina_roll": parse_sina_roll,
    "polymarket_gamma": parse_polymarket,
}


# ----------------------------------------------------------------- column logic
def _rx(p):
    return re.compile(p, re.I) if p else None


def compile_filters(col: dict):
    col["_exclude"] = _rx(col.get("exclude"))
    for f in col.get("feeds") or []:
        f["_require"] = _rx(f.get("require"))
        f["_title_require"] = _rx(f.get("title_require"))
        f["_exclude"] = _rx(f.get("exclude"))
        f["_exclude_url"] = _rx(f.get("exclude_url"))
    col["_exclude_url"] = _rx(col.get("exclude_url"))


def match_feed(item, feed, col) -> bool | None:
    """True = passes feed filters, False = excluded, None = no keyword match."""
    title = item["title"]
    both = title + " " + item.get("snippet", "")
    for rx in (col.get("_exclude"), feed.get("_exclude")):
        if rx and rx.search(both):
            return False
    for rx in (col.get("_exclude_url"), feed.get("_exclude_url")):
        if rx and rx.search(item.get("url", "")):
            return False
    if feed.get("_title_require") and not feed["_title_require"].search(title):
        return None
    if feed.get("_require") and not feed["_require"].search(both):
        return None
    return True


POLY_BLOCK_TAGS = {"sports", "nfl", "nba", "nhl", "mlb", "soccer", "epl", "games", "movies", "box office",
                   "tweet markets", "music", "awards", "tennis", "ufc", "mma", "golf", "f1", "formula 1",
                   "ncaa", "cfb", "cricket", "esports", "weather", "mentions", "chess"}
POLY_BLOCK_TITLE = re.compile(r"\bvs\.?\b|tweets|box office|temperature|afcon|super bowl|world cup|ballon|eurovision|album|grammy|oscar", re.I)


def build_polymarket(col, fetched, limit, now):
    pool = {}
    for feed in col.get("feeds") or []:
        res = fetched.get(feed["url"])
        if not res or res.get("error"):
            continue
        for it in res["items"]:
            pool.setdefault(it["url"], it)
    cands = []
    for it in pool.values():
        tags = {t.lower() for t in it.get("tags", [])}
        if tags & POLY_BLOCK_TAGS or POLY_BLOCK_TITLE.search(it["title"]):
            continue
        cands.append(it)
    cands.sort(key=lambda x: x.get("volume24hr", 0), reverse=True)
    out, series = [], {}
    caps = [(re.compile(c["pattern"], re.I), int(c.get("max", 2))) for c in col.get("cluster_caps") or []]
    picked_titles = []
    for it in cands:
        if len(out) >= limit:
            break
        tk = title_key(it["title"])
        if any(similar(tk, t) for t in picked_titles):
            continue
        hit = [i for i, (rx, mx) in enumerate(caps) if rx.search(it["title"])]
        if any(series.get(i, 0) >= caps[i][1] for i in hit):
            continue
        for i in hit:
            series[i] = series.get(i, 0) + 1
        picked_titles.append(tk)
        out.append({"title": it["title"], "url": it["url"], "source": "Polymarket",
                    "published_at": "", "snippet": it["snippet"]})
    return out


def build_column(col, fetched, hours, official_hours, limit, now, snip_max):
    strict_pool, loose_pool = [], []
    ok_sources, failed = 0, []
    order = 0
    for feed in col.get("feeds") or []:
        res = fetched.get(feed["url"])
        if res is None or res.get("error"):
            failed.append({"name": feed["name"], "error": (res or {}).get("error", "not fetched")})
            continue
        ok_sources += 1
        max_h = float(feed.get("max_hours") or (official_hours if feed.get("official") else hours))
        for it in res["items"]:
            order += 1
            url = norm_url(it["url"])
            if not valid_https(url):
                continue
            d = it.get("dt")
            age_h = (now - d).total_seconds() / 3600 if d else None
            if age_h is None:
                if not feed.get("allow_undated"):
                    continue
                age_h = hours
            if age_h > max_h or age_h < -3:
                continue
            m = match_feed(it, feed, col)
            if m is False:
                continue
            rec = dict(it, url=url, age_h=age_h, order=order, feed=feed)
            if m is True:
                strict_pool.append(rec)
            elif not feed.get("strict"):
                loose_pool.append(rec)

    def score(r):
        fresh = max(0.0, 1.0 - max(r["age_h"], 0) / max(hours, 1)) * 3.0
        return fresh + float(r["feed"].get("weight", 0)) + (0.5 if r["feed"].get("official") else 0)

    chosen, seen_urls, seen_titles = [], set(), []
    clusters = []
    src_count = {}
    for c in col.get("cluster_caps") or []:
        clusters.append([re.compile(c["pattern"], re.I), int(c.get("max", 2)), 0])

    def cluster_ok(title, bump):
        ok = True
        for c in clusters:
            if c[0].search(title):
                if c[2] >= c[1]:
                    ok = False
                elif bump:
                    c[2] += 1
        return ok

    def take(pool):
        for r in sorted(pool, key=lambda r: (-score(r), r["order"])):
            if len(chosen) >= limit:
                return
            key = r["url"].rstrip("/").lower()
            if key in seen_urls:
                continue
            tk = title_key(r["title"])
            if any(similar(tk, t) for t in seen_titles):
                continue
            if not cluster_ok(r["title"], True):
                continue
            scap = r["feed"].get("max_items")
            if scap is not None and src_count.get(id(r["feed"]), 0) >= int(scap):
                continue
            src_count[id(r["feed"])] = src_count.get(id(r["feed"]), 0) + 1
            seen_urls.add(key)
            seen_titles.append(tk)
            chosen.append(r)

    take(strict_pool)
    used_fallback = 0
    if len(chosen) < int(col.get("min_candidates_ok") or 0):
        before = len(chosen)
        take(loose_pool)
        used_fallback = len(chosen) - before

    items = []
    for r in chosen:
        title = clean_text(r["title"])
        snip = clean_text(r.get("snippet"))
        if snip and title_key(snip) == title_key(title):
            snip = ""
        items.append({"title": title, "url": r["url"], "source": r["source"],
                      "published_at": iso_bj(r.get("dt")), "snippet": truncate(snip, snip_max)})
    return items, ok_sources, failed, used_fallback


# ----------------------------------------------------------------- main
def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Fetch hotboard candidate sources (stdlib only).")
    ap.add_argument("--hours", type=float, default=None, help="recency window in hours (default from config, 36)")
    ap.add_argument("--max-per-col", type=int, default=None, help="override candidate_limit for every non-X column")
    ap.add_argument("--output", default=str(DEFAULT_OUTPUT))
    ap.add_argument("--config", default=str(DEFAULT_CONFIG))
    ap.add_argument("--timeout", type=float, default=None)
    ap.add_argument("--workers", type=int, default=None)
    ap.add_argument("--quiet", action="store_true")
    args = ap.parse_args(argv)

    t0 = time.time()
    cfg = json.loads(Path(args.config).read_text(encoding="utf-8"))
    defaults = cfg.get("defaults") or {}
    hours = args.hours if args.hours is not None else float(defaults.get("window_hours", 36))
    official_hours = max(hours, float(defaults.get("official_window_hours", 96)))
    timeout = args.timeout or float(defaults.get("timeout_seconds", 9))
    workers = args.workers or int(defaults.get("workers", 16))
    budget = float(defaults.get("time_budget_seconds", 27))
    snip_max = int(defaults.get("snippet_max_chars", 120))
    columns = cfg["columns"]
    for c in columns:
        compile_filters(c)

    urls = {}
    for c in columns:
        if c.get("enabled", True) is False:
            continue
        if c.get("source_mode") == "x_public_read":
            continue
        for f in c.get("feeds") or []:
            urls.setdefault(f["url"], f)

    def job(url):
        feed = urls[url]
        try:
            data = http_get(url, timeout, deadline=t0 + budget)
            items = PARSERS[feed.get("type", "rss")](data, feed)
            if not items:
                return url, {"error": "no items parsed", "items": []}
            return url, {"items": items}
        except Exception as e:
            return url, {"error": str(e)[:120], "items": []}

    fetched = {}
    with cf.ThreadPoolExecutor(max_workers=workers) as ex:
        futs = {ex.submit(job, u): u for u in urls}
        try:
            for fu in cf.as_completed(futs, timeout=timeout * 2 + 12):
                u, res = fu.result()
                fetched[u] = res
        except cf.TimeoutError:
            pass
        for fu, u in futs.items():
            fetched.setdefault(u, {"error": "global deadline exceeded", "items": []})
            fu.cancel()

    now = dt.datetime.now(UTC)
    out_cols, summary = [], {}
    total = 0
    for c in columns:
        cid = c["id"]
        if c.get("enabled", True) is False:
            continue
        top_n = int(c.get("top_n", 10))
        base = {"id": cid, "label": c.get("label", cid), "top_n": top_n, "target_top": top_n,
                "source_mode": c.get("source_mode", "rss_api")}
        if c.get("source_mode") == "x_public_read":
            base.update({"candidate_limit": 0, "items": [], "stats": {
                "ok_sources": 0, "candidate_count": 0, "failed_sources": [], "needs_supplement": False, "note": X_NOTE}})
            out_cols.append(base)
            summary[cid] = 0
            continue
        limit = args.max_per_col if args.max_per_col else int(c.get("candidate_limit", 20))
        if cid == "polymarket":
            ok = sum(1 for f in c.get("feeds") or [] if fetched.get(f["url"]) and not fetched[f["url"]].get("error"))
            failed = [{"name": f["name"], "error": (fetched.get(f["url"]) or {}).get("error", "not fetched")}
                      for f in c.get("feeds") or [] if not (fetched.get(f["url"]) and not fetched[f["url"]].get("error"))]
            items = build_polymarket(c, fetched, limit, now)
            fallback = 0
        else:
            items, ok, failed, fallback = build_column(c, fetched, hours, official_hours, limit, now, snip_max)
        for it in items:
            it["snippet"] = truncate(clean_text(it["snippet"]), snip_max)
        min_ok = int(c.get("min_candidates_ok", 10))
        stats = {"ok_sources": ok, "candidate_count": len(items), "failed_sources": failed,
                 "needs_supplement": len(items) < min_ok}
        if fallback:
            stats["note"] = f"{fallback} item(s) added from loosely matched feed items to reach minimum"
        base.update({"candidate_limit": limit, "min_candidates_ok": min_ok, "items": items, "stats": stats})
        out_cols.append(base)
        summary[cid] = len(items)
        total += len(items)

    elapsed = round(time.time() - t0, 2)
    result = {
        "generated_at": dt.datetime.now(BJ).replace(microsecond=0).isoformat(),
        "window_hours": hours,
        "elapsed_seconds": elapsed,
        "total_candidates": total,
        "sources_fetched": len(urls),
        "sources_failed": sum(1 for r in fetched.values() if r.get("error")),
        "summary": summary,
        "columns": out_cols,
    }
    out = Path(args.output)
    out.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=".raw_candidates.", suffix=".tmp", dir=str(out.parent))
    os.chmod(tmp, 0o644)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(result, fh, ensure_ascii=False, indent=1)
            fh.write("\n")
        os.replace(tmp, out)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)

    if not args.quiet:
        print(f"wrote {out} ({out.stat().st_size} bytes) in {elapsed}s; sources {len(urls)} fetched, {result['sources_failed']} failed")
        for c in out_cols:
            s = c["stats"]
            fl = ", ".join(f"{f['name']}({f['error']})" for f in s["failed_sources"]) or "-"
            print(f"  {c['id']:<14} top{c['top_n']:<3} candidates={s['candidate_count']:<3} ok_sources={s['ok_sources']:<2} "
                  f"needs_supplement={str(s['needs_supplement']).lower():<5} failed={fl}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
