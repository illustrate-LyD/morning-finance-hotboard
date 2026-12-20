# 晨间财经热榜 · 视觉层次感升级规范

面向实现：`/workspace/hotboard/build.py`（在完全保留 `/workspace/hotboard/docs/GRID_11_SPEC.md` 11 源 4 列网格、断点、440px 卡高与截断规则的前提下，仅升级表面层级、光影与视觉锚点）。  
参考方法：结合 B 站参考视频（BV13P4wzkEMi）核心层次感手法——**同色相 4 档明度阶梯、顶部受光微渐变、内高光 + 贴边深影 + 柔和外影组合、凹陷槽降层、以光影代粗描边、做到「刚好」即止**。

---

## 1. 同色相 4 档明度阶梯（Color-as-Elevation）

沿用冷蓝深色基调（色相约 222°–226°），用「越靠前越亮、凹陷区更暗」替代当前卡片与画布仅约 1.11:1 的发平对比：

| 层级变量 | 建议色值 | 角色与用途 |
|----------|----------|------------|
| `--surface-0` | `#070A12` | 页面画布底（最深），仅保留顶部克制环境光 |
| `--surface-recessed` | `#0A0E18` | 凹陷槽：空态虚线框底、Rank 4–10 序号槽 |
| `--surface-1` | `linear-gradient(180deg, #171E2E 0%, #111725 100%)` | 主卡片（有数据）与底部外链卡默认面，模拟上方受光 |
| `--surface-1-muted` | `#0E1320` | 空态卡（`.card.is-empty`）退后半层的卡片底，弱化视觉权重 |
| `--surface-2` | `#1E273B` | 抬升小控件：顶部 chip、`.source-rail` 胶囊、条目悬停底（hover 可到 `#243047`） |

> 性能与清晰度：主卡片 `.card` 建议**移除 `backdrop-filter: blur(10px)`**，改用实色微渐变 `--surface-1`，既消除 11 卡并发模糊开销，也让明度阶梯更干净利落。

---

## 2. 三组阴影 Token（顶部高光 + 双层外影 / 凹陷内影）

直接采用「顶部 1px 内高光 + 贴边深色接触影 + 柔和扩散影」三层组合，取代当前看不见的 4% 顶光与过散的外阴影：

```css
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
```

- **以光影代粗描边**：`.card` 外框减淡为 `1px solid rgba(155, 180, 225, 0.11)`，靠顶部内高光与贴边接触影立出边缘；桌面悬停卡片时边框微亮至 `rgba(138, 180, 255, 0.26)` 并切 `--shadow-m-hover`（不改变布局尺寸）。

---

## 3. 分区层次改造要点

### 3.1 头部与芯片（Header & Chips）
- **头部与网格分界**：`header` 底部加一条轻分隔线 `border-bottom: 1px solid rgba(155, 180, 225, 0.10)`（桌面维持原有紧凑纵向间距，确保 1440×900 首屏仍完整露出第一行 4 卡并见第二行顶部）。
- **`.chip` 抬升**：底色由 `rgba(255,255,255,0.03)` 升至 `--surface-2` + `--shadow-s` + `border: 1px solid rgba(155, 180, 225, 0.14)`。
- **`.chip-count`（`11 源`）锚点化**：底色用 `linear-gradient(180deg, rgba(138,180,255,0.18), rgba(138,180,255,0.09))` + `--shadow-s`，文字亮白，与「更新」chip 形成主次。

### 3.2 卡片头部与列表分隔（Card Head & Rows）
- **卡头雕刻分隔线**：`.card-head` 底部使用双线槽感：`border-bottom: 1px solid rgba(155, 180, 225, 0.12); box-shadow: 0 1px 0 rgba(0, 0, 0, 0.35);`，让标题区与滚动列表清晰分层。
- **条目微分隔与悬停抬升**：
  - `li + li .row-link` 顶部加极轻 `border-top: 1px solid rgba(155, 180, 225, 0.05)`（或底分隔去末项），降低高密度文字黏连感。
  - 桌面 `.row-link:hover`：背景升至 `rgba(138, 180, 255, 0.08)`，加 `box-shadow: inset 0 1px 0 rgba(255, 255, 255, 0.06)`。
