#!/usr/bin/env python3
"""Daily snapshot generator for the morning finance hotboard.

Reads columns_config.json and data/raw_candidates.json (from fetch_sources.py),
selects Top N items per enabled column with URL/title dedupe, recency + weight
+ source-diversity ranking, and writes data/YYYY-MM-DD.json plus data/latest.json
as regular files (never a symlink). Stdlib only.

When DEEPSEEK_API_KEY is set, each enabled RSS/API column is optionally refined
by DeepSeek (Chinese titles + one-sentence notes). URLs are always backfilled
from the original candidates. API failures fall back to the deterministic ranker.

Columns with source_mode x_public_read (x_ai) are externally maintained: they
are not ranked or sent to DeepSeek. Existing items are preserved from
data/latest.json, or from the most recent dated snapshot if needed.

Usage:
  python3 generate_daily.py [--config PATH] [--candidates PATH] [--data-dir PATH]
                            [--date YYYY-MM-DD] [--build]
  python3 generate_daily.py --patch-column COL_ID --patch-file PATH
                            [--config PATH] [--data-dir PATH] [--date YYYY-MM-DD]
                            [--build]
"""
from __future__ import annotations

import argparse
import concurrent.futures as cf
import datetime as dt
import json
import os
import re
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent
DEFAULT_CONFIG = ROOT / "columns_config.json"
DEFAULT_CANDIDATES = ROOT / "data" / "raw_candidates.json"
DEFAULT_DATA_DIR = ROOT / "data"
BJ = dt.timezone(dt.timedelta(hours=8))
NOTE_MAX = 120
TITLE_MAX = 200
NOTE_PUBLISH_MAX = 500
SOURCE_SOFT_CAP = 3
TITLE_JACCARD = 0.72
TOKEN_JACCARD = 0.80
DEFAULT_CANDIDATE_LIMIT = 20
DEEPSEEK_DEFAULT_BASE = "https://api.deepseek.com/v1/chat/completions"
DEEPSEEK_DEFAULT_MODEL = "deepseek-chat"
DEEPSEEK_DEFAULT_TIMEOUT = 45.0
DEEPSEEK_DEFAULT_WORKERS = 4
DEEPSEEK_RETRY_BACKOFF = 1.5
DEEPSEEK_TEMPERATURE = 0.2
# 10 Chinese titles + 10 one-sentence notes typically need well under 1k tokens;
# 4096 leaves ample headroom so JSON is not cut off mid-object.
DEEPSEEK_MAX_TOKENS = 4096
EXTERNAL_SOURCE_MODE = "x_public_read"
DATED_JSON_RE = re.compile(r"^(\d{4}-\d{2}-\d{2})\.json$")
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
_FENCE_RE = re.compile(r"^```(?:json)?\s*|\s*```$", re.IGNORECASE)
_FENCE_BLOCK_RE = re.compile(r"```(?:json)?\s*([\s\S]*?)```", re.IGNORECASE)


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


def valid_http_url(u: Any) -> bool:
    """Allow only absolute http:// or https:// URLs with a host and no credentials."""
    raw = str(u or "").strip()
    if not raw or re.search(r"\s", raw) or raw.startswith("//") or "\\" in raw:
        return False
    try:
        parts = urllib.parse.urlsplit(raw)
    except Exception:
        return False
    scheme = (parts.scheme or "").lower()
    if scheme not in ("http", "https"):
        return False
    if not parts.netloc or parts.username is not None or parts.password is not None:
        return False
    host = parts.hostname or ""
    return bool(host) and "." in host


class SnapshotValidationError(ValueError):
    """Raised when a snapshot must not be written over existing published JSON."""


def _enabled_column_cfgs(columns_cfg: Any) -> list[dict[str, Any]]:
    if isinstance(columns_cfg, dict):
        cols = columns_cfg.get("columns") or []
    elif isinstance(columns_cfg, list):
        cols = columns_cfg
    else:
        cols = []
    out: list[dict[str, Any]] = []
    for col in cols:
        if not isinstance(col, dict) or not col.get("id"):
            continue
        if col.get("enabled", True) is False:
            continue
        out.append(col)
    return out


