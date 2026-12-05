# Lavender 客户端 UI 统一规范与只读设计审查

> 审查范围：`D:\Lavender\client\src`（分支 `feat/ui-polish`），全量扫描 40 个非 `components/ui` 的 `.tsx` 文件 + `src/index.css` + `docs/v5-design-tokens.md`。  
> 目标：**全客户端统一采用 `components/ui`（Radix 原语 + Pine `base-nova` 样式）+ 语义主题变量**，消除各页面手写控件、任意像素值与组件默认样式覆写。

---

## 1. 统一规则（短）

### 1.1 组件选型白名单

严禁在业务页面手写原生 `<button>`、`<input>`、`<select>`、`<textarea>`、`<details>` 或用 `<div>` 拼装同类控件；严禁通过 `className` 覆写组件库内置的圆角（如给 `Button`/`Input` 加 `rounded-full`）、默认高度（如 `h-7`/`h-[30px]`/`h-auto`）、默认内边距（如给 `Card`/`Alert` 重写 `py-*`/`px-*`）或毛玻璃（`backdrop-blur-*`，同时避免 WebView2 合成开销）。

| 界面元素 | 唯一允许组件 | 允许的 `variant` / `size` | 禁止事项 |
| --- | --- | --- | --- |
| **主按钮** | `Button` | `variant="default"`；表单/弹窗用 `size="default"`（`h-8`，32px），行内/卡片用 `size="sm"`（`h-7`，28px），紧凑操作用 `size="xs"`（`h-6`，24px） | 禁止 `rounded-full`、`h-7`/`h-8` 手动覆写 |
| **次按钮** | `Button` | 取消/次级动作统一 `variant="outline"`；低优先级辅助用 `variant="secondary"` 或 `variant="ghost"`；行内文字跳转用 `variant="link"`；`size` 同上 | 禁止同一弹窗内取消按钮混用 `ghost` 与 `outline` |
| **图标按钮** | `Button` | `variant="ghost"`（工具栏/关闭）或 `variant="outline"`（独立操作）；`size="icon"`（32px）、`size="icon-sm"`（28px，顶栏/输入栏）或 `size="icon-xs"`（24px，行内/卡片角标） | 禁止 `size-5`/`size-6`/`rounded-full` 手写圆形按钮 |
| **列表行** | `ItemGroup` + `Item`（侧栏用 `SidebarMenuButton` / `SidebarMenuSubButton`） | `Item` 仅用 `variant="default" \| "outline" \| "muted"`，`size="sm"`（紧凑列表）或 `size="default"`（富内容行） | 禁止 `<button>` + `rounded-[10px] hover:bg-foreground/[0.05]` 手写行 |
| **卡片** | `Card` + `CardHeader`/`CardTitle`/`CardDescription`/`CardAction`/`CardContent`/`CardFooter` | 使用 Pine `base-nova` 无阴影发丝线（`ring-1 ring-foreground/10`），允许 `size="default"`（16px）或 `size="sm"`（12px），`CardFooter` 带 `bg-muted/50`；继续废弃 `variant="tray"` 与双层 `.card-tray` 壳 | 禁止覆写 `Card` 的 `py-*`/`px-*`/`gap-*`/`rounded-[20px]`；禁止手写 `div.rounded-xl.border.bg-card` |
| **弹窗** | `Dialog` + `DialogContent`/`DialogHeader`/`DialogTitle`/`DialogDescription`/`DialogFooter` | 保持默认 `p-6 gap-4 sm:max-w-md`（宽表单可传 `sm:max-w-lg`）；默认保留右上角 `showCloseButton` | 禁止手写 `div` 替代 `DialogHeader`；禁止覆写 `DialogTitle` 字号 |
| **抽屉** | `Sheet` + `SheetContent`/`SheetHeader`/`SheetTitle` | `side="left"`（移动端侧栏/搜索）或 `side="right"`（上下文侧栏） | 禁止手写 `fixed`/`absolute` 滑出面板 + 手动监听 Escape |
| **表单** | `FieldGroup` + `Field` + `FieldLabel` + `FieldDescription` + `FieldError`；控件用 `Input` / `Textarea` / `Checkbox` / `Switch` / `RadioGroup` / `ToggleGroup` / `DropdownMenu`（单选替代缺失的 `Select`） / `Calendar` | `Input` 用 `variant="default"`；分段切换用 `ToggleGroup variant="outline" size="sm"`；开关只用 `Switch` | 禁止原生 `<input>`/`<select>`/`<textarea>`；禁止手写 `role="switch"` 与手写月历；禁止给 `Input`/`ToggleGroupItem` 加 `rounded-full` |
| **状态标记** | `Badge`（文字标签）；极小状态点仅用 `size-1.5 rounded-full` + 语义状态色 | `Badge` 仅用 `variant="default" \| "secondary" \| "outline" \| "destructive"` | 禁止覆写 `Badge` 的 `px-1`/`py-0`/`text-[9px]`/`text-[10px]`/`text-[11px]` |
| **错误提示** | `Alert` + `AlertTitle` + `AlertDescription`（表单字段校验用 `FieldError`） | `variant="destructive"`（错误）/ `variant="default"`（中性提示）；动作按钮放进 `AlertDescription` 内用 `Button variant="outline" size="xs"` | 禁止裸 `<p role="alert">`；禁止用 `flex` + `col-start-1` 破坏 `Alert` 内置 `grid-cols-[0_1fr]` 布局 |
| **空态** | 统一使用 `Empty`（`EmptyHeader`/`EmptyMedia`/`EmptyTitle`/`EmptyDescription`/`EmptyContent`）；命令面板内用 `CommandEmpty` | `EmptyMedia` 用 `variant="default" \| "icon"` | 禁止借用 `CardDescription` 裸放弹窗，禁止手写居中 `<div>` 或虚线框空态 |
| **加载** | `Skeleton`（列表/区块骨架，**必须**带宽高如 `h-16 w-full`，内置 300ms `skeleton-wait` 防闪烁）；AI 工作中/流式等待唯一使用 `<Pulse />`（锁步步进灰点）；按钮内加载直接用文案 `加载中…` + `disabled` | 无变体 | 禁止空 `<Skeleton />`（0px 高度不可见）；禁止呼吸点与弹跳三点；禁止手写进度条（改用 `Progress`） |

### 1.2 间距、字号与颜色档位

- **间距仅用 3 档**：
  - 紧凑（元素内/图标与文字）：`gap-1.5`（6px）或 `gap-2`（8px），内边距 `p-3`（12px）
  - 常规（表单项/卡片区/列表区）：`gap-3`（12px）或 `gap-4`（16px），内边距 `p-4`（16px）
  - 宽松（弹窗/大卡片）：组件默认 `p-6`（24px）与 `gap-6`（24px）
- **圆角仅用主题档位**：`rounded-sm` / `rounded-md` / `rounded-lg` / `rounded-xl`（严禁 `rounded-[5px]`、`rounded-[7px]`、`rounded-[9px]`、`rounded-[10px]`、`rounded-[12px]`、`rounded-[14px]`、`rounded-[18px]`、`rounded-[20px]`、`rounded-2xl`）。
- **字号仅用 5 档**（严禁一切任意字号 `text-[8px]`–`text-[22px]`；Markdown 正文标题单列阶梯 `text-lg`/`text-xl`/`text-2xl` 配 `font-medium`）：
  - `text-xs`（12px）：辅助说明、时间戳、元信息、徽章、紧凑按钮
  - `text-sm`（14px）：界面正文、列表标题、表单标签、标准按钮
  - `text-read`（15px / 1.625 行高）：对话长文本阅读正文
  - `text-base`（16px）：顶栏视图标题、卡片主标题
  - `text-xl`（20px）：聊天空态欢迎大标题
- **图标尺寸仅用 3 档**：`size-3.5`（14px，紧凑行内）、`size-4`（16px，默认按钮/菜单/顶栏）、`size-5`（20px，空态/头图），严禁 `size-[13px]`/`size-[15px]`/`size-[18px]`。
- **颜色只用 shadcn 主题语义类与 Pine 语义色**：
  - 表面与文字：`bg-background`、`bg-card`、`bg-popover`、`bg-secondary`、`bg-muted`、`bg-accent`、`bg-sidebar`、`bg-sidebar-accent`、`text-foreground`、`text-muted-foreground`、`text-faint`、`text-primary`、`text-destructive`、`text-warn`、`bg-warn-soft`、`text-info`、`text-add`、`text-del`、`border-border`、`border-line-soft`、`border-input`、`ring-ring`（统一 1px `--ring: var(--faint)` 聚焦，无 3px 光晕）
  - 状态色：`bg-status-running` / `text-status-running`、`bg-status-attention`、`bg-status-error`、`bg-status-idle`
  - **全部废弃**：`text-ink`、`text-dim`、`bg-lav`、`text-bot`、`bg-bot`、`--surface-*`、`--capsule-*`、`--card-tray-*`、`--sidebar-hover`、`--popover-shadow`，以及一切紫/粉紫与硬编码色（`bg-black/50`、`text-white`、`hover:bg-[#ff655d]`、`text-red-400/70`）。

