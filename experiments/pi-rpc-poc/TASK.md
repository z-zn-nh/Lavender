# TASK-POC-pi-rpc：pi RPC 无头模式最小验证（design-v4 第 9 节第 1 条）

## 目的
决定主力 Worker 底座走路线 A（Python 核心 + pi RPC）还是退回路线 B。只做验证，不写产品代码。

## 范围与禁区
- 只在 `D:\Lavender\experiments\pi-rpc-poc\` 下新建文件。不得修改 `src/`、`tests/`、`docs/`、`client/`、`pyproject.toml`，不得 git commit、不得 git add、不得 stash。
- 不得修改 `C:\Users\30130\.pi\` 下任何配置，不得安装或升级任何包（可用项目现有的 `.venv` 和 Python 标准库）。
- 被测 pi 进程使用模型 `chatflowsai/gpt-6.2-sol`（通过 pi 的命令行参数指定，不改配置）。每次调用的提示要短，省额度。
- 先读 pi 自己的文档确认 RPC 协议（`pi --help`，以及 `E:\Nodejs\node-v24.5.0-win-x64\node_modules\@earendil-works\pi-coding-agent\` 下的 README 或 docs 里关于 rpc mode、session、steer、compact 的部分），以文档为准，不要猜命令格式。

## 要做的
写一个 Python 驱动脚本 `poc.py`，以子进程方式启动 `pi --mode rpc`（或文档里的等价参数），通过 stdin/stdout 的 JSON 行协议驱动，逐项测下面 4 项。每项的原始收发 JSON 行完整存到 `logs/<项名>.jsonl`。

1. 会话恢复 resume：第一轮让模型记住一个随机口令（脚本随机生成，例如 `LV-` 加 6 位数字），拿到会话 id 或会话文件路径；然后结束 pi 进程；重新启动 pi 并恢复同一会话，问口令。通过标准：重启后的回答包含同一口令，且第二个进程确实是新进程（记录两个 PID）。
2. 运行中插话 steer：发一个需要较长输出的任务（例如“从 1 数到 200，每行一个数”），在模型还在输出时发送 steer 消息（例如“停止计数，只回复 STEERED”）。通过标准：日志能证明 steer 是在本轮结束前送达的，且模型的后续输出体现了 steer。如果协议只支持排队到本轮结束后，记为“部分支持：仅排队”，写明证据。
3. 会话压缩 compact：在一个已有几轮对话的会话上触发压缩（RPC 命令或 /compact）。通过标准：收到压缩完成的事件或返回，且压缩前后的上下文 token 数（或消息数）有可比较的数字证明变小；压缩后问一个压缩前的事实，记录能否答对。
4. 用量上报 usage：从事件流中取出每轮的 input、output、cache 命中等 token 字段（以及费用字段，如果有）。通过标准：至少 2 轮都拿到数字，列出字段名原样。

## 交付
`D:\Lavender\experiments\pi-rpc-poc\REPORT.md`，包含：
- pi 版本号、实际使用的启动命令行。
- 4 项各自一个结论：通过 / 部分支持 / 不通过，每项后面贴关键证据（直接摘自 logs 里的原始 JSON 行，标明文件和行号），不得只写“已验证”。
- 不确定或文档与实际不符的地方，单独列出。
- 最后一句结论：建议路线 A 还是路线 B，理由一两句。

## 验收（审核方会逐条核对，没有证据的一律算未完成）
- [ ] `poc.py` 可以用 `.venv\Scripts\python.exe experiments\pi-rpc-poc\poc.py` 从 `D:\Lavender` 直接重跑。
- [ ] `logs/` 下 4 个 jsonl 文件都存在且非空。
- [ ] REPORT.md 的每条结论都引用了日志原文。
- [ ] `git status` 显示除 `experiments/pi-rpc-poc/` 外没有新增或新修改的文件（与开工前对比）。
完成后在回复里列出：新建了哪些文件、4 项结论、以及你没能验证的部分。不要说“全部完成”，除非上面 4 条验收你都亲自跑过。