def validate_snapshot(snapshot: Any, columns_cfg: Any) -> None:
    """Reject structurally unsafe snapshots before any published JSON is overwritten."""
    if not isinstance(snapshot, dict):
        raise SnapshotValidationError("snapshot must be an object")
    for field in ("date", "updated_at", "timezone", "columns"):
        value = snapshot.get(field)
        if value is None or value == "":
            raise SnapshotValidationError(f"missing required field: {field}")
    try:
        dt.date.fromisoformat(str(snapshot.get("date")))
    except ValueError as exc:
        raise SnapshotValidationError(f"invalid date: {snapshot.get('date')}") from exc
    columns = snapshot.get("columns")
    if not isinstance(columns, list) or not columns:
        raise SnapshotValidationError("empty snapshot: columns must be a non-empty array")

    enabled = _enabled_column_cfgs(columns_cfg)
    enabled_ids = [str(c.get("id")) for c in enabled]
    present: dict[str, dict[str, Any]] = {}
    for col in columns:
        if not isinstance(col, dict):
            raise SnapshotValidationError("column entries must be objects")
        cid = str(col.get("id") or "")
        if not cid:
            raise SnapshotValidationError("column missing id")
        if cid in present:
            raise SnapshotValidationError(f"duplicate column id: {cid}")
        present[cid] = col
    missing = [cid for cid in enabled_ids if cid not in present]
    if missing:
        raise SnapshotValidationError("missing enabled columns: " + ", ".join(missing))

    rss_ids = [
        str(c.get("id"))
        for c in enabled
        if str(c.get("source_mode") or "") != EXTERNAL_SOURCE_MODE
    ]
    rss_with_items = 0
    any_items = 0
    for cid, col in present.items():
        items = col.get("items")
        if items is None:
            items = []
        if not isinstance(items, list):
            raise SnapshotValidationError(f"{cid}: items must be an array")
        if items:
            any_items += 1
        if cid in rss_ids and items:
            rss_with_items += 1
        title = str(col.get("title") or "").strip()
        if not title:
            raise SnapshotValidationError(f"{cid}: column title is empty")
        if len(title) > TITLE_MAX:
            raise SnapshotValidationError(f"{cid}: column title exceeds {TITLE_MAX} characters")
        seen_ranks: set[int] = set()
        for idx, item in enumerate(items, start=1):
            if not isinstance(item, dict):
                raise SnapshotValidationError(f"{cid}: item {idx} must be an object")
            try:
                rank = int(item.get("rank"))
            except (TypeError, ValueError) as exc:
                raise SnapshotValidationError(f"{cid}: item {idx} has invalid rank") from exc
            if rank < 1 or rank in seen_ranks:
                raise SnapshotValidationError(f"{cid}: item {idx} has invalid rank {rank}")
            seen_ranks.add(rank)
            item_title = str(item.get("title") or "").strip()
            if not item_title:
                raise SnapshotValidationError(f"{cid}: item {idx} title is empty")
            if len(item_title) > TITLE_MAX:
                raise SnapshotValidationError(
                    f"{cid}: item {idx} title exceeds {TITLE_MAX} characters"
                )
            href = str(item.get("href") or "").strip()
            if not valid_http_url(href):
                raise SnapshotValidationError(
                    f"{cid}: item {idx} href is not a valid http:// or https:// URL"
                )
            note = str(item.get("note") or "")
            if len(note) > NOTE_PUBLISH_MAX:
                raise SnapshotValidationError(
                    f"{cid}: item {idx} note exceeds {NOTE_PUBLISH_MAX} characters"
                )

    if not any_items:
        raise SnapshotValidationError("empty snapshot: no column contains items")
    if rss_ids and rss_with_items == 0:
        raise SnapshotValidationError("empty snapshot: all RSS/API columns are empty")

    footer = snapshot.get("footer")
    if footer is None:
        return
    if not isinstance(footer, list):
        raise SnapshotValidationError("footer must be an array")
    for idx, link in enumerate(footer, start=1):
        if not isinstance(link, dict):
            raise SnapshotValidationError(f"footer link {idx} must be an object")
        href = str(link.get("href") or "").strip()
        if href and not valid_http_url(href):
            raise SnapshotValidationError(
                f"footer link {idx} href is not a valid http:// or https:// URL"
            )


def assert_rss_hrefs_from_candidates(
    columns_out: list[dict[str, Any]],
    candidates_by_id: dict[str, dict[str, Any]],
    enabled_cols: list[dict[str, Any]],
) -> None:
    """Ensure RSS/API hrefs were backfilled from original candidates, never model-invented."""
    enabled_by_id = {str(c.get("id")): c for c in enabled_cols}
    for col in columns_out:
        cid = str(col.get("id") or "")
        cfg = enabled_by_id.get(cid) or {}
        if str(cfg.get("source_mode") or "") == EXTERNAL_SOURCE_MODE:
            continue
        allowed: set[str] = set()
        src_col = candidates_by_id.get(cid) or {}
        for raw in src_col.get("items") or []:
            if not isinstance(raw, dict):
                continue
            href = norm_url(str(raw.get("url") or raw.get("href") or ""))
            if valid_https(href):
                allowed.add(href)
        for item in col.get("items") or []:
            href = str((item or {}).get("href") or "")
            if href not in allowed:
                raise SnapshotValidationError(
                    f"{cid}: href was not backfilled from original candidates: {href}"
                )
            if not valid_http_url(href):
                raise SnapshotValidationError(
                    f"{cid}: href failed http/https protocol validation: {href}"
                )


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


