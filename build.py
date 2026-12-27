#!/usr/bin/env python3
"""Build static index.html from a daily JSON snapshot. No network I/O."""

from __future__ import annotations

import argparse
import html
import json
import re
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

ROOT = Path(__file__).resolve().parent
DATA_DIR = ROOT / "data"
OUT = ROOT / "index.html"

# Canonical 11-source layout (2026-12-20): (id, title, rail/badge short label), display order.
CANONICAL_COLUMNS: list[tuple[str, str, str]] = [
    ("us_stocks", "美股", "美股"),
    ("a_shares", "A 股", "A股"),
    ("hk_cn_adr", "港股 · 中概", "港股中概"),
    ("jp_kr_stocks", "日韩股市", "日韩"),
    ("x_ai", "X · AI", "AI"),
    ("hard_tech", "硬科技 · 芯片/机器人", "硬科技"),
    ("central_banks", "央行 · 财政", "央行"),
    ("fx_bonds", "汇率 · 债市", "汇债"),
    ("commodities", "商品 · 期货", "商品"),
    ("geopolitics", "地缘政治", "地缘"),
    ("polymarket", "Polymarket", "Polymarket"),
]
CANONICAL_IDS = [c[0] for c in CANONICAL_COLUMNS]
CANONICAL_TITLES = {c[0]: c[1] for c in CANONICAL_COLUMNS}
RAIL_LABELS = {c[0]: c[2] for c in CANONICAL_COLUMNS}
EMPTY_SUB_DEFAULT = "每日 07:00 更新，首次抓取后自动展示"
EMPTY_SUB_ERROR = "本次抓取异常，稍后或次日 07:00 重试"

# Single source of truth for per-column Top N (and fetcher limits): columns_config.json
CONFIG_PATH = ROOT / "columns_config.json"
DEFAULT_TOP_N = 10
ALLOWED_URL_SCHEMES = frozenset({"http", "https"})
# Meta CSP cannot enforce frame-ancestors; omit it so browsers stay console-clean.
CSP_META = (
    "default-src 'none'; style-src 'unsafe-inline'; script-src 'unsafe-inline'; "
    "img-src 'self' data:; font-src 'self' data:; connect-src 'none'; "
    "base-uri 'none'; form-action 'none'"
)
_SAFE_FRAGMENT_RE = re.compile(r"^[A-Za-z][A-Za-z0-9_-]*$")


def load_columns_config() -> dict[str, dict[str, Any]]:
    """Return {column_id: config_entry} from columns_config.json ({} if missing/invalid)."""
    try:
        cfg = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
    except Exception:
        return {}
    out: dict[str, dict[str, Any]] = {}
    for c in cfg.get("columns") or []:
        if isinstance(c, dict) and c.get("id"):
            out[str(c["id"])] = c
    return out


COLUMNS_CONFIG = load_columns_config()


def column_top_n(col_id: str) -> int:
    entry = COLUMNS_CONFIG.get(str(col_id) or "")
    try:
        n = int((entry or {}).get("top_n", DEFAULT_TOP_N))
    except (TypeError, ValueError):
        n = DEFAULT_TOP_N
    return n if n > 0 else DEFAULT_TOP_N


def is_column_enabled(col_id: str) -> bool:
    """Return whether a column should be fetched/rendered (default True if unspecified)."""
    entry = COLUMNS_CONFIG.get(str(col_id) or "")
    if not entry:
        return True
    return bool(entry.get("enabled", True))


def enabled_canonical_ids() -> list[str]:
    return [cid for cid in CANONICAL_IDS if is_column_enabled(cid)]


def subtitle_text(columns: list[dict[str, Any]]) -> str:
    """Header subtitle generated from the distinct top_n values of rendered columns.

    all equal  -> "每个源 Top N"
    mixed      -> "核心源 Top A / 精简源 Top B" (distinct values, descending)
    """
    vals = sorted({column_top_n(str(c.get("id") or "")) for c in columns}, reverse=True)
    if not vals:
        vals = [DEFAULT_TOP_N]
    if len(vals) == 1:
        head = f"每个源 Top {vals[0]}"
    else:
        head = f"核心源 Top {vals[0]} / " + " / ".join(f"精简源 Top {v}" for v in vals[1:])
    return head


