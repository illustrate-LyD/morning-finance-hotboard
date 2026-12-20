# 晨间财经热榜 · 11 源网格布局与样式规范（v1.1 榜单放大版）

面向实现：`/workspace/hotboard/build.py`（及 `docs/DATA_SCHEMA.md`）。  
视觉层次感与光影 Token 见 `/workspace/hotboard/docs/DEPTH_UPGRADE_SPEC.md`。  
本版调整原则：**保留现有视觉层次感与头部/页脚原有尺寸，只放大「榜单区块」（卡片与列表条目），不全站等比放大。**

## 1. 11 栏固定顺序与手机端短标签

兼容现有 7 源 JSON 与新 11 源 JSON，按 `columns[]` 实际顺序渲染；11 源标准顺序如下（4 列排布为 4 + 4 + 3，3 列排布为 3 + 3 + 3 + 2，末行空位自然留空，不拉宽卡片、不补占位假卡）：

| 行（4列） | `id` | 卡片标题 | `.source-rail` 短标签 |
|-----------|------|----------|-----------------------|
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

## 2. 断点与网格布局（四档自然过渡）

- 容器 `max-width`（`header`、`main`、`.links`、`footer`）：建议放宽至 **`1560px`**（在 1440px 视口下左右留 24px 边距，4 列每卡约 338px；更大桌面屏下可进一步舒展，利于 14.5px 标题与 13px 摘要阅读）。
- **宽桌面（`≥ 1440px`）**：`main` 为 **4 列** `grid-template-columns: repeat(4, minmax(0, 1fr))`，`gap: 14px`；隐藏 `.source-rail`；`.link-row` 保持 4 列。
- **常规桌面（`1200px – 1439px`）**：`main` 为 **3 列** `grid-template-columns: repeat(3, minmax(0, 1fr))`，`gap: 14px`；隐藏 `.source-rail`；`.link-row` 保持 4 列。
- **中屏 / 平板（`640px – 1199px`）**：`main` 为 **2 列** `grid-template-columns: repeat(2, minmax(0, 1fr))`，`gap: 14px`；`--page-pad-x: 24px`；保留 `.source-rail` 便于 11 栏跳转；`.link-row` 保持 2 列。
- **手机（`< 640px`）**：`main` 为 **1 列** `1fr`，`gap: 12px`；保留吸顶 `.source-rail`；`.link-row` 为 1 列。

## 3. 顶部与页脚（保持原尺寸，不放大）

- 头部 `header`（`.eyebrow`、`h1`、`.sub`、`.meta` / `.chip`）与底部 `.links` / `footer` **维持既有字号与间距，不随榜单区块放大**。
- 顶部动态计数徽章保持全端显示：`<span class="chip chip-count"><b>{len(columns)} 源</b></span>`（兼容 7 源 / 11 源），搭配 `<span class="chip"><b>更新</b> {update_chip}</span>`。
- `.sub-scroll` 文案保持 `· 框内滚动可看全部`。

## 4. 榜单区块尺寸、滚动区与行密度

- **桌面（`≥ 1200px`，含 3 列与 4 列）与中屏（`640–1199px`）**：
  - `.card`：**`height: 440px`**、`border-radius: 14px`、`padding: 12px 12px 8px`。横屏短视口（`max-width: 1199.98px` 且 `max-height: 500px` 且 `landscape`）同步改为 `min(440px, calc(100dvh - var(--sticky-offset) - env(safe-area-inset-bottom, 0px) - 24px))`。
  - `.card-head`：`padding-bottom: 8px; margin-bottom: 6px`；`h2` 字号微调至 `1rem`（16px，与 14.5px 条目标题保持明确主次），加 `white-space: nowrap; overflow: hidden; text-overflow: ellipsis; min-width: 0;` 防长栏名折行；`.badge` `flex-shrink: 0`（`10.5px`，`padding: 2px 7px`）。
  - `ol` 滚动区：`flex: 1; min-height: 0; overflow-y: auto; overflow-x: hidden; padding: 0 4px 4px 0; overscroll-behavior: contain; scrollbar-width: thin;`。
  - 条目行 `.row-link`：**`min-height: 44px`**、`grid-template-columns: 26px 1fr`、`gap: 9px`、`padding: 8px 6px`、`border-radius: 8px`。
  - 序号 `.rank`：**`width: 24px; height: 24px;`**、`border-radius: 7px`、字号 **`12px`**（`font-weight: 700`）、`margin-top: 1px`（桌面/中屏/手机三端统一 24×24 / 12px）。
- **手机（`< 640px`）**：`.card { height: auto; }`、整页自然滚动（`ol { overflow: visible; flex: none; }`）；`.row-link` 维持触控友好 `min-height: 48px; padding: 10px 8px; grid-template-columns: 26px 1fr; gap: 10px;`。

## 5. 标题与摘要行数截断

- **标题 `.item-title`**：最多 **2 行截断**（`-webkit-line-clamp: 2`，`overflow-wrap: break-word`）。
  - 桌面（`≥ 1200px`）与中屏（`640–1199px`）：**`14.5px`**（`0.90625rem`），`line-height: 1.42`（在 14–15px 范围内兼顾 4 列窄卡 2 行信息量与易读性，且中屏切桌面无字号跳变）。
  - 手机（`< 640px`）：保持 **`15px`**（`0.9375rem`），`line-height: 1.42`。
- **摘要 `.body p`**：**1 行截断**（`white-space: nowrap; overflow: hidden; text-overflow: ellipsis`）。
  - 桌面与中屏：**`13px`**（`0.8125rem`），`line-height: 1.38`，`margin-top: 3px`。
  - 手机：同步 **`13px`**（`0.8125rem`）。`note` 为空时不渲染 `<p>`。

## 6. 新增栏空态样式

当 `status != "ok"` 或 `items` 为空时：
- 卡头正常展示栏目名，右侧 `.badge` 加 `.badge-empty` 修饰，文案改为 `待更新`。
- 正文区使用 `.empty-state`（`flex: 1`，手机 `min-height: 120px`），具体降层与凹陷槽光影按 `DEPTH_UPGRADE_SPEC.md` §3.4 实现：
  - 主文案：`暂无更新`（`0.875rem`）。
  - 辅文案（`0.8125rem` / `13px`，与摘要字号呼应）：
    - `status == "error"`：`本次抓取异常，稍后或次日 07:00 重试`
    - 其他（`empty` / 尚未抓取）：`每日 07:00 更新，首次抓取后自动展示`
