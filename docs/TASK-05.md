# TASK-05：Tauri 桌面客户端（聊天 + Inbox）

依据 design-v3 第 10、11 节：客户端只通过 HTTP/WebSocket 连接核心，不直接读 core.db，也不调用任何 Rust 业务命令。本步只做桌面端，不做 Android，不做窗口特效和托盘。

## 核心侧（Python，改动要小）

1. `create_app` 加 CORS 中间件（FastAPI 自带的 `CORSMiddleware`，不新增依赖）。允许的 origin 为 `http://localhost:1420`、`http://tauri.localhost`、`https://tauri.localhost`、`tauri://localhost`，可以通过环境变量 `LAVENDER_CORS_ORIGINS`（逗号分隔）覆盖。允许的方法为 GET 和 POST。
2. `main()` 从环境变量 `LAVENDER_HOST`（默认 `127.0.0.1`）和 `LAVENDER_PORT`（默认 `8000`）读取监听地址。
3. 新增测试 `tests/test_cors.py`：对允许的 origin 发预检请求，响应头里带 `access-control-allow-origin`；不允许的 origin 不带这个头。

## 客户端侧（client/，TS/React，不新增 npm 依赖）

- 删除模板里的 greet 示例。Rust 端只保留启动代码和 opener 插件，不加命令。
- `tauri.conf.json`：`productName` 和窗口标题都改为 `Lavender`，窗口 1100×750；`csp` 设为允许 `connect-src` 指向 `http://127.0.0.1:*` 和 `ws://127.0.0.1:*`，再加 self。
- 核心地址读取 `import.meta.env.VITE_LAVENDER_URL`，默认 `http://127.0.0.1:8000`。
- `src/api.ts`：带类型的薄封装，字段名与 `models/api.py`、`models/rows.py` 严格一致。只用附件里真实存在的接口：`POST /messages`、`GET /events?after=`、`GET /inbox`、`GET /inbox/{id}`、`POST /inbox/{id}/actions`、`WS /ws?after=`。
- `src/events.ts`：事件流。
  - 先用 `GET /events?after=` 补齐，再连 WebSocket。
  - 断线后指数退避重连（1s 起，封顶 30s），重连时带上最后一个 event id。
  - 按 event id 去重。
  - `last_event_id` 存到 localStorage。
- 界面分两栏：左栏切换「聊天」和「Inbox」，右栏是内容区。
  - **聊天**：
    - 只显示当前会话（`conversation_id` 固定为 `default`）。
    - 用户消息和 Router 回复按事件顺序排列。具体用哪些事件类型、payload 字段名，以附件代码为准。
    - 结果卡和卡住卡渲染成卡片，点击后跳到 Inbox 对应的 Task。
    - 发送：Enter 发送，Shift+Enter 换行。
  - **Inbox**：
    - 列表来自 `GET /inbox`。`needs_user` 的条目置顶并加标记，带一个「显示全部」开关（对应 `?all=1`）。
    - 详情页显示 Task 名称、状态、当前 Brief 的 goal、Run 列表、结果、未处理卡片和待审批项。
    - 动作按钮只在合法时显示：retry、cancel、answer（需输入框）、feedback（输入框加 next_run/immediate 选择）、approve 和 reject（对每个待审批项）。
    - 动作返回 409 时显示服务端给出的错误文本。
    - 收到 WS 事件后刷新当前打开的 Task。
  - 纯 CSS，深色主题，少即是好，不做毛玻璃。
- 不写前端测试框架。验收标准是 `pnpm build`（tsc + vite）零错误。

## 验收

- `uv run pytest` 全绿（含新增测试）。
- `client` 下 `pnpm build` 通过，`src-tauri` 下 `cargo check` 通过。
- README 加一段说明：如何启动核心与客户端（`uv run lavender-server` 或 `python -m`，以附件实际入口为准；`pnpm tauri dev`）。
