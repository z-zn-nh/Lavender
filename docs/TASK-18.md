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
