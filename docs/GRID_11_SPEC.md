# 晨间财经热榜 · 11 源 4 列网格布局与样式规范

面向实现：`/workspace/hotboard/build.py`（及 `docs/DATA_SCHEMA.md`）。  
视觉基调沿用现有深色冷蓝面板（`--bg0: #07090f`、`--card`、`--accent`、`--accent2`、`--rank-top`），仅借鉴 `hot.sapi.run` 的紧凑 4 列信息密度、固定卡高与框内滚动。

## 1. 11 栏固定顺序与手机端短标签

兼容现有 7 源 JSON 与新 11 源 JSON，按 `columns[]` 实际顺序渲染；11 源标准顺序如下（4 列排布为 4 + 4 + 3，第 3 行第 4 格自然留空，不拉宽卡片、不补占位假卡）：

| 行 | `id` | 卡片标题 | `.source-rail` 短标签 |
|----|------|----------|-----------------------|
| 1 | `us_stocks` | 美股 | 美股 |
| 1 | `a_shares` | A 股 | A股 |
| 1 | `hk_cn_adr` | 港股 · 中概 | 港股中概 |
| 1 | `jp_kr_stocks` | 日韩股市 | 日韩 |
| 2 | `x_ai` | X · AI | AI |
| 2 | `hard_tech` | 硬科技 · 芯片/机器人 | 硬科技 |
| 2 | `central_banks` | 央行 · 财政 | 央行 |
| 2 | `fx_bonds` | 汇率 · 债市 | 汇债 |
| 3 | `commodities` | 商品 · 期货 | 商品 |
| 3 | `geopolitics` | 地缘政治 | 地缘 |
| 3 | `polymarket` | Polymarket | Polymarket |

- `.source-rail` 的 `aria-label` 动态生成为 `f"{len(columns)} 个来源"`。

## 2. 断点与网格布局

- 容器 `max-width`（`header`、`main`、`.links`、`footer`）由 `1280px` 放宽至 **`1440px`**。
- **桌面（`≥ 1200px`）**：`main` 为 `grid-template-columns: repeat(4, minmax(0, 1fr))`，`gap: 14px`；隐藏 `.source-rail`；`.link-row` 保持 4 列。
- **中屏（`640px – 1199px`）**：`main` 为 `grid-template-columns: repeat(2, minmax(0, 1fr))`，`gap: 14px`；`--page-pad-x: 24px`；保留 `.source-rail` 便于 11 栏跳转；`.link-row` 保持 2 列。
- **手机（`< 640px`）**：`main` 为 `1fr`，`gap: 12px`；保留吸顶 `.source-rail`；`.link-row` 为 1 列。

## 3. 顶部精简与动态「N 源」徽章

- 原写死的 `.chip-sources`（`七源 美股 / AI / ...`）改为动态计数徽章，全端显示，不再拼接全部来源名：
  - `<span class="chip chip-count"><b>{len(columns)} 源</b></span>`（11 源显示 `11 源`，旧 7 源 JSON 显示 `7 源`）。
- 保留 `<span class="chip"><b>更新</b> {update_chip}</span>`。
- 桌面顶栏纵向收紧：`header` `padding-top: 20px; padding-bottom: 12px`，`h1` `margin: 8px 0 6px`，`.meta` `margin-top: 10px`，确保 1440×900 首屏完整露出第一行 4 卡并见第二行顶部。
- `.sub-scroll` 文案由 `· 框内滚动默认 1–5` 改为 `· 框内滚动可看全部`。

## 4. 卡片高度、滚动区与行密度

- **桌面（`≥ 1200px`）与中屏（`≥ 640px`）**：
  - `.card`：`height: 400px`、`border-radius: 14px`、`padding: 12px 12px 8px`。横屏短视口（`max-width: 1199.98px` 且 `max-height: 500px` 且 `landscape`）同步改为 `min(400px, calc(100dvh - var(--sticky-offset) - env(safe-area-inset-bottom, 0px) - 24px))`。
  - `.card-head`：`padding-bottom: 8px; margin-bottom: 6px`；`h2` 字号 `0.95rem`，加 `white-space: nowrap; overflow: hidden; text-overflow: ellipsis; min-width: 0;` 防止长栏名（「硬科技 · 芯片/机器人」）折行；`.badge` 加 `flex-shrink: 0`，字号 `10.5px`，`padding: 2px 7px`。
  - `ol` 滚动区：`flex: 1; min-height: 0; overflow-y: auto; overflow-x: hidden; padding: 0 4px 4px 0; overscroll-behavior: contain; scrollbar-width: thin;`。
  - 桌面（`≥ 1200px`）紧凑行：`.row-link` 为 `grid-template-columns: 22px 1fr; gap: 8px; padding: 6px 6px; min-height: 36px; border-radius: 8px;`；`.rank` 为 `20px × 20px; border-radius: 6px; font-size: 11px; margin-top: 2px;`（约展示 6–7 条）。
- **手机（`< 640px`）**：`.card { height: auto; }`、整页自然滚动（`ol { overflow: visible; flex: none; }`）；保持触控友好 `.row-link { min-height: 48px; padding: 10px 8px; }` 与 `.rank { width: 24px; height: 24px; }`。

## 5. 标题与摘要行数截断

- 标题 `.item-title`：最多 **2 行截断**（`-webkit-line-clamp: 2`，`overflow-wrap: break-word`）。字号：桌面 `0.8125rem`（13px，行高 `1.4`）、中屏 `0.875rem`（14px）、手机 `0.9375rem`（15px）。
- 摘要 `.body p`：**1 行截断**（`white-space: nowrap; overflow: hidden; text-overflow: ellipsis`）。桌面字号 `0.72rem`，`margin-top: 2px`。`note` 为空时不渲染 `<p>`。

## 6. 新增栏空态样式

当 `status != "ok"` 或 `items` 为空时：
- 卡头正常展示栏目名，右侧 `.badge` 加 `.badge-empty` 修饰，文案改为 `待更新`（色值：`color: var(--muted); background: rgba(154,166,191,0.12); border-color: rgba(154,166,191,0.22);`，与有数据时的青绿 `TOP 10` 区分）。
- 正文区使用 `.empty-state` 替代原单行 `.empty`：
  - 布局：`flex: 1; display: flex; flex-direction: column; align-items: center; justify-content: center; gap: 6px; margin: 4px 0; padding: 16px; border: 1px dashed var(--card-border); border-radius: 10px; background: rgba(255,255,255,0.015); text-align: center;`（手机端加 `min-height: 120px`）。
  - 主文案：`暂无更新`（`0.875rem`，`color: rgba(238,242,255,0.78)`）。
  - 辅文案（`0.75rem`，`color: var(--muted)`）：
    - `status == "error"`：`本次抓取异常，稍后或次日 07:00 重试`
    - 其他（`empty` / 尚未抓取）：`每日 07:00 更新，首次抓取后自动展示`
