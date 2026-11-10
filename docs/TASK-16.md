# TASK-16：Tauri 客户端界面重做

基于 `master` / `5c4289e`，按定稿的暗色三栏布局重做 `client/`。读取了参考站首页以及 `index-BqRmYziG.js`、`index-qBCCPdcv.css`，采用其头像表情、灰阶层次、胶囊状态和邮件式阅读结构；没有引入参考站的示例任务、账号、记忆、成本或编号。

## 改动文件

| 文件 | 改动 |
| --- | --- |
| `client/src/App.tsx` | 三栏组合、聊天与 Inbox 切换、折叠状态、真实任务停止与转后台、统一头像和计数。 |
| `client/src/App.css` | 集中颜色变量；暗色层次、软阴影、响应式布局、头像状态、折叠与消息动画、减少动态效果偏好。 |
| `client/src/Sidebar.tsx` | 大头像、名字与状态、更多入口、Inbox 徽标、真实定时计划、底部连接器和设置。 |
| `client/src/ui.tsx` | 无额外依赖的 SVG 图标和头像；思考涟漪、工作光环、等待细环、卡住珊瑚环。 |
| `client/src/Chat.tsx` | 单条连续对话；纯文本与换行、即时思考反馈、乐观消息、失败恢复草稿、中文输入法兼容。 |
| `client/src/Attention.tsx` | 右侧审批、结果、暂停/卡住、连接提示卡；收件人和完整草稿优先，审批操作共用。 |
| `client/src/Inbox.tsx` | 邮件列表与阅读区、待处理筛选、结果全文、附件路径、审批、回复、反馈、重试、停止、折叠任务详情。 |
| `client/src/SettingsDialog.tsx` | 改名、人设、连接器入口和设置；原生 dialog 管理焦点、Escape 关闭与遮罩。 |
| `client/src/useWorkspace.ts` | 事件流和 REST 快照接入、统一待处理集合、审批操作、结果已阅、本地已阅持久化。 |
| `client/src/workspaceModel.ts` | 真实事件到卡片、消息状态的转换；审批去重与决策、过期卡片消除、外发草稿提取。 |
| `client/src/api.ts` | 补齐已有后端的 `Approval.task_id`、`TaskView` 类型和 `GET /tasks`；保留原有 API。 |
| `client/src/events.ts` | 增加连接状态回调，供界面显示重连状态；保留追赶事件和 WebSocket 重连。 |
| `client/index.html` | 中文页面语言、Lavender 标题、暗色主题色，移除模板 favicon。 |
| `client/package.json` | 增加无额外依赖的 `npm test`。 |
| `client/tests/workspaceModel.test.mjs` | 卡片、审批、已阅与会话状态的 7 项回归测试。 |
| `docs/TASK-16.md` | 实现说明、接口限制和验收结果。 |

## 数据与交互

- 聊天只显示 `default` 对话中的 `message.received` / `reply.created`，以文本节点和 `white-space: pre-wrap` 展示，不解析 Markdown、不添加任务编号。每次启动从事件 0 追赶，再接 WebSocket；修复了只保存游标、刷新后聊天内容消失的问题。
- 右侧与 Inbox 使用同一个卡片集合。待审批、仍需回复的暂停/卡住任务、未读结果组成待处理集合；徽标、头像数字、右侧计数和窄屏入口均取这个集合的长度。审批按 approval ID 去重，已决策审批消失；`task.answer`、`task.retried`、`task.cancelled`、新 Run 等消除旧卡片。
- 查看或标记已阅的结果退出右侧待处理区，仍可在 Inbox「全部」中阅读和反馈。仅仅打开审批/待回复任务不会减少待处理数。普通工作中任务不进入 Inbox；无通知的 `result.silent` 不生成新卡片。
- 外发审批先展示真实参数中的收件人、主题、草稿，再显示「发吧」「改一下」。前者提交批准；后者先拒绝当前审批，再把原草稿带回聊天输入框供用户补充修改要求，用户发送后由现有后端继续处理。没有直接修改审批参数的后端接口。
- 长任务的状态行展示「转后台」「停止」。转后台收起当前任务的说明，后端原本就在独立执行；停止调用该 Task 的现有 `cancel` action。针对没有 Task 的 Router handle，后端没有独立取消 API，所以不展示假停止按钮。
- 定时区读取 `/tasks` 中真实的非一次性 Schedule。收到该任务的新结果时亮起，打开后进入详情并清除对应结果的未读状态。列表为空时显示「还没有定时推送」。不以浏览器时钟伪造定时执行或结果。
- 整体最大宽度 1480px，居中显示；默认 Tauri 的 1100×750 保持三栏。980px 以下收起右侧栏，通过「等你处理」入口打开同一 Inbox；760px 以下侧栏为抽屉、Inbox 列表与详情分屏。折叠侧栏同时设置 `inert` 和 `aria-hidden`，并把焦点移到展开按钮。

