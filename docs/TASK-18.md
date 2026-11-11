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