def prepare_ranked(
    items: list[dict[str, Any]],
    col_cfg: dict[str, Any],
    now: dt.datetime,
    window_hours: float,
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
    return prepared


def select_ranked(
    prepared: list[dict[str, Any]],
    top_n: int,
    *,
    seen_urls: set[str] | None = None,
    seen_titles: list[str] | None = None,
) -> list[dict[str, Any]]:
    seen_urls = set(seen_urls or [])
    seen_titles = list(seen_titles or [])

    def select(cap: int | None) -> list[dict[str, Any]]:
        chosen: list[dict[str, Any]] = []
        local_urls = set(seen_urls)
        local_titles = list(seen_titles)
        src_count: dict[str, int] = {}
        for rec in prepared:
            if len(chosen) >= top_n:
                break
            key = rec["href"].rstrip("/").lower()
            if key in local_urls:
                continue
            if any(titles_near_duplicate(rec["title"], t) for t in local_titles):
                continue
            src = rec["source"] or "_"
            if cap is not None and src_count.get(src, 0) >= cap:
                continue
            local_urls.add(key)
            local_titles.append(rec["title"])
            src_count[src] = src_count.get(src, 0) + 1
            chosen.append(rec)
        return chosen

    chosen = select(SOURCE_SOFT_CAP)
    if len(chosen) < top_n:
        chosen = select(None)
    return chosen


def items_from_ranked(chosen: list[dict[str, Any]], note_max: int) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for rank, rec in enumerate(chosen, start=1):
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


def rank_column(
    items: list[dict[str, Any]],
    col_cfg: dict[str, Any],
    top_n: int,
    now: dt.datetime,
    window_hours: float,
    note_max: int,
) -> list[dict[str, Any]]:
    prepared = prepare_ranked(items, col_cfg, now, window_hours)
    chosen = select_ranked(prepared, top_n)
    return items_from_ranked(chosen[:top_n], note_max)


def today_shanghai() -> str:
    return dt.datetime.now(BJ).date().isoformat()


def env_stripped(name: str, default: str = "") -> str:
    return (os.environ.get(name) or default).strip()


def redact_secret(text: str, secret: str) -> str:
    if not text:
        return ""
    out = str(text)
    if secret:
        out = out.replace(secret, "***")
    return out


def normalize_deepseek_endpoint(base: str) -> str:
    url = (base or DEEPSEEK_DEFAULT_BASE).strip() or DEEPSEEK_DEFAULT_BASE
    url = url.rstrip("/")
    if not url.endswith("/chat/completions"):
        url = url + "/chat/completions"
    return url


def clamp_workers(raw: Any, default: int = DEEPSEEK_DEFAULT_WORKERS) -> int:
    try:
        n = int(str(raw).strip())
    except (TypeError, ValueError, AttributeError):
        n = default
    return max(1, min(8, n))


def parse_timeout(raw: Any, default: float = DEEPSEEK_DEFAULT_TIMEOUT) -> float:
    try:
        n = float(str(raw).strip())
    except (TypeError, ValueError, AttributeError):
        return default
    if n <= 0:
        return default
    return n


def load_deepseek_config() -> dict[str, Any] | None:
    api_key = env_stripped("DEEPSEEK_API_KEY")
    if not api_key:
        return None
    timeout_raw = env_stripped("DEEPSEEK_TIMEOUT")
    workers_raw = env_stripped("DEEPSEEK_WORKERS")
    return {
        "api_key": api_key,
        "endpoint": normalize_deepseek_endpoint(env_stripped("DEEPSEEK_BASE_URL") or DEEPSEEK_DEFAULT_BASE),
        "model": env_stripped("DEEPSEEK_MODEL") or DEEPSEEK_DEFAULT_MODEL,
        "timeout": parse_timeout(timeout_raw or DEEPSEEK_DEFAULT_TIMEOUT),
        "workers": clamp_workers(workers_raw or DEEPSEEK_DEFAULT_WORKERS),
    }


def candidate_limit_for(col_cfg: dict[str, Any]) -> int:
    try:
        n = int(col_cfg.get("candidate_limit") or DEFAULT_CANDIDATE_LIMIT)
    except (TypeError, ValueError):
        n = DEFAULT_CANDIDATE_LIMIT
    if n <= 0:
        return DEFAULT_CANDIDATE_LIMIT
    return min(DEFAULT_CANDIDATE_LIMIT, n) if n > DEFAULT_CANDIDATE_LIMIT else n


def prepare_llm_candidates(
    items: list[dict[str, Any]],
    col_cfg: dict[str, Any],
    now: dt.datetime,
    window_hours: float,
) -> list[dict[str, Any]]:
    """Pre-clean, URL-dedupe, rank, then tag up to 20 candidates with idx 0..M-1."""
    prepared = prepare_ranked(items, col_cfg, now, window_hours)
    limit = candidate_limit_for(col_cfg)
    chosen: list[dict[str, Any]] = []
    seen_urls: set[str] = set()
    for rec in prepared:
        key = rec["href"].rstrip("/").lower()
        if key in seen_urls:
            continue
        seen_urls.add(key)
        chosen.append(dict(rec))
        if len(chosen) >= limit:
            break
    for i, rec in enumerate(chosen):
        rec["idx"] = i
    return chosen


def llm_prompt_payload(candidates: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [
        {
            "idx": rec["idx"],
            "title": rec["title"],
            "source": rec["source"],
            "published_at": rec["published_at"],
            "snippet": rec["snippet"],
        }
        for rec in candidates
    ]


def build_deepseek_messages(col_cfg: dict[str, Any], candidates: list[dict[str, Any]], top_n: int) -> list[dict[str, str]]:
    label = clean_text(col_cfg.get("label") or col_cfg.get("id") or "")
    cid = clean_text(col_cfg.get("id") or "")
    payload = llm_prompt_payload(candidates)
    system = (
        "你是财经编辑。只根据用户提供的候选新闻做筛选与中文精炼，"
        "不得编造候选之外的事实、数字或链接。必须返回严格 JSON 对象，不要输出 JSON 以外的文字。"
    )
    user = {
        "task": (
            f"为栏目「{label}」({cid}) 选出最重要、互不重复的 {top_n} 条财经/市场新闻。"
            "将英文标题译为自然、简洁的中文财经标题；过长的中文标题应压缩，但保留具体数字、代码与主体。"
            "为每条写一句约 20–45 个汉字的中文核心摘要，突出关键事实、数字或市场影响；"
            "不要使用「本文报道」等套话，也不要只重复标题。"
            "idx 必须来自候选列表（从 0 开始）。不要返回 URL。"
        ),
        "output_schema": {
            "items": [{"idx": "<int>", "title": "<精炼中文标题>", "note": "<20-45字一句话中文核心摘要>"}]
        },
        "top_n": top_n,
        "candidates": payload,
        "response_example": {
            "items": [{"idx": 0, "title": "精炼中文标题", "note": "一句二十到四十五字的中文核心摘要"}]
        },
    }
    return [
        {"role": "system", "content": system},
        {
            "role": "user",
            "content": (
                "请只返回 JSON："
                '{"items":[{"idx":<int>,"title":"<精炼中文标题>","note":"<20-45字一句话中文核心摘要>"}]}\n'
                + json.dumps(user, ensure_ascii=False)
            ),
        },
    ]


def _strip_trailing_commas(text: str) -> str:
    """Drop commas that immediately precede } or ], ignoring commas inside strings."""
    out: list[str] = []
    in_str = False
    escape = False
    i = 0
    n = len(text)
    while i < n:
        ch = text[i]
        if in_str:
            out.append(ch)
            if escape:
                escape = False
            elif ch == "\\":
                escape = True
            elif ch == '"':
                in_str = False
            i += 1
            continue
        if ch == '"':
            in_str = True
            out.append(ch)
            i += 1
            continue
        if ch == ",":
            j = i + 1
            while j < n and text[j] in " \t\r\n":
                j += 1
            if j < n and text[j] in "}]":
                i += 1
                continue
        out.append(ch)
        i += 1
    return "".join(out)


def _extract_balanced_json(text: str, opener: str, closer: str) -> str | None:
    start = text.find(opener)
    if start < 0:
        return None
    depth = 0
    in_str = False
    escape = False
    for i in range(start, len(text)):
        ch = text[i]
        if in_str:
            if escape:
                escape = False
            elif ch == "\\":
                escape = True
            elif ch == '"':
                in_str = False
            continue
        if ch == '"':
            in_str = True
        elif ch == opener:
            depth += 1
        elif ch == closer:
            depth -= 1
            if depth == 0:
                return text[start : i + 1]
    return None


def _coerce_json_payload(obj: Any) -> dict[str, Any] | None:
    if isinstance(obj, dict):
        return obj
    if isinstance(obj, list):
        return {"items": obj}
    return None


def _try_load_json_object(text: str) -> dict[str, Any] | None:
    raw = (text or "").strip()
    if not raw:
        return None
    for candidate in (raw, _strip_trailing_commas(raw)):
        try:
            parsed = json.loads(candidate)
        except json.JSONDecodeError:
            continue
        coerced = _coerce_json_payload(parsed)
        if coerced is not None:
            return coerced
    return None


def extract_json_object(text: str) -> dict[str, Any]:
    raw = (text or "").strip()
    if not raw:
        raise ValueError("response is not a JSON object")

    candidates: list[str] = [raw]
    if raw.startswith("```"):
        stripped = _FENCE_RE.sub("", raw).strip()
        if stripped and stripped not in candidates:
            candidates.append(stripped)
    for match in _FENCE_BLOCK_RE.finditer(raw):
        inner = (match.group(1) or "").strip()
        if inner and inner not in candidates:
            candidates.append(inner)

    for cand in candidates:
        loaded = _try_load_json_object(cand)
        if loaded is not None:
            return loaded
        for opener, closer in (("{", "}"), ("[", "]")):
            balanced = _extract_balanced_json(cand, opener, closer)
            if not balanced:
                continue
            loaded = _try_load_json_object(balanced)
            if loaded is not None:
                return loaded
        start = cand.find("{")
        end = cand.rfind("}")
        if start >= 0 and end > start:
            loaded = _try_load_json_object(cand[start : end + 1])
            if loaded is not None:
                return loaded
        start = cand.find("[")
        end = cand.rfind("]")
        if start >= 0 and end > start:
            loaded = _try_load_json_object(cand[start : end + 1])
            if loaded is not None:
                return loaded
    raise ValueError("response is not a JSON object")


def parse_usage(payload: dict[str, Any]) -> dict[str, int | None]:
    usage = payload.get("usage") if isinstance(payload, dict) else None
    if not isinstance(usage, dict):
        return {"prompt_tokens": None, "completion_tokens": None, "total_tokens": None}

    def _int(v: Any) -> int | None:
        try:
            return int(v)
        except (TypeError, ValueError):
            return None

    return {
        "prompt_tokens": _int(usage.get("prompt_tokens")),
        "completion_tokens": _int(usage.get("completion_tokens")),
        "total_tokens": _int(usage.get("total_tokens")),
    }


def parse_deepseek_items(content: Any) -> list[dict[str, Any]]:
    if isinstance(content, dict):
        obj = content
    elif isinstance(content, list):
        obj = {"items": content}
    elif isinstance(content, str):
        obj = extract_json_object(content)
    else:
        raise ValueError("missing message content")
    items = obj.get("items")
    if not isinstance(items, list):
        raise ValueError("JSON schema missing items array")
    return items


def coerce_idx(value: Any) -> int | None:
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, float) and value.is_integer():
        return int(value)
    if isinstance(value, str) and re.fullmatch(r"-?\d+", value.strip()):
        return int(value.strip())
    return None


def apply_llm_selection(
    llm_items: list[Any],
    candidates: list[dict[str, Any]],
    top_n: int,
    note_max: int,
    raw_items: list[dict[str, Any]],
    col_cfg: dict[str, Any],
    now: dt.datetime,
    window_hours: float,
) -> tuple[list[dict[str, Any]], int, int]:
    by_idx = {int(rec["idx"]): rec for rec in candidates}
    accepted: list[dict[str, Any]] = []
    used_idx: set[int] = set()
    seen_urls: set[str] = set()
    seen_titles: list[str] = []

    for raw in llm_items:
        if len(accepted) >= top_n:
            break
        if not isinstance(raw, dict):
            continue
        idx = coerce_idx(raw.get("idx"))
        title = clean_text(raw.get("title"))
        if idx is None or idx not in by_idx or idx in used_idx or not title:
            continue
        rec = by_idx[idx]
        href = rec["href"]
        if not valid_https(href):
            continue
        url_key = href.rstrip("/").lower()
        if url_key in seen_urls:
            continue
        if any(titles_near_duplicate(rec["title"], t) for t in seen_titles):
            continue
        note = clean_text(raw.get("note"))
        if not note:
            note = make_note(title, rec["snippet"], rec["source"], rec["published_at"], note_max)
        else:
            note = truncate(note, note_max)
        used_idx.add(idx)
        seen_urls.add(url_key)
        seen_titles.append(rec["title"])
        accepted.append({"title": title, "href": href, "note": note, "orig_title": rec["title"]})

    llm_count = len(accepted)
    if llm_count < top_n:
        unused_raw = []
        used_urls = {rec["href"].rstrip("/").lower() for rec in candidates if rec["idx"] in used_idx}
        # Fill from unused original candidates (not only the LLM shortlist) using deterministic ranking.
        for raw in raw_items or []:
            if not isinstance(raw, dict):
                continue
            href = norm_url(str(raw.get("url") or raw.get("href") or ""))
            if href and href.rstrip("/").lower() in used_urls:
                continue
            unused_raw.append(raw)
        prepared = prepare_ranked(unused_raw, col_cfg, now, window_hours)
        fills = select_ranked(
            prepared,
            top_n - llm_count,
            seen_urls=seen_urls,
            seen_titles=seen_titles,
        )
        for rec in fills:
            accepted.append(
                {
                    "title": rec["title"],
                    "href": rec["href"],
                    "note": make_note(
                        rec["title"], rec["snippet"], rec["source"], rec["published_at"], note_max
                    ),
                    "orig_title": rec["title"],
                }
            )

    fill_count = max(0, len(accepted) - llm_count)
    out: list[dict[str, Any]] = []
    for rank, rec in enumerate(accepted[:top_n], start=1):
        out.append({"rank": rank, "title": rec["title"], "href": rec["href"], "note": rec["note"]})
    return out, llm_count, fill_count


class DeepSeekError(RuntimeError):
    pass


def _http_error_label(exc: BaseException, secret: str) -> str:
    if isinstance(exc, urllib.error.HTTPError):
        return f"HTTP {exc.code}"
    if isinstance(exc, urllib.error.URLError):
        reason = getattr(exc, "reason", exc)
        return redact_secret(f"URLError: {reason}", secret)[:160]
    return redact_secret(f"{type(exc).__name__}: {exc}", secret)[:160]


def build_deepseek_request_payload(
    ds_cfg: dict[str, Any],
    messages: list[dict[str, str]],
    *,
    json_mode: bool = True,
) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "model": ds_cfg["model"],
        "messages": messages,
        "temperature": DEEPSEEK_TEMPERATURE,
        "max_tokens": DEEPSEEK_MAX_TOKENS,
    }
    if json_mode:
        payload["response_format"] = {"type": "json_object"}
    return payload