---

## 2. 主题变量对比与建议

对比 [`client/src/index.css`](file:///D:/Lavender/client/src/index.css) 与 [`docs/v5-design-tokens.md`](file:///D:/Lavender/docs/v5-design-tokens.md)：

| 维度 | `client/src/index.css`（现状） | `docs/v5-design-tokens.md`（参考图推导） | 建议采用哪边与理由 |
| --- | --- | --- | --- |
| **主色 `--primary` / `--ring`** | 中性黑白（浅 `#18181b` / 深 `#e4f0fb`），`--ring: var(--faint)` + 1px 聚焦（去 3px 光晕），并补齐 `--faint`/`--warn`/`--warn-soft`/`--info`/`--line-soft`/`--add`/`--del` 语义色 | 暖沙金 `#8f744f`（浅）/ `#a68c67`（深），并新增 `--accent-lavender`（`#7b6899`/`#9b89b8`） | **以 `index.css` 为准**。保持中性基底与禁紫约束，同时吸收 Pine 的低干扰 1px `--faint` 聚焦与 5 层表面语义色。 |
| **侧栏主色 `--sidebar-primary` / `--sidebar-ring`** | 与 `--primary` / `--ring` 一致的中性黑白与 `--faint` 聚焦 | 沙金色 `#8f744f` / `#a68c67` | **以 `index.css` 为准**：保持与 `--primary` / `--ring` 一致（`--sidebar-ring: var(--faint)`）。 |
| **深色基底与侧栏层次** | Pine 5 层深灰蓝中性层次：画布 `--bg: #1b1e28`、卡片 `--surface: #1e212c`、抬升 `--raised: #232633`、下沉 `--sunk: #171922`、侧栏 `--side: #13151d`，次文字 `--text-muted: #a6accd` | 画布 `#1a1c21`，侧栏反亮 `#212227`，次文字 `#6b6e78`（在 `#212227` 上对比度仅 ~3.0:1） | **以 `index.css` 为准**。Pine 5 层明度递进 + 侧栏微沉层次清晰，文字对比度健康，且避免纯黑发灰。 |
| **浅色基底与边框** | 纯白 `--bg: #ffffff`，侧栏 `--side: #f7f7f5`，边框 `--line`，次文字 `#71717a`（5 层表面语义与深色同构） | 暖白 `#fcfcfb`，侧栏 `#f5f5f4`，次文字 `#8c8c94` | **以 `index.css` 为准**。中性灰阶无暖黄偏色，与 Pine 5 层表面语义完全对齐。 |
| **圆角与控件几何** | `--radius: 0.625rem`（10px），通过 `@theme inline` 推导 `sm(6)/md(8)/lg(10)/xl(14)` | 另起 `--radius-sm: 7px`、`--sidebar-row-h: 28px` | **以 `index.css` 为准**。v5 的 `7px`/`28px` 与 shadcn `rounded-md`(8px) 和 `h-8`(32px) 冲突，是侧栏充斥 `h-[30px]`、`rounded-[7px]` 的根源。 |
| **字体与排版细节** | 已采纳 `Inter` + `Microsoft YaHei UI`、OpenType `cv02/03/04/11`、`font-synthesis-weight: none` | 同左（§6、§9 的 Windows 清晰度策略） | **保留 `index.css` 现有字体配置**（这部分 v5 文档有充分 Windows 渲染依据且已落地）。 |
| **壁纸与全局毛玻璃** | 未实现；`dialog.tsx` 明确注释规避 WebView2 全屏 `backdrop-filter` 卡顿 | §8 提议透明侧栏 + 壁纸 + 毛玻璃 | **拒绝 v5 §8**，保持纯色主题表面，同时清除现有零散 `backdrop-blur-*`。 |
| **历史遗留别名** | `index.css` L59–62/148–151/275–278 残留 `--lav`/`--bot`/`--ink`/`--dim`，以及 `--surface-*`、`--capsule-*`、`--composer-*`、`--card-tray-*`、`--sidebar-hover`、`--popover-shadow` | 无此批旧变量 | **清理 `index.css`**：业务文件替换完毕后，删除 `--lav`/`--bot`/`--ink`/`--dim` 及平行表面变量，全部收敛回 shadcn 标准变量（仅保留 `--status-*` 与 `--diff-*` 语义色）。 |

---

## 3. 全量违规清单（40 个文件，共 211 处）

按「用户最常看到」顺序排列：**主聊天 → 侧栏 → 顶栏与壳层 → 线程页/右栏/子页面 → 设置/连接器/搜索等弹窗**。零违规文件亦列出以确认全覆盖。

### 分组 1：主聊天（13 个文件，57 处）

#### 1. [`Chat.tsx`](file:///D:/Lavender/client/src/Chat.tsx)（18 处）
- **L376**（覆写默认）：`Button variant="ghost" size="xs"` 覆写 `h-auto px-0 py-0 hover:bg-transparent` → 改为 `Button variant="link" size="xs"` 或纯文本触发元素。
- **L663**（覆写默认）：`Button` 覆写 `h-auto w-fit max-w-[72%] opacity-50` 充当消息引用条 → 改为 `Item variant="muted" size="sm"`（`asChild`）。
- **L759–761**（覆写默认）：`Button variant="ghost"` 覆写 `h-auto overflow-hidden rounded-xl bg-background/40 p-0` 包裹图片 → 改为标准缩略图容器 `rounded-lg border border-border overflow-hidden`。
- **L1021**（任意字号）：`MessageHeader` 覆写 `text-[11px]` → 移除字号覆写，保持默认 `text-xs`。
- **L1212–1221**（手写卡片/旧变量）：`ActionApprovalCard` 手写 `<div className="... rounded-xl border bg-card px-4 py-3">`、旧变量 `text-ink`/`text-dim`、任意字号 `text-[11px]`、自定义代码块 `bg-[var(--surface-code)] max-h-[200px]` → 改为 `Card` + `CodeBlock`（或 `bg-muted text-xs max-h-52`）。
- **L1232, L1234**（手写错误）：裸 `<p role="alert" className="text-ink">` → 改为 `Alert variant="destructive"`。
- **L1258–1261, L1271–1272**（手写卡片/错误）：`AdapterCooldownCard` 手写 `<section className="rounded-xl border bg-card px-4 py-3">` + `text-dim` + 裸 `<p role="alert">` → 改为 `Card` + `Alert variant="destructive"`。
- **L1264–1267**（原生控件）：原生 `<select>` 选择外部适配器 → 改为 `DropdownMenu` + `DropdownMenuRadioGroup`。
- **L1279–1282**（原生控件/旧变量）：`AttachmentPill` 图片分支原生 `<button>` + `bg-[var(--surface-media)]` → 改为统一缩略图容器 + `bg-muted`。
- **L1301, L1307, L1346, L1356**（旧变量/手写错误）：`ProviderWaitRow` 与 `HandlePromotionRow` 使用 `text-dim` 与裸 `<span role="alert">` → 改为 `Item size="sm"` + `text-muted-foreground` / `text-destructive`。
- **L1672, L1722**（覆写默认）：`Button variant="outline" size="sm"` 覆写 `text-xs text-dim`（L1672），`Button variant="ghost" size="sm"` 覆写 `h-auto px-1 py-0.5`（L1722）→ 统一改为 `size="xs"` 并移除高度/内边距覆写。
- **L3117**（内联 style）：划词浮层 `style={{ left: selectionPopup.x, top: selectionPopup.y }}` → 属动态选区坐标（可受控保留，或迁至 Radix `PopoverAnchor` 虚拟锚点）。
- **L3198**（任意字号）：欢迎标题 `text-[22px]` → 改为 `text-xl`。
- **L3282**（重度覆写）：「回到底部」`Button variant="secondary" size="sm"` 覆写 `h-8 rounded-full border-[var(--capsule-border)] bg-[var(--capsule-bg)] shadow-[var(--capsule-shadow)] backdrop-blur-md text-xs` → 改为 `<Button variant="outline" size="sm" className="pointer-events-auto shadow-sm">`。
- **L3291, L3306, L3315**（手写卡片/错误）：轻后台操作与供应商排队手写 `<section className="rounded-xl border bg-card px-3 py-2">`，错误条手写 `<div role="alert" className="rounded-xl border bg-secondary">` → 改为 `Card` 与 `Alert variant="destructive"`。
- **L3323–3335, L3356–3369**（手写控件/原生按钮）：审批引用与回复引用预览条手写 `rounded-2xl bg-secondary/75 backdrop-blur-xl`、任意字号手写徽章（`text-[11px]`/`text-[10.5px]`/`text-[10px]`）及原生 `<button>`（L3358）→ 改为 `Item variant="muted" size="sm"` + `Badge variant="outline"` + `Button variant="ghost" size="xs"`。
- **L3413, L3426, L3443–3450, L3492**（原生控件/覆写默认）：输入区 `.composer` 胶囊样式 + `min-h-[48px]`、原生 `<textarea>`（L3443）、附件与发送 `Button size="icon-sm"` 覆写 `rounded-full`（L3426, L3492）→ 改为 `rounded-lg border border-input bg-card` + `Textarea` + 默认 `Button size="icon-sm"`。
- **L3524–3526, L3560–3587**（覆写默认/原生按钮）：`@` 提及 `PopoverContent` 覆写 `rounded-xl bg-popover/95 p-1.5 shadow-lg backdrop-blur-xl`、`text-[11px]`、手写 `listbox` + 原生 `<button role="option">` → 改为默认 `PopoverContent` + `Command` / `CommandList` / `CommandItem`。

#### 2. [`components/chat/ChatAttachmentCards.tsx`](file:///D:/Lavender/client/src/components/chat/ChatAttachmentCards.tsx)（13 处）
- **L121–122, L126, L135, L140, L149, L157, L162, L166**（手写卡片/任意字号）：文件附件手写 `h-[64px] w-[204px] rounded-2xl`、任意字号 `text-[9px]`/`text-[12px]`/`text-[11px]` → 改为 `Item variant="outline" size="sm"` + `text-xs`。
- **L179–185**（手写进度/内联 style）：手写上传进度条 + `style={{ width }}` → 改为 `Progress`。
- **L190**（原生按钮）：重试原生 `<button>`（`rounded-full bg-destructive/15`）→ 改为 `Button variant="destructive" size="icon-xs"`。
- **L202**（原生按钮）：移除文件原生 `<button>`（`size-[18px] rounded-full`）→ 改为 `Button variant="outline" size="icon-xs"`。
- **L237–240, L263–265, L290, L297–299**（手写尺寸/硬编码色）：图片卡片 `size-[68px] rounded-2xl`、`text-[9px]`/`text-[10px]`、硬编码 `bg-black/50 text-white` → 改为 `rounded-lg` + `text-xs` + 主题色变量。
- **L253**（原生按钮）：图片预览覆层原生 `<button>` → 改为语义按钮或 `Button variant="ghost"`。
- **L271–277**（手写进度/硬编码色）：图片进度条 + `style={{ width }}` + 硬编码 `bg-white` → 改为 `Progress`。
- **L282**（原生按钮）：图片重试覆层原生 `<button>` → 改为 `Button variant="destructive" size="xs"`。
- **L304**（原生按钮）：移除图片原生 `<button>`（`size-[18px] rounded-full`）→ 改为 `Button variant="outline" size="icon-xs"`。
- **L427–438, L446**（原生按钮/内联 style/硬编码色）：`ScatteredPhotoStack` 原生 `<button>` + `style={{ transform, zIndex }}` + `h-[148px] w-[104px] rounded-[20px] shadow-[0_10px_28px_...]` + 硬编码 `+N` 徽章（`bg-black/65 text-white backdrop-blur-md`）→ 改为标准网格缩略图（`rounded-lg border`）+ `Badge variant="secondary"`。
- **L487–492**（覆写默认）：`ImagePreviewDialog` 覆写 `DialogContent`（`p-4`）与 `DialogTitle`（`text-sm font-medium`）→ 使用默认 `DialogContent` / `DialogHeader` / `DialogTitle`。
- **L539**（原生按钮）：画廊底部缩略图切换原生 `<button>` → 改为 `Button variant="ghost"` 或 `ToggleGroup`。
- **L570**（手写卡片）：`DragDropOverlay` 手写 `rounded-2xl shadow-lg` → 改为 `Card`。

#### 3. [`SoulEditCard.tsx`](file:///D:/Lavender/client/src/SoulEditCard.tsx)（6 处）
- **L81**（手写卡片/旧变量）：`<div className="mt-2 rounded-[10px] border border-border bg-[var(--surface-subtle)] px-3.5 py-2.5">` → 改为 `Card`。
- **L84, L86, L105**（旧变量/任意字号）：`text-ink`/`text-dim` 与 `text-[11px]` → 改为 `text-foreground`/`text-muted-foreground` 与 `text-xs`。
- **L88**（内联 style/旧变量）：`style={expanded ? undefined : { maxHeight: DIFF_MAX_H }}` + `bg-[var(--surface-code)] text-[11px]` → 改为 `max-h-60 bg-muted text-xs`（或 `CodeBlock`）。
- **L91**（原生按钮）：展开/收起原生 `<button>` → 改为 `Button variant="ghost" size="xs"`。
- **L98, L99, L101**（覆写默认）：三个 `Button size="sm"` 覆写 `h-7 rounded-full px-3 text-xs` → 改为 `Button size="xs"`。
- **L108, L110**（手写错误）：裸 `<p role="alert" className="text-ink">` → 改为 `Alert variant="destructive"`。

#### 4. [`UsageGuardNotices.tsx`](file:///D:/Lavender/client/src/UsageGuardNotices.tsx)（5 处）
- **L10, L26, L29, L57, L60**（手写卡片/旧变量）：`<article className="rounded-lg border bg-popover p-3 text-xs text-ink shadow-md">` + `text-dim` → 改为 `Card` 或 `Alert` + `text-foreground`/`text-muted-foreground`。
- **L32**（手写错误）：裸 `<p role="alert">` → 改为 `Alert variant="destructive"`。
- **L34**（原生按钮）：停止任务原生 `<button>` → 改为 `Button variant="destructive" size="xs"`。
- **L36**（原生按钮）：继续执行原生 `<button>` → 改为 `Button variant="secondary" size="xs"`。
- **L62**（原生按钮）：关闭原生 `<button>` → 改为 `Button variant="ghost" size="icon-xs"`。

#### 5. [`cards/CardRenderer.tsx`](file:///D:/Lavender/client/src/cards/CardRenderer.tsx)（10 处）
- **L180, L1496**（覆写默认）：`CardTitle` 覆写 `text-[15.5px] leading-snug tracking-[-0.01em]` → 使用默认 `CardTitle`。
- **L458, L465**（覆写默认）：`Item` 覆写 `rounded-2xl border p-3` / `px-3.5 py-2.5` → 改为默认 `Item variant="outline" size="sm"`。
- **L684–707**（错用组件）：`callout` 块用 `Item` + `FieldError` 拼提示框 → 改为 `Alert`（`variant="default"` / `"destructive"`）。
- **L903**（覆写默认）：`ToggleGroupItem` 覆写 `rounded-full border border-border/80 bg-muted/40 px-3.5` → 改为默认 `ToggleGroup variant="outline" size="sm"`。
- **L939–943**（覆写默认）：多选 `Item` 覆写 `rounded-full border px-4` 与主色填充 → 改为默认 `Item variant="outline" size="sm"` + `Checkbox`。
- **L1059, L1076**（覆写默认）：步进器 `Button variant="outline" size="icon-sm"` 覆写 `rounded-full` → 移除 `rounded-full`。
- **L1113**（覆写默认）：日期选择 `Button variant="outline" size="sm"` 覆写 `rounded-full px-3.5` → 移除 `rounded-full`。
- **L1161**（覆写默认）：文本 `Input` 覆写 `rounded-full px-4` → 使用默认 `Input`。
- **L1235, L1552, L1562**（覆写默认）：操作/提交 `Button size="sm"` 覆写 `rounded-full px-4` → 使用默认 `Button size="sm"`。
- **L1481–1489**（覆写默认）：套用 `CardTray` + `CARD_TRAY_SURFACE_CLASS`（`rounded-[20px]` + `--card-tray-*`）→ 统一改为默认 `Card`（`variant="default"`）。

#### 6. [`cards/CardTray.tsx`](file:///D:/Lavender/client/src/cards/CardTray.tsx)（2 处）
- **L11–12**（覆写默认）：`CARD_TRAY_SURFACE_CLASS` 绑定非标 `rounded-[20px]` 与 `--card-tray-*` → 废弃 `tray` 变体，统一用默认 `Card`。
- **L22**（手写双壳）：`.card-tray` 外层包裹（`index.css:1119` 写死 `border-radius: 27px; padding: 7px`）→ 移除双层托盘壳，直接渲染 `Card`。

#### 7. [`components/ai-elements/chain-of-thought.tsx`](file:///D:/Lavender/client/src/components/ai-elements/chain-of-thought.tsx)（1 处）
- **L177**（冗余覆写）：`Badge` 传入冗余 `px-2 py-0.5 text-xs`（与默认重复）→ 移除冗余 `className`。

#### 8. [`components/ai-elements/code-block.tsx`](file:///D:/Lavender/client/src/components/ai-elements/code-block.tsx)（1 处）
- **L153**（内联 style）：`style={{ counterReset: ... }}` → 属代码块行号 CSS Counter 功能需求（标注受控保留）。

#### 9. [`components/ai-elements/sources.tsx`](file:///D:/Lavender/client/src/components/ai-elements/sources.tsx)（1 处）
- **L38, L72**（尺寸写法）：图标用 `h-4 w-4` → 统一为 `size-4`。

#### 10–13. 零违规文件（主聊天基础原语）
- [`components/ai-elements/bubble.tsx`](file:///D:/Lavender/client/src/components/ai-elements/bubble.tsx)：**0 处**（已完全基于主题变量）。
- [`components/ai-elements/message.tsx`](file:///D:/Lavender/client/src/components/ai-elements/message.tsx)：**0 处**。
- [`components/ai-elements/trace.tsx`](file:///D:/Lavender/client/src/components/ai-elements/trace.tsx)：**0 处**。
- [`components/overflow-fade/OverflowFadeContainer.tsx`](file:///D:/Lavender/client/src/components/overflow-fade/OverflowFadeContainer.tsx)：**0 处**。

---

### 分组 2：侧栏（2 个文件，16 处）

#### 14. [`Sidebar.tsx`](file:///D:/Lavender/client/src/Sidebar.tsx)（12 处）
- **L70–76**（覆写默认/任意值）：品牌 `Button` 覆写 `h-8`，图标容器 `rounded-[5px]`，任意字号 `text-[11px]`/`text-[13.5px]`，状态点 `size-[5px]` → 改为 `Button size="sm"` + `rounded-sm` + `text-sm`/`text-xs` + `size-1.5`。
- **L84–86, L91–93, L107**（覆写默认/任意尺寸）：`Button size="icon-xs"` 冗余传 `size-7`，图标用 `size-[15px]` → 移除 `size-7`，图标统一 `size-4`。
- **L114–115, L122–123, L212–213**（覆写默认/任意字号）：`Alert` 覆写 `flex px-2.5 py-1.5`，`AlertDescription` 用 `text-[11.5px]` → 使用默认 `Alert` + `text-xs`。
- **L130–136**（任意圆角/字号）：文件夹空态手写 `rounded-[9px]`、`text-[12.5px]`、`text-[11.5px]` → 改为 `rounded-lg` + `text-sm`/`text-xs`。
- **L149**（手写行/旧变量）：文件夹行容器 `h-[30px] rounded-[7px] hover:bg-[var(--sidebar-hover)]` → 改为 `SidebarMenuButton` 或 `h-8 rounded-md hover:bg-sidebar-accent`。
- **L153–156**（覆写默认/任意值）：文件夹 `Button size="sm"` 覆写 `h-[30px]`、`text-[12.5px]`、`size-[15px]` → 改为 `SidebarMenuButton` / `Button size="sm"` + `text-sm` + `size-4`。
- **L163–168**（覆写默认）：行内 `Badge variant="ghost"` 覆写 `px-1 text-[11.5px]`，两个 `Button size="icon-xs"` 覆写 `size-5` → 恢复默认 `Badge` 与 `Button size="icon-xs"`。
- **L174–175**（任意间距/旧变量）：线程树缩进 `pl-[26px]` 与引导线 `left-[17px] bg-[var(--sidebar-tree-guide)]` → 改为 `pl-6` + `left-4 bg-sidebar-border`。
- **L177, L187, L189–191**（覆写默认/任意字号）：线程行 `Button size="sm"` 覆写 `h-[30px]`、`text-[13px]`/`text-[11.5px]`，`Badge variant="outline"` 覆写 `px-1 py-0 text-[9px]` → 改为 `SidebarMenuSubButton` / `Button size="sm"` + `text-xs` + 默认 `Badge`。
- **L196**（任意字号）：空文件夹提示 `text-[11px]` → 改为 `text-xs`。
- **L210, L218, L223–226, L232–240, L251, L255**（任意字号/尺寸）：面板与历史区多处 `text-[11.5px]`/`text-[12px]`/`text-[13px]`、`size-[15px]`/`size-[14px]`/`size-[6px]` → 统一为 `text-xs`/`text-sm` 与 `size-4`/`size-3.5`/`size-1.5`。
- **L259–260**（任意高度/覆写默认）：底部栏 `h-[38px]` 且设置 `Button size="sm"` 覆写 `h-7 text-xs` → 改为 `h-10` + `Button size="xs"`。

#### 15. [`SidebarHelpers.tsx`](file:///D:/Lavender/client/src/SidebarHelpers.tsx)（4 处）
- **L77**（任意尺寸）：运行图标 `size-[13px] text-[var(--status-running)]` → 改为 `size-3.5 text-status-running`。
- **L85**（任意尺寸/阴影）：待处理圆点 `size-[6px] shadow-[0_0_0_2.5px_var(--status-attention-soft)]` → 改为 `size-1.5 bg-status-attention ring-2 ring-status-attention-soft`。
- **L93**（任意尺寸）：错误圆点 `size-[6px] bg-[var(--status-error)]` → 改为 `size-1.5 bg-status-error`。
- **L100**（任意尺寸）：空闲圆点 `size-[4.5px] bg-[var(--status-idle)]` → 改为 `size-1.5 bg-status-idle`。

---

### 分组 3：顶栏与全局壳层（6 个文件，32 处）

#### 16. [`App.tsx`](file:///D:/Lavender/client/src/App.tsx)（17 处）
- **L539**（内联 style）：`style={{ "--left-w": ... }}` → 属动态拖拽侧栏宽度（标注受控保留）。
- **L549–554**（手写告警/原生按钮）：全局错误浮层手写 `div`（`rounded-xl border bg-popover shadow-xl`）+ 原生 `<button>` 关闭 → 改为 `Alert variant="destructive"` + `Button variant="ghost" size="xs"`。
- **L584**（覆写默认）：侧栏收起态左下设置 `Button variant="outline" size="icon-sm"` 覆写 `rounded-full` → 移除 `rounded-full`。
- **L589**（原生按钮）：移动端侧栏遮罩原生 `<button className="sidebar-scrim">` → 移动端侧栏改用 `Sheet side="left"`。
- **L595**（内联 style）：顶栏 `style={{ paddingRight: topBarRightReserve }}` → 改为 CSS 变量 `--titlebar-right-reserve` 或标注受控窗口避让。
- **L597–604**（原生按钮/旧变量）：搜索、收件箱 2 个顶栏原生 `<button>`（`rounded-[10px] text-dim hover:bg-foreground/[0.07] hover:text-ink`）→ 改为 `Button variant="ghost" size="icon-sm"`。
- **L607, L617, L635, L647**（原生按钮/任意字号）：4 处面包屑返回原生 `<button>`（`text-[13px] text-dim hover:text-ink`）→ 改为 `Button variant="ghost" size="xs"`。
- **L613, L623, L626, L630–631, L640, L642, L652**（任意字号/尺寸/旧变量）：顶栏标题与路径使用 `text-[13px]`/`text-[14px]`/`text-[15px]`、`size-[15px]`、`text-ink`/`text-dim` → 改为 `text-sm`/`text-base`、`size-4`、`text-foreground`/`text-muted-foreground`。
- **L676–685, L722–729, L820–833**（覆写默认/任意值）：通知下拉 `DropdownMenuContent` 任意宽 `w-[360px]`；多处 `Alert` 覆写 `px-2.5 py-2 text-[11.5px]`/`text-[11px]` + `AlertDescription col-start-1`；`Button variant="link"` 覆写 `h-auto p-0 text-[11px]` → 改为 `w-96` + 默认 `Alert` + `text-xs`。
- **L748–766**（覆写默认/任意字号）：下拉内审批 `Card` 覆写 `gap-2 py-2.5`、`Badge` 覆写 `text-[10px]`/`text-[10.5px]`、正文 `text-[11.5px]` → 改为 `Item variant="outline" size="sm"` + 默认 `Badge` + `text-xs`。
- **L879–888**（原生按钮/内联 style）：浮动路由头像原生 `<button className="router-avatar ... rounded-full">` + `style={avatarStyle}`（FLIP）→ 改为 `Button variant="ghost" size="icon-sm"`（FLIP 几何受控保留）。
- **L892–899**（原生按钮/内联 style）：右上操作按钮原生 `<button>`（`rounded-full hover:bg-foreground/[0.07]`）+ `style={{ right }}` → 改为 `Button variant="ghost" size="icon-sm"`。
- **L907–910, L920–932, L946–964, L1128**（手写浮条/原生按钮）：四处断线/状态手写胶囊 `div`（`rounded-full border bg-popover shadow-md` + `text-dim`/`text-ink`）及原生重试/关闭 `<button>` → 改为 `Alert` + `Button variant="link" size="xs"`。
- **L1033, L1047**（内联 style）：顶部渐隐遮罩 `style={{ background: "linear-gradient(...)" }}` → 提取至 `index.css` 语义类或移除。
- **L1043**（内联 style）：`style={view === "chat" ? undefined : { display: "none" }}` → 移除冗余 `style`（已有 `hidden={view !== "chat"}`）。
- **L1051–1057**（手写胶囊/旧变量）：`.chat-status-capsule` 手写 `min-h-[30px] rounded-full border-[var(--capsule-border)] bg-[var(--capsule-bg)] text-[12.5px] shadow-[var(--capsule-shadow)]` + `text-ink`/`text-dim`/`bg-bot` → 改为 `Badge` / `Card` + 语义主题色 + `text-xs`。
- **L1058, L1061, L1070, L1071**（原生按钮）：状态胶囊内 4 个原生 `<button>`（打开任务/转后台/停止）→ 改为 `Button variant="ghost" size="xs"`。

#### 17. [`WindowControls.tsx`](file:///D:/Lavender/client/src/WindowControls.tsx)（4 处）
- **L9, L66–67**（原生按钮/旧变量）：最小化、最大化原生 `<button>` + `text-dim hover:bg-foreground/[0.07] hover:text-ink` → 改为 `Button variant="ghost" size="icon-sm"`。
- **L68**（原生按钮/硬编码色）：关闭窗口原生 `<button>` + 硬编码 `hover:bg-[#ff655d] hover:text-white` → 改为 `Button variant="ghost" size="icon-sm" className="hover:bg-destructive hover:text-destructive-foreground"`。
- **L70–72**（手写错误浮层）：手写 `div`（`rounded-lg border bg-popover shadow-lg text-ink`）→ 改为 `Alert variant="destructive"`。
- **L73**（原生按钮）：浮层内原生关闭 `<button>` → 改为 `Button variant="ghost" size="icon-xs"`。

#### 18. [`TaskBallMenu.tsx`](file:///D:/Lavender/client/src/TaskBallMenu.tsx)（6 处）
- **L162**（原生按钮）：任务球触发器原生 `<button>` → 改为 `Button variant="ghost" size="icon-xs"`。
- **L173**（原生按钮）：`+N` 溢出按钮原生 `<button>`（`rounded-full hover:bg-foreground/[0.07]`）→ 改为 `Button variant="ghost" size="xs"`。
- **L185–196**（手写下拉）：手写弹出容器 `div`（`w-[300px] rounded-[12px] shadow-[var(--popover-shadow)]`）+ `text-[11px]` → 改为 `DropdownMenu` / `Popover`。
- **L202–206, L224**（手写徽章/旧变量）：手写状态胶囊 `span`（`text-[10px]`、`bg-lav/15 text-bot`、`bg-foreground/[0.07] text-dim`）→ 改为 `Badge variant="secondary"` / `Badge variant="outline"`。
- **L209–222**（原生按钮）：菜单项原生 `<button role="menuitem">`（`rounded-[10px] hover:bg-foreground/[0.06]`）→ 改为 `DropdownMenuItem`。
- **L215–230**（任意字号/旧变量）：菜单项内 `text-[13px]`/`text-[11px]` 与 `text-ink`/`text-dim` → 改为 `text-sm`/`text-xs` 与 `text-foreground`/`text-muted-foreground`。

#### 19. [`Attention.tsx`](file:///D:/Lavender/client/src/Attention.tsx)（2 处）
- **L14–15, L17, L21–25**（旧变量）：全篇使用 `text-dim` / `text-ink` → 改为 `text-muted-foreground` / `text-foreground`。
- **L18**（非语义背景）：参数摘要 `bg-foreground/[0.04] text-dim` → 改为 `bg-muted text-muted-foreground`。

#### 20. [`ui.tsx`](file:///D:/Lavender/client/src/ui.tsx)（3 处）
- **L137–141**（内联 style）：`Avatar` 注入 `--avatar-size` / `--ring-*` → 属动态尺寸计算（标注受控保留）。
- **L164**（旧变量）：在线指示点使用 `bg-lav` → 改为 `bg-primary` 或 `bg-status-attention`。
- **L177**（内联 style）：`TaskBall` 使用 `style={{ animationDelay }}` → 属动画错峰（标注受控保留）。

#### 21. [`main.tsx`](file:///D:/Lavender/client/src/main.tsx)（0 处）

---

### 分组 4：线程页 / 右栏 / 子页面（9 个文件，71 处）

#### 22. [`ThreadView.tsx`](file:///D:/Lavender/client/src/ThreadView.tsx)（14 处）
- **L661–662**（覆写默认）：头部 `Card` 覆写 `py-5`、`CardContent` 覆写 `px-5` → 移除覆写，使用默认 `Card`。
- **L672, L689, L694**（任意字号）：`Badge` 与元信息使用 `text-[11px]` → 改为默认 `Badge` / `text-xs`。
- **L766–770, L777–781, L788–789**（覆写默认）：三处 `Alert` 覆写 `flex px-3 py-2 text-xs` + `AlertDescription col-start-1` + `Button variant="link" h-auto p-0` → 恢复默认 `Alert` 布局。
- **L802**（毛玻璃覆写）：吸顶审批区使用 `bg-background/92 backdrop-blur-md` → 改为纯色 `bg-background border-b border-border`。
- **L824–826, L833**（覆写默认）：文件差异 `Card` 覆写 `gap-3 py-4`、`CardHeader`/`CardContent` 覆写 `px-4`、`CardTitle` 覆写 `text-xs` → 使用默认 `Card` 与 `CardTitle`。
- **L834–838**（布局错位/裸空态）：`Alert` 内平铺 `Button` 受 `grid-cols-[0_1fr]` 影响错位；加载态与空态用裸 `<p>` → `Button` 放入 `AlertDescription` 内；加载态用 `Skeleton`、空态用规范 `text-sm text-muted-foreground`。
- **L844**（无样式代码块）：diff 补丁使用裸 `<pre>` → 改为 `CodeBlock` 或 `rounded-md border bg-muted p-3 font-mono text-xs`。
- **L851–854, L859**（覆写默认/任意字号）：事件流水 `Card` 覆写 `gap-3 py-4` / `px-4` / `CardTitle text-xs`，计数用 `text-[11px]` → 恢复默认 `Card` + `text-xs`。
- **L861–867**（覆写默认）：`Alert` 覆写 `flex px-3 py-2 text-xs` + `AlertDescription col-start-1` + `Button variant="link" h-auto p-0` → 恢复默认 `Alert`。
- **L882–887, L891, L901, L905, L911, L919**（手写列表/任意字号）：事件项手写 `<li>`（`rounded-lg bg-muted/30 px-3 py-2`）、状态点 `bg-[var(--status-*)]`、任意字号 `text-[10.5px]`/`text-[10px]`（覆写 `Badge`）/`text-[12px]`/`text-[11px]` → 改为 `ItemGroup`/`Item variant="muted" size="sm"` + 默认 `Badge` + `text-xs`。
- **L928–929**（覆写默认）：分页 `Alert` 覆写 `flex px-3 py-2 text-xs` + `AlertDescription col-start-1` → 恢复默认 `Alert`。
- **L956, L963**（任意字号）：底部状态提示 `text-[11.5px]` → 改为 `text-xs`。
- **L973–974**（覆写默认）：发送错误 `Alert` 覆写 `px-3 py-2 text-xs` + `AlertDescription col-start-1` → 恢复默认 `Alert`。
- **L1004**（任意高度）：`Textarea` 覆写 `min-h-[38px]` → 使用默认 `Textarea` 或 `min-h-10`。

#### 23. [`ThreadApprovalCard.tsx`](file:///D:/Lavender/client/src/ThreadApprovalCard.tsx)（7 处）
- **L177–179, L216, L241–243, L272, L290, L296, L344, L367**（覆写默认）：`Card`/`CardHeader`/`CardContent`/`CardFooter` 多处覆写 `gap-2 py-2.5 px-3.5` 与 `gap-3 py-3 px-4` → 统一回默认 `Card`（如需紧凑列项改用 `Item variant="outline" size="sm"`）。
- **L190, L194, L198, L252, L258, L264**（任意字号）：`Badge`/`CardDescription`/`CardAction` 多处 `text-[11px]`/`text-[10.5px]` → 改为默认 `Badge` / `text-xs`。
- **L207**（覆写默认）：`Button variant="link" size="xs"` 覆写 `h-auto p-0 text-[11px]` → 使用默认 `Button variant="link" size="xs"`。
- **L225**（任意字号）：引用 `blockquote` 使用 `text-[11.5px]` → 改为 `text-xs`。
- **L246**（旧变量）：`CardTitle` 使用 `text-ink` → 移除 `text-ink`（默认 `text-card-foreground`）。
- **L278–281**（旧变量/任意字号）：diff 预览 `<pre>` 使用 `bg-[var(--surface-code)] max-h-[200px] text-[11px] text-dim` → 改为 `CodeBlock` 或 `bg-muted max-h-52 text-xs text-muted-foreground`。
- **L345–346, L368–369**（覆写默认）：两处 `Alert` 覆写 `flex px-2.5 py-1.5 text-xs` + `AlertDescription col-start-1` → 恢复默认 `Alert`。

#### 24. [`ThreadContextPanel.tsx`](file:///D:/Lavender/client/src/ThreadContextPanel.tsx)（2 处）
- **L102**（缺少尺寸）：`<Skeleton />` 无宽高类，渲染为 0px 不可见 → 补充 `className="h-16 w-full"`。
- **L114**（半透明背景）：`<aside>` 使用 `bg-background/95` → 改为实色 `bg-background`（或与 `Sheet` 一致的 `bg-sidebar`）。

#### 25. [`ThreadApprovalPlaceholder.tsx`](file:///D:/Lavender/client/src/ThreadApprovalPlaceholder.tsx)（0 处）

#### 26. [`RightPanel.tsx`](file:///D:/Lavender/client/src/RightPanel.tsx)（14 处）
- **L16–19, L25**（旧变量/任意字号）：`DiffBlock` 使用 `text-bot/80`、`text-dim`、`bg-[var(--surface-code)]`、`max-h-[240px]`、`text-[11px]` → 改为 `bg-muted max-h-60 text-xs text-muted-foreground`（或 `CodeBlock`）。
- **L33–36**（原生按钮/旧变量）：`ArtifactPills` 原生 `<button>`（`rounded-full bg-[var(--surface-subtle)] text-[11px] text-dim hover:text-ink`）→ 改为 `Button variant="outline" size="xs"`。
- **L53–54**（覆写默认/旧变量）：`ApprovalDecision` 两个 `Button size="sm"` 覆写 `h-8 rounded-full px-3.5 text-xs` 与 `text-dim hover:text-ink` → 改为 `Button size="xs"` / `Button variant="outline" size="xs"`。
- **L55**（手写错误）：裸 `<span role="alert" className="text-[11px] text-ink">` → 改为 `Alert variant="destructive"`。
- **L69–71**（旧变量/任意字号）：`MailDetail` 使用 `text-[11px]`、`text-dim`、`text-ink` → 改为 `text-xs text-muted-foreground` / `text-foreground`。
- **L76**（覆写默认）：「去连接」`Button size="sm"` 覆写 `h-8 rounded-full px-3.5 text-xs` → 改为 `Button size="xs"`。
- **L98–100**（手写状态点/旧变量）：`StepDot` 使用 `border-[1.5px]` 与 `border-t-bot` → 统一改为 `size-2` 语义状态点或 `Badge`。
- **L181, L253–256, L287**（旧变量/任意字号）：加载与空态使用 `text-dim`、`text-[11px]` → 改为 `Skeleton` / 规范空态 `text-xs text-muted-foreground`。
- **L206, L223, L233, L236**（手写卡片/毛玻璃/旧变量）：`TaskProgressPanel` 手写 3 张浮动 `<article className="rounded-[12px] bg-card/95 p-3 shadow-[var(--popover-shadow)] backdrop-blur-md">` 及子卡片 `rounded-[8px] bg-[var(--surface-subtle)]`，混用 `text-[11px]`/`text-[11.5px]`/`text-ink`/`text-dim` → 改为 `Card` + `Item variant="muted" size="sm"` + `text-xs`。
- **L214–216**（手写进度/内联 style）：手写 `role="progressbar"` + `style={{ width }}` + 旧渐变 `from-lav to-bot` → 改为 `Progress`。
- **L275, L280, L284, L291–292**（旧变量/手写错误）：`DocumentPanel` 使用 `bg-[var(--surface-media)]`、裸 `<p role="alert" className="text-ink">`、`text-ink/90`/`text-dim`/`text-[11px]` → 改为 `bg-muted` + `Alert variant="destructive"` + `text-xs text-muted-foreground`。
- **L298–307**（手写徽章/任意字号）：`PanelTitle` 使用 `text-[13px]`、`text-ink`/`text-dim` 与手写扩展名徽章 `rounded-[5px] bg-lav/15 text-[8px] text-bot` → 改为 `Badge variant="secondary"` + `text-sm text-foreground`。
- **L337**（内联 style）：`<header style={{ paddingRight }}>` → 改为 CSS 变量或标注受控窗口避让。
- **L339–346**（原生按钮/旧变量）：放大与关闭 2 个原生 `<button>`（`text-dim hover:bg-foreground/[0.07] hover:text-ink`）→ 改为 `Button variant="ghost" size="icon-sm"`。

#### 27. [`TaskDetail.tsx`](file:///D:/Lavender/client/src/TaskDetail.tsx)（7 处）
- **L98–102**（命令式内联 style）：直接操作 `input.style.height` / `overflowY` → 迁至受控 `Textarea` 封装。
- **L145, L160**（旧变量）：加载态与空态使用 `text-dim` → 改为 `Skeleton` / `text-muted-foreground`。
- **L147–157**（手写卡片/任意字号）：任务布置手写 `<article className="... rounded-[12px] border bg-secondary px-4 py-3.5">`，含 `text-[11px]`/`text-[15px]`/`text-[13.5px]`、`text-ink`/`text-dim` 及手写 verify 标签 → 改为 `Card` + `Badge variant="outline"` + `text-sm`/`text-xs`。
- **L173, L176, L191, L195, L197**（手写气泡/任意尺寸）：Router 手写气泡 `rounded-[18px] border bg-secondary text-ink`、Coordinator 头像 `size-[18px]` + `pl-[26px]`、`text-dim` → 复用 `Bubble` + `pl-7` + 语义主题色。
- **L215**（手写错误）：手写 `<div role="alert" className="rounded-md border bg-foreground/[0.04] px-3 py-2 text-xs text-ink">` → 改为 `Alert variant="destructive"`。
- **L216–221**（原生控件/旧变量）：`.composer` 胶囊样式 + `min-h-[46px]` + 原生 `<textarea>`（`min-h-[32px] max-h-[200px] text-ink placeholder:text-dim`）→ 改为 `rounded-lg border border-input bg-card` + `Textarea`。
- **L222–225**（原生按钮）：原生发送 `<button type="submit">`（`rounded-full bg-foreground/[0.07] text-dim`）→ 改为 `Button size="icon-sm"`。

#### 28. [`PageView.tsx`](file:///D:/Lavender/client/src/PageView.tsx)（14 处）
- **L165**（旧变量）：空态使用 `text-dim` → 改为 `text-muted-foreground`。
- **L170–179**（原生按钮拼行）：`taskRow` 原生 `<button>`（`rounded-[10px] hover:bg-foreground/[0.05]` + `text-ink`/`text-dim`）→ 改为 `ItemGroup` + `Item asChild size="sm"` + `Badge variant="secondary"`。
- **L185–193**（原生按钮拼行）：`automationRow`（legacy 分支）原生 `<button>`（`rounded-[10px] hover:bg-foreground/[0.05]`）→ 改为 `Item asChild size="sm"` + `Badge variant="outline"`。
- **L197–204**（手写行/旧变量）：`automationRow` 手写 `div` 列表行（`rounded-[10px] hover:bg-foreground/[0.05]` + `text-ink`/`text-dim`）→ 改为 `Item size="sm"` + `Badge`。
- **L206–211**（原生控件）：原生 `<input type="checkbox">` + 裸 `<label>` → 改为 `Checkbox` + `Label`（或 `Field orientation="horizontal"`）。
- **L212–225**（手写告警/原生按钮）：blocked 告警手写 `div`（`border-warning/40 text-warning`）+ 2 个原生 `<button>`（`rounded px-2 py-1 text-ink`）→ 改为 `Alert` + `Button variant="outline" size="xs"`。
- **L226–229**（原生按钮）：启用/暂停原生 `<button>`（`rounded-full text-dim hover:bg-foreground/[0.07]`）→ 改为 `Button variant="ghost" size="xs"`（或 `Switch`）。
- **L260–269**（原生控件/旧变量）：RSS Feed 行使用 `text-dim`/`text-ink` + 原生 `<input type="checkbox">` → 改为 `Item` + `Checkbox`（或 `Switch`）。
- **L270–279**（原生控件）：原生 `<input type="number">` + 原生 `<button>`「保存间隔」→ 改为 `Input` + `Button variant="outline" size="xs"`。
- **L310–316**（全套原生表单）：RSS 绑定表单含 2 个原生 `<input>`（L311, L313）、2 个原生 `<select>`（L312, L314）、1 个原生 `<button>`（L315）与裸 `<label>` → 改为 `Card` + `FieldGroup`/`Field`/`FieldLabel` + `Input` + `DropdownMenu`（单选）+ `Button size="sm"`。
- **L317, L358**（手写错误）：裸 `<p role="alert">` → 改为 `Alert variant="destructive"`。
- **L319–327, L331**（旧变量）：旧绑定区与空态使用 `text-ink`/`text-dim` → 改为 `ItemGroup`/`Item` + `text-foreground`/`text-muted-foreground`。
- **L343**（内联 style）：`style={hasTopBanner ? { paddingTop: 8 } : undefined}` → 改为 Tailwind 条件类 `hasTopBanner ? "pt-2" : "pt-[calc(var(--titlebar-h)+8px)]"`。
- **L345–355**（手写 Tab/内联 style）：手写胶囊 `role="tablist"` + `style={{ width, transform }}` 滑块 + 原生 `<button role="tab">`（`rounded-full text-ink`/`text-dim`）→ 改为 `ToggleGroup type="single" variant="outline" size="sm"` + `ToggleGroupItem`。

#### 29. [`PanelView.tsx`](file:///D:/Lavender/client/src/PanelView.tsx)（5 处）
- **L85–86**（覆写默认）：头部 `Card` 覆写 `py-3`、`CardHeader` 覆写 `px-4` → 使用默认 `Card` / `CardHeader`。
- **L88–89, L93**（旧变量/任意尺寸）：图标容器 `bg-[var(--sidebar-hover)]`、`size-[18px]`、`CardTitle` 覆写 `text-[14px] font-medium` → 改为 `bg-muted` + `size-4` + 默认 `CardTitle`。
- **L132–149**（覆写默认）：`Alert` 覆写 `flex px-4 py-2.5 text-xs` + `AlertDescription col-start-1` + `Button variant="link" h-auto p-0` → 恢复默认 `Alert`。
- **L153**（手写空态）：手写虚线框空态 `rounded-xl border border-dashed` → 改为统一规范空态。
- **L171–174, L182**（覆写默认/任意字号）：列表 `Card` 覆写 `gap-1.5 py-3` / `CardContent px-4`、`Badge` 覆写 `px-1.5 py-0 text-[11px]`、正文 `text-[13.5px]` → 改为 `Item variant="outline" size="sm"` + 默认 `Badge` + `text-sm`/`text-xs`。

#### 30. [`activityView.tsx`](file:///D:/Lavender/client/src/activityView.tsx)（8 处）
- **L29, L37**（旧变量/任意字号）：`StreamOutput` / `OutputBlock` 使用 `bg-[var(--surface-code-deep)]`、`bg-[var(--surface-code)]`、`max-h-[240px]`、`text-[11px]`、`text-ink/90`/`text-dim` → 改为 `CodeBlock` 或 `bg-muted max-h-60 text-xs text-muted-foreground`。
- **L44–49, L66–69**（手写卡片/原生按钮）：`ActivityStrip`/`RunningRow` 手写 `rounded-[10px] bg-[var(--surface-subtle)]` + 原生 `<button aria-expanded>` + `bg-bot`/`text-dim`/`text-[11px]` → 改为 `Card` + `Collapsible` + `Button variant="ghost" size="xs"` + `text-xs`。
- **L76–81**（原生按钮/任意字号）：`FinishedRow` 原生 `<button aria-expanded>` + `text-dim` + `text-[11px]` → 改为 `Collapsible` + `Button variant="ghost" size="xs"` + `text-xs`。
- **L136–138**（旧变量/硬编码色）：`StatusMark` 使用 `bg-bot`/`text-dim` 与硬编码 `text-red-400/70` → 改为 `bg-status-running` / `text-muted-foreground` / `text-destructive`。
- **L156–162**（原生按钮/任意字号）：`CardRow` 原生 `<button aria-expanded>` + `text-dim`/`text-[11px]` → 改为 `CollapsibleTrigger` + `Button variant="ghost" size="xs"`。
- **L164–167**（原生按钮/旧变量）：`CardRow` 文件预览原生 `<button>`（`rounded-full bg-[var(--surface-subtle)] text-[11px] text-dim hover:text-ink`）→ 改为 `Button variant="outline" size="xs"`。
- **L200**（旧变量）：思考态文案 `text-dim` → 改为 `text-muted-foreground`。
- **L213–226**（手写卡片/原生按钮）：`LiveActivityCard` 手写 `rounded-[10px] bg-[var(--surface-subtle)]` + 原生 `<button aria-expanded>` + `bg-bot`/`text-ink`/`text-dim` → 改为 `Card` + `Collapsible`（或复用 `ai-elements/trace`）。

---

### 分组 5：设置 / 连接器 / 搜索等弹窗（10 个文件，35 处）

#### 31. [`SettingsDialog.tsx`](file:///D:/Lavender/client/src/SettingsDialog.tsx)（10 处）
- **L26–28**（内联 style）：`ThemeDots` 使用 `style={{ backgroundColor }}` → 动态色板预览（如后续保留配色主题则标注受控保留；若彻底单一中性黑白可直接下线配色选择器）。
- **L89–93**（覆写默认）：`DialogContent` 覆写 `gap-0` 且手写 `div.pb-5` 替代 `DialogHeader` → 改为标准 `DialogHeader` + 默认 `DialogContent`。
- **L95–96**（裸标签/覆写默认）：裸 `<label>` + `Input` 覆写 `h-9 bg-muted text-sm text-foreground` → 改为 `Field` + `FieldLabel` + 默认 `Input readOnly`。
- **L108**（任意字号）：`text-[11px]` → 改为 `text-xs`。
- **L113–126**（手写单选/覆写圆角）：外观模式手写胶囊 `role="radiogroup"`（`rounded-full bg-muted p-0.5`）+ `Button size="xs" className="rounded-full"` → 改为 `ToggleGroup type="single" variant="outline" size="sm"` + `ToggleGroupItem`。
- **L133**（任意高度）：`ScrollArea` 视口 `max-h-[212px]` → 改为 `max-h-56`。
- **L135–148, L152–170**（覆写默认/任意字号）：配色选择用 `Button size="sm"` 覆写 `h-auto px-2.5 py-2 border border-ring` 充当 RadioCard，且 L167 用 `text-[10px]` → 改为 `RadioGroup` 或 `Item variant="outline" size="sm"` + `text-xs`。
- **L177–185**（手写开关）：原生 `<button role="switch">` 手写滑块开关 → 替换为 shadcn `Switch`。
- **L187–196**（手写开关）：第二个原生 `<button role="switch">` + 裸 `<label>` → 改为 `Field orientation="horizontal"` + `FieldLabel` + `Switch`。
- **L197**（手写错误）：裸 `<p role="alert" className="text-xs text-warning">` → 改为 `Alert variant="destructive"`。

#### 32. [`SearchDialog.tsx`](file:///D:/Lavender/client/src/SearchDialog.tsx)（7 处）
- **L61**（任意圆角/旧变量）：高亮 `<mark>` 用 `rounded-[3px] bg-bot/25 text-ink` → 改为 `rounded-sm bg-accent text-foreground`。
- **L363–368**（手写抽屉）：手写 `<aside className="search-drawer absolute inset-y-0 left-0 ... pt-[48px]">` + 手动管理 Escape/动画 → 替换为 `Sheet side="left"`（或 `CommandDialog`）。
- **L371–389**（手写输入框/原生控件）：手写胶囊搜索框 `div`（`rounded-full bg-foreground/[0.04]`）+ 原生 `<input>` + 原生清空 `<button>`（`size-5 rounded-full`）→ 改为 `CommandInput` 或 `Input` + `Button variant="ghost" size="icon-xs"`。
- **L391–397**（原生按钮）：原生圆形关闭 `<button>`（`size-9 rounded-full`）→ 改为 `Button variant="outline" size="icon-sm"`（或 `SheetClose`）。
- **L400–404**（手写胶囊/原生按钮）：手写日期过滤胶囊 `div`（`rounded-full text-[11px]`）+ 原生「清除」`<button>`（`text-bot`）→ 改为 `Badge variant="secondary"` + `Button variant="ghost" size="xs"`。
- **L407–439**（手写列表/原生按钮/任意字号）：手写 `role="listbox"`、分组头 `text-[10px]`、原生 `<button role="option">`（`rounded-[10px] hover:bg-foreground/[0.05]`）、`text-[10px]` 与 `text-ink`/`text-dim` → 直接替换为组件库已有的 `CommandList`/`CommandGroup`/`CommandItem`/`CommandEmpty`。
- **L442–477**（手写日历/原生按钮）：整块手写月历 `<section>`（`rounded-[14px]`）、原生翻月 `<button>`（`size-6 rounded-full`）、原生日期格 `<button>`（`h-6 rounded-full text-[11px] ring-bot/50 bg-bot`）、`text-[10px]` → 直接替换为组件库已有的 `Calendar`。

#### 33. [`InboxDialog.tsx`](file:///D:/Lavender/client/src/InboxDialog.tsx)（6 处）
- **L31–33**（覆写默认）：`DialogContent` 覆写 `gap-3 p-6`，且未用 `DialogHeader` 包裹标题 → 改为标准 `DialogHeader` + 默认 `DialogContent`。
- **L34–35**（手写错误）：两处裸 `<p role="alert" className="text-xs text-warning">` → 改为 `Alert variant="destructive"`。
- **L36**（旧变量）：空态使用 `text-dim` → 改为 `text-muted-foreground`。
- **L38–42**（原生按钮拼行）：任务列表行用原生 `<button>` + 手写「等你处理」`span` → 改为 `ItemGroup` + `Item asChild size="sm"` + `Badge variant="outline"`。
- **L45, L48–54**（原生折叠/旧变量）：使用 `text-dim` 与原生 `<details>/<summary>` → 改为 `Collapsible` + `Item` + `text-muted-foreground`。
- **L55–58**（原生按钮）：「重试初筛」原生 `<button>`（`rounded border border-border px-2 py-1 text-ink`）→ 改为 `Button variant="outline" size="xs"`。

#### 34. [`WorkersDialog.tsx`](file:///D:/Lavender/client/src/WorkersDialog.tsx)（4 处）
- **L78, L121**（结构不统一）：关闭默认右上角关闭按钮（`showCloseButton={false}`），底部裸放 `<DialogClose asChild><Button variant="ghost">关闭</Button></DialogClose>`（未进 `DialogFooter`）→ 恢复默认 `showCloseButton` 或放入 `DialogFooter` 并用 `variant="outline"`。
- **L84–90**（布局错位）：`Alert` 内直接放 `<Button size="sm" variant="outline">`（与 `grid-cols-[0_1fr]` 网格错位）→ 移入 `AlertDescription` 内并改用 `size="xs"`。
- **L93**（缺少尺寸）：`<Skeleton role="status" ... />` 无宽高类，渲染高度 0px → 补充 `className="h-16 w-full"`。
- **L94**（错用组件）：弹窗内借用 `<CardDescription>` 做空态 → 改为统一空态 `<p className="py-6 text-center text-sm text-muted-foreground">`。

#### 35. [`CreateThreadDialog.tsx`](file:///D:/Lavender/client/src/CreateThreadDialog.tsx)（3 处）
- **L266, L269**（覆写默认）：`ToggleGroupItem` 手动覆写 `text-xs` → 改在 `ToggleGroup` 上设 `size="sm"` 并去掉手写字号。
- **L295–297**（布局错位）：`Alert` 内直接放 `<Button variant="outline" size="sm">`（与 `grid-cols-[0_1fr]` 错位）→ 移入 `AlertDescription` 内改用 `size="xs"`。
- **L310**（变体不统一）：`DialogFooter` 取消按钮用 `variant="ghost"` → 统一为 `variant="outline"`。

#### 36. [`RegisterFolderDialog.tsx`](file:///D:/Lavender/client/src/RegisterFolderDialog.tsx)（1 处）
- **L99**（变体不统一）：`DialogFooter` 取消按钮用 `variant="ghost"` → 统一为 `variant="outline"`。

#### 37. [`GitHubConnector.tsx`](file:///D:/Lavender/client/src/GitHubConnector.tsx)（2 处）
- **L81–83**（语义错位）：`CardHeader` 内用 `FieldDescription`（`<p>`）包裹 `Badge` → 改用 `CardAction` 包裹 `Badge`。
- **L126**（缺少间距）：`CardFooter` 内双按钮无 `gap`（组件默认无 `gap`）→ 补 `className="gap-2"`。

#### 38. [`MailConnector.tsx`](file:///D:/Lavender/client/src/MailConnector.tsx)（2 处）
- **L96**（语义错位）：`FieldDescription`（`<p>`）直接包裹 `Badge` → 改为 `CardAction` 或独立 `div` 承接状态 `Badge`。
- **L103**（缺少间距）：`CardFooter` 多按钮缺少 `gap` → 补 `className="gap-2"`。

#### 39–40. 零违规文件（弹窗与连接器标杆）
- [`RssRebindDialog.tsx`](file:///D:/Lavender/client/src/RssRebindDialog.tsx)：**0 处**（标准 `Dialog` + `FieldGroup` + `DropdownMenu` + `RadioGroup` + `Alert` + `Button` 示范）。
- [`LocalDirectoryConnector.tsx`](file:///D:/Lavender/client/src/LocalDirectoryConnector.tsx)：**0 处**（标准 `Card` + `ItemGroup` + `Switch` + `Field` + `Input` + `Alert` 示范）。

---

## 4. 分批改造计划（6 批，每批 ≤30 分钟）

每批独立可验、可单独提 PR，先定底色变量再由高频视图向低频弹窗收敛：

| 批次 | 预计耗时 | 覆盖文件 | 违规数 | 改造重点与验收标准 |
| --- | --- | --- | --- | --- |
| **第 1 批：主题变量与零散全局控件** | ~25 min | `index.css`（主题变量）、`WindowControls.tsx`(4)、`TaskBallMenu.tsx`(6)、`Attention.tsx`(2)、`ui.tsx`(3) | **15** | 修正 `--sidebar-primary`/`--sidebar-ring` 沙金泄漏；清除 `WindowControls` 硬编码红与原生按钮；`TaskBallMenu` 迁至 `DropdownMenu` + `Badge`；清理 `Attention`/`ui` 旧变量 `text-ink`/`text-dim`/`bg-lav`。 |
| **第 2 批：侧栏与顶栏壳层** | ~30 min | `Sidebar.tsx`(12)、`SidebarHelpers.tsx`(4)、`App.tsx`(17) | **33** | 侧栏全面消除 `h-[30px]`/`rounded-[7px]`/任意字号与 `Alert` 覆写；顶栏搜索/收件箱/面包屑/状态胶囊全部改用 `Button` + `Alert` + 标准字号；清理多余内联 `style`。 |
| **第 3 批：主聊天核心与卡片系统** | ~30 min | `Chat.tsx`(18)、`SoulEditCard.tsx`(6)、`UsageGuardNotices.tsx`(5)、`cards/CardRenderer.tsx`(10)、`cards/CardTray.tsx`(2)、`ai-elements/{chain-of-thought,code-block,sources}.tsx`(3) | **44** | 输入区换 `Textarea` + 默认 `Button`；`@` 提及换 `Command`；回到底部与引用条去毛玻璃/去 `rounded-full`；统一审批/冷却/灵魂编辑/用量提示为默认 `Card` + `Alert`；废除 `CardTray` 双壳与卡片内 `rounded-full` 覆写。 |
| **第 4 批：附件卡片、线程页与右栏** | ~30 min | `ChatAttachmentCards.tsx`(13)、`ThreadView.tsx`(14)、`ThreadApprovalCard.tsx`(7)、`ThreadContextPanel.tsx`(2)、`RightPanel.tsx`(14) | **50** | 附件进度条换 `Progress`、去硬编码黑白与散落堆叠阴影；线程页与审批卡恢复默认 `Card`/`Alert`/`Item` 间距并去任意字号；右栏去毛玻璃浮动卡与原生按钮；补齐 `ThreadContextPanel` 骨架高度。 |
| **第 5 批：任务详情、子页面与活动条** | ~30 min | `TaskDetail.tsx`(7)、`PageView.tsx`(14)、`PanelView.tsx`(5)、`activityView.tsx`(8) | **34** | `PageView` 顶部滑块 Tab 换 `ToggleGroup`，RSS 表单原生 `input`/`select`/`checkbox`/`button` 全部换 shadcn；`TaskDetail`/`activityView` 去原生按钮、旧变量与硬编码色；`PanelView` 列表迁 `Item`。 |
| **第 6 批：设置、搜索、收件箱、Worker 与连接器弹窗** | ~30 min | `SettingsDialog.tsx`(10)、`SearchDialog.tsx`(7)、`InboxDialog.tsx`(6)、`WorkersDialog.tsx`(4)、`CreateThreadDialog.tsx`(3)、`RegisterFolderDialog.tsx`(1)、`GitHubConnector.tsx`(2)、`MailConnector.tsx`(2) | **35** | `SettingsDialog` 手写开关换 `Switch`、外观切换换 `ToggleGroup`；`SearchDialog` 整块换 `Sheet` + `Command` + `Calendar`；`InboxDialog` 换 `Item` + `Collapsible`；统一所有弹窗关闭/取消按钮与 `Alert`/`CardFooter` 间距；最后删除 `index.css` 废弃旧别名。 |

**合计**：6 批 / 32 个待改文件（另有 8 个零违规文件无需改动）/ **211 处违规**。

---

## 5. anti-slop 规则（2026-12-02 用户批准，长期有效）

1. **字号最多 4 级**：仅用 `text-xs`、`text-sm`、`text-base`、`text-xl`；禁止 `text-[Npx]` 任意值。
2. **字重只用 2 种**：仅用 `font-normal` 与 `font-semibold`（`components/ui` 内部默认不算）。
3. **颜色只用主题变量**：只用 `client/src/index.css` 中性色主题变量，不再出现 `--ink`、`--dim`、`--bot`、`--capsule-*`、`--paper`、`--ember` 等命名；除 `destructive` 外不引入第二种彩色；任何紫色 / 薰衣草色禁止。
4. **不用渐变**：禁止装饰性渐变（`linear-gradient` / `radial-gradient` / `bg-gradient-*`）；滚动淡出遮罩（fade 遮罩）如必须保留，须在报告列出理由。
5. **界面文字禁用 Emoji 与破折号**：界面可见文字不用 Emoji、不用破折号「`—`」（代码注释不算）。
6. **等宽字体受限使用**：等宽字体（`font-mono` / `monospace`）只用于代码、命令、路径、ID。
7. **无装饰动效与阴影**：不加装饰性动画、发光、阴影（`box-shadow` / `shadow-*` / 装饰性 `@keyframes`）；保留组件库自带的过渡和 loading（如 `animate-spin`、`transition-*`）。
8. **克制排版装饰**：不加眉题文字（`uppercase` + `tracking-*` 小标题）、不加装饰分隔线、不在组件下方加微缩说明文字。
9. **系统字体栈**：去掉 `Inter`，改用系统字体栈（`font-sans` 默认）。
10. **保留清单**：保留 Lucide 图标、`Badge`、`Separator` 组件本身（使用组件库默认）。

