# TASK-06b：真实模型客户端（OpenAI 兼容，流式）

- `lavender/model/openai_compat.py`：`OpenAICompatClient`，只用标准库，`/chat/completions` 且 `stream=true`。happycoding 网关对非流式请求约 30 秒就返回 524，所以必须用流式。
- 配置：`LAVENDER_MODEL_API_KEY`（未设置时退回离线模型）、`LAVENDER_MODEL_BASE_URL`（默认 `https://api.deepseek.com/v1`）、`LAVENDER_MODEL`（默认 `deepseek-v4.1-flash`）。key 只走环境变量，不进仓库。
- `LAVENDER_MODEL_USER_AGENT` 设置模型请求的 HTTP `User-Agent`，未设置或留空时为 `Lavender/0.1`。
- 各阶段的映射：
  - classify：强制调用 `submit_classifications` 工具。
  - act：Router 工具，外加 `ask_user`（对应 `waiting_user`）；纯文本即回复。
  - summarize：纯文本。
- 上下文：系统提示词带上 PROFILE、INDEX、最近的摘要、撤销项和活跃 handle。事件压成一行一条，untrusted 的标 `[untrusted]`，单条截到 1500 字。本轮的工具结果用文本附在用户消息里，不走原生 tool 消息。
- 重试：402、408、409、425、429、5xx、520、522、524 和连接错误最多重试 3 次，指数退避；401 等其他错误不重试。
- `scripts/smoke_model.py`：手动跑的真实连通性检查，不放进 pytest。
- 不做：Worker 侧接真实模型（Worker 仍是 `LAVENDER_WORKER_MODEL=fake:`）、费用计算。