def _drain_http_error(exc: urllib.error.HTTPError) -> None:
    try:
        exc.read()
    except Exception:
        pass
    try:
        exc.close()
    except Exception:
        pass


def call_deepseek(
    ds_cfg: dict[str, Any],
    messages: list[dict[str, str]],
) -> tuple[list[dict[str, Any]], dict[str, int | None]]:
    secret = ds_cfg["api_key"]
    last_err = "unknown error"
    attempts = 2  # initial try + 1 retry
    json_mode = True
    downgraded = False
    attempt = 0
    while attempt < attempts:
        body = json.dumps(
            build_deepseek_request_payload(ds_cfg, messages, json_mode=json_mode),
            ensure_ascii=False,
        ).encode("utf-8")
        req = urllib.request.Request(
            ds_cfg["endpoint"],
            data=body,
            method="POST",
            headers={
                "Content-Type": "application/json",
                "Accept": "application/json",
                "Authorization": f"Bearer {secret}",
            },
        )
        try:
            with urllib.request.urlopen(req, timeout=ds_cfg["timeout"]) as resp:
                status = getattr(resp, "status", None) or resp.getcode()
                raw = resp.read()
            if int(status) != 200:
                raise DeepSeekError(f"HTTP {status}")
            payload = json.loads(raw.decode("utf-8"))
            if not isinstance(payload, dict):
                raise DeepSeekError("response JSON is not an object")
            choices = payload.get("choices")
            if not isinstance(choices, list) or not choices:
                raise DeepSeekError("response missing choices")
            message = (choices[0] or {}).get("message") if isinstance(choices[0], dict) else None
            if not isinstance(message, dict):
                raise DeepSeekError("response missing message")
            items = parse_deepseek_items(message.get("content"))
            return items, parse_usage(payload)
        except Exception as exc:  # HTTP / network / JSON / schema
            if isinstance(exc, urllib.error.HTTPError):
                _drain_http_error(exc)
                # Custom OpenAI-compatible gateways may reject response_format with HTTP 400.
                if exc.code == 400 and json_mode and not downgraded:
                    json_mode = False
                    downgraded = True
                    last_err = _http_error_label(exc, secret)
                    continue
            last_err = _http_error_label(exc, secret)
            attempt += 1
            if attempt < attempts:
                time.sleep(DEEPSEEK_RETRY_BACKOFF)
                continue
            raise DeepSeekError(last_err) from None
    raise DeepSeekError(last_err)


