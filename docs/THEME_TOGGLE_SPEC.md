# 晨间财经热榜 · 日间 / 夜间双主题与切换按钮规范

面向实现：`/workspace/hotboard/build.py`（纯静态内联 CSS/JS，无外部依赖）。  
基线约束：严格保持 `GRID_11_SPEC.md`（v1.1）的 4/3/2/1 列断点、440px 卡高、14.5px 标题 / 13px 摘要、24×24 序号，以及 `DEPTH_UPGRADE_SPEC.md` 与 `REORDER_SPEC.md` 的层次感与交互结构，**不增高页头、手机端不挤换行**。

---

## 1. 右上角按钮组（`.header-actions`）

- **结构**：在 `.header-top` 右侧用 `.header-actions`（`display: inline-flex; align-items: center; gap: 8px; flex-shrink: 0;`）包裹两枚次级按钮，顺序为 **日/夜切换按钮（`.btn-theme`）在左，「调整顺序」（`.btn-reorder`）在右**。
- **视觉统一**：`.btn-theme` 与 `.btn-reorder` 共享同一套按钮骨架（`background: var(--surface-2); box-shadow: var(--shadow-s); border: 1px solid var(--btn-border); border-radius: 10px; height: 36px; font-size: 13px; color: var(--text);`）。
- **图标与文案**：
  - 使用内联 15px SVG（太阳 / 月亮图标，无外部图标库）。
  - **桌面与中屏（`≥ 640px`）**：图标 + 短文案（深色态显示 太阳 + `日间`，浅色态显示 月亮 + `夜间`），`padding: 0 11px`。
  - **手机（`< 640px`）**：`.btn-theme` 自动切为**纯图标方钮**（`width: 40px; height: 40px; padding: 0; justify-content: center;`），隐藏文字 span，确保与 `.btn-reorder` 并排时不挤占 `h1`、不触发折行。
- **无障碍属性**：
  - 深色态：`aria-label="切换到日间模式"`、`title="切换到日间模式"`、`aria-pressed="false"`；
  - 浅色态：`aria-label="切换到夜间模式"`、`title="切换到夜间模式"`、`aria-pressed="true"`。

---

## 2. 浅色（日间）主题设计 · Cool Slate Daylight

通过 `html[data-theme="light"]` 覆盖 CSS 变量（默认与 `html[data-theme="dark"]` 保持现有深色冷蓝主题一字不变）。  
核心原则：**浅冷灰画布衬托纯白抬升卡片，避免刺眼纯白对纯白；沿用同色相 4 档明度阶梯与顶部高光 + 双层柔影，所有正文与摘要满足 WCAG AA（≥ 4.5:1）。**

### 2.1 表面明度阶梯（`html[data-theme="light"]`）

| 变量 | 日间色值 | 用途与层次说明 |
|------|----------|----------------|
| `--bg0` / `--surface-0` | `#EDF1F7` | 页面画布底（柔和浅冷灰，零刺眼感）；顶部环境光改为极淡冷蓝/薄荷光晕 `rgba(59,130,246,0.08)` 与 `rgba(16,185,129,0.05)` |
| `--bg1` | `#E7ECF4` | 画布顶部微渐变起点 |
| `--surface-recessed` | `#E4EAF3` | 凹陷槽：空态虚线框底、Rank 4–10 序号槽 |
| `--surface-1` | `linear-gradient(180deg, #FFFFFF 0%, #F9FBFE 100%)` | 有数据主卡片与底部 `.ext` 外链卡，明显抬高于 `#EDF1F7` 画布 |
| `--surface-1-muted` | `#F3F6FA` | 空态卡（`.card.is-empty`）退后半层，弱于纯白实卡 |
| `--surface-2` | `#FFFFFF` | 抬升控件：顶部 chip、`.btn-theme`、`.btn-reorder`、`.source-rail a`、抽屉列表项（悬停 `#F3F7FD`） |

### 2.2 光影与描边（`html[data-theme="light"]`）

```css
--card-border: rgba(15, 23, 42, 0.09);
--card-border-hover: rgba(29, 95, 214, 0.30);
--btn-border: rgba(15, 23, 42, 0.11);
--divider: rgba(15, 23, 42, 0.08);
--row-divider: rgba(15, 23, 42, 0.05);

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
```

### 2.3 文字、徽章与排名（WCAG AA 校验）

