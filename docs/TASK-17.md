# TASK-17：无原生标题栏与界面精修

基于 `master` / `fbb878a`。未提交、未 push。

## 窗口

保留初始 1100×750，最小 1040×640；设置 `decorations: false`、`shadow: true`，使用 Tauri 的 Windows 11 阴影与圆角支持。没有增加独立标题栏：侧栏头像上方和聊天头部的既有留白使用 `data-tauri-drag-region`，Inbox 顶部留白也可拖动。采用 Tauri 自带的单击拖动、双击最大化逻辑；头像、胶囊、按钮和输入框不参与拖动。

右上角三个按钮调用 `@tauri-apps/api/window`，监听 resize 同步最大化/还原图标。浏览器模式通过 `isTauri()` 隐藏按钮，不调用窗口 API。按钮位于卡片标题上方，折叠/展开按钮保留在左侧。

权限只新增 `allow-start-dragging`、`allow-minimize`、`allow-toggle-maximize`、`allow-close`。现有 `core:default` 已包含 `is-maximized`、内部双击最大化和事件监听权限，无需重复增加或扩大权限。

## Figma 依据与调整

先用 `curl.exe` 获取 [参考站](https://tall-forest-83318015.figma.site) 的 HTML、`index-BqRmYziG.js`、`index-qBCCPdcv.css`，提取组件内联参数和 CSS：

| 项目 | 参考站实值与本次实现 |
| --- | --- |
| 气泡 | 14px / 1.625，内边距上下 10px、左右 16px，圆角 16px，最大宽度 78%；换说话人间距 20px，连续消息 6px。小头像与首行垂直对齐。 |
| 头像 | 侧栏 88px、折叠后 104px；光晕外扩 12%、不透明度 .16、模糊尺寸的 18%；环间距 `max(2.5px, size × .07)`、基础线宽 `max(1px, size × .016)`。眼睛中心 x=36.5/63.5、y=47，半径 5.5×8.5；还原眨眼、视线偏移、思考波纹、工作旋转环、等待白环和卡住红环。 |
| 卡片 | 参考内边距/圆角均为 16px，标题 13.5px、预览 12.5px、卡距 12px。本次按可读性要求提高为标题 15px/600、正文 14px、卡距 16px；结果标题一行、预览最多三行，随后显示操作。任务名缺失时用摘要第一句，Inbox 结果全文保留。 |
| 输入区 | 字号 14.5px，输入与发送按钮高 40px，圆角 24px，外层内边距 8/8/8/20px。参考站没有聊天底部快捷键行；保留现有提示，采用其 `kbd` 小圆角键帽形式，提示字号升至 12px。 |
| 阴影与布局 | 参考浮层阴影 `0 10px 36px #00000047, 0 2px 8px #0000001f`；侧栏顶部 56px 留白。1440px 下侧栏 280px；1100px 下适配为 232px，以保留三栏（参考站此尺寸会收起右栏）。 |

TASK-16 的暗色变量保持原值；状态文字改用已有 `--secondary` 并升至 14px。定时空状态加入时钟、柔和背景与居中间距。未引入参考站的演示任务、账号或假数据。

## 00:10 追加：隐藏滚动条

`client/src/App.css` 统一使用 `* { scrollbar-width: none; }` 和 `*::-webkit-scrollbar { display: none; }`，覆盖聊天区、右侧卡片区、Inbox 列表与详情、侧栏定时区、弹窗及多行输入框。保留各容器原有的 overflow 与原生滚动处理，滚轮、触控板和键盘继续滚动。

本次追加重新执行 `npm run typecheck`、`npm run build`、`npm test`，全部通过（8/8 测试）。Edge 中用临时 DOM 内容使上述六处容器溢出，验证滚动条样式均隐藏，滚轮、小幅像素 wheel 输入（触控板滚动路径）及 PageDown 均可滚动，页面脚本无错误。截图与记录位于下述 TEMP 目录的 `scrollbars-hidden-chat.png`、`scrollbars-hidden-inbox.png`、`scrollbars-hidden-dialog.png`、`scrollbars-verification.json`；截图已检查，验收内容未写入产品。

## 改动文件

- `client/src-tauri/tauri.conf.json`、`client/src-tauri/capabilities/default.json`
- `client/src/WindowControls.tsx`（新增）、`client/src/App.tsx`、`client/src/App.css`
- `client/src/Sidebar.tsx`、`client/src/ui.tsx`、`client/src/Chat.tsx`、`client/src/Attention.tsx`
- `client/src/workspaceModel.ts`、`client/tests/workspaceModel.test.mjs`
- `docs/TASK-17.md`

## 验证与截图

- `npm run typecheck`：通过。
- `npm run build`：通过。
- `npm test`：8/8 通过，包含标题回退、版本号不被错误拆句及全文保留。
- `cargo check --offline`：失败；默认并发出现 DLL 初始化/资源错误。改用 `cargo check --offline -j 1` 后，在 `windows v0.62.2` 依赖处报告 `memory allocation of 2097152 bytes failed`，rustc 退出 `0xc0000409`。使用 TEMP 中独立 `CARGO_HOME`，未改系统设置。日志：`C:\Users\30130\AppData\Local\Temp\lavender-task17\cargo-check.log`。内存资源可用后需重跑 Rust 检查并重建 Tauri；现有已安装客户端不会因修改源码自动更新，原生拖动、窗口按钮和 Win11 阴影/圆角仍待实机验收。
- Edge 156：1100×750、1440×900 均已截图并人工查看。浏览器无页面脚本错误；检查三栏、折叠/展开、标题一行、预览三行、正文 14px、Inbox 全文。使用已安装 Tauri 的拖动脚本及 IPC mock 检查单击/双击、交互元素不拖动、三个窗口 API、resize 图标同步以及按钮不遮挡。
- 未运行 pytest；未启动或修改后端、数据库、memory、tasks，也未安装全局工具。

全部截图在 `C:\Users\30130\AppData\Local\Temp\lavender-task17\`（不入仓库）：

| 尺寸 | Figma | 客户端（Edge / Vite） | 并排对比（左 Figma、右客户端） |
| --- | --- | --- | --- |
| 1100×750 | `figma-1100x750.png` | `client-1100x750.png` | `compare-1100x750.png` |
| 1440×900 | `figma-1440x900.png` | `client-1440x900.png` | `compare-1440x900.png` |

同目录另有 `client-empty-1100x750.png`、`client-collapsed-{尺寸}.png` 和 `desktop-ipc-{尺寸}.png` / `desktop-ipc-collapsed-{尺寸}.png`。`desktop-ipc` 是 Edge 中的 Tauri IPC 模拟截图，非原生窗口截图。客户端内容来自 TEMP 验收脚本中的独立 API 夹具，未写入产品或真实数据。`verify.cjs` 与 `verification.json` 保存交互检查和实测尺寸。