def refine_column_deepseek(
    raw_items: list[dict[str, Any]],
    col_cfg: dict[str, Any],
    top_n: int,
    now: dt.datetime,
    window_hours: float,
    note_max: int,
    ds_cfg: dict[str, Any],
) -> dict[str, Any]:
    t0 = time.perf_counter()
    cid = str(col_cfg.get("id") or "")
    candidates = prepare_llm_candidates(raw_items, col_cfg, now, window_hours)
    if not candidates:
        items = rank_column(raw_items, col_cfg, top_n, now, window_hours, note_max)
        return {
            "id": cid,
            "mode": "deterministic",
            "items": items,
            "elapsed": time.perf_counter() - t0,
            "usage": {"prompt_tokens": None, "completion_tokens": None, "total_tokens": None},
            "llm_count": 0,
            "fill_count": len(items),
            "warning": None,
        }
    try:
        messages = build_deepseek_messages(col_cfg, candidates, top_n)
        llm_items, usage = call_deepseek(ds_cfg, messages)
        items, llm_count, fill_count = apply_llm_selection(
            llm_items,
            candidates,
            top_n,
            note_max,
            raw_items,
            col_cfg,
            now,
            window_hours,
        )
        if not items:
            raise DeepSeekError("no valid items after selection")
        return {
            "id": cid,
            "mode": "deepseek",
            "items": items,
            "elapsed": time.perf_counter() - t0,
            "usage": usage,
            "llm_count": llm_count,
            "fill_count": fill_count,
            "warning": None,
        }
    except Exception as exc:
        warning = redact_secret(
            f"{cid} DeepSeek failed ({_http_error_label(exc, ds_cfg['api_key'])}); "
            "falling back to deterministic ranking",
            ds_cfg["api_key"],
        )
        items = rank_column(raw_items, col_cfg, top_n, now, window_hours, note_max)
        return {
            "id": cid,
            "mode": "fallback",
            "items": items,
            "elapsed": time.perf_counter() - t0,
            "usage": {"prompt_tokens": None, "completion_tokens": None, "total_tokens": None},
            "llm_count": 0,
            "fill_count": len(items),
            "warning": warning,
        }