def normalize_columns(columns: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Return columns in render order.

    Disabled columns (`enabled: false` in columns_config.json) are dropped from
    both the snapshot input and the canonical missing-column fallbacks, so a
    hidden id such as x_ai never produces an empty/dashed card.

    - If every enabled canonical id is present, keep the given order as-is.
    - Otherwise (legacy 7-source snapshots, partial data) merge into the
      canonical enabled-column order; missing enabled canonical columns become
      status "empty" cards (rendered as the dashed empty state).
    - Unknown / future ids beyond the canonical set are preserved and appended
      after the canonical columns when they are enabled (or unspecified).
    """
    cols = [
        c for c in (columns or [])
        if isinstance(c, dict) and is_column_enabled(str(c.get("id") or ""))
    ]
    canonical_ids = enabled_canonical_ids()
    by_id: dict[str, dict[str, Any]] = {}
    extras: list[dict[str, Any]] = []
    for c in cols:
        cid = str(c.get("id") or "")
        if cid in CANONICAL_IDS and cid not in by_id:
            by_id[cid] = c
        else:
            extras.append(c)
    if all(cid in by_id for cid in canonical_ids):
        return cols
    merged: list[dict[str, Any]] = []
    for cid in canonical_ids:
        if cid in by_id:
            merged.append(by_id[cid])
        else:
            merged.append(
                {
                    "id": cid,
                    "title": CANONICAL_TITLES[cid],
                    "status": "empty",
                    "items": [],
                }
            )
    extras = [c for c in extras if is_column_enabled(str(c.get("id") or ""))]
    return merged + extras


def safe_http_url(raw: Any) -> str | None:
    """Return a stripped http(s) URL, or None if the value is not a safe link target."""
    if raw is None:
        return None
    url = str(raw).strip()
    if not url or any(ch.isspace() for ch in url):
        return None
    if url.startswith("//") or "\\" in url:
        return None
    try:
        parts = urlsplit(url)
    except Exception:
        return None
    scheme = (parts.scheme or "").lower()
    if scheme not in ALLOWED_URL_SCHEMES:
        return None
    if not parts.netloc or parts.username is not None or parts.password is not None:
        return None
    host = parts.hostname or ""
    if not host or host.startswith(".") or ".." in host:
        return None
    return url


def safe_fragment_id(raw: Any) -> str:
    cid = str(raw or "").strip()
    if _SAFE_FRAGMENT_RE.fullmatch(cid):
        return cid
    return ""


def load_data(date: str | None) -> dict[str, Any]:
    if date:
        path = DATA_DIR / f"{date}.json"
    else:
        path = DATA_DIR / "latest.json"
    if not path.exists():
        raise SystemExit(f"data file not found: {path}")
    with path.open(encoding="utf-8") as f:
        return json.load(f)


BEIJING_TZ = timezone(timedelta(hours=8))


def format_beijing_chip(data: dict[str, Any]) -> str:
    """Prefer updated_at; fall back to date + 07:00. Always render Asia/Shanghai."""
    raw = data.get("updated_at") or ""
    try:
        # Support Z and +08:00
        dt = datetime.fromisoformat(raw.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=BEIJING_TZ)
        local = dt.astimezone(BEIJING_TZ)
        stamp = local.strftime("%Y-%m-%d %H:%M")
        return f"北京时间 {stamp} 更新"
    except Exception:
        date = data.get("date") or "—"
        return f"北京时间 {date} 约 07:00 更新"


def render_items(col: dict[str, Any]) -> str:
    status = (col.get("status") or "ok").lower()
    items = col.get("items") or []
    if status != "ok" or not items:
        sub = EMPTY_SUB_ERROR if status == "error" else EMPTY_SUB_DEFAULT
        return (
            '<div class="empty-state">'
            '<p class="empty-main">暂无更新</p>'
            f'<p class="empty-sub">{sub}</p>'
            "</div>"
        )

    parts: list[str] = ["<ol>"]
    top_n = column_top_n(str(col.get("id") or ""))
    for it in sorted(items, key=lambda x: int(x.get("rank") or 0))[:top_n]:
        rank = int(it.get("rank") or 0)
        title = html.escape(str(it.get("title") or ""))
        safe_href = safe_http_url(it.get("href"))
        note = html.escape(str(it.get("note") or ""))
        top_rank_cls = f" top rank-{rank}" if 1 <= rank <= 3 else ""
        row_top_cls = " is-top" if 1 <= rank <= 3 else ""
        note_html = f"<p>{note}</p>" if note else ""
        inner = (
            f'<span class="rank{top_rank_cls}">{rank}</span>'
            f'<div class="body">'
            f'<span class="item-title">{title}</span>'
            f"{note_html}"
            f"</div>"
        )
        if safe_href:
            href = html.escape(safe_href, quote=True)
            row = (
                f'<a class="row-link{row_top_cls}" href="{href}" '
                f'target="_blank" rel="noopener noreferrer">{inner}</a>'
            )
        else:
            row = f'<div class="row-link{row_top_cls}">{inner}</div>'
        parts.append(f"      <li>\n        {row}\n      </li>")
    parts.append("      </ol>")
    return "\n".join(parts)


def render_columns(columns: list[dict[str, Any]]) -> str:
    blocks: list[str] = []
    for col in columns:
        raw_id = safe_fragment_id(col.get("id"))
        cid = html.escape(raw_id, quote=True)
        title = html.escape(str(col.get("title") or col.get("id") or "—"))
        id_attr = f' id="{cid}"' if cid else ""
        body = render_items(col)
        is_empty = (col.get("status") or "ok").lower() != "ok" or not (col.get("items") or [])
        card_cls = "card is-empty" if is_empty else "card"
        badge_html = (
            '<span class="badge badge-empty">待更新</span>'
            if is_empty
            else f'<span class="badge">TOP {column_top_n(str(col.get("id") or ""))}</span>'
        )
        blocks.append(
            f"""    <section class="{card_cls}"{id_attr}>
      <div class="card-head">
        <h2>{title}</h2>
        {badge_html}
      </div>
{body}
    </section>"""
        )
    return "\n".join(blocks)


def render_source_rail(columns: list[dict[str, Any]]) -> str:
    links: list[str] = []
    for col in columns:
        cid = safe_fragment_id(col.get("id"))
        if not cid:
            continue
        label = RAIL_LABELS.get(cid) or str(col.get("title") or cid)
        href = html.escape(cid, quote=True)
        text = html.escape(label)
        links.append(f'    <a href="#{href}">{text}</a>')
    inner = "\n".join(links)
    return (
        f'  <nav class="source-rail" aria-label="{len(links)} 个来源">\n'
        + inner
        + "\n  </nav>"
    )


def render_sources_chip(columns: list[dict[str, Any]]) -> str:
    """Dynamic count badge shown on all viewports, e.g. <b>11 源</b>."""
    return f"<b>{len(columns)} 源</b>"


def render_footer_links(footer: list[dict[str, Any]]) -> str:
    parts: list[str] = []
    for link in footer:
        name = html.escape(str(link.get("name") or ""))
        sub = html.escape(str(link.get("sub") or ""))
        inner = (
            f'<span class="ext-name">{name}</span>'
            f'<span class="ext-sub">{sub}</span>'
        )
        safe_href = safe_http_url(link.get("href"))
        if safe_href:
            href = html.escape(safe_href, quote=True)
            parts.append(
                f'      <a class="ext" href="{href}" target="_blank" rel="noopener noreferrer">'
                f"{inner}</a>"
            )
        else:
            parts.append(f'      <div class="ext">{inner}</div>')
    return "\n".join(parts)


CSS = """
  :root {
    --surface-0: #070A12;
    --surface-recessed: #0A0E18;
    --surface-1: linear-gradient(180deg, #171E2E 0%, #111725 100%);
    --surface-1-muted: #0E1320;
    --surface-2: #1E273B;
    --surface-2-hover: #243047;
    --bg0: var(--surface-0);
    --bg1: #0B101C;
    --card-border: rgba(155, 180, 225, 0.11);
    --btn-border: rgba(155, 180, 225, 0.16);
    --text: #eef2ff;
    --text-top: #F4F7FF;
    --text-row: #D6DFF0;
    --muted: #9aa6bf;
    --accent: #8ab4ff;
    --accent2: #6ee7c5;
    --rank: #8593B0;
    --shadow-s:
      inset 0 1px 0 rgba(255, 255, 255, 0.14),
      0 1px 2px rgba(0, 0, 0, 0.48),
      0 3px 8px rgba(0, 0, 0, 0.24);
    --shadow-m:
      inset 0 1px 0 rgba(255, 255, 255, 0.13),
      inset 0 1px 2px rgba(173, 205, 255, 0.06),
      0 2px 4px rgba(0, 0, 0, 0.55),
      0 10px 24px rgba(0, 0, 0, 0.36);
    --shadow-m-hover:
      inset 0 1px 0 rgba(255, 255, 255, 0.18),
      0 4px 8px rgba(0, 0, 0, 0.55),
      0 14px 28px rgba(0, 0, 0, 0.42);
    --shadow-inset:
      inset 0 2px 6px rgba(0, 0, 0, 0.52),
      inset 0 -1px 0 rgba(255, 255, 255, 0.05);
    --page-pad-x: 16px;
    --page-max: 1560px;
    --rail-height: 56px;
    --sticky-offset: calc(var(--rail-height) + env(safe-area-inset-top, 0px));
  }
  * { box-sizing: border-box; }
  html {
    -webkit-text-size-adjust: 100%;
    color-scheme: dark;
    background-color: var(--surface-0);
  }
  body {
    margin: 0;
    min-height: 100vh;
    min-height: 100dvh;
    font-family: "SF Pro Display", -apple-system, BlinkMacSystemFont, "Segoe UI", "PingFang SC", "Noto Sans SC", sans-serif;
    color: var(--text);
    background-color: var(--surface-0);
    background-image:
      radial-gradient(1100px 460px at 14% -12%, rgba(90,130,255,0.14), transparent 55%),
      radial-gradient(850px 400px at 88% -8%, rgba(110,231,197,0.07), transparent 50%),
      linear-gradient(180deg, var(--bg1) 0%, var(--surface-0) 260px, var(--surface-0) 100%);
    line-height: 1.5;
    -webkit-font-smoothing: antialiased;
  }
  header {
    max-width: var(--page-max);
    margin: 0 auto;
    padding: 24px max(var(--page-pad-x), env(safe-area-inset-right, 0px)) 12px max(var(--page-pad-x), env(safe-area-inset-left, 0px));
    border-bottom: 1px solid rgba(155, 180, 225, 0.10);
  }
  .eyebrow {
    display: inline-flex;
    align-items: center;
    gap: 8px;
    padding: 5px 10px;
    border-radius: 999px;
    border: 1px solid rgba(138,180,255,0.28);
    background: rgba(138,180,255,0.08);
    color: var(--accent);
    font-size: 12px;
    letter-spacing: 0.04em;
  }
  h1 {
    margin: 14px 0 8px;
    font-size: 1.375rem;
    font-weight: 700;
    letter-spacing: -0.02em;
  }
  .sub {
    margin: 0;
    color: var(--muted);
    font-size: 0.875rem;
    font-weight: 400;
  }
  .sub-scroll { display: none; }
  .meta {
    display: flex;
    flex-wrap: wrap;
    gap: 10px;
    margin-top: 16px;
  }
  .chip {
    padding: 6px 11px;
    border-radius: 10px;
    background: var(--surface-2);
    border: 1px solid rgba(155, 180, 225, 0.14);
    box-shadow: var(--shadow-s);
    color: var(--muted);
    font-size: 12.5px;
    font-weight: 400;
  }
  .chip b { color: var(--text); font-weight: 600; }
  .chip-count {
    display: inline-flex;
    align-items: center;
    background: linear-gradient(180deg, rgba(138,180,255,0.18), rgba(138,180,255,0.09));
    border-color: rgba(138,180,255,0.28);
    box-shadow: var(--shadow-s);
    color: var(--text-top);
  }
  .chip-count b { color: var(--text-top); }
  .source-rail {
    position: sticky;
    top: env(safe-area-inset-top, 0px);
    z-index: 20;
    display: flex;
    flex-wrap: nowrap;
    align-items: center;
    gap: 8px;
    width: 100%;
    max-width: 100vw;
    min-width: 0;
    height: var(--rail-height);
    padding-left: max(var(--page-pad-x), env(safe-area-inset-left, 0px));
    padding-right: max(var(--page-pad-x), env(safe-area-inset-right, 0px));
    background: rgba(10, 14, 24, 0.94);
    backdrop-filter: blur(10px);
    border-bottom: 1px solid rgba(155, 180, 225, 0.10);
    box-shadow: 0 4px 14px rgba(0, 0, 0, 0.38);
    overflow-x: auto;
    overflow-y: hidden;
    scroll-snap-type: x proximity;
    overscroll-behavior-x: contain;
    -webkit-overflow-scrolling: touch;
    scrollbar-width: none;
  }
  .source-rail::-webkit-scrollbar { display: none; }
  .source-rail a {
    flex: 0 0 auto;
    display: inline-flex;
    align-items: center;
    justify-content: center;
    min-height: 44px;
    padding: 0 12px;
    border-radius: 999px;
    color: var(--text);
    text-decoration: none;
    font-size: 0.8125rem;
    font-weight: 600;
    background: var(--surface-2);
    border: 1px solid rgba(155, 180, 225, 0.14);
    box-shadow: var(--shadow-s);
    scroll-snap-align: start;
    touch-action: manipulation;
    -webkit-tap-highlight-color: rgba(138,180,255,0.22);
  }
  .source-rail a:active { background: var(--surface-2-hover); }
  .source-rail a:focus-visible,
  .row-link:focus-visible,
  .ext:focus-visible {
    outline: 2px solid var(--accent);
    outline-offset: 2px;
  }
  main {
    max-width: var(--page-max);
    margin: 0 auto;
    padding: 12px max(var(--page-pad-x), env(safe-area-inset-right, 0px)) 28px max(var(--page-pad-x), env(safe-area-inset-left, 0px));
    display: grid;
    grid-template-columns: 1fr;
    gap: 12px;
  }
  .card {
    background: var(--surface-1);
    border: 1px solid var(--card-border);
    border-radius: 18px;
    padding: 14px 14px 10px;
    box-shadow: var(--shadow-m);
    transition: border-color .15s ease, box-shadow .15s ease;
    display: flex;
    flex-direction: column;
    height: auto;
    min-width: 0;
    scroll-margin-top: calc(var(--rail-height) + env(safe-area-inset-top, 0px) + 8px);
  }
  .card.is-empty {
    background: var(--surface-1-muted);
    border-color: rgba(155, 180, 225, 0.08);
    box-shadow:
      inset 0 1px 0 rgba(255, 255, 255, 0.05),
      0 2px 8px rgba(0, 0, 0, 0.28);
  }
  .card.is-empty .card-head h2 {
    color: rgba(238, 242, 255, 0.72);
  }
  .card:target {
    border-color: rgba(138, 180, 255, 0.45);
    box-shadow:
      0 0 0 1px rgba(138,180,255,0.45),
      var(--shadow-m);
  }
  .card-head {
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: 10px;
    margin-bottom: 8px;
    padding-bottom: 10px;
    border-bottom: 1px solid rgba(155, 180, 225, 0.12);
    box-shadow: 0 1px 0 rgba(0, 0, 0, 0.35);
    flex-shrink: 0;
  }
  .card-head h2 {
    margin: 0;
    font-size: 1.0625rem;
    font-weight: 600;
    color: var(--text);
  }
  .badge {
    font-size: 11px;
    font-weight: 600;
    letter-spacing: 0.06em;
    color: var(--accent2);
    background: rgba(110,231,197,0.1);
    border: 1px solid rgba(110,231,197,0.25);
    border-radius: 999px;
    padding: 3px 8px;
    flex-shrink: 0;
  }
  ol {
    list-style: none;
    margin: 0;
    padding: 0;
    overflow: visible;
    flex: none;
    min-height: 0;
  }
  ol::-webkit-scrollbar { width: 6px; }
  ol::-webkit-scrollbar-thumb {
    background: rgba(148, 168, 205, 0.22);
    border-radius: 8px;
  }
  ol::-webkit-scrollbar-thumb:hover {
    background: rgba(148, 168, 205, 0.38);
  }
  ol::-webkit-scrollbar-track { background: transparent; }
  li { margin: 0; padding: 0; }
  li + li .row-link {
    border-top: 1px solid rgba(155, 180, 225, 0.05);
  }
  li, .row-link, .body, .item-title { min-width: 0; }
  .body { overflow: hidden; }
  .row-link {
    display: grid;
    grid-template-columns: 26px 1fr;
    gap: 10px;
    align-items: start;
    padding: 10px 8px;
    border-radius: 10px;
    min-height: 48px;
    width: 100%;
    text-decoration: none;
    color: inherit;
    touch-action: manipulation;
    -webkit-tap-highlight-color: rgba(138,180,255,0.22);
  }
  .row-link:active { background: rgba(138, 180, 255, 0.08); }
  .rank {
    width: 24px; height: 24px;
    border-radius: 7px;
    display: grid; place-items: center;
    font-size: 12px; font-weight: 700;
    color: var(--rank);
    background: var(--surface-recessed);
    box-shadow: var(--shadow-inset);
    border: 1px solid rgba(155, 180, 225, 0.08);
    margin-top: 1px;
  }
  .rank.top {
    border: none;
    color: #1A1206;
    background: linear-gradient(180deg, #E8C082 0%, #C68B42 100%);
    box-shadow: var(--shadow-s);
  }
  .rank.rank-1 {
    color: #1A1206;
    background: linear-gradient(180deg, #FFE09E 0%, #F5A63B 100%);
    box-shadow: var(--shadow-s), 0 0 10px rgba(245, 166, 59, 0.22);
  }
  .rank.rank-2 {
    color: #1A1206;
    background: linear-gradient(180deg, #E8C082 0%, #C68B42 100%);
    box-shadow: var(--shadow-s);
  }
  .rank.rank-3 {
    color: #16100A;
    background: linear-gradient(180deg, #C8A27A 0%, #9A6F46 100%);
    box-shadow: var(--shadow-s);
  }
  .item-title {
    color: var(--text-row);
    font-size: 0.9375rem;
    line-height: 1.42;
    font-weight: 500;
    display: -webkit-box;
    -webkit-line-clamp: 2;
    -webkit-box-orient: vertical;
    overflow: hidden;
    overflow-wrap: break-word;
  }
  .row-link.is-top .item-title {
    color: var(--text-top);
    font-weight: 600;
  }
  .body p {
    margin: 3px 0 0;
    color: var(--muted);
    font-size: 0.8125rem;
    line-height: 1.38;
    font-weight: 400;
    white-space: nowrap;
    overflow: hidden;
    text-overflow: ellipsis;
  }
  .badge.badge-empty {
    color: var(--muted);
    background: rgba(154,166,191,0.12);
    border-color: rgba(154,166,191,0.22);
  }
  .empty-state {
    flex: 1;
    display: flex;
    flex-direction: column;
    align-items: center;
    justify-content: center;
    gap: 6px;
    margin: 4px 0;
    padding: 16px;
    min-height: 120px;
    border: 1px dashed rgba(155, 180, 225, 0.18);
    border-radius: 10px;
    background: var(--surface-recessed);
    box-shadow: var(--shadow-inset);
    text-align: center;
  }
  .empty-state p { margin: 0; }
  .empty-main {
    font-size: 0.875rem;
    color: rgba(238,242,255,0.78);
  }
  .empty-sub {
    font-size: 0.8125rem;
    color: var(--muted);
  }
  .links {
    max-width: var(--page-max);
    margin: 0 auto;
    padding: 4px max(var(--page-pad-x), env(safe-area-inset-right, 0px)) 40px max(var(--page-pad-x), env(safe-area-inset-left, 0px));
  }
  .links h3 {
    margin: 0 0 12px;
    font-size: 1rem;
    font-weight: 600;
  }
  .link-row {
    display: grid;
    grid-template-columns: 1fr;
    gap: 12px;
  }
  .ext {
    display: flex;
    flex-direction: column;
    justify-content: center;
    gap: 4px;
    text-decoration: none;
    padding: 16px 16px;
    min-height: 48px;
    border-radius: 14px;
    background: var(--surface-1);
    border: 1px solid var(--card-border);
    box-shadow: var(--shadow-s);
    transition: border-color .15s ease, box-shadow .15s ease, transform .15s ease;
    touch-action: manipulation;
    -webkit-tap-highlight-color: rgba(138,180,255,0.22);
  }
  .ext-name { color: var(--text); font-weight: 600; }
  .ext-sub { color: var(--muted); font-size: 0.8rem; font-weight: 400; }
  footer {
    max-width: var(--page-max);
    margin: 0 auto;
    padding: 0 max(var(--page-pad-x), env(safe-area-inset-right, 0px)) max(48px, env(safe-area-inset-bottom, 0px)) max(var(--page-pad-x), env(safe-area-inset-left, 0px));
    color: var(--muted);
    font-size: 0.75rem;
    font-weight: 400;
  }

  /* Tablet / mid (640px - 1199px): 2 columns, source rail kept for 11-source jumps. */
  @media (min-width: 640px) {
    :root { --page-pad-x: 24px; }
    header { padding-top: 28px; padding-bottom: 16px; }
    h1 { font-size: 1.5rem; }
    .sub { font-size: 0.9375rem; }
    .sub-scroll { display: inline; }
    main {
      grid-template-columns: repeat(2, minmax(0, 1fr));
      gap: 14px;
    }
    .card {
      height: 440px;
      border-radius: 14px;
      padding: 12px 12px 8px;
    }
    .card-head {
      padding-bottom: 8px;
      margin-bottom: 6px;
    }
    .card-head h2 {
      font-size: 1rem;
      white-space: nowrap;
      overflow: hidden;
      text-overflow: ellipsis;
      min-width: 0;
    }
    .badge { font-size: 10.5px; padding: 2px 7px; }
    ol {
      padding: 0 4px 4px 0;
      overflow-x: hidden;
      overflow-y: auto;
      flex: 1;
      min-height: 0;
      scrollbar-width: thin;
      scrollbar-color: rgba(148, 168, 205, 0.24) transparent;
      overscroll-behavior: contain;
      -webkit-overflow-scrolling: touch;
    }
    .row-link {
      grid-template-columns: 26px 1fr;
      gap: 9px;
      padding: 8px 6px;
      min-height: 44px;
      border-radius: 8px;
    }
    .item-title { font-size: 0.90625rem; line-height: 1.42; }
    .body p { font-size: 0.8125rem; line-height: 1.38; margin-top: 3px; }
    .link-row { grid-template-columns: repeat(2, minmax(0, 1fr)); }
    footer { font-size: 0.8rem; }
  }

  @media (min-width: 1024px) {
    h1 { font-size: clamp(1.6rem, 2.4vw, 2.1rem); }
    .sub { font-size: 0.95rem; }
  }

  /* Desktop standard (1200px - 1439px): 3 equal columns (11 cards = 3 + 3 + 3 + 2). */
  @media (min-width: 1200px) {
    header { padding-top: 20px; padding-bottom: 12px; }
    h1 { margin: 8px 0 6px; }
    .meta { margin-top: 10px; }
    .source-rail { display: none; }
    main {
      grid-template-columns: repeat(3, minmax(0, 1fr));
      gap: 14px;
    }
    .link-row { grid-template-columns: repeat(4, minmax(0, 1fr)); }
  }

  /* Desktop wide (>= 1440px): 4 equal columns (11 cards = 4 + 4 + 3). */
  @media (min-width: 1440px) {
    main {
      grid-template-columns: repeat(4, minmax(0, 1fr));
    }
  }

  @media (max-width: 1199.98px) and (max-height: 500px) and (orientation: landscape) {
    .eyebrow, .sub { display: none; }
    header {
      display: flex;
      flex-wrap: wrap;
      align-items: baseline;
      gap: 8px 16px;
      padding-top: 8px;
      padding-bottom: 8px;
    }
    h1 { margin: 0; font-size: 1.125rem; }
    .meta { margin-top: 0; }
    .card {
      height: 440px;
      height: min(440px, calc(100vh - var(--sticky-offset) - env(safe-area-inset-bottom, 0px) - 24px));
      height: min(440px, calc(100dvh - var(--sticky-offset) - env(safe-area-inset-bottom, 0px) - 24px));
    }
    ol {
      padding: 0 4px 4px 0;
      overflow-x: hidden;
      overflow-y: auto;
      flex: 1;
      min-height: 0;
      overscroll-behavior: contain;
      -webkit-overflow-scrolling: touch;
      scrollbar-width: thin;
      scrollbar-color: rgba(148, 168, 205, 0.24) transparent;
    }
  }

  @media (hover: hover) and (pointer: fine) {
    .card:not(.is-empty):hover {
      border-color: rgba(138, 180, 255, 0.26);
      box-shadow: var(--shadow-m-hover);
    }
    .row-link:hover {
      background: rgba(138, 180, 255, 0.08);
      box-shadow: inset 0 1px 0 rgba(255, 255, 255, 0.06);
    }
    .row-link:hover .item-title {
      color: var(--accent);
      text-decoration: underline;
      text-underline-offset: 3px;
    }
    .ext:hover {
      border-color: rgba(138, 180, 255, 0.35);
      box-shadow: var(--shadow-m);
      transform: translateY(-1px);
    }
    .source-rail a:hover { background: var(--surface-2-hover); }
  }

  @media (prefers-reduced-motion: reduce) {
    .card, .ext { transition: none; }
    .ext:hover { transform: none; }
  }

  /* ===== Manual column reorder (REORDER_SPEC) ===== */
  .header-top {
    display: flex;
    align-items: flex-start;
    justify-content: space-between;
    gap: 16px;
    width: 100%;
  }
  .header-titles { min-width: 0; flex: 1 1 auto; }
  .header-actions {
    display: inline-flex;
    align-items: center;
    gap: 8px;
    flex-shrink: 0;
  }
  .btn-theme {
    flex: 0 0 auto;
    display: inline-flex;
    align-items: center;
    gap: 6px;
    height: 36px;
    padding: 0 11px;
    margin: 0;
    border-radius: 10px;
    background: var(--surface-2);
    box-shadow: var(--shadow-s);
    border: 1px solid var(--btn-border);
    color: var(--text);
    font: inherit;
    font-size: 13px;
    font-weight: 500;
    line-height: 1;
    white-space: nowrap;
    cursor: pointer;
    touch-action: manipulation;
    -webkit-tap-highlight-color: rgba(138,180,255,0.22);
    transition: background .15s ease, border-color .15s ease;
  }
  .btn-theme:hover {
    background: var(--surface-2-hover);
    border-color: rgba(138, 180, 255, 0.35);
  }
  .btn-theme:focus-visible {
    outline: 2px solid var(--accent);
    outline-offset: 2px;
  }
  .btn-theme svg { width: 15px; height: 15px; flex: 0 0 auto; color: var(--accent); }
  .btn-theme-moon { display: none; }
  .btn-theme-label-light { display: none; }
  html[data-theme="light"] .btn-theme-sun { display: none; }
  html[data-theme="light"] .btn-theme-moon { display: block; }
  html[data-theme="light"] .btn-theme-label-dark { display: none; }
  html[data-theme="light"] .btn-theme-label-light { display: inline; }
  .btn-reorder {
    flex: 0 0 auto;
    display: inline-flex;
    align-items: center;
    gap: 6px;
    height: 36px;
    padding: 0 12px;
    margin: 0;
    border-radius: 10px;
    background: var(--surface-2);
    box-shadow: var(--shadow-s);
    border: 1px solid var(--btn-border);
    color: var(--text);
    font: inherit;
    font-size: 13px;
    font-weight: 500;
    line-height: 1;
    white-space: nowrap;
    cursor: pointer;
    touch-action: manipulation;
    -webkit-tap-highlight-color: rgba(138,180,255,0.22);
    transition: background .15s ease, border-color .15s ease;
  }
  .btn-reorder:hover {
    background: var(--surface-2-hover);
    border-color: rgba(138, 180, 255, 0.35);
  }
  .btn-reorder:focus-visible,
  .reorder-close:focus-visible,
  .reorder-move:focus-visible,
  .reorder-reset:focus-visible {
    outline: 2px solid var(--accent);
    outline-offset: 2px;
  }
  .btn-reorder svg { width: 14px; height: 14px; flex: 0 0 auto; color: var(--accent); }
  .btn-reorder-label-short { display: none; }
  .reorder-dot {
    display: none;
    width: 6px;
    height: 6px;
    border-radius: 50%;
    background: var(--accent);
    box-shadow: 0 0 6px rgba(138, 180, 255, 0.55);
    flex: 0 0 auto;
  }
  .btn-reorder.is-custom .reorder-dot { display: inline-block; }
  @media (max-width: 639.98px) {
    .header-actions { margin-top: -2px; }
    .btn-reorder { min-height: 40px; height: 40px; }
    .btn-theme {
      width: 40px;
      height: 40px;
      padding: 0;
      justify-content: center;
    }
    .btn-theme-label,
    html[data-theme="light"] .btn-theme-label-light,
    html[data-theme="light"] .btn-theme-label-dark { display: none; }
  }
  @media (max-width: 359.98px) {
    .btn-reorder-label { display: none; }
    .btn-reorder-label-short { display: inline; }
    .header-top { gap: 10px; }
  }

  .reorder-backdrop {
    position: fixed;
    inset: 0;
    z-index: 60;
    background: rgba(4, 7, 13, 0.55);
    opacity: 0;
    transition: opacity .2s ease;
  }
  .reorder-backdrop.is-open { opacity: 1; }
  .reorder-drawer {
    position: fixed;
    z-index: 61;
    top: 0;
    right: 0;
    width: 360px;
    max-width: 92vw;
    height: 100vh;
    height: 100dvh;
    display: flex;
    flex-direction: column;
    background: #111725;
    box-shadow: var(--shadow-m);
    border-left: 1px solid rgba(155, 180, 225, 0.16);
    color: var(--text);
    transform: translateX(100%);
    visibility: hidden;
    transition: transform .22s ease, visibility 0s linear .22s;
  }
  .reorder-drawer.is-open {
    transform: translateX(0);
    visibility: visible;
    transition: transform .22s ease, visibility 0s;
  }
  .reorder-backdrop[hidden], .reorder-drawer[hidden], #reorder-drawer[hidden] { display: none; }
  .reorder-head {
    display: flex;
    align-items: flex-start;
    justify-content: space-between;
    gap: 12px;
    padding: 18px 16px 14px;
    border-bottom: 1px solid rgba(155, 180, 225, 0.10);
    flex: 0 0 auto;
  }
  .reorder-head h2 {
    margin: 0;
    font-size: 1.0625rem;
    font-weight: 600;
  }
  .reorder-head p {
    margin: 4px 0 0;
    font-size: 0.8125rem;
    color: var(--muted);
  }
  .reorder-close {
    flex: 0 0 auto;
    width: 32px;
    height: 32px;
    border-radius: 8px;
    border: 1px solid rgba(155, 180, 225, 0.14);
    background: var(--surface-2);
    box-shadow: var(--shadow-s);
    color: var(--text);
    font-size: 20px;
    line-height: 1;
    cursor: pointer;
    display: grid;
    place-items: center;
  }
  .reorder-close:hover { background: var(--surface-2-hover); }
  .reorder-list {
    list-style: none;
    margin: 0;
    padding: 12px 16px;
    display: flex;
    flex-direction: column;
    gap: 8px;
    overflow-y: auto;
    overscroll-behavior: contain;
    flex: 1 1 auto;
    min-height: 0;
    scrollbar-width: thin;
    scrollbar-color: rgba(148, 168, 205, 0.24) transparent;
  }
  .reorder-item {
    position: relative;
    display: flex;
    align-items: center;
    gap: 8px;
    min-height: 44px;
    padding: 6px 10px;
    border-radius: 10px;
    background: var(--surface-2);
    box-shadow: var(--shadow-s);
    border: 1px solid rgba(155,180,225,0.12);
    transition: opacity .12s ease, border-color .12s ease;
  }
  .reorder-item.is-dragging {
    border-color: var(--accent);
    opacity: 0.6;
  }
  .reorder-item.drop-before::before,
  .reorder-item.drop-after::after {
    content: "";
    position: absolute;
    left: 0;
    right: 0;
    height: 2px;
    border-radius: 2px;
    background: var(--accent);
    box-shadow: 0 0 6px rgba(138, 180, 255, 0.6);
    pointer-events: none;
  }
  .reorder-item.drop-before::before { top: -5px; }
  .reorder-item.drop-after::after { bottom: -5px; }
  .reorder-handle {
    flex: 0 0 auto;
    cursor: grab;
    color: var(--muted);
    font-size: 14px;
    letter-spacing: -2px;
    padding: 0 2px;
    user-select: none;
    -webkit-user-select: none;
  }
  .reorder-handle:active { cursor: grabbing; }
  .reorder-index {
    flex: 0 0 auto;
    min-width: 18px;
    text-align: right;
    font-variant-numeric: tabular-nums;
    font-size: 12.5px;
    color: var(--muted);
  }
  .reorder-title {
    flex: 1 1 auto;
    min-width: 0;
    white-space: nowrap;
    overflow: hidden;
    text-overflow: ellipsis;
    font-size: 0.9rem;
    font-weight: 500;
  }
  .reorder-pending {
    flex: 0 0 auto;
    font-size: 11px;
    color: rgba(154,166,191,0.75);
    border: 1px solid rgba(154,166,191,0.18);
    border-radius: 999px;
    padding: 1px 6px;
  }
  .reorder-moves { display: flex; gap: 6px; flex: 0 0 auto; }
  .reorder-move {
    width: 32px;
    height: 32px;
    border-radius: 8px;
    border: 1px solid rgba(155, 180, 225, 0.14);
    background: rgba(10, 14, 24, 0.55);
    color: var(--text);
    font-size: 15px;
    line-height: 1;
    cursor: pointer;
    display: grid;
    place-items: center;
    padding: 0;
    touch-action: manipulation;
  }
  .reorder-move:hover:not(:disabled) {
    background: var(--surface-2-hover);
    border-color: rgba(138, 180, 255, 0.35);
  }
  .reorder-move:disabled { opacity: 0.35; cursor: default; }
  .reorder-foot {
    flex: 0 0 auto;
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: 12px;
    padding: 12px 16px calc(12px + env(safe-area-inset-bottom, 0px));
    border-top: 1px solid rgba(155, 180, 225, 0.10);
  }
  .reorder-reset {
    height: 36px;
    padding: 0 14px;
    border-radius: 10px;
    background: var(--surface-2);
    box-shadow: var(--shadow-s);
    border: 1px solid rgba(155, 180, 225, 0.16);
    color: var(--text);
    font: inherit;
    font-size: 13px;
    font-weight: 500;
    cursor: pointer;
  }
  .reorder-reset:hover:not(:disabled) { background: var(--surface-2-hover); }
  .reorder-reset:disabled { opacity: 0.4; cursor: default; }
  .reorder-status {
    font-size: 12.5px;
    color: var(--accent2);
    opacity: 0;
    transition: opacity .35s ease;
  }
  .reorder-status.is-visible { opacity: 1; }
  body.reorder-open { overflow: hidden; }
  @media (max-width: 639.98px) {
    .reorder-drawer {
      top: auto;
      bottom: 0;
      left: 0;
      right: 0;
      width: 100%;
      max-width: none;
      height: auto;
      max-height: 82vh;
      max-height: 82dvh;
      border-left: none;
      border-top: 1px solid rgba(155, 180, 225, 0.16);
      border-radius: 16px 16px 0 0;
      transform: translateY(100%);
    }
    .reorder-drawer.is-open { transform: translateY(0); }
    .reorder-head { padding-top: 16px; }
    .reorder-move { width: 36px; height: 36px; }
  }
  @media (prefers-reduced-motion: reduce) {
    .reorder-drawer, .reorder-backdrop, .reorder-status, .btn-reorder, .btn-theme { transition: none; }
  }

  /* ===== Cool Slate Daylight (THEME_TOGGLE_SPEC) ===== */
  html[data-theme="light"] {
    color-scheme: light;
    --bg0: #EDF1F7;
    --surface-0: #EDF1F7;
    --bg1: #E7ECF4;
    --surface-recessed: #E4EAF3;
    --surface-1: linear-gradient(180deg, #FFFFFF 0%, #F9FBFE 100%);
    --surface-1-muted: #F3F6FA;
    --surface-2: #FFFFFF;
    --surface-2-hover: #F3F7FD;
    --card-border: rgba(15, 23, 42, 0.09);
    --card-border-hover: rgba(29, 95, 214, 0.30);
    --btn-border: rgba(15, 23, 42, 0.11);
    --divider: rgba(15, 23, 42, 0.08);
    --row-divider: rgba(15, 23, 42, 0.05);
    --text: #0F172A;
    --text-top: #0F172A;
    --text-row: #1E293B;
    --muted: #4B5970;
    --accent: #1D5FD6;
    --accent2: #0F766E;
    --rank: #4B5970;
    --shadow-s:
      inset 0 1px 0 rgba(255, 255, 255, 0.90),
      0 1px 2px rgba(15, 23, 42, 0.08),
      0 2px 6px rgba(15, 23, 42, 0.05);
    --shadow-m:
      inset 0 1px 0 rgba(255, 255, 255, 0.95),
      0 1px 2px rgba(15, 23, 42, 0.07),
      0 8px 20px rgba(15, 23, 42, 0.07);
    --shadow-m-hover:
      inset 0 1px 0 rgba(255, 255, 255, 1),
      0 2px 4px rgba(15, 23, 42, 0.09),
      0 12px 26px rgba(15, 23, 42, 0.10);
    --shadow-inset:
      inset 0 1px 3px rgba(15, 23, 42, 0.10),
      inset 0 -1px 0 rgba(255, 255, 255, 0.85);
    background-color: var(--surface-0);
  }
  html[data-theme="light"] body {
    background-color: var(--surface-0);
    background-image:
      radial-gradient(1100px 460px at 14% -12%, rgba(59,130,246,0.08), transparent 55%),
      radial-gradient(850px 400px at 88% -8%, rgba(16,185,129,0.05), transparent 50%),
      linear-gradient(180deg, var(--bg1) 0%, var(--surface-0) 260px, var(--surface-0) 100%);
  }
  html[data-theme="light"] header {
    border-bottom-color: var(--divider);
  }
  html[data-theme="light"] .eyebrow {
    border-color: rgba(29, 95, 214, 0.22);
    background: rgba(29, 95, 214, 0.08);
  }
  html[data-theme="light"] .chip {
    border-color: var(--btn-border);
  }
  html[data-theme="light"] .chip-count {
    background: linear-gradient(180deg, rgba(29, 95, 214, 0.12), rgba(29, 95, 214, 0.06));
    border-color: rgba(29, 95, 214, 0.22);
    color: #123B8A;
  }
  html[data-theme="light"] .chip-count b { color: #123B8A; }
  html[data-theme="light"] .source-rail {
    background: rgba(237, 241, 247, 0.92);
    backdrop-filter: blur(10px);
    border-bottom-color: rgba(15, 23, 42, 0.08);
    box-shadow: 0 4px 12px rgba(15, 23, 42, 0.06);
  }
  html[data-theme="light"] .source-rail a {
    background: #FFFFFF;
    border-color: var(--btn-border);
    box-shadow: var(--shadow-s);
    -webkit-tap-highlight-color: rgba(29, 95, 214, 0.18);
  }
  html[data-theme="light"] .source-rail a:focus-visible,
  html[data-theme="light"] .row-link:focus-visible,
  html[data-theme="light"] .ext:focus-visible,
  html[data-theme="light"] .btn-theme:focus-visible,
  html[data-theme="light"] .btn-reorder:focus-visible,
  html[data-theme="light"] .reorder-close:focus-visible,
  html[data-theme="light"] .reorder-move:focus-visible,
  html[data-theme="light"] .reorder-reset:focus-visible {
    outline: 2px solid var(--accent);
    outline-offset: 2px;
  }
  html[data-theme="light"] .card.is-empty {
    background: var(--surface-1-muted);
    border-color: rgba(15, 23, 42, 0.08);
    box-shadow:
      inset 0 1px 0 rgba(255, 255, 255, 0.70),
      0 2px 8px rgba(15, 23, 42, 0.05);
  }
  html[data-theme="light"] .card.is-empty .card-head h2 {
    color: rgba(15, 23, 42, 0.72);
  }
  html[data-theme="light"] .card:target {
    border-color: rgba(29, 95, 214, 0.45);
    box-shadow:
      0 0 0 1px rgba(29, 95, 214, 0.35),
      var(--shadow-m);
  }
  html[data-theme="light"] .card-head {
    border-bottom: 1px solid var(--divider);
    box-shadow: 0 1px 0 rgba(255, 255, 255, 0.8);
  }
  html[data-theme="light"] .badge {
    color: #0F766E;
    background: rgba(15, 118, 110, 0.10);
    border-color: rgba(15, 118, 110, 0.24);
  }
  html[data-theme="light"] ol::-webkit-scrollbar-thumb {
    background: rgba(71, 85, 105, 0.24);
  }
  html[data-theme="light"] ol::-webkit-scrollbar-thumb:hover {
    background: rgba(71, 85, 105, 0.42);
  }
  html[data-theme="light"] li + li .row-link {
    border-top-color: var(--row-divider);
  }
  html[data-theme="light"] .row-link:active { background: rgba(29, 95, 214, 0.06); }
  html[data-theme="light"] .rank {
    color: #4B5970;
    background: var(--surface-recessed);
    box-shadow: var(--shadow-inset);
    border-color: rgba(15, 23, 42, 0.08);
  }
  html[data-theme="light"] .rank.top,
  html[data-theme="light"] .rank.rank-2 {
    border: none;
    color: #1A1206;
    background: linear-gradient(180deg, #E6C28B 0%, #C48B44 100%);
    box-shadow: var(--shadow-s);
  }
  html[data-theme="light"] .rank.rank-1 {
    color: #1A1206;
    background: linear-gradient(180deg, #FCD34D 0%, #E59A1B 100%);
    box-shadow: var(--shadow-s);
  }
  html[data-theme="light"] .rank.rank-3 {
    color: #16100A;
    background: linear-gradient(180deg, #D7B492 0%, #A87B54 100%);
    box-shadow: var(--shadow-s);
  }
  html[data-theme="light"] .badge.badge-empty {
    color: #4B5970;
    background: rgba(75, 89, 112, 0.10);
    border-color: rgba(75, 89, 112, 0.22);
  }
  html[data-theme="light"] .empty-state {
    border-color: rgba(15, 23, 42, 0.14);
    background: var(--surface-recessed);
    box-shadow: var(--shadow-inset);
  }
  html[data-theme="light"] .empty-main {
    color: #1E293B;
  }
  html[data-theme="light"] .ext {
    -webkit-tap-highlight-color: rgba(29, 95, 214, 0.18);
  }
  html[data-theme="light"] .btn-theme:hover,
  html[data-theme="light"] .btn-reorder:hover {
    background: var(--surface-2-hover);
    border-color: rgba(29, 95, 214, 0.30);
  }
  html[data-theme="light"] .reorder-dot {
    box-shadow: 0 0 6px rgba(29, 95, 214, 0.35);
  }
  html[data-theme="light"] .reorder-backdrop {
    background: rgba(15, 23, 42, 0.32);
  }
  html[data-theme="light"] .reorder-drawer {
    background: #F6F8FC;
    border-left-color: var(--btn-border);
  }
  html[data-theme="light"] .reorder-head {
    border-bottom-color: var(--divider);
  }
  html[data-theme="light"] .reorder-close {
    border-color: var(--btn-border);
    background: #FFFFFF;
  }
  html[data-theme="light"] .reorder-close:hover,
  html[data-theme="light"] .reorder-reset:hover:not(:disabled) {
    background: var(--surface-2-hover);
  }
  html[data-theme="light"] .reorder-list {
    scrollbar-color: rgba(71, 85, 105, 0.32) transparent;
  }
  html[data-theme="light"] .reorder-item {
    background: #FFFFFF;
    box-shadow: var(--shadow-s);
    border-color: var(--btn-border);
  }
  html[data-theme="light"] .reorder-item:hover {
    background: #F3F7FD;
  }
  html[data-theme="light"] .reorder-item.is-dragging {
    border-color: #1D5FD6;
  }
  html[data-theme="light"] .reorder-item.drop-before::before,
  html[data-theme="light"] .reorder-item.drop-after::after {
    background: #1D5FD6;
    box-shadow: 0 0 6px rgba(29, 95, 214, 0.35);
  }
  html[data-theme="light"] .reorder-pending {
    color: #4B5970;
    border-color: rgba(75, 89, 112, 0.22);
  }
  html[data-theme="light"] .reorder-move {
    border-color: var(--btn-border);
    background: #F1F5F9;
    color: var(--text);
  }
  html[data-theme="light"] .reorder-move:hover:not(:disabled) {
    background: #E2E8F0;
    border-color: rgba(29, 95, 214, 0.30);
  }
  html[data-theme="light"] .reorder-foot {
    border-top-color: var(--divider);
  }
  html[data-theme="light"] .reorder-reset {
    background: #FFFFFF;
    border-color: var(--btn-border);
  }
  @media (min-width: 640px) {
    html[data-theme="light"] ol {
      scrollbar-color: rgba(71, 85, 105, 0.32) transparent;
    }
  }
  @media (max-width: 1199.98px) and (max-height: 500px) and (orientation: landscape) {
    html[data-theme="light"] ol {
      scrollbar-color: rgba(71, 85, 105, 0.32) transparent;
    }
  }
  @media (max-width: 639.98px) {
    html[data-theme="light"] .reorder-drawer {
      border-top-color: var(--btn-border);
    }
  }
  @media (hover: hover) and (pointer: fine) {
    html[data-theme="light"] .card:not(.is-empty):hover {
      border-color: var(--card-border-hover);
      box-shadow: var(--shadow-m-hover);
    }
    html[data-theme="light"] .row-link:hover {
      background: rgba(29, 95, 214, 0.06);
      box-shadow: none;
    }
    html[data-theme="light"] .row-link:hover .item-title {
      color: var(--accent);
      text-decoration: underline;
      text-underline-offset: 3px;
    }
    html[data-theme="light"] .ext:hover {
      border-color: var(--card-border-hover);
      box-shadow: var(--shadow-m);
    }
    html[data-theme="light"] .source-rail a:hover { background: var(--surface-2-hover); }
  }
"""


REORDER_JS = r"""(function () {
  "use strict";
  var KEY = "hotboard_column_order_v1";
  var main = document.querySelector("main");
  var rail = document.querySelector(".source-rail");
  if (!main) return;
  var cards = Array.prototype.slice.call(main.querySelectorAll(".card[id]"));
  var DEFAULT_ORDER = cards.map(function (c) { return c.id; });
  var cardById = {};
  cards.forEach(function (c) { cardById[c.id] = c; });
  var railById = {};
  if (rail) {
    Array.prototype.forEach.call(rail.querySelectorAll('a[href^="#"]'), function (a) {
      var id = decodeURIComponent(a.getAttribute("href").slice(1));
      if (cardById[id]) railById[id] = a;
    });
  }

  function sameOrder(a, b) {
    if (a.length !== b.length) return false;
    for (var i = 0; i < a.length; i++) if (a[i] !== b[i]) return false;
    return true;
  }
  // Keep known ids (dedup), drop unknown/removed ids, append missing ids in default order.
  function normalize(saved) {
    if (!Array.isArray(saved)) return DEFAULT_ORDER.slice();
    var seen = {}, out = [];
    saved.forEach(function (id) {
      if (typeof id === "string" && cardById[id] && !seen[id]) { seen[id] = 1; out.push(id); }
    });
    DEFAULT_ORDER.forEach(function (id) { if (!seen[id]) { seen[id] = 1; out.push(id); } });
    return out;
  }
  function readSaved() {
    try {
      var raw = window.localStorage.getItem(KEY);
      if (!raw) return null;
      var v = JSON.parse(raw);
      return Array.isArray(v) ? v : null;
    } catch (e) { return null; }
  }
  function writeSaved(order) {
    try {
      if (sameOrder(order, DEFAULT_ORDER)) window.localStorage.removeItem(KEY);
      else window.localStorage.setItem(KEY, JSON.stringify(order));
    } catch (e) { /* storage unavailable: keep in-memory order only */ }
  }

  var current = normalize(readSaved());

  function applyOrder(order) {
    order.forEach(function (id) { if (cardById[id]) main.appendChild(cardById[id]); });
    if (rail) {
      order.forEach(function (id) { if (railById[id]) rail.appendChild(railById[id]); });
      // Keep the new first source visible after the rail nodes are moved.
      rail.scrollLeft = 0;
    }
  }
  // Apply immediately (script sits before </body>) to avoid a flash of the default order.
  if (!sameOrder(current, DEFAULT_ORDER)) applyOrder(current);

  var btn = document.querySelector(".btn-reorder");
  var backdrop = document.getElementById("reorder-backdrop");
  var drawer = document.querySelector("#reorder-drawer");
  var list = document.getElementById("reorder-list");
  var closeBtn = drawer && drawer.querySelector(".reorder-close");
  var resetBtn = drawer && drawer.querySelector(".reorder-reset");
  var statusEl = drawer && drawer.querySelector(".reorder-status");
  if (!btn || !drawer || !list) return;

  function isDefault() { return sameOrder(current, DEFAULT_ORDER); }
  function updateChrome() {
    btn.classList.toggle("is-custom", !isDefault());
    if (resetBtn) resetBtn.disabled = isDefault();
  }
  updateChrome();

  var statusTimer = null;
  function flash(text) {
    if (!statusEl) return;
    statusEl.textContent = text;
    statusEl.classList.add("is-visible");
    if (statusTimer) clearTimeout(statusTimer);
    statusTimer = setTimeout(function () { statusEl.classList.remove("is-visible"); }, 1800);
  }

  function titleOf(id) {
    var h = cardById[id] && cardById[id].querySelector("h2");
    return h ? h.textContent.trim() : id;
  }

  function renderList(focusId, focusDir) {
    while (list.firstChild) list.removeChild(list.firstChild);
    current.forEach(function (id, i) {
      var li = document.createElement("li");
      li.className = "reorder-item";
      li.setAttribute("draggable", "true");
      li.setAttribute("data-id", id);
      var t = titleOf(id);
      var handle = document.createElement("span");
      handle.className = "reorder-handle";
      handle.setAttribute("aria-hidden", "true");
      handle.textContent = "⋮⋮";
      var indexEl = document.createElement("span");
      indexEl.className = "reorder-index";
      indexEl.textContent = String(i + 1);
      var titleEl = document.createElement("span");
      titleEl.className = "reorder-title";
      titleEl.textContent = t;
      li.appendChild(handle);
      li.appendChild(indexEl);
      li.appendChild(titleEl);
      if (cardById[id] && cardById[id].classList.contains("is-empty")) {
        var pending = document.createElement("span");
        pending.className = "reorder-pending";
        pending.textContent = "待更新";
        li.appendChild(pending);
      }
      var moves = document.createElement("span");
      moves.className = "reorder-moves";
      var up = document.createElement("button");
      up.type = "button";
      up.className = "reorder-move";
      up.setAttribute("data-dir", "-1");
      up.textContent = "↑";
      var down = document.createElement("button");
      down.type = "button";
      down.className = "reorder-move";
      down.setAttribute("data-dir", "1");
      down.textContent = "↓";
      up.setAttribute("aria-label", "上移 " + t);
      down.setAttribute("aria-label", "下移 " + t);
      up.disabled = i === 0;
      down.disabled = i === current.length - 1;
      moves.appendChild(up);
      moves.appendChild(down);
      li.appendChild(moves);
      list.appendChild(li);
    });
    if (focusId) {
      var row = list.querySelector('.reorder-item[data-id="' + cssEscape(focusId) + '"]');
      if (row) {
        var want = row.querySelector('[data-dir="' + focusDir + '"]');
        var alt = row.querySelector('[data-dir="' + (-focusDir) + '"]');
        var target = want && !want.disabled ? want : (alt && !alt.disabled ? alt : closeBtn);
        if (target) target.focus();
      }
    }
  }
  function cssEscape(s) { return String(s).replace(/["\\]/g, "\\$&"); }

  function commit(order, message) {
    current = order;
    applyOrder(current);
    writeSaved(current);
    updateChrome();
    if (message) flash(message);
  }

  function moveBy(id, dir) {
    var i = current.indexOf(id), j = i + dir;
    if (i < 0 || j < 0 || j >= current.length) return;
    var next = current.slice();
    next.splice(i, 1);
    next.splice(j, 0, id);
    commit(next, "已保存");
    renderList(id, dir);
  }

  list.addEventListener("click", function (e) {
    var b = e.target.closest ? e.target.closest(".reorder-move") : null;
    if (!b || b.disabled) return;
    var row = b.closest(".reorder-item");
    moveBy(row.getAttribute("data-id"), parseInt(b.getAttribute("data-dir"), 10));
  });

  if (resetBtn) resetBtn.addEventListener("click", function () {
    if (isDefault()) return;
    commit(DEFAULT_ORDER.slice(), "已恢复默认顺序");
    renderList();
    resetBtn.disabled = true;
    if (closeBtn) closeBtn.focus();
  });

  // Desktop HTML5 drag & drop
  var dragId = null;
  function clearDropMarks() {
    Array.prototype.forEach.call(list.querySelectorAll(".drop-before,.drop-after,.is-dragging"), function (el) {
      el.classList.remove("drop-before", "drop-after", "is-dragging");
    });
  }
  function dropPos(row, e) {
    var r = row.getBoundingClientRect();
    return e.clientY < r.top + r.height / 2 ? "before" : "after";
  }
  list.addEventListener("dragstart", function (e) {
    var row = e.target.closest ? e.target.closest(".reorder-item") : null;
    if (!row) return;
    dragId = row.getAttribute("data-id");
    row.classList.add("is-dragging");
    try { e.dataTransfer.effectAllowed = "move"; e.dataTransfer.setData("text/plain", dragId); } catch (err) {}
  });
  list.addEventListener("dragover", function (e) {
    if (!dragId) return;
    e.preventDefault();
    try { e.dataTransfer.dropEffect = "move"; } catch (err) {}
    var row = e.target.closest ? e.target.closest(".reorder-item") : null;
    Array.prototype.forEach.call(list.querySelectorAll(".drop-before,.drop-after"), function (el) {
      el.classList.remove("drop-before", "drop-after");
    });
    if (row && row.getAttribute("data-id") !== dragId) row.classList.add("drop-" + dropPos(row, e));
  });
  list.addEventListener("drop", function (e) {
    if (!dragId) return;
    e.preventDefault();
    var row = e.target.closest ? e.target.closest(".reorder-item") : null;
    var src = dragId;
    dragId = null;
    clearDropMarks();
    if (!row) return;
    var targetId = row.getAttribute("data-id");
    if (targetId === src) return;
    var pos = dropPos(row, e);
    var next = current.filter(function (x) { return x !== src; });
    var idx = next.indexOf(targetId) + (pos === "after" ? 1 : 0);
    next.splice(idx, 0, src);
    if (sameOrder(next, current)) return;
    commit(next, "已保存");
    renderList();
  });
  list.addEventListener("dragend", function () { dragId = null; clearDropMarks(); });

  // Open / close
  var isOpen = false;
  function focusables() {
    return Array.prototype.filter.call(
      drawer.querySelectorAll("button:not(:disabled), [href], [tabindex]:not([tabindex='-1'])"),
      function (el) { return el.offsetParent !== null; });
  }
  function open() {
    if (isOpen) return;
    isOpen = true;
    renderList();
    updateChrome();
    backdrop.hidden = false;
    drawer.hidden = false;
    void drawer.offsetWidth;
    backdrop.classList.add("is-open");
    drawer.classList.add("is-open");
    document.body.classList.add("reorder-open");
    btn.setAttribute("aria-expanded", "true");
    (closeBtn || drawer).focus();
  }
  function close() {
    if (!isOpen) return;
    isOpen = false;
    backdrop.classList.remove("is-open");
    drawer.classList.remove("is-open");
    document.body.classList.remove("reorder-open");
    btn.setAttribute("aria-expanded", "false");
    var done = function () { if (!isOpen) { backdrop.hidden = true; drawer.hidden = true; } };
    var reduce = window.matchMedia && window.matchMedia("(prefers-reduced-motion: reduce)").matches;
    if (reduce) done(); else setTimeout(done, 240);
    btn.focus();
  }
  btn.addEventListener("click", open);
  if (closeBtn) closeBtn.addEventListener("click", close);
  backdrop.addEventListener("click", close);
  document.addEventListener("keydown", function (e) {
    if (!isOpen) return;
    if (e.key === "Escape" || e.key === "Esc") { e.preventDefault(); close(); return; }
    if (e.key === "Tab") {
      var f = focusables();
      if (!f.length) return;
      var first = f[0], last = f[f.length - 1];
      if (e.shiftKey && (document.activeElement === first || !drawer.contains(document.activeElement))) {
        e.preventDefault(); last.focus();
      } else if (!e.shiftKey && (document.activeElement === last || !drawer.contains(document.activeElement))) {
        e.preventDefault(); first.focus();
      }
    }
  });
})();
"""


THEME_FOUC_JS = r"""(function(){try{var t=localStorage.getItem("hotboard_theme_v1");if(t!=="light"&&t!=="dark")t="dark";document.documentElement.setAttribute("data-theme",t);var c=t==="light"?"#edf1f7":"#070a12";var s=t==="light"?"light":"dark";var m=document.querySelector('meta[name="theme-color"]');if(m)m.setAttribute("content",c);var n=document.querySelector('meta[name="color-scheme"]');if(n)n.setAttribute("content",s);}catch(e){document.documentElement.setAttribute("data-theme","dark");}})();"""


THEME_JS = r"""(function () {
  "use strict";
  var KEY = "hotboard_theme_v1";
  var btn = document.querySelector(".btn-theme");
  function currentTheme() {
    return document.documentElement.getAttribute("data-theme") === "light" ? "light" : "dark";
  }
  function applyTheme(theme, persist) {
    theme = theme === "light" ? "light" : "dark";
    document.documentElement.setAttribute("data-theme", theme);
    var color = theme === "light" ? "#edf1f7" : "#070a12";
    var scheme = theme === "light" ? "light" : "dark";
    var metaTheme = document.querySelector('meta[name="theme-color"]');
    var metaScheme = document.querySelector('meta[name="color-scheme"]');
    if (metaTheme) metaTheme.setAttribute("content", color);
    if (metaScheme) metaScheme.setAttribute("content", scheme);
    if (btn) {
      var light = theme === "light";
      btn.setAttribute("aria-pressed", light ? "true" : "false");
      btn.setAttribute("aria-label", light ? "切换到夜间模式" : "切换到日间模式");
      btn.setAttribute("title", light ? "切换到夜间模式" : "切换到日间模式");
    }
    if (persist) {
      try { window.localStorage.setItem(KEY, theme); } catch (e) {}
    }
  }
  applyTheme(currentTheme(), false);
  if (!btn) return;
  btn.addEventListener("click", function () {
    applyTheme(currentTheme() === "light" ? "dark" : "light", true);
  });
})();
"""


def render_html(data: dict[str, Any]) -> str:
    date = html.escape(str(data.get("date") or ""))
    update_chip = html.escape(format_beijing_chip(data))
    columns = normalize_columns(data.get("columns") or [])
    columns_html = render_columns(columns)
    rail_html = render_source_rail(columns)
    footer_html = render_footer_links(data.get("footer") or [])
    sources_chip = render_sources_chip(columns)
    return f"""<!DOCTYPE html>
<html lang="zh-Hans" data-theme="dark">
<head>
<meta charset="utf-8" />
<meta name="viewport" content="width=device-width, initial-scale=1, viewport-fit=cover" />
<meta name="theme-color" content="#070a12" />
<meta name="color-scheme" content="dark" />
<meta http-equiv="Content-Security-Policy" content="{CSP_META}" />
<script>
{THEME_FOUC_JS}
</script>
<title>晨间财经热榜 · {date}</title>
<style>
{CSS}
</style>
</head>
<body>
  <header>
    <div class="header-top">
      <div class="header-titles">
        <div class="eyebrow">DAILY · BEIJING 07:00</div>
        <h1>晨间财经热榜</h1>
      </div>
      <div class="header-actions">
        <button type="button" class="btn-theme" aria-label="切换到日间模式" title="切换到日间模式" aria-pressed="false">
          <svg class="btn-theme-icon btn-theme-sun" viewBox="0 0 16 16" width="15" height="15" aria-hidden="true" focusable="false" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linecap="round"><circle cx="8" cy="8" r="3"/><path d="M8 1.4v1.7M8 12.9v1.7M1.4 8h1.7M12.9 8h1.7M3.15 3.15l1.2 1.2M11.65 11.65l1.2 1.2M3.15 12.85l1.2-1.2M11.65 4.35l1.2-1.2"/></svg>
          <svg class="btn-theme-icon btn-theme-moon" viewBox="0 0 16 16" width="15" height="15" aria-hidden="true" focusable="false" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round"><path d="M13.1 9.55A5.35 5.35 0 0 1 6.45 2.9 5.5 5.5 0 1 0 13.1 9.55z"/></svg>
          <span class="btn-theme-label btn-theme-label-dark">日间</span><span class="btn-theme-label btn-theme-label-light">夜间</span>
        </button>
        <button type="button" class="btn-reorder" aria-haspopup="dialog" aria-expanded="false" aria-controls="reorder-drawer">
          <svg viewBox="0 0 16 16" width="14" height="14" aria-hidden="true" focusable="false" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round"><path d="M5 2.5v11M5 13.5 2.8 11.3M5 13.5l2.2-2.2"/><path d="M11 13.5v-11M11 2.5 8.8 4.7M11 2.5l2.2 2.2"/></svg>
          <span class="btn-reorder-label">调整顺序</span><span class="btn-reorder-label-short" aria-hidden="true">排序</span><span class="reorder-dot" aria-hidden="true"></span>
        </button>
      </div>
    </div>
    <p class="sub">{html.escape(subtitle_text(columns))} · 点标题看原文<span class="sub-scroll"> · 框内滚动可看全部</span> · 非实时</p>
    <div class="meta">
      <span class="chip chip-count">{sources_chip}</span>
      <span class="chip"><b>更新</b> {update_chip}</span>
    </div>
  </header>
{rail_html}
  <main>
{columns_html}
  </main>
  <div class="links">
    <h3>外链热榜 / 快讯</h3>
    <div class="link-row">
{footer_html}
    </div>
  </div>
  <footer>公开信息整理，仅供参考，不构成投资建议。价格、赔率与链接目标页可能变动。</footer>
  <div class="reorder-backdrop" id="reorder-backdrop" hidden></div>
  <aside class="reorder-drawer" id="reorder-drawer" role="dialog" aria-modal="true" aria-labelledby="reorder-title" tabindex="-1" hidden>
    <div class="reorder-head">
      <div>
        <h2 id="reorder-title">调整板块顺序</h2>
        <p>拖拽或点上下键调整，实时生效并自动保存</p>
      </div>
      <button type="button" class="reorder-close" aria-label="关闭">×</button>
    </div>
    <ol class="reorder-list" id="reorder-list" aria-label="板块顺序"></ol>
    <div class="reorder-foot">
      <button type="button" class="reorder-reset">恢复默认</button>
      <span class="reorder-status" aria-live="polite"></span>
    </div>
  </aside>
  <script>
{THEME_JS}
  </script>
  <script>
{REORDER_JS}
  </script>
</body>
</html>
"""


def main() -> None:
    parser = argparse.ArgumentParser(description="Build hotboard index.html from JSON")
    parser.add_argument(
        "--date",
        help="YYYY-MM-DD to load from data/<date>.json (default: data/latest.json)",
    )
    parser.add_argument(
        "-o",
        "--output",
        type=Path,
        default=OUT,
        help=f"output HTML path (default: {OUT})",
    )
    args = parser.parse_args()
    data = load_data(args.date)
    html_out = render_html(data)
    args.output.write_text(html_out, encoding="utf-8")
    print(f"wrote {args.output} ({len(html_out)} bytes) from date={data.get('date')}")


if __name__ == "__main__":
    main()
