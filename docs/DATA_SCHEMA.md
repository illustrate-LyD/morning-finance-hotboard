# Daily JSON Schema · 晨间财经热榜

每日一份快照，北京时间约 07:00 由流水线写入 `data/YYYY-MM-DD.json`，并更新 `data/latest.json`。  
`build.py` 只读本地 JSON，生成静态 `index.html`（运行时不发起网络请求）。

## Root object

| Field | Type | Required | Description |
|-------|------|----------|-------------|
| `date` | string | yes | Calendar date of the brief, `YYYY-MM-DD` (Asia/Shanghai). |
| `timezone` | string | yes | Always `"Asia/Shanghai"`. |
| `updated_at` | string | yes | ISO 8601 datetime when the snapshot was finalized (prefer offset `+08:00`). |
| `columns` | array | yes | 11 column objects in the canonical order below (since 2026-12-21). Legacy snapshots (e.g. `2026-12-20.json`) have 7 columns; `build.py` normalizes them to the 11-column layout at build time (see “11-column layout & compatibility”). |
| `footer` | array | yes | External link cards (typically 4). |

## 11 canonical columns (since 2026-12-21)

| # | `id` | `title` | `.source-rail` short label | New? |
|---|------|---------|----------------------------|------|
| 1 | `us_stocks` | 美股 | 美股 | |
| 2 | `a_shares` | A 股 | A股 | |
| 3 | `hk_cn_adr` | 港股 · 中概 | 港股中概 | new |
| 4 | `jp_kr_stocks` | 日韩股市 | 日韩 | new |
| 5 | `x_ai` | X · AI | AI | |
| 6 | `hard_tech` | 硬科技 · 芯片/机器人 | 硬科技 | new |
| 7 | `central_banks` | 央行 · 财政 | 央行 | |
| 8 | `fx_bonds` | 汇率 · 债市 | 汇债 | new |
| 9 | `commodities` | 商品 · 期货 | 商品 | |
| 10 | `geopolitics` | 地缘政治 | 地缘 | |
| 11 | `polymarket` | Polymarket | Polymarket | |

On desktop (≥ 1200px) the 11 cards form a 4-column grid laid out 4 + 4 + 3 (the 4th slot of row 3 stays empty). Mid screens (640–1199px) use 2 columns; phones (< 640px) use 1 column with the sticky source rail. Layout/style details: [`GRID_11_SPEC.md`](./GRID_11_SPEC.md).

## `columns[]`

| Field | Type | Required | Description |
|-------|------|----------|-------------|
| `id` | string | yes | Stable id, one of the 11 canonical ids listed below (unknown future ids are also accepted and rendered after the canonical columns). |
| `title` | string | yes | Display title (e.g. `美股`, `X · AI`). |
| `status` | string | yes | `"ok"` \| `"empty"` \| `"error"`. |
| `items` | array | yes | Ranked stories; length 0–10. When `status != "ok"` or `items` is empty, the card shows the dashed empty state: badge「待更新」, main copy「暂无更新」, sub copy「每日 07:00 更新，首次抓取后自动展示」(`empty`) or「本次抓取异常，稍后或次日 07:00 重试」(`error`). |

## `columns[].items[]`

| Field | Type | Required | Description |
|-------|------|----------|-------------|
| `rank` | integer | yes | 1–10, unique within the column, ascending. |
| `title` | string | yes | Headline shown as clickable text. |
| `href` | string | yes | Absolute `https://` URL. |
| `note` | string | no | One-line subtitle / context (may be `""`); when empty, no `<p>` is rendered. |

## `footer[]`

| Field | Type | Required | Description |
|-------|------|----------|-------------|
| `name` | string | yes | Link label (e.g. `华尔街见闻`). |
| `sub` | string | yes | Short subtitle (e.g. `快讯 / 热门`). |
| `href` | string | yes | Absolute `https://` URL. |

## 11-column layout & compatibility

`build.py` calls `normalize_columns()` before rendering (the JSON files themselves are never rewritten):

- If all 11 canonical ids are present (11-source snapshots from 2026-12-21), columns render in the order given in `columns[]`.
- If any canonical id is missing (legacy 7-source snapshots such as `data/latest.json` / `data/2026-12-20.json`), the columns are merged into the canonical 11-column order and each missing canonical column is inserted as `{"status": "empty", "items": []}`, so all 11 cards show.
- Unknown / future ids beyond the 11 are preserved and appended after the canonical columns (the 4-column grid scales to 4×4 = 16 cards).
- The header badge `<span class="chip chip-count"><b>{N} 源</b></span>` and the rail `aria-label="{N} 个来源"` use the rendered column count `N`.

## Example (truncated)

```json
{
  "date": "2026-11-02",
  "timezone": "Asia/Shanghai",
  "updated_at": "2026-11-02T07:00:00+08:00",
  "columns": [
    {
      "id": "us_stocks",
      "title": "美股",
      "status": "ok",
      "items": [
        {
          "rank": 1,
          "title": "英特尔指引差砸盘，科技与半导体重挫",
          "href": "https://example.com/story",
          "note": "英特尔单日约跌31%"
        }
      ]
    }
  ],
  "footer": [
    {
      "name": "华尔街见闻",
      "sub": "快讯 / 热门",
      "href": "https://wallstreetcn.com/"
    }
  ]
}
```

## File layout

- `data/YYYY-MM-DD.json` — immutable daily snapshot
- `data/latest.json` — copy or symlink of the newest snapshot (what `build.py` reads by default)
