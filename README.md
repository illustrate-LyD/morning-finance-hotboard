# 晨间财经热榜

静态热榜页：默认 **10 个 RSS / 公开 API 源 × Top 10** + 底栏外链。栏目开关、条数与抓取源以 `columns_config.json` 为唯一配置；`x_ai` 条目保留但 `"enabled": false`，改回 `true` 并补上 RSS 后即可重新启用。页面**不实时**；GitHub Actions 在工作日北京时间 07:00（UTC 周日–周四 23:00）自动抓取、生成 JSON 并重建 `index.html`。全程不调用 LLM、付费 API 或 Grok Bot。

## Layout

```
hotboard/
  data/
    YYYY-MM-DD.json       # daily snapshot (regular file)
    latest.json           # regular-file copy of the newest day (never a symlink)
    raw_candidates.json   # temporary fetch dump (gitignored)
  .github/workflows/
    daily-hotboard.yml    # weekday 07:00 Asia/Shanghai publisher
  columns_config.json     # column order, enabled, top_n, feeds
  fetch_sources.py        # public RSS / JSON → raw_candidates.json
  generate_daily.py       # deterministic Top N snapshot (stdlib only)
  build.py                # JSON → index.html (no network)
  index.html              # generated static page
  README.md
```

## Build

```bash
python3 fetch_sources.py
python3 generate_daily.py
python3 build.py              # reads data/latest.json → index.html
python3 build.py --date 2026-11-02
python3 generate_daily.py --build
```

Open `index.html` in a browser (file:// or any static host). Runtime JS does **not** fetch remote APIs.

## Daily pipeline

1. `fetch_sources.py` pulls enabled columns from public RSS / JSON endpoints.
2. `generate_daily.py` dedupes, ranks, and writes `data/YYYY-MM-DD.json` and a byte-identical regular-file `data/latest.json`.
3. `build.py` renders `index.html`. Disabled columns are omitted (no empty cards).
4. The `Daily Finance Hotboard` workflow commits `data/YYYY-MM-DD.json`, `data/latest.json`, and `index.html` to `main`.

Failed sources: a column with no usable items is written with `status: "error"` and the card shows「暂无更新」without breaking other columns.

Manual run: GitHub → Actions → Daily Finance Hotboard → Run workflow.
