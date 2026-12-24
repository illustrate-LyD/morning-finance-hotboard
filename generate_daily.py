#!/usr/bin/env python3
"""Deterministic daily snapshot generator for the morning finance hotboard.

Reads columns_config.json and data/raw_candidates.json (from fetch_sources.py),
selects Top N items per enabled column with URL/title dedupe, recency + weight
+ source-diversity ranking, and writes data/YYYY-MM-DD.json plus data/latest.json
as regular files (never a symlink). Stdlib only; no LLM or paid API calls.

Usage:
  python3 generate_daily.py [--config PATH] [--candidates PATH] [--data-dir PATH]
                            [--date YYYY-MM-DD] [--build]
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import re
import subprocess
import sys
import tempfile
import urllib.parse
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent
DEFAULT_CONFIG = ROOT / "columns_config.json"
DEFAULT_CANDIDATES = ROOT / "data" / "raw_candidates.json"
DEFAULT_DATA_DIR = ROOT / "data"
BJ = dt.timezone(dt.timedelta(hours=8))
NOTE_MAX = 120
SOURCE_SOFT_CAP = 3
TITLE_JACCARD = 0.72
TOKEN_JACCARD = 0.80
DEFAULT_FOOTER = [
    {"name": "华尔街见闻", "sub": "快讯 / 热门", "href": "https://wallstreetcn.com/"},
    {"name": "财联社", "sub": "电报 / 深度", "href": "https://www.cls.cn/"},
    {"name": "Reuters", "sub": "World / Markets", "href": "https://www.reuters.com/"},
    {"name": "Bloomberg", "sub": "Markets / Economics", "href": "https://www.bloomberg.com/"},
]

_TAG_RE = re.compile(r"<[^>]+>")
_WS_RE = re.compile(r"\s+")
_PUNCT_RE = re.compile(r"[\W_]+", re.UNICODE)
_CJK_RE = re.compile(r"[\u4e00-\u9fff]")


def clean_text(s: Any) -> str:
    if s is None:
        return ""
    s = str(s)
    if "<" in s or "&" in s:
        import html as html_mod

        s = html_mod.unescape(s)
        s = _TAG_RE.sub(" ", s)
        s = html_mod.unescape(s)
    s = s.replace("\u200b", "").replace("\ufeff", "")
    return _WS_RE.sub(" ", s).strip()


def truncate(s: str, n: int) -> str:
    s = s.strip()
    if len(s) <= n:
        return s
    cut = s[: n - 1]
    sp = cut.rfind(" ")
    if sp >= n * 0.6 and not _CJK_RE.search(cut):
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
    q = [
        (k, v)
        for k, v in urllib.parse.parse_qsl(p.query, keep_blank_values=True)
        if not k.lower().startswith("utm_")
        and k.lower() not in ("fbclid", "gclid", "cmpid", "mod", "ref", "mc_cid", "mc_eid")
        and not (k.lower().startswith("at_") and "bbc." in p.netloc)
    ]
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


def title_norm(t: str) -> str:
    t = clean_text(t).lower()
    t = re.sub(r"^\((lead|update\s*\d*|exclusive|breaking)\)\s*", "", t)
    return _WS_RE.sub(" ", _PUNCT_RE.sub(" ", t)).strip()


def title_key(t: str) -> str:
    return re.sub(r"[\W_]+", "", title_norm(t))


def token_set(t: str) -> set[str]:
    n = title_norm(t)
    if not n:
        return set()
    words = [w for w in n.split(" ") if w]
    grams: set[str] = set(words)
    compact = n.replace(" ", "")
    if _CJK_RE.search(compact):
        grams.update(compact[i : i + 2] for i in range(max(0, len(compact) - 1)))
    return grams


def jaccard(a: set[str], b: set[str]) -> float:
    if not a or not b:
        return 0.0
    return len(a & b) / len(a | b)


def titles_near_duplicate(a: str, b: str) -> bool:
    ka, kb = title_key(a), title_key(b)
    if not ka or not kb:
        return False
    if ka == kb:
        return True
    if len(ka) >= 8 and len(kb) >= 8 and (ka in kb or kb in ka):
        if min(len(ka), len(kb)) / max(len(ka), len(kb)) > 0.6:
            return True
    ga = {ka[i : i + 2] for i in range(len(ka) - 1)}
    gb = {kb[i : i + 2] for i in range(len(kb) - 1)}
    if ga and gb and jaccard(ga, gb) >= TITLE_JACCARD:
        return True
    return jaccard(token_set(a), token_set(b)) >= TOKEN_JACCARD


def parse_published(s: Any) -> dt.datetime | None:
    if s is None:
        return None
    raw = str(s).strip()
    if not raw:
        return None
    iso = raw.replace("Z", "+00:00")
    try:
        d = dt.datetime.fromisoformat(iso)
        if d.tzinfo is None:
            d = d.replace(tzinfo=BJ)
        return d
    except Exception:
        return None


def recency_score(published_at: Any, now: dt.datetime, window_hours: float) -> float:
    d = parse_published(published_at)
    if d is None:
        return 0.35
    age_h = (now - d.astimezone(dt.timezone.utc)).total_seconds() / 3600.0
    if age_h < -3:
        return 0.0
    return max(0.0, 1.0 - max(age_h, 0.0) / max(window_hours, 1.0))


def lookup_weight(item: dict[str, Any], col_cfg: dict[str, Any]) -> float:
    if item.get("weight") is not None:
        try:
            return float(item["weight"])
        except (TypeError, ValueError):
            pass
    source = clean_text(item.get("source") or "")
    best = 0.0
    for feed in col_cfg.get("feeds") or []:
        name = clean_text(feed.get("name") or "")
        if name and (name == source or name in source or source in name):
            try:
                best = max(best, float(feed.get("weight") or 0))
            except (TypeError, ValueError):
                continue
    return best


def note_repeats_title(note: str, title: str) -> bool:
    if not note:
        return True
    if title_key(note) == title_key(title):
        return True
    return titles_near_duplicate(note, title)


def fallback_note(source: str, published_at: Any) -> str:
    source = clean_text(source) or "公开来源"
    d = parse_published(published_at)
    if d is None:
        return source
    stamp = d.astimezone(BJ).strftime("%m-%d %H:%M")
    return f"{source} · {stamp}"


def make_note(title: str, snippet: str, source: str, published_at: Any, note_max: int) -> str:
    snip = truncate(clean_text(snippet), note_max)
    if note_repeats_title(snip, title):
        return truncate(fallback_note(source, published_at), note_max)
    return snip


def atomic_write_json(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.is_symlink() or path.exists():
        # Always replace with a regular file; never leave or create a symlink.
        pass
    fd, tmp = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=str(path.parent))
    os.chmod(tmp, 0o644)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(payload, fh, ensure_ascii=False, indent=2)
            fh.write("\n")
        os.replace(tmp, path)
        if path.is_symlink():
            raise RuntimeError(f"{path} is a symlink after write")
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)


def load_json(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))


def existing_footer(data_dir: Path) -> list[dict[str, Any]]:
    latest = data_dir / "latest.json"
    if latest.exists() and not latest.is_symlink():
        try:
            footer = load_json(latest).get("footer")
            if isinstance(footer, list) and footer:
                return footer
        except Exception:
            pass
    elif latest.is_symlink():
        try:
            footer = load_json(latest).get("footer")
            if isinstance(footer, list) and footer:
                return footer
        except Exception:
            pass
    return [dict(x) for x in DEFAULT_FOOTER]


def rank_column(
    items: list[dict[str, Any]],
    col_cfg: dict[str, Any],
    top_n: int,
    now: dt.datetime,
    window_hours: float,
    note_max: int,
) -> list[dict[str, Any]]:
    prepared: list[dict[str, Any]] = []
    for idx, raw in enumerate(items or []):
        if not isinstance(raw, dict):
            continue
        title = clean_text(raw.get("title"))
        href = norm_url(str(raw.get("url") or raw.get("href") or ""))
        if not title or not valid_https(href):
            continue
        source = clean_text(raw.get("source") or "")
        published_at = raw.get("published_at") or ""
        snippet = clean_text(raw.get("snippet") or raw.get("note") or "")
        weight = lookup_weight(raw, col_cfg)
        recency = recency_score(published_at, now, window_hours)
        score = recency * 3.0 + weight
        prepared.append(
            {
                "title": title,
                "href": href,
                "source": source,
                "published_at": published_at,
                "snippet": snippet,
                "score": score,
                "order": idx,
            }
        )

    prepared.sort(key=lambda r: (-r["score"], r["order"]))

    def select(cap: int | None) -> list[dict[str, Any]]:
        chosen: list[dict[str, Any]] = []
        seen_urls: set[str] = set()
        seen_titles: list[str] = []
        src_count: dict[str, int] = {}
        for rec in prepared:
            if len(chosen) >= top_n:
                break
            key = rec["href"].rstrip("/").lower()
            if key in seen_urls:
                continue
            if any(titles_near_duplicate(rec["title"], t) for t in seen_titles):
                continue
            src = rec["source"] or "_"
            if cap is not None and src_count.get(src, 0) >= cap:
                continue
            seen_urls.add(key)
            seen_titles.append(rec["title"])
            src_count[src] = src_count.get(src, 0) + 1
            chosen.append(rec)
        return chosen

    chosen = select(SOURCE_SOFT_CAP)
    if len(chosen) < top_n:
        chosen = select(None)

    out: list[dict[str, Any]] = []
    for rank, rec in enumerate(chosen[:top_n], start=1):
        out.append(
            {
                "rank": rank,
                "title": rec["title"],
                "href": rec["href"],
                "note": make_note(
                    rec["title"], rec["snippet"], rec["source"], rec["published_at"], note_max
                ),
            }
        )
    return out


def today_shanghai() -> str:
    return dt.datetime.now(BJ).date().isoformat()


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Generate the daily hotboard JSON snapshot (stdlib only).")
    ap.add_argument("--config", default=str(DEFAULT_CONFIG))
    ap.add_argument("--candidates", default=str(DEFAULT_CANDIDATES))
    ap.add_argument("--data-dir", default=str(DEFAULT_DATA_DIR))
    ap.add_argument("--date", default=None, help="YYYY-MM-DD in Asia/Shanghai (default: today)")
    ap.add_argument("--build", action="store_true", help="also invoke build.py after writing JSON")
    args = ap.parse_args(argv)

    cfg = load_json(Path(args.config))
    defaults = cfg.get("defaults") or {}
    window_hours = float(defaults.get("window_hours", 36))
    note_max = int(defaults.get("snippet_max_chars", NOTE_MAX))
    date = args.date or today_shanghai()
    try:
        dt.date.fromisoformat(date)
    except ValueError:
        print(f"invalid --date: {date}", file=sys.stderr)
        return 2

    cand_path = Path(args.candidates)
    if not cand_path.exists():
        print(f"candidates file not found: {cand_path}", file=sys.stderr)
        return 2
    candidates = load_json(cand_path)
    by_id = {
        str(c.get("id")): c
        for c in (candidates.get("columns") or [])
        if isinstance(c, dict) and c.get("id")
    }

    now = dt.datetime.now(dt.timezone.utc)
    columns_out: list[dict[str, Any]] = []
    for col in cfg.get("columns") or []:
        if not isinstance(col, dict) or not col.get("id"):
            continue
        if col.get("enabled", True) is False:
            continue
        cid = str(col["id"])
        top_n = int(col.get("top_n") or 10)
        src_col = by_id.get(cid) or {}
        items = rank_column(
            src_col.get("items") or [],
            col,
            top_n,
            now,
            window_hours,
            note_max,
        )
        columns_out.append(
            {
                "id": cid,
                "title": col.get("label") or cid,
                "status": "ok" if items else "error",
                "items": items,
            }
        )

    data_dir = Path(args.data_dir)
    payload = {
        "date": date,
        "timezone": "Asia/Shanghai",
        "updated_at": dt.datetime.now(BJ).replace(microsecond=0).isoformat(),
        "columns": columns_out,
        "footer": existing_footer(data_dir),
    }

    dated = data_dir / f"{date}.json"
    latest = data_dir / "latest.json"
    atomic_write_json(dated, payload)
    atomic_write_json(latest, payload)

    print(f"wrote {dated} and {latest} ({dated.stat().st_size} bytes) date={date}")
    for col in columns_out:
        print(f"  {col['id']:<14} status={col['status']:<5} items={len(col['items'])}")

    if args.build:
        cmd = [sys.executable, str(ROOT / "build.py")]
        if Path(args.data_dir).resolve() == DEFAULT_DATA_DIR.resolve():
            cmd.extend(["--date", date])
        subprocess.check_call(cmd, cwd=str(ROOT))
    return 0


if __name__ == "__main__":
    sys.exit(main())