- **文字对比**：
  - `--text`（h1 / 卡头 / Top 1–3 标题）：`#0F172A`（白底对比 ~17.8:1）
  - Rank 4–10 标题：`#1E293B`（`font-weight: 500`，白底对比 ~14.6:1）
  - `--muted`（摘要 / 页脚 / 副标题 / 空态说明）：`#4B5970`（白底 ~7.0:1，画布 ~6.1:1，远超 AA 4.5:1）
  - `--accent`（eyebrow / 悬停标题 / 焦点外框 / 自定义圆点）：`#1D5FD6`（白底 ~5.8:1）
  - `--accent2`（`TOP 10` 徽章）：文字 `#0F766E`，底 `rgba(15, 118, 110, 0.10)`，边 `rgba(15, 118, 110, 0.24)`
- **Top 1–3 与 4–10 序号**：
  - **Rank 1**：`linear-gradient(180deg, #FCD34D 0%, #E59A1B 100%)`，文字 `#1A1206`（柔和暖金，不刺眼）
  - **Rank 2**：`linear-gradient(180deg, #E6C28B 0%, #C48B44 100%)`，文字 `#1A1206`
  - **Rank 3**：`linear-gradient(180deg, #D7B492 0%, #A87B54 100%)`，文字 `#16100A`
  - **Rank 4–10**：`background: var(--surface-recessed)` + `--shadow-inset`，文字 `#4B5970`（对比 ~5.6:1）
- **交互态**：
  - 条目行 `.row-link:hover`：`background: rgba(29, 95, 214, 0.06)`，标题切 `--accent` 并带下划线；
  - 键盘焦点 `:focus-visible`：`outline: 2px solid var(--accent); outline-offset: 2px;`。

### 2.4 全组件浅色适配清单

- **Header 与 `.chip-count`**：`.eyebrow` 改淡蓝底 `rgba(29,95,214,0.08)` + 边 `rgba(29,95,214,0.22)`；`.chip-count`（`11 源`）改 `linear-gradient(180deg, rgba(29,95,214,0.12), rgba(29,95,214,0.06))`，文字 `#123B8A`；`.card-head` 下分隔线用 `var(--divider)` + `0 1px 0 rgba(255,255,255,0.8)` 做出浅色浮雕槽线。
- **空态卡（`.card.is-empty` & `.empty-state`）**：`.badge-empty` 用 `rgba(75,89,112,0.10)` 底 + `#4B5970` 字；`.empty-state` 虚线边 `rgba(15,23,42,0.14)` + `--surface-recessed` + `--shadow-inset`。
- **吸顶来源条（`.source-rail`）**：背景 `rgba(237, 241, 247, 0.92)` + `backdrop-filter: blur(10px)` + 底边 `rgba(15,23,42,0.08)` + `box-shadow: 0 4px 12px rgba(15,23,42,0.06)`；胶囊按钮 `#FFFFFF` + `--shadow-s`。
- **「调整顺序」抽屉（`.reorder-drawer`）**：背景 `#F6F8FC`、遮罩 `rgba(15,23,42,0.32)`、列表项 `#FFFFFF` + `--shadow-s`、↑/↓ 按钮 `#F1F5F9`（hover `#E2E8F0`），拖拽高亮边 `#1D5FD6`。
- **滚动条**：`html[data-theme="light"] { color-scheme: light; }`，`ol::-webkit-scrollbar-thumb` 调为 `rgba(71, 85, 105, 0.24)`（hover `0.42`），Firefox `scrollbar-color: rgba(71,85,105,0.32) transparent`。

---

## 3. 默认态、持久化与防闪烁（Zero FOUC）

- **存储 Key**：`localStorage` 键名固定为 `hotboard_theme_v1`，值仅接受 `"dark"` 或 `"light"`；未设置或读取异常时**默认 `"dark"`**。
- **无闪烁首屏初始化**：在 `<head>` 中（`<style>` 之前）放置极短同步内联 `<script>`：
  1. 读取 `localStorage.getItem('hotboard_theme_v1')`（加 `try/catch`）；
  2. 立即设置 `document.documentElement.setAttribute('data-theme', theme)`；
  3. 同步更新 `<meta name="theme-color">`（深色 `#070a12`，浅色 `#edf1f7`）与 `<meta name="color-scheme">`（`dark` / `light`）。
- **即时切换**：点击 `.btn-theme` 时切换 `data-theme`、写入 `localStorage`、更新按钮图标/文案/`aria-label`/`aria-pressed` 与 `meta[name="theme-color"]`，无需刷新页面。

---

## 4. 验收要点

1. 默认打开为深色主题，与当前线上视觉无回归；点右上角日间按钮后，全站（页头、11 卡、空态、外链卡、滚动条、吸顶 `.source-rail`、排序抽屉）同步切至浅色层次风，无残留深色色块或低对比文字。
2. 浅色态刷新页面无深色闪烁（FOUC），`<meta name="theme-color">` 同步变更为 `#edf1f7`。
3. 手机 390px 宽度下，右上角纯图标日/夜钮与「调整顺序」并排不换行、不遮挡主标题。
