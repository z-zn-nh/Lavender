# TASK-18：按 Paradev UI 重做 Lavender 客户端界面

基于 `master` / `0da1952`。工作目录 `D:\Lavender`。未 push。

## 做法

改用 [Paradev](https://github.com/ParadevAI/Paradev) `packages/ui`（MIT，Copyright (c) 2025-2026 Superset Inc.）的组件库：shadcn/ui + Radix + Tailwind CSS 4 + lucide-react + class-variance-authority + clsx + tailwind-merge。

- `pnpm add` 只安装了 tailwindcss、@tailwindcss/vite、lucide-react、class-variance-authority、clsx、tailwind-merge，以及实际用到的 Radix 包：@radix-ui/react-dialog、@radix-ui/react-dropdown-menu、@radix-ui/react-scroll-area、@radix-ui/react-separator、@radix-ui/react-slot、@radix-ui/react-tooltip。没有安装其它依赖。
- 从 Paradev 复制并本地化：`lib/utils.ts`、`hooks/use-overflow-fade.ts`、`components/overflow-fade/*`（OverflowFadeContainer、fade-edge.css）、`components/ui/{button,input,textarea,scroll-area,separator,tooltip,dropdown-menu,dialog}.tsx`。Paradev 的 `components/ui/*.tsx` 源文件本身没有文件头注释，因此按归属要求在复制文件的头部统一加了指向 `client/THIRD_PARTY_NOTICES.md` 的注释；`dialog.tsx` 去掉了 Lingui `Trans` 依赖（本地改动已在文件头注明）。`client/THIRD_PARTY_NOTICES.md` 收录 MIT 全文与文件清单。
- `client/src/index.css` 取代原手写 `client/src/App.css`：`@import "tailwindcss"`，Paradev globals.css 的暗色 token 映射（`@theme inline`）改为暗色单主题，`--background: #000000`、`--radius: 10px`；保留 `* { scrollbar-width: none }` 隐藏滚动条；只留下组件库无法表达的部分（app 栅格、窄屏侧栏覆盖、`kbd`、滚动条隐藏、Lavender 头像动画、`animate-in/out`、顶部渐变遮罩 `top-veil`）。
- 界面：窗口纯黑；侧栏 #0B0B0C + 右侧 1px `rgba(255,255,255,.06)` 分隔线，宽 248px，自上而下是 Inbox 行（Inbox 图标 + 计数 + PanelLeft 折叠按钮）、80px 原版 Lavender 头像（淡环 + 柔光）+ 名称 + 状态、定时分组（14px 图标 + 标题 + 右侧时间 + 第二行灰色截断预览 + 新内容小圆点，选中行 4% 白底 6px 圆角）、底部 Connect apps 药丸行 + 齿轮。聊天区顶部同样居中放大头像；`Chat` 的日志顶部用 `sticky` + `backdrop-blur` + `mask-image: linear-gradient(to bottom, black, transparent)` 做无硬边的渐变模糊/压暗，WindowControls 在其之上；AI 回复无气泡，用户消息是 #4F3C8F 药丸；输入框按 ai-elements PromptInput 布局（rgba(255,255,255,.04) 底、1px rgba(255,255,255,.08) 边、上方 textarea、下方 `+` 与 Auto / 需确认 chips、右侧圆形发送键，有字时 #4F3C8F、禁用时灰色）。右侧「等你处理」改为带分隔线的素列表，主按钮为 #4F3C8F，次按钮为纯文字，无白色/近白按钮。折叠后侧栏完全隐藏，只在左上角保留展开按钮。
- API 调用、Inbox/待处理集合、定时项、审批、停止、已读、无边框窗口拖动与窗口按钮逻辑全部未改，只改样式与结构。

## 验证（真实输出）

### 1) cd client; pnpm typecheck

```
> client@0.1.0 typecheck D:\Lavender\client
> tsc --noEmit
```

退出码 0。

### 2) pnpm build

```
> client@0.1.0 build D:\Lavender\client
> tsc && vite build

vite v8.3.6 building client environment for production...
transforming...
✓ 2181 modules transformed.
rendering chunks...
computing gzip size...
dist/index.html                   0.46 kB │ gzip:   0.29 kB
dist/assets/index-C8D__nCV.css   45.89 kB │ gzip:   8.91 kB
dist/assets/index-BFizSTQa.js   441.42 kB │ gzip: 138.51 kB

✓ built in 242ms
```

退出码 0。

### 3) pnpm test

```
> client@0.1.0 test D:\Lavender\client
> node --experimental-strip-types --test tests/*.test.mjs

✔ approval reassignment and decisions produce one actionable card (0.8659ms)
✔ result read state clears attention while keeping the letter and ignores silent results (0.2575ms)
✔ result titles prefer the task name, then the first summary sentence, without truncating the result (0.1927ms)
✔ retry, answer and cancellation remove obsolete pause cards (0.1378ms)
✔ external send preview preserves recipient and full draft before approval (0.1291ms)
✔ connection cards require a real failure mentioning missing account credentials (0.3454ms)
✔ thinking tracks real message states and does not stick after a failed turn (0.2354ms)
✔ conversation approvals from another conversation do not leak into the default chat (0.0932ms)
ℹ tests 8
ℹ suites 0
ℹ pass 8
ℹ fail 0
ℹ cancelled 0
ℹ skipped 0
ℹ todo 0
ℹ duration_ms 89.1815
```

退出码 0。现有 8 个测试没有依赖类名，全部无需修改。

### 4) 改动文件

`git status --short`（工作区里另有与本任务无关的未跟踪文件 `review-task45.out.md`，未提交）：

```
 M client/index.html
 M client/package.json
 M client/pnpm-lock.yaml
 D client/src/App.css
 M client/src/App.tsx
 M client/src/Attention.tsx
 M client/src/Chat.tsx
 M client/src/Inbox.tsx
 M client/src/SettingsDialog.tsx
 M client/src/Sidebar.tsx
 M client/src/WindowControls.tsx
 M client/src/main.tsx
 M client/src/ui.tsx
 M client/vite.config.ts
?? client/THIRD_PARTY_NOTICES.md
?? client/src/components/
?? client/src/hooks/
?? client/src/index.css
?? client/src/lib/
```

展开未跟踪目录后的完整清单：

```
 M client/index.html
 M client/package.json
 M client/pnpm-lock.yaml
 D client/src/App.css
 M client/src/App.tsx
 M client/src/Attention.tsx
 M client/src/Chat.tsx
 M client/src/Inbox.tsx
 M client/src/SettingsDialog.tsx
 M client/src/Sidebar.tsx
 M client/src/WindowControls.tsx
 M client/src/main.tsx
 M client/src/ui.tsx
 M client/vite.config.ts
?? client/THIRD_PARTY_NOTICES.md
?? client/src/components/overflow-fade/OverflowFadeContainer.tsx
?? client/src/components/overflow-fade/fade-edge.css
?? client/src/components/ui/button.tsx
?? client/src/components/ui/dialog.tsx
?? client/src/components/ui/dropdown-menu.tsx
?? client/src/components/ui/input.tsx
?? client/src/components/ui/scroll-area.tsx
?? client/src/components/ui/separator.tsx
?? client/src/components/ui/textarea.tsx
?? client/src/components/ui/tooltip.tsx
?? client/src/hooks/use-overflow-fade.ts
?? client/src/index.css
?? client/src/lib/utils.ts
```

## 补充说明

- 本机 Linux 侧没有 Node，改用 Windows 安装的 Node 24.5.0 与 corepack 自带的 pnpm 10.33.2 执行上面三条命令；输出即上面粘贴的内容。
- 额外做了一次 `vite build --ssr` 的渲染冒烟检查：用 stub 数据 `renderToString` 渲染 Sidebar / Attention / Chat，得到 10525 字节 HTML，无异常，并确认 `bg-primary`、`top-veil`、`backdrop-blur`、`需确认`、`Auto`、`等你处理`、`Connect apps`、`定时`、`Inbox`、`Lavender` 都在输出里；临时文件已删除，未进入仓库。
- 未运行 pytest；未改动 core、core.db、memory、tasks 或任何 Python 代码。

---

# TASK-18c：修复 TASK-18b 未提交改动导致的 WebView Out of Memory

## 结论：根因是新的 `client/src/markdown.tsx`，与 layout 无关

TASK-18b 的布局改动（App/Attention/Chat/Sidebar/index.css/fade-edge.css）本身是安全的；崩溃由新增的极简 Markdown 渲染器引起，一共两个会「永不前进」的循环，都会让 React 节点数组无限增长，最终把 WebView 撑到 Out of Memory：

1. **共享 `/g` 正则 + 递归（主因）。** `inline()` 使用模块级全局正则 `INLINE`，并在粗体 / 链接分支里递归调用 `inline()`。递归调用开头把 `INLINE.lastIndex = 0`，返回后外层 `for` 的 `INLINE.exec(source)` 又从下标 0 重新匹配同一个 token，于是同一段 `**粗体**` 被无限 push，数组无界增长。只要 Router 回复里出现 `**…**`、`__…__`、`*…*`、`_…_` 或 Markdown 链接，页面就会立刻卡死 → OOM。最小复现（已本地验证，20 次封顶）：`inline("a **bold** b")` 输出 `["a ",["bold"],["bold"],…,"...CAP..."]`。
2. **`isFence` 与严格围栏正则之间的死区（次因）。** `isFence(line)=/^\s*```/` 判定为「代码围栏」，但真正解析用的 `/^\s*```\s*([\w+#-]*)\s*$/` 对 ` ```js extra `、` ```` ` 这类行不匹配。该行既进不了围栏分支，又让段落 `while` 因为 `!isFence(lines[i])` 为假而一个字符都不消费，`i` 不前进 → 死循环。

两个 bug 都属于「聚焦 workspaceModel / markdown / 无稳定依赖的 useEffect」范围；`workspaceModel.ts` 的 `taskName` 只做了 `split(/
?
/,1)` + `slice(60)`，`useWorkspace` / `OverflowFadeContainer` 的 effect 都带等价判断或稳定依赖，没有发现别的无界增长点。

## 修复

- 把 `client/src/markdown.tsx` 重写为 `client/src/markdown.ts`（`createElement`，无 JSX，因此可在 `node --experimental-strip-types` 下直接单测），并拆出纯函数 `parseInline` / `parseMarkdown`：
  - `parseInline` 每次调用**新建局部正则**（`new RegExp(INLINE_SOURCE, "g")`），递归不再污染外层 `lastIndex`，循环一定前进。
  - 围栏改为「任何 `^\s*``` ` 前缀行都开启围栏，信息串可任意」，并在段落分支加了 `paragraph.length === 0` 时的强制前进兜底。
- 渲染结构、class 名与 TASK-18b 完全一致，布局目标不变（标题、列表、引用、行内 code、`pre` 代码块、粗体/斜体/链接仍是原来的样式）。
- 新增回归测试 `client/tests/markdown.test.mjs`：用 `react-dom/server` 的 `renderToStaticMarkup` 真实渲染 Markdown，并对 workspace model 的 `buildCards` / `taskName` 用典型输入与病态输入（40 万字符长行、10 万换行、未闭合 ```、` ```js extra ` 非法信息串、2 万个 `*a*b`、5000 事件 + 超长 goal）断言每次都在 1 秒内完成。
- 删除根目录临时文件 `devcss.tmp.css`、`devindex.tmp.html`、`events.tmp.json`、`fetchcss.bat`、`probe.tmp.mjs`、`probe2.tmp.mjs`、`probe3.tmp.mjs`（均为未跟踪文件）。

所有 node / pnpm 命令都用 `timeout 90` 包住执行；未启动任何长驻进程，未碰 tauri dev。

## 验证输出（真实粘贴）

```
### pnpm typecheck

> client@0.1.0 typecheck D:\Lavender\client
> tsc --noEmit

### pnpm build

> client@0.1.0 build D:\Lavender\client
> tsc && vite build

vite v8.3.6 building client environment for production...
transforming...
✓ 2182 modules transformed.
rendering chunks...
computing gzip size...
dist/index.html                   0.46 kB │ gzip:   0.29 kB
dist/assets/index-B29yDij7.css   47.97 kB │ gzip:   9.30 kB
dist/assets/index-BAVB3iZn.js   446.40 kB │ gzip: 139.88 kB

✓ built in 230ms
### pnpm test

> client@0.1.0 test D:\Lavender\client
> node --experimental-strip-types --test tests/*.test.mjs

✔ typical markdown renders real structure within budget (6.6354ms)
✔ pathological markdown (long text, unclosed fence, many newlines) never hangs (239.6491ms)
✔ workspace model handles typical cards within budget (7.0424ms)
✔ workspace model survives pathological event volume and long text (54.0447ms)
✔ approval reassignment and decisions produce one actionable card (1.0428ms)
✔ result read state clears attention while keeping the letter and ignores silent results (0.3075ms)
✔ result titles prefer the task name, then the first summary sentence, without truncating the result (0.2628ms)
✔ retry, answer and cancellation remove obsolete pause cards (0.7703ms)
✔ external send preview preserves recipient and full draft before approval (0.1461ms)
✔ connection cards require a real failure mentioning missing account credentials (0.389ms)
✔ thinking tracks real message states and does not stick after a failed turn (0.2866ms)
✔ conversation approvals from another conversation do not leak into the default chat (0.1044ms)
ℹ tests 12
ℹ suites 0
ℹ pass 12
ℹ fail 0
ℹ cancelled 0
ℹ skipped 0
ℹ todo 0
ℹ duration_ms 955.0425
```

说明：本机 WSL 侧没有 `node`，命令实际通过 Windows 版 `node.exe E:/Nodejs/node-v24.5.0-win-x64/node_modules/corepack/dist/pnpm.js <script>` 执行（pnpm 10.33.2，node v24.5.0），输出与 `pnpm <script>` 一致。

---

# TASK-18d：聊天顶部固定头图 + 头像白环 + 右栏标题对齐

基于 `0f54bc0`，只改 `client/src`（另加本文件）。未 push。

## 改动

1. **聊天顶部头像块不再压住消息**（`App.tsx` / `Chat.tsx` / `index.css`）
   - 顶部改为固定 120px 的头部（新增 `--chat-header-h: 120px`，即 12px 上边距 + 72px 头像 + 名称 + 状态），`absolute` 覆盖在消息滚动区之上。
   - 背景层真实遮住下方内容：外层 `background: linear-gradient(to bottom, #000 0%, #000 55%, rgba(0,0,0,0) 100%)`，内层 `backdrop-filter: blur(12px)`（带 `-webkit-` 前缀）并用同形状 `mask-image` 让模糊向下淡出（渐进模糊）；黑色只由外层负责，不被 mask 二次淡出。整层为 `pointer-events-none`，不挡滚动。
   - 消息列表顶部改为 `padding-top: var(--chat-header-h)`，原 `h-24` 占位 `<div>` 删除；列表滚到顶时第一条消息正好落在头部下方。
   - 层级重排：拖拽条 `z-20` 落在头部背景层（`z-40`）之下；头部内容 `z-50`；窗口三键改为 `z-30`，并在 <980px 时让头部背景层右边界停在 `right-[140px]`（≥980px 时为 `right-0`，因为此时三键在右栏），按钮不再压在背景层上；右下角「等你处理」浮动按钮下移到 `top-12`，避开窗口三键。
2. **头像白环**（`index.css`）
   - 删除 `.avatar-glow::before` 的额外光晕和 `.avatar-glow .avatar-ring` 的 1px 环，改为在大头像本体上一条 `box-shadow: 0 0 0 1px rgba(191,160,250,.35), 0 0 24px rgba(191,160,250,.25)`（构建产物压缩为 `#bfa0fa59` / `#bfa0fa40`）。
   - 删除 `.avatar-waiting .avatar-ring` 的 `#f2f2f2` 白环（等待态不再有第二道更亮的白边），脸色仍为 `#BFA0FA`。侧栏与聊天顶部同时生效。
3. **右栏标题对齐**（`Attention.tsx`）
   - 右栏 `aside` 改用 `p-3`，标题行改成与侧栏 Inbox 行相同的 `h-11 + pt-1.5 + items-center`（`h2` 与计数同在一条 44px 行内），两者中心线一致；该行同时充当窗口拖拽区。

## 验证输出（真实粘贴）

命令通过 Windows 版 `node.exe E:/Nodejs/node-v24.5.0-win-x64/node_modules/corepack/dist/pnpm.js <script>` 执行（pnpm 10.33.2，node v24.5.0），每条都用 `timeout 90` 包住。

### pnpm typecheck

```
> client@0.1.0 typecheck D:\Lavender\client
> tsc --noEmit

```

退出码 0。

### pnpm build

```
> client@0.1.0 build D:\Lavender\client
> tsc && vite build

vite v8.3.6 building client environment for production...
transforming...
✓ 2182 modules transformed.
rendering chunks...
computing gzip size...
dist/index.html                   0.46 kB │ gzip:   0.29 kB
dist/assets/index-DbV3548B.css   45.05 kB │ gzip:   9.00 kB
dist/assets/index-CpVP_qbY.js   446.73 kB │ gzip: 140.00 kB

✓ built in 237ms
```

退出码 0。

### pnpm test

```
> client@0.1.0 test D:\Lavender\client
> node --experimental-strip-types --test tests/*.test.mjs

✔ typical markdown renders real structure within budget (6.573ms)
✔ pathological markdown (long text, unclosed fence, many newlines) never hangs (239.8481ms)
✔ workspace model handles typical cards within budget (7.4977ms)
✔ workspace model survives pathological event volume and long text (54.3587ms)
✔ approval reassignment and decisions produce one actionable card (1.024ms)
✔ result read state clears attention while keeping the letter and ignores silent results (0.3076ms)
✔ result titles prefer the task name, then the first summary sentence, without truncating the result (0.2533ms)
✔ retry, answer and cancellation remove obsolete pause cards (0.7892ms)
✔ external send preview preserves recipient and full draft before approval (0.1238ms)
✔ connection cards require a real failure mentioning missing account credentials (0.4817ms)
✔ thinking tracks real message states and does not stick after a failed turn (0.2801ms)
✔ conversation approvals from another conversation do not leak into the default chat (0.1006ms)
ℹ tests 12
ℹ suites 0
ℹ pass 12
ℹ fail 0
ℹ cancelled 0
ℹ skipped 0
ℹ todo 0
ℹ duration_ms 442.4635
```

退出码 0。

### 构建产物抽查

```
$ grep -o "\.avatar-glow{[^}]*}" dist/assets/*.css
.avatar-glow{box-shadow:0 0 0 1px #bfa0fa59,0 0 24px #bfa0fa40}

$ grep -o "\-\-chat-header-h:[^;]*" dist/assets/*.css
--chat-header-h:120px

$ grep -o "linear-gradient(to bottom, #000 0%, #000 55%, rgba(0,0,0,0) 100%)" dist/assets/*.js | wc -l
3

$ grep -o "blur(12px)" dist/assets/*.js | wc -l
2
```

（同一个渐变串在 JS 出现 3 次：外层 `background`、内层 `maskImage`、`WebkitMaskImage`；`blur(12px)` 出现 2 次：`backdropFilter` 与 `WebkitBackdropFilter`。）

即压缩后的 `#bfa0fa59` = `rgba(191,160,250,.35)`、`#bfa0fa40` = `rgba(191,160,250,.25)` 正确；旧的等待态白环已在产物中消失。

### 改动文件

```
 M client/src/App.tsx
 M client/src/Attention.tsx
 M client/src/Chat.tsx
 M client/src/WindowControls.tsx
 M client/src/index.css
```

（工作区里另有与本任务无关的未跟踪文件 `review-task45.out.md`，未提交。）

---

# TASK-18e：聊天顶部头部仍压着消息（堆叠 / 渐变不透明区修复）

基于 `690daef`（18d），只改 `client/src`（另加本文件与 `client/tests/chatHeader.test.mjs`）。未 push。

## 复现与根因

把仓库里 18d 的真实窗口截图（`D:\window-mcp\workspace\cap.jpg`，1116×759，即窗口 1116×759 → 该尺寸 ≥980px，右栏 300px 存在）用无头 Edge 画到 canvas 上做逐像素分析，并对照同尺寸下的真实布局探针，得到：

```
purple  bbox  x0=92 y0=75 x1=891 y1=542      # 全图紫色（含右栏按钮）
row profile   y=104: P[598,600,2]            # 会话列里第一块用户气泡出现
              y=120: P[432,783,333]          # 气泡已近乎实心，x 432..783
color samples y=90  x=500:24,20,34   y=100 x=500:49,43,71   y=119 x=500:78,64,143
```

而同尺寸（viewport 1116×759）下探针给出的头部几何是：

```
avatar [12, 84]      name [88, 105.5]      status [107.5, 123.5]
veil   rect [0, 120] gradient = linear-gradient(#000 0%, #000 55%, rgba(0,0,0,0) 100%)
```

结论（截图里气泡顶边在 y≈104，说明日志被 `nearBottom` 自动滚到底、离顶只差约 16px，并不是滚到顶——探针确认滚到顶时首条消息本来就在 y=120）：

1. **黑渐变的不透明区太短。** 渐变只在 120px 的 55%（= 66px）之前是纯黑，之后线性变淡。头像（12..84）尚可，而名称（88..105.5）处的 alpha 只有 59%→27%，状态行（107.5..123.5）只有 49%→0%。于是滚上来的用户气泡直接透出：y=90 采样已是 (24,20,34)、y=100 是 (49,43,71)，正是被 50% 左右黑盖住的 `#4f3c8f`。这就是「气泡整个透出来」。
2. **消息层的 padding-top 与渐变尾段重叠。** padding 与反转层同为 120px，即渐变透明端正好落在第一条消息的顶边，头部内容（状态行 123.5）本身就超出了 120px 的头部盒子——没有任何「已经纯黑」的余量留给淡出。
3. **堆叠顺序只是隐式成立。** `header z-50 / veil z-40` 在 `.conversation`（`position: relative`、`z-index: auto`）里，按 CSS 绘制规则会被提升到最近的真实层叠上下文（根元素）；探针的 `elementsFromPoint` 确认当时顺序恰好是对的，但只要消息层里出现任何 `position`/`transform` 层叠上下文就有翻盘风险，`z-index` 也没有被限制在聊天列内。
4. **<980px 时反转层右边界停在 `right-[140px]`**（18d 为了避开窗口三键），在窄窗口下会留出一条 140px 宽的无覆盖区，右对齐的用户气泡正好从那里露出来。

## 改动

1. **把反转层做成真正的一层，并把不透明区拉满整个头部**（`App.tsx` / `index.css` / `Chat.tsx`）
   - 新增 token：`--chat-fade-h: 24px`、`--chat-content-top: calc(var(--chat-header-h) + var(--chat-fade-h))`（= 144px）。
   - `chatVeil = "linear-gradient(to bottom, #000 0px, #000 var(--chat-header-h), rgba(0,0,0,0) var(--chat-content-top))"`：整个 120px 头部都是纯黑（头像、名称、状态行下面什么都不透），淡出只发生在头部下方 24px 的尾段。
   - 反转层高度改为 `h-[var(--chat-content-top)]`，消息列表顶部内边距改为 `pt-[var(--chat-content-top)]`：滚到顶时第一条消息正好落在渐变已经全透明的位置（y=144），滚动时消息在 120→144 这段化开。
   - 反转层本身仍是 `pointer-events-none`，`backdrop-filter: blur(12px)` 用同一条 ramp 做 mask（渐进模糊）。
2. **显式化堆叠顺序**
   - `.conversation` 加 `isolate`（`isolation: isolate`），把头部/反转层的 `z-index` 关在聊天列内；
   - `Chat` 根节点改为 `relative z-0`，整个消息层被钉在 0 层，内部任何层叠上下文都不可能跑到头部之上；
   - 顺序固定为：消息层 z-0 < 反转层 z-40 < 头部内容 z-50。
3. **反转层改为 `inset-x-0`**：不再为窗口三键留 `right-[140px]`。`WindowControls` 在 `.app` 里是 `absolute z-30`，位于被 isolate 的聊天列之外、层级更高，所以三键仍然画在反转层之上；而聊天列现在被 100% 覆盖，窄窗口下气泡也不会从右侧露出。
4. **新增静态回归测试** `client/tests/chatHeader.test.mjs`：读取真实的 `index.css` / `App.tsx` / `Chat.tsx`，解析 `--chat-*` token（含 `calc(var()+var())`）、解析 `chatVeil` 的渐变停靠点并做插值，断言：整条 120px 头部 alpha 恒为 1、头像/名称处 alpha 恒为 1、状态行下沿 ≥0.85、`--chat-content-top` = 头部+尾段且此处 alpha 为 0、padding 用的是 `--chat-content-top`、以及 `isolate` / `z-0` / `z-40` / `z-50` 的堆叠契约。

## 验证输出（真实粘贴）

命令通过 Windows 版 `node.exe E:/Nodejs/node-v24.5.0-win-x64/node_modules/corepack/dist/pnpm.js <script>` 执行（pnpm 10.33.2，node v24.5.0），每条都用 `timeout 90` 包住。

### pnpm typecheck

```
> client@0.1.0 typecheck D:\Lavender\client
> tsc --noEmit

```
退出码 0。

### pnpm build

```
> client@0.1.0 build D:\Lavender\client
> tsc && vite build

vite v8.3.6 building client environment for production...
transforming...
✓ 2182 modules transformed.
rendering chunks...
computing gzip size...
dist/index.html                   0.46 kB │ gzip:   0.29 kB
dist/assets/index-DRbz8l2B.css   45.52 kB │ gzip:   9.09 kB
dist/assets/index-CeJDLLCg.js   446.65 kB │ gzip: 140.02 kB

✓ built in 239ms
```
退出码 0。

### pnpm test

```
> client@0.1.0 test D:\Lavender\client
> node --experimental-strip-types --test tests/*.test.mjs

✔ veil is opaque black behind the whole avatar and name (0.8912ms)
✔ veil fades out below the header, before the first message (0.1433ms)
✔ message list padding puts the first message below the 120px header (0.181ms)
✔ header is a stacking layer above the message layer (0.212ms)
✔ typical markdown renders real structure within budget (6.6463ms)
✔ pathological markdown (long text, unclosed fence, many newlines) never hangs (245.866ms)
✔ workspace model handles typical cards within budget (7.5511ms)
✔ workspace model survives pathological event volume and long text (53.2045ms)
✔ approval reassignment and decisions produce one actionable card (1.0958ms)
✔ result read state clears attention while keeping the letter and ignores silent results (0.3058ms)
✔ result titles prefer the task name, then the first summary sentence, without truncating the result (0.2291ms)
✔ retry, answer and cancellation remove obsolete pause cards (0.8731ms)
✔ external send preview preserves recipient and full draft before approval (0.1434ms)
✔ connection cards require a real failure mentioning missing account credentials (0.4079ms)
✔ thinking tracks real message states and does not stick after a failed turn (0.2815ms)
✔ conversation approvals from another conversation do not leak into the default chat (0.123ms)
ℹ tests 16
ℹ suites 0
ℹ pass 16
ℹ fail 0
ℹ cancelled 0
ℹ skipped 0
ℹ todo 0
ℹ duration_ms 460.4761
```
退出码 0。

### 构建产物抽查（确认类/变量真的落在正确的元素上）

```
$ grep -o '\.pt-\[var\(--chat-content-top\)\]{[^}]*}' dist/assets/*.css
.pt-\[var\(--chat-content-top\)\]{padding-top:var(--chat-content-top)}
$ grep -o '\.h-\[var\(--chat-content-top\)\]{[^}]*}' dist/assets/*.css
.h-\[var\(--chat-content-top\)\]{height:var(--chat-content-top)}
$ grep -o '\.isolate{[^}]*}' dist/assets/*.css ; grep -o '\.z-0{[^}]*}' dist/assets/*.css
.isolate{isolation:isolate}
.z-0{z-index:0}
$ grep -o '\-\-chat[a-z-]*:[^;}]*' dist/assets/*.css
--chat-header-h:120px
--chat-fade-h:24px
--chat-content-top:calc(var(--chat-header-h) + var(--chat-fade-h))
$ grep -c 'pt-\[var(--chat-header-h)\]' dist/assets/*.css dist/assets/*.js
dist/assets/index-DRbz8l2B.css:0
dist/assets/index-CeJDLLCg.js:0          # 旧 padding 已彻底消失
$ grep -c 'linear-gradient(to bottom, #000 0px, #000 var(--chat-header-h), rgba(0, 0, 0, 0) var(--chat-content-top))' dist/assets/*.js
1
$ grep -c 'conversation relative isolate flex' dist/assets/*.js
1
$ grep -c 'relative z-0 flex min-h-0 flex-1 flex-col' dist/assets/*.js
1
```

### 无头 Edge / WebView2 真实布局探针（viewport 1116×759，与截图窗口一致）

把 `client/dist` 的产物 + 24 条会话事件 fixture 挂在本地 HTTP 上，用 CDP 驱动 `msedge --headless=new` 取值：

```json
{ "viewport": [1116, 759],
  "paddingTop": "144px",
  "firstRowTopAt0": 144, "firstUserTopAt0": 144,
  "log": { "scrollTop": 0, "scrollHeight": 1731, "clientHeight": 448 },
  "veil":   { "rect": [0, 144, 248, 816], "height": "144px", "z": "40",
              "bg": "linear-gradient(rgb(0,0,0) 0px, rgb(0,0,0) 120px, rgba(0,0,0,0) 144px)" },
  "header": { "rect": [0, 120, 248, 816], "z": "50", "position": "absolute" },
  "section": { "isolation": "isolate", "position": "relative" },
  "chatRoot": { "z": "0", "position": "relative" },
  "avatar": [12, 84, 496, 568], "name": [88, 105.5, 500.4, 563.6], "status": [107.5, 123.5, 520, 544] }
```

`paddingTop` 在真实滚动容器内容上 = 144px，`--chat-*` 变量与 `h-[...]` 都命中；滚到顶 `scrollTop=0` 时第一条消息 `top=144`（> 120）。把首条用户气泡滚到 `y=60..121.5`（深埋头部之下）后 `elementsFromPoint`（临时把 `pointer-events` 打开，否则会被 `pointer-events-none` 跳过）在 x=中心、y=12/60/88/100/118/130 的顺序全部是：

```
y=12/60   circle → svg → SPAN.avatar → HEADER → DIV.absolute.inset-0 → DIV.pointer-events-none.absolute
y=88/100  SPAN.mt-1.text-sm → HEADER → DIV.absolute.inset-0 → DIV.pointer-events-none.absolute
y=118     SPAN.text-xs.text-dim → HEADER → DIV.absolute.inset-0 → …
y=130     DIV.absolute.inset-0 → DIV.pointer-events-none.absolute → DIV.mt-auto.flex → …
```

即头部内容 / 反转层始终排在消息行之前（更晚绘制、更靠上）。

### 前后对照：同一份产物、同一气泡位置，只换渐变

把首条用户气泡都固定在 `y=60..121.5`，只把反转层换回 18d 的 `#000 0%,#000 55%,transparent 100%` / 高 120px（`padding` 同步回到 120px、`scrollTop=60`）与新版对比，数会话列（x 248..816）里被判为 `#4f3c8f` 的像素：

```
--- old ---  {"padding":"120px","veilHeight":"120px",
              "veilBg":"linear-gradient(rgb(0,0,0) 0%, rgb(0,0,0) 55%, rgba(0,0,0,0) 100%)",
              "scrollTop":60,"bubble":[60,121.5]}
  above avatar  0-12      0
  avatar band   12-84     44
  name band     84-108    1214      <- 气泡在名称后面透出来
  status band   108-120   4166      <- 状态行后面几乎整块可见
  fade 120-132  120-132   655
  fade 132-144  132-144   0
  below veil    144-200   2079
--- new ---  {"padding":"144px","veilHeight":"144px",
              "veilBg":"linear-gradient(rgb(0,0,0) 0px, rgb(0,0,0) 120px, rgba(0,0,0,0) 144px)",
              "scrollTop":84,"bubble":[60,121.5]}
  above avatar  0-12      0
  avatar band   12-84     35        <- 只剩头像自带 lavender 光晕（44-35 是气泡透出量）
  name band     84-108    0
  status band   108-120   0
  fade 120-132  120-132   0
  fade 132-144  132-144   0
  below veil    144-200   2079      <- 反转层之下气泡照常显示
```

### 窄窗口（viewport 896×621 < 980px）

```
{"viewport":[896,621],
 "veil":[0,144,248,896],            <- 覆盖整条聊天列（旧版会停在 896-140=756）
 "bubble":[60,121.5,272,872],
 "veilCoversBubble":true,
 "controlChain":["DIV.absolute.right-1.5",      <- .app 层的 z-30 控件（用同层替身验证）
                 "DIV.absolute.inset-0",
                 "DIV.pointer-events-none.absolute", ...],
 "stripChain":["DIV.absolute.inset-0",
               "DIV.pointer-events-none.absolute",  <- x=836,y=100 处反转层仍压住气泡
               "DIV.max-w-[70%].whitespace-pre-wrap", ...]}
```

（`WindowControls` 只在 Tauri 里渲染，无头浏览器里用 `.app` 下同层 `absolute z-30` 的替身元素验证，其上仍排在反转层之前。）

### 改动文件

```
 M client/src/App.tsx
 M client/src/Chat.tsx
 M client/src/index.css
?? client/tests/chatHeader.test.mjs
```

（工作区里另有与本任务无关的未跟踪文件 `review-task45.out.md`，未提交。）
