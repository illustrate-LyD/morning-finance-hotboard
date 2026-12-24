# 晨间财经热榜

静态热榜页：默认 **11 个栏目 × Top 10** + 底栏外链。栏目开关、条数与抓取源以 `columns_config.json` 为唯一配置。其中 **10 个 RSS / 公开 API 栏目**由 GitHub Actions 在工作日北京时间 07:00（UTC 周日–周四 23:00）自动抓取、生成 JSON 并重建 `index.html`；**`x_ai`（X · AI）**由 Nibble 通过公开 X 读取在约 07:10 UTC+8 维护。Actions 运行会跳过 `x_ai` 的抓取与排序，并保留已有 `x_ai` 数据，不会清空或删除。若仓库配置了可选 secret `DEEPSEEK_API_KEY`，`generate_daily.py` 会用 DeepSeek 精炼其余 10 栏的中文标题与一句话摘要；未配置、超时或接口失败时自动回退到纯脚本确定性排序，流水线不会中断。页面**不实时**。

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
  generate_daily.py       # Top N snapshot; optional DeepSeek refine; x_ai preserve / patch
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
python3 generate_daily.py --patch-column x_ai --patch-file /tmp/x_ai.json --build
```

Open `index.html` in a browser (file:// or any static host). Runtime JS does **not** fetch remote APIs.

## Daily pipeline

1. `fetch_sources.py` pulls enabled RSS/API columns from public endpoints and skips `source_mode: x_public_read` (`x_ai`).
2. `generate_daily.py` dedupes, ranks, and writes `data/YYYY-MM-DD.json` and a byte-identical regular-file `data/latest.json` for the 10 RSS/API columns. With `DEEPSEEK_API_KEY` set it may refine those titles/notes; original `https://` URLs are always kept, and any API error falls back to the deterministic ranker. `x_ai` is copied from existing `data/latest.json`, or from the most recent dated snapshot if needed.
3. Around 07:10 Asia/Shanghai, Nibble updates only `x_ai` with `generate_daily.py --patch-column x_ai --patch-file ...` (optionally `--build`).
4. `build.py` renders `index.html`. Disabled columns are omitted (no empty cards).
5. The `Daily Finance Hotboard` workflow commits `data/YYYY-MM-DD.json`, `data/latest.json`, and `index.html` to `main`.

Failed sources: a column with no usable items is written with `status: "error"` and the card shows「暂无更新」without breaking other columns. If no prior `x_ai` data exists, that column is written with `status: "empty"`.

Optional DeepSeek: add repository secret `DEEPSEEK_API_KEY` (Settings → Secrets and variables → Actions). Leave it unset to keep the previous no-LLM path.

Manual run: GitHub → Actions → Daily Finance Hotboard → Run workflow.
