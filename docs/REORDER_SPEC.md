# 晨间财经热榜 · 手动调整板块顺序 UI 与交互规范

面向实现：`/workspace/hotboard/build.py`（纯静态内联 JS/CSS，无外部依赖）。  
视觉与布局基线：严格沿用 `/workspace/hotboard/docs/GRID_11_SPEC.md`（v1.1）与 `/workspace/hotboard/docs/DEPTH_UPGRADE_SPEC.md`，**不增高页头、不破坏 1440×900 首屏 4 卡露出**。

---

## 1. 右上角入口按钮（Header 右侧）

- **位置**：在 `<header>` 顶部增加 flex 行 `.header-top`（`display: flex; align-items: flex-start; justify-content: space-between; gap: 16px;`），左侧放 `.eyebrow` 与 `h1`，右侧放入口按钮 `.btn-reorder`（对齐标题区右上角）。
- **文案与图标**：内联 14px 上下排序 SVG 图标 + `调整顺序`（`< 360px` 极窄屏可自动缩为图标 + `排序`）。
- **视觉样式**（贴合深色层次风，不抢主标题）：
  - `background: var(--surface-2);`（`#1E273B`）
  - `box-shadow: var(--shadow-s);`
  - `border: 1px solid rgba(155, 180, 225, 0.16);`
  - `border-radius: 10px; height: 36px; padding: 0 12px; font-size: 13px; font-weight: 500; color: var(--text);`
  - 悬停态：`background: #243047; border-color: rgba(138, 180, 255, 0.35);`
  - 移动端（`< 640px`）：`min-height: 40px` 保证触控面积，保持右对齐不挤占 `h1`。
- **自定义状态提示**：当 `localStorage` 中存在非默认顺序时，按钮内右上/文字右侧显示一个 `6px` 冷蓝小圆点（`var(--accent)`），提示当前已启用自定义排序。

---

## 2. 排序交互（轻量抽屉，桌面右滑 / 手机底弹）

采用独立排序抽屉而非直接整页拖拽 440px 高卡，避免跨行滚屏误触，且一屏可纵览全部 11 栏：

- **桌面与中屏（`≥ 640px`）**：右侧滑出抽屉，`width: 360px; max-width: 92vw; height: 100dvh;`，背景 `#111725` + `--shadow-m` + 左边线 `1px solid rgba(155, 180, 225, 0.16)`；背后遮罩 `rgba(4, 7, 13, 0.55)`，点击遮罩或按 `Esc` 关闭。
- **手机（`< 640px`）**：底部弹出抽屉，`width: 100%; max-height: 82dvh; border-radius: 16px 16px 0 0;`，内部列表纵向滚动，底部留 `env(safe-area-inset-bottom, 0px)`。
- **抽屉三段结构**：
  1. **顶栏**：标题「调整板块顺序」+ 小字说明「拖拽或点上下键调整，实时生效并自动保存」+ 右上角关闭按钮 `×`（`aria-label="关闭"`）。
  2. **列表区**：按当前展示顺序渲染全部板块（每项 `min-height: 44px; padding: 6px 10px; border-radius: 10px; background: var(--surface-2); box-shadow: var(--shadow-s); border: 1px solid rgba(155,180,225,0.12);`，项间距 `8px`）：
     - **左侧**：拖拽手柄图标（`⋮⋮`，`cursor: grab`）+ 当前顺序号（`1`–`11`，`tabular-nums`，`color: var(--muted)`）+ 板块名称（单行省略；若该栏为空态可附极淡「待更新」标签）。
     - **右侧**：**上移（↑）/ 下移（↓）** 两个 `32×32px` 次级图标按钮（首项禁用上移、末项禁用下移，兼顾触控与键盘操作，`aria-label="上移 美股"`）。
     - **拖拽反馈**：桌面支持拖拽排序（HTML5 Drag & Drop 或 Pointer Events）；拖拽项边框高亮 `var(--accent)` 并微降透明度，目标插入位显示 `2px` 冷蓝指示线。
  3. **底栏（固定）**：
     - 左侧：「恢复默认」次级按钮（当前已是默认顺序时 `disabled` 降透明）。
     - 右侧：简短保存反馈文案（每次调整立即显示 `已保存`，恢复默认显示 `已恢复默认顺序`，约 1.8 秒后淡出，使用 `aria-live="polite"`）。

---

## 3. 实时生效、持久化与兼容规则

- **存储 Key**：`localStorage` 使用固定键 `hotboard_column_order_v1`，存储板块 `id` 字符串数组 JSON（例如 `["a_shares","us_stocks",...]`）。
- **双区同步**：任意调整或恢复默认时，**立即同步重排 `<main>` 中的 `.card[id]` 与 `.source-rail` 中的 `a[href="#..."]`**，使桌面网格与手机吸顶导航保持同一顺序。
- **防首屏闪动**：在 `</body>` 前通过轻量内联脚本立即读取 `localStorage` 并重排 DOM（无需等外部资源），减少首屏顺序跳变。
- **向前兼容与容错**：
  - 快照新增板块 `id`（不在本地缓存中）时，**自动按默认顺序追加至末尾**；
  - 本地缓存中若含已下线/不存在的 `id`，静默忽略；
  - 若 `localStorage` 不可用（隐私模式/受限环境）或数据损坏，静默回退默认顺序且不影响页面正常浏览；
  - 保留页面初始默认顺序（来自构建期 HTML 顺序），作为「恢复默认」基准。
- **无障碍**：抽屉设置 `role="dialog" aria-modal="true"`，打开时焦点移入抽屉，关闭时焦点回到 `.btn-reorder`；支持 `Esc` 关闭与键盘 Tab 操控上下移按钮。

---

## 4. 验收要点

1. 桌面 1440px 与 1280px：右上角「调整顺序」按钮与标题区齐平，不拉高页头，第一行卡片仍完整露在首屏。
2. 排序与持久化：拖拽或点 ↑/↓ 后，背后卡片网格与 `.source-rail` 同步变化；刷新页面后顺序保留；点「恢复默认」立刻还原且清除自定义圆点。
3. 新源兼容：模拟旧 7 源缓存打开 11 源页面，其余 4 个新栏自动追加在末尾、不丢失。
4. 手机 390px：右上角按钮可点不重叠，底部抽屉可流畅用 ↑/↓ 排序并关闭。