def format_tokens(usage: dict[str, int | None]) -> str:
    p, c, t = usage.get("prompt_tokens"), usage.get("completion_tokens"), usage.get("total_tokens")
    if p is None and c is None and t is None:
        return "tokens=-"
    return f"tokens={p if p is not None else '-'} / {c if c is not None else '-'} / {t if t is not None else '-'}"


def print_column_stats(stat: dict[str, Any]) -> None:
    if stat.get("mode") == "preserved":
        source = stat.get("source_file") or "-"
        print(
            f"  {stat['id']:<14} mode=preserved    "
            f"items={len(stat.get('items') or [])} source={source}"
        )
        return
    print(
        f"  {stat['id']:<14} mode={stat['mode']:<13} "
        f"elapsed={stat['elapsed']:.2f}s {format_tokens(stat['usage'])} "
        f"llm={stat['llm_count']} fill={stat['fill_count']}"
    )


def is_external_column(col: dict[str, Any]) -> bool:
    return str(col.get("source_mode") or "") == EXTERNAL_SOURCE_MODE


def enabled_columns(cfg: dict[str, Any]) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for col in cfg.get("columns") or []:
        if not isinstance(col, dict) or not col.get("id"):
            continue
        if col.get("enabled", True) is False:
            continue
        out.append(col)
    return out


def snapshot_column(payload: Any, cid: str) -> dict[str, Any] | None:
    if not isinstance(payload, dict):
        return None
    for col in payload.get("columns") or []:
        if isinstance(col, dict) and str(col.get("id") or "") == cid:
            return col
    return None


def load_snapshot(path: Path) -> dict[str, Any] | None:
    if not path.exists():
        return None
    try:
        payload = load_json(path)
    except Exception:
        return None
    return payload if isinstance(payload, dict) else None


def normalize_board_items(
    items: Any,
    top_n: int,
    *,
    require_https_prefix: bool = False,
) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    if not isinstance(items, list):
        return out
    for raw in items:
        if not isinstance(raw, dict):
            continue
        title = clean_text(raw.get("title"))
        href = str(raw.get("href") or raw.get("url") or "").strip()
        if require_https_prefix:
            if not href.startswith("https://"):
                continue
        else:
            href = norm_url(href)
        if not title or not valid_https(href):
            continue
        if not valid_http_url(href):
            continue
        note = clean_text(raw.get("note") or raw.get("snippet") or "")
        out.append({"rank": len(out) + 1, "title": title, "href": href, "note": note})
        if len(out) >= top_n:
            break
    return out


def preserved_column_result(
    col: dict[str, Any],
    data_dir: Path,
) -> dict[str, Any]:
    t0 = time.perf_counter()
    cid = str(col.get("id") or "")
    top_n = int(col.get("top_n") or 10)
    items: list[dict[str, Any]] = []
    source_file = ""

    latest = load_snapshot(data_dir / "latest.json")
    latest_col = snapshot_column(latest, cid) if latest else None
    latest_items = (latest_col or {}).get("items") if latest_col else None
    if isinstance(latest_items, list) and latest_items:
        items = normalize_board_items(latest_items, top_n)
        if items:
            source_file = "latest.json"

    if not items:
        dated: list[tuple[str, Path]] = []
        if data_dir.exists():
            for path in data_dir.glob("*.json"):
                match = DATED_JSON_RE.match(path.name)
                if match:
                    dated.append((match.group(1), path))
        dated.sort(key=lambda pair: pair[0], reverse=True)
        for _date, path in dated:
            payload = load_snapshot(path)
            found = snapshot_column(payload, cid) if payload else None
            if not found or found.get("status") != "ok":
                continue
            raw_items = found.get("items")
            if not isinstance(raw_items, list) or not raw_items:
                continue
            items = normalize_board_items(raw_items, top_n)
            if items:
                source_file = path.name
                break

    return {
        "id": cid,
        "mode": "preserved",
        "items": items,
        "elapsed": time.perf_counter() - t0,
        "usage": {"prompt_tokens": None, "completion_tokens": None, "total_tokens": None},
        "llm_count": 0,
        "fill_count": 0,
        "source_file": source_file,
        "warning": None,
    }


