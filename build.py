#!/usr/bin/env python3
"""Build static index.html from a daily JSON snapshot. No network I/O."""

from __future__ import annotations

import argparse
import html
import json
from datetime import datetime
from pathlib import Path
from typing import Any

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


def normalize_columns(columns: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Return columns in render order.

    - If every canonical id is present (e.g. the 11-source snapshot), keep the
      given order as-is.
    - Otherwise (legacy 7-source snapshots, partial data) merge into the
      canonical 11-column order; missing canonical columns become
      status "empty" cards (rendered as the dashed empty state).
    - Unknown / future ids beyond the 11 are always preserved and appended
      after the canonical columns.
    """
    cols = [c for c in (columns or []) if isinstance(c, dict)]
    by_id: dict[str, dict[str, Any]] = {}
    extras: list[dict[str, Any]] = []
    for c in cols:
        cid = str(c.get("id") or "")
        if cid in CANONICAL_IDS and cid not in by_id:
            by_id[cid] = c
        else:
            extras.append(c)
    if all(cid in by_id for cid in CANONICAL_IDS):
        return cols
    merged: list[dict[str, Any]] = []
    for cid in CANONICAL_IDS:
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
    return merged + extras


def load_data(date: str | None) -> dict[str, Any]:
    if date:
        path = DATA_DIR / f"{date}.json"
    else:
        path = DATA_DIR / "latest.json"
    if not path.exists():
        raise SystemExit(f"data file not found: {path}")
    with path.open(encoding="utf-8") as f:
        return json.load(f)


def format_beijing_chip(data: dict[str, Any]) -> str:
    """Prefer updated_at; fall back to date + 07:00."""
    raw = data.get("updated_at") or ""
    try:
        # Support Z and +08:00
        dt = datetime.fromisoformat(raw.replace("Z", "+00:00"))
        # Display in Asia/Shanghai wall time without requiring zoneinfo if offset present
        local = dt.astimezone() if dt.tzinfo else dt
        # If offset is already +08:00, astimezone() uses box local (also +08)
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
    for it in sorted(items, key=lambda x: int(x.get("rank") or 0))[:10]:
        rank = int(it.get("rank") or 0)
        title = html.escape(str(it.get("title") or ""))
        href = html.escape(str(it.get("href") or "#"), quote=True)
        note = html.escape(str(it.get("note") or ""))
        top_rank_cls = f" top rank-{rank}" if 1 <= rank <= 3 else ""
        row_top_cls = " is-top" if 1 <= rank <= 3 else ""
        note_html = f"<p>{note}</p>" if note else ""
        parts.append(
            f"""      <li>
        <a class="row-link{row_top_cls}" href="{href}" target="_blank" rel="noopener noreferrer">
          <span class="rank{top_rank_cls}">{rank}</span>
          <div class="body">
            <span class="item-title">{title}</span>
            {note_html}
          </div>
        </a>
      </li>"""
        )
    parts.append("      </ol>")
    return "\n".join(parts)


def render_columns(columns: list[dict[str, Any]]) -> str:
    blocks: list[str] = []
    for col in columns:
        cid = html.escape(str(col.get("id") or ""), quote=True)
        title = html.escape(str(col.get("title") or col.get("id") or "—"))
        id_attr = f' id="{cid}"' if cid else ""
        body = render_items(col)
        is_empty = (col.get("status") or "ok").lower() != "ok" or not (col.get("items") or [])
        card_cls = "card is-empty" if is_empty else "card"
        badge_html = (
            '<span class="badge badge-empty">待更新</span>'
            if is_empty
            else '<span class="badge">TOP 10</span>'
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
        cid = str(col.get("id") or "")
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
        href = html.escape(str(link.get("href") or "#"), quote=True)
        parts.append(
            f"""      <a class="ext" href="{href}" target="_blank" rel="noopener noreferrer">
        <span class="ext-name">{name}</span>
        <span class="ext-sub">{sub}</span>
      </a>"""
        )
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
<html lang="zh-Hans">
<head>
<meta charset="utf-8" />
<meta name="viewport" content="width=device-width, initial-scale=1, viewport-fit=cover" />
<meta name="theme-color" content="#07090f" />
<meta name="color-scheme" content="dark" />
<title>晨间财经热榜 · {date}</title>
<style>
{CSS}
</style>
</head>
<body>
  <header>
    <div class="eyebrow">DAILY · BEIJING 07:00</div>
    <h1>晨间财经热榜</h1>
    <p class="sub">每个源 Top 10，点标题看原文<span class="sub-scroll"> · 框内滚动可看全部</span> · 非实时</p>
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