- **滚动条降噪**：`ol::-webkit-scrollbar { width: 6px; }`，thumb 降为 `rgba(148, 168, 205, 0.22)`，hover 时 `0.38`，不抢卡片边缘视觉。

### 3.3 Top 1–3 与 Rank 4–10 分层
在 `build.py` 中为前 3 名保留 `.rank.top` 的同时增加 `.rank-1` / `.rank-2` / `.rank-3`（并在对应 `<li>` 或 `.row-link` 上加 `.is-top`），拉出「头名 > 二三名 > 常规条目」三层：

| 排名 | 序号底色 / 样式 | 序号文字 | 标题层级 |
|------|-----------------|----------|----------|
| **Rank 1** | `linear-gradient(180deg, #FFE09E 0%, #F5A63B 100%)` + `--shadow-s` + `0 0 10px rgba(245, 166, 59, 0.22)` | `#1A1206` | `#F4F7FF`，`font-weight: 600` |
| **Rank 2** | `linear-gradient(180deg, #E8C082 0%, #C68B42 100%)` + `--shadow-s` | `#1A1206` | `#F4F7FF`，`font-weight: 600` |
| **Rank 3** | `linear-gradient(180deg, #C8A27A 0%, #9A6F46 100%)` + `--shadow-s` | `#16100A` | `#F4F7FF`，`font-weight: 600` |
| **Rank 4–10** | 凹陷槽：`background: var(--surface-recessed); box-shadow: var(--shadow-inset); border: 1px solid rgba(155, 180, 225, 0.08);` | `#8593B0` | `#D6DFF0`，`font-weight: 500` |

### 3.4 空态卡（`.card.is-empty`）降层与凹陷槽
利用已有 `is-empty` 类名补齐 CSS，让空态退到有数据卡之后，不再与实卡争抢焦点：
- `.card.is-empty`：
  - `background: var(--surface-1-muted);`（纯深底，无顶部亮渐变）
  - `box-shadow: inset 0 1px 0 rgba(255, 255, 255, 0.05), 0 2px 8px rgba(0, 0, 0, 0.28);`
  - `border-color: rgba(155, 180, 225, 0.08);`
  - 卡头 `h2` 降为 `rgba(238, 242, 255, 0.72)`，保留现有灰底「待更新」`.badge-empty`。
- `.empty-state`（凹陷内槽）：
  - `background: var(--surface-recessed);`
  - `box-shadow: var(--shadow-inset);`
  - `border: 1px dashed rgba(155, 180, 225, 0.18);`
  - 保留既有主/辅两行文案结构不变。

### 3.5 吸顶来源条与底部外链卡
- **`.source-rail`**（中屏与手机）：底部加 `border-bottom: 1px solid rgba(155, 180, 225, 0.10); box-shadow: 0 4px 14px rgba(0, 0, 0, 0.38);`；胶囊 `.source-rail a` 升至 `--surface-2` + `--shadow-s`。
- **`.ext` 外链卡**：统一使用 `--surface-1` + `--shadow-s`（悬停切 `--shadow-m`），消除当前「外链卡反而比主卡片更有质感」的视觉倒挂。

---

## 4. 不可破坏的约束与验收检查项

1. **零布局回归**：严格保持 `GRID_11_SPEC.md` 的 1560px 容器、4（≥1440px）/ 3（1200–1439px）/ 2（640–1199px）/ 1（<640px）列断点、440px 桌面/中屏卡高，仅放大榜单区块而不放大头部/页脚、2 行标题 + 1 行摘要截断、手机 48px 触控行高、1440×900 首屏完整露出第一行 4 卡。
2. **数据快照提醒**：本地 `data/latest.json` 目前仍为 7 源，重生成线上 11 源页面时请基于最新 11 源快照，不要误覆回 7 源。
3. **克制红线**：不加高饱和霓虹外发光、不做大面积噪点纹理，保证高密度财经文字长时间扫读舒适。
4. **验收必看**：桌面 1440px 下「有数据卡 vs 空态卡」分层清晰、顶部内高光与贴边阴影肉眼可见、Rank 1/2/3 与 4–10 梯度明确、手机 390px 吸顶条与卡片不粘连。