## 后端缺口与已知差异

- **改名、人设：**没有配置读写 API，仅提供入口和明确的未开放状态，继续使用 Lavender，不保存会让用户误以为后端已生效的本地人设。
- **连接器：**没有账号列表、授权、连接或断开 API；入口显示「暂时没有可连接的服务」。真实任务问题或 Router 错误明确提到缺账号/凭据时显示「去连接」卡，点击进入该空状态，不能完成实际账号授权。当前也没有规范化的缺账号事件，识别基于真实错误文案；未包含账号信息的错误保留普通问题卡。
- **定时：**现有接口可以列出并阅读真实 Schedule，因此接入列表；创建订阅、修改推送时间没有对应 UI/API，未制作演示条目或编辑器。
- **已阅：**后端没有已读/归档 API，结果的已阅标记保存在当前客户端的 `localStorage`，按 API 地址区分；不跨设备同步。审批和任务完成状态仍以后端为准。
- **审批预览：**使用已有 arguments 的常见字段；后端没有提供收件人或草稿时会明确说明，不补造内容。长草稿可滚动阅读；结果卡预览最多六行，Inbox 保留全文。
- **动画：**头像大小、头部和侧栏采用 CSS 过渡，保留状态光环；没有照搬参考站的头像飞行特效或桌面窗口模拟层。遵循 `prefers-reduced-motion`。
- **范围：**本次构建为前端 `npm run build`，没有进行 Rust/Tauri 安装包构建；实际渲染和交互通过本机 Edge 浏览器验证。

## 验证结果

在 `D:\Lavender\client`：

```text
npm run typecheck    PASS
npm run build        PASS（26 modules）
npm test             7 passed
```

在仓库根目录执行一轮全量后端测试；缓存路径按要求指定，临时测试目录使用唯一 UUID，并禁用 Python 字节码写入：

```powershell
$env:UV_CACHE_DIR = "D:\Lavender\.uv-cache"
$env:PYTHONDONTWRITEBYTECODE = "1"
$testBase = Join-Path $env:TEMP ("lavender-task16-pytest-" + [guid]::NewGuid().ToString("N"))
uv run pytest -q -p no:cacheprovider -W ignore --basetemp="$testBase"
```

结果：**567 passed, 3 skipped in 120.90s**。三个付费真实 CLI E2E 测试按已有 opt-in 条件跳过。

浏览器检查使用 `%TEMP%\lavender-task16` 中的隔离工具与数据：

- 在临时工作目录启动未修改的真实后端，验证发送、真实离线回复、刷新后的完整对话恢复；未连接项目实际数据库或任务目录。
- 按实际 API/event 结构在浏览器测试中提供固定夹具，验证会话审批拒绝并修改、任务审批批准、结果已阅、Inbox 回复和反馈、卡住任务回答、转后台和停止、连接入口、实时定时结果亮起/已读、刷新保持已读。夹具不在产品代码中。
- 验证中文输入法组合回车不误发、点击发送立即出现头像动画和思考气泡、服务失败恢复草稿、空输入禁用、折叠后键盘不进入侧栏、弹窗焦点与 Escape。
- 实际查看 1440×900、1100×750、390×844 的聊天、审批卡和 Inbox 截图；检查 320px 窄屏可用以及 1920px 下居中最大宽度。修正了窄屏绝对定位侧栏导致主网格落入零宽列的问题；浏览器无页面脚本错误。

未提交、未 push。后端源码、项目 `core.db`、`memory`、`tasks/` 和系统设置未改动。