def parse_patch_payload(raw: Any) -> list[Any]:
    if isinstance(raw, list):
        return raw
    if isinstance(raw, dict) and isinstance(raw.get("items"), list):
        return raw["items"]
    raise ValueError("patch file must be a list of items or an object with an items array")


def invoke_build(data_dir: Path, date: str) -> None:
    cmd = [sys.executable, str(ROOT / "build.py")]
    if data_dir.resolve() == DEFAULT_DATA_DIR.resolve():
        cmd.extend(["--date", date])
    subprocess.check_call(cmd, cwd=str(ROOT))


def write_snapshot(
    data_dir: Path,
    date: str,
    payload: dict[str, Any],
    columns_cfg: dict[str, Any] | None = None,
) -> tuple[Path, Path]:
    if columns_cfg is not None:
        validate_snapshot(payload, columns_cfg)
    dated = data_dir / f"{date}.json"
    latest = data_dir / "latest.json"
    atomic_write_json(dated, payload)
    atomic_write_json(latest, payload)
    return dated, latest


def patch_column_main(args: argparse.Namespace, cfg: dict[str, Any], date: str) -> int:
    col_id = str(args.patch_column or "").strip()
    patch_path = Path(args.patch_file)
    if not col_id:
        print("missing --patch-column", file=sys.stderr)
        return 2
    if not patch_path.exists():
        print(f"patch file not found: {patch_path}", file=sys.stderr)
        return 2

    enabled = enabled_columns(cfg)
    col_cfg = next((c for c in enabled if str(c.get("id")) == col_id), None)
    if col_cfg is None:
        known = next(
            (
                c
                for c in (cfg.get("columns") or [])
                if isinstance(c, dict) and str(c.get("id") or "") == col_id
            ),
            None,
        )
        if known is None:
            print(f"unknown column id: {col_id}", file=sys.stderr)
            return 2
        print(f"column is disabled: {col_id}", file=sys.stderr)
        return 2

    try:
        patch_raw = load_json(patch_path)
        patch_items_raw = parse_patch_payload(patch_raw)
    except Exception as exc:
        print(f"invalid patch file: {exc}", file=sys.stderr)
        return 2

    top_n = int(col_cfg.get("top_n") or 10)
    items = normalize_board_items(patch_items_raw, top_n, require_https_prefix=True)
    patched = {
        "id": col_id,
        "title": col_cfg.get("label") or col_id,
        "status": "ok" if items else "empty",
        "items": items,
    }

    data_dir = Path(args.data_dir)
    dated_path = data_dir / f"{date}.json"
    latest_path = data_dir / "latest.json"
    base = load_snapshot(dated_path) or load_snapshot(latest_path) or {}
    existing_by_id = {
        str(c.get("id")): c
        for c in (base.get("columns") or [])
        if isinstance(c, dict) and c.get("id")
    }

    columns_out: list[dict[str, Any]] = []
    for col in enabled:
        cid = str(col["id"])
        if cid == col_id:
            columns_out.append(patched)
            continue
        prev = existing_by_id.get(cid)
        if isinstance(prev, dict):
            kept_items = prev.get("items") if isinstance(prev.get("items"), list) else []
            columns_out.append(
                {
                    "id": cid,
                    "title": prev.get("title") or col.get("label") or cid,
                    "status": prev.get("status") or ("ok" if kept_items else "empty"),
                    "items": kept_items,
                }
            )
        else:
            columns_out.append(
                {
                    "id": cid,
                    "title": col.get("label") or cid,
                    "status": "empty",
                    "items": [],
                }
            )

    footer = base.get("footer") if isinstance(base.get("footer"), list) and base.get("footer") else existing_footer(data_dir)
    payload = {
        "date": date,
        "timezone": "Asia/Shanghai",
        "updated_at": dt.datetime.now(BJ).replace(microsecond=0).isoformat(),
        "columns": columns_out,
        "footer": footer,
    }
    try:
        dated, latest = write_snapshot(data_dir, date, payload, cfg)
    except SnapshotValidationError as exc:
        print(f"snapshot validation failed: {exc}", file=sys.stderr)
        return 1
    print(
        f"patched {col_id} in {dated} and {latest} "
        f"({dated.stat().st_size} bytes) date={date} items={len(items)} status={patched['status']}"
    )
    if args.build:
        invoke_build(data_dir, date)
    return 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Generate the daily hotboard JSON snapshot (stdlib only).")
    ap.add_argument("--config", default=str(DEFAULT_CONFIG))
    ap.add_argument("--candidates", default=str(DEFAULT_CANDIDATES))
    ap.add_argument("--data-dir", default=str(DEFAULT_DATA_DIR))
    ap.add_argument("--date", default=None, help="YYYY-MM-DD in Asia/Shanghai (default: today)")
    ap.add_argument("--build", action="store_true", help="also invoke build.py after writing JSON")
    ap.add_argument("--patch-column", default=None, help="replace only this column id from --patch-file")
    ap.add_argument("--patch-file", default=None, help="JSON items for --patch-column")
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

    patch_column = (args.patch_column or "").strip() if args.patch_column else ""
    patch_file = (args.patch_file or "").strip() if args.patch_file else ""
    if patch_column or patch_file:
        if not patch_column or not patch_file:
            print("both --patch-column and --patch-file are required together", file=sys.stderr)
            return 2
        return patch_column_main(args, cfg, date)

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
    ds_cfg = load_deepseek_config()
    enabled_cols = enabled_columns(cfg)
    rank_cols = [col for col in enabled_cols if not is_external_column(col)]

    results_by_id: dict[str, dict[str, Any]] = {}
    if ds_cfg is None:
        for col in rank_cols:
            cid = str(col["id"])
            top_n = int(col.get("top_n") or 10)
            src_col = by_id.get(cid) or {}
            t0 = time.perf_counter()
            items = rank_column(
                src_col.get("items") or [],
                col,
                top_n,
                now,
                window_hours,
                note_max,
            )
            results_by_id[cid] = {
                "id": cid,
                "mode": "deterministic",
                "items": items,
                "elapsed": time.perf_counter() - t0,
                "usage": {"prompt_tokens": None, "completion_tokens": None, "total_tokens": None},
                "llm_count": 0,
                "fill_count": len(items),
                "warning": None,
            }
    elif rank_cols:
        workers = min(ds_cfg["workers"], max(1, len(rank_cols)))
        with cf.ThreadPoolExecutor(max_workers=workers) as pool:
            futs = {}
            for col in rank_cols:
                cid = str(col["id"])
                top_n = int(col.get("top_n") or 10)
                src_col = by_id.get(cid) or {}
                fut = pool.submit(
                    refine_column_deepseek,
                    src_col.get("items") or [],
                    col,
                    top_n,
                    now,
                    window_hours,
                    note_max,
                    ds_cfg,
                )
                futs[fut] = cid
            for fut in cf.as_completed(futs):
                cid = futs[fut]
                try:
                    results_by_id[cid] = fut.result()
                except Exception as exc:
                    # refine_column_deepseek already falls back; this is a last-resort guard.
                    col = next(c for c in rank_cols if str(c["id"]) == cid)
                    src_col = by_id.get(cid) or {}
                    items = rank_column(
                        src_col.get("items") or [],
                        col,
                        int(col.get("top_n") or 10),
                        now,
                        window_hours,
                        note_max,
                    )
                    results_by_id[cid] = {
                        "id": cid,
                        "mode": "fallback",
                        "items": items,
                        "elapsed": 0.0,
                        "usage": {
                            "prompt_tokens": None,
                            "completion_tokens": None,
                            "total_tokens": None,
                        },
                        "llm_count": 0,
                        "fill_count": len(items),
                        "warning": redact_secret(
                            f"{cid} DeepSeek worker failed ({type(exc).__name__}); "
                            "falling back to deterministic ranking",
                            ds_cfg["api_key"],
                        ),
                    }

    data_dir = Path(args.data_dir)
    for col in enabled_cols:
        if is_external_column(col):
            results_by_id[str(col["id"])] = preserved_column_result(col, data_dir)

    columns_out: list[dict[str, Any]] = []
    stats: list[dict[str, Any]] = []
    for col in enabled_cols:
        cid = str(col["id"])
        result = results_by_id[cid]
        items = result["items"]
        if result.get("mode") == "preserved":
            status = "ok" if items else "empty"
        else:
            status = "ok" if items else "error"
        columns_out.append(
            {
                "id": cid,
                "title": col.get("label") or cid,
                "status": status,
                "items": items,
            }
        )
        stats.append(result)

    payload = {
        "date": date,
        "timezone": "Asia/Shanghai",
        "updated_at": dt.datetime.now(BJ).replace(microsecond=0).isoformat(),
        "columns": columns_out,
        "footer": existing_footer(data_dir),
    }

    try:
        assert_rss_hrefs_from_candidates(columns_out, by_id, enabled_cols)
        dated, latest = write_snapshot(data_dir, date, payload, cfg)
    except SnapshotValidationError as exc:
        print(f"snapshot validation failed: {exc}", file=sys.stderr)
        return 1

    print(f"wrote {dated} and {latest} ({dated.stat().st_size} bytes) date={date}")
    for col, stat in zip(columns_out, stats):
        print(f"  {col['id']:<14} status={col['status']:<5} items={len(col['items'])}")
        if stat.get("warning"):
            print(f"WARNING: {stat['warning']}", file=sys.stderr)
        print_column_stats(stat)

    mode_counts = {"deepseek": 0, "fallback": 0, "deterministic": 0, "preserved": 0}
    token_total = 0
    token_known = False
    llm_total = 0
    fill_total = 0
    for stat in stats:
        mode_counts[stat["mode"]] = mode_counts.get(stat["mode"], 0) + 1
        llm_total += int(stat["llm_count"])
        fill_total += int(stat["fill_count"])
        tot = stat["usage"].get("total_tokens")
        if tot is not None:
            token_total += int(tot)
            token_known = True
    engine = "deepseek" if ds_cfg is not None else "deterministic"
    token_part = f" tokens_total={token_total}" if token_known else ""
    print(
        f"summary engine={engine} columns={len(stats)} "
        f"deepseek={mode_counts.get('deepseek', 0)} "
        f"fallback={mode_counts.get('fallback', 0)} "
        f"deterministic={mode_counts.get('deterministic', 0)} "
        f"preserved={mode_counts.get('preserved', 0)} "
        f"llm_items={llm_total} fill_items={fill_total}{token_part}"
    )

    if args.build:
        invoke_build(data_dir, date)
    return 0


if __name__ == "__main__":
    sys.exit(main())
