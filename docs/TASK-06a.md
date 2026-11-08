# TASK-06a：Router 记忆（原始级、摘要级、记忆目录）

依据 design-v3 第 2 节（Epoch、截断）和第 9 节（三级记忆）。这一步是 Dreaming（TASK-06c）的前提：先让 Router 有可检索的存档、Epoch 摘要段，以及一个只读的记忆目录。Dreaming 本身和真实模型客户端都不在这一步。

## 1. Migration 4（只追加，不改旧迁移）

- `archive_fts`：FTS5 虚表，`tokenize='trigram'`（SQLite ≥3.34 内置，不引入 jieba，中文按 3 字切片）。
  - 索引对象：用户消息（`messages.content`）和 Router 回复（`reply.created` 事件里的文本，字段名以附件代码为准）。
  - 带 `conversation_id`、`source`（message/reply）、`ref_id`（message id 或 event id）、`created_at` 列，后三者 UNINDEXED。
  - 用触发器或在 Repository 写入路径里同步，二选一，以简单为准。
  - 迁移时回填已有数据。
- `epoch_summaries`：
  - 列：`id`、`conversation_id`、`epoch`（从 1 递增）、`first_event_id`、`last_event_id`、`summary`（≤4000 字）、`created_at`、`digested_at`（可空，留给 Dreaming）。
  - 约束：`UNIQUE(conversation_id, epoch)`。
  - 和 brief 一样，加禁止 UPDATE（`digested_at` 除外）和禁止 DELETE 的触发器。
- `docs/schema.md` 同步更新。

## 2. 检索（原始级）

- `Repository.search_archive(query, conversation_id=None, limit=10)`：
  - 查询词长度 ≥3 时走 FTS5 MATCH；短于 3 的退化为 `LIKE`。
  - 用户输入要转义成 FTS5 字面量短语，不能让用户语法注入 MATCH。
  - 返回 `ref_id`、`source`、`created_at` 和一段片段（≤300 字）。
- Router 快工具 `search_archive(query, limit?)`：只读档位，limit 上限 20。

## 3. Epoch 与摘要级

- 常量放进 `constants.py`：
  - `EPOCH_HIGH_WATER_TOKENS = 24000`
  - `CHARS_PER_TOKEN = 2`（粗估，待实验）
  - `EPOCH_SUMMARIZE_FRACTION = 0.5`（每次压缩最早的一半）
  - `ROUTER_TOOL_OUTPUT_LIMIT = 3000`、`ROUTER_TURN_OUTPUT_LIMIT = 10000`（按字符计；也可以复用已有的同名常量）
- **当前 Epoch 起点** = 该会话最新一条 `epoch_summaries.last_event_id`，没有则为 0。
- `Router._request`：
  - `events` 只放 id 大于起点的事件。
  - `context` 里加 `memory`：`profile`（PROFILE.md 全文）、`index`（INDEX.md 全文）、`summaries`（该会话最近 5 段摘要，含 epoch 和区间）。
  - 已有字段和行为不变。
- **轮末检查**：在 `run_turn` 写完 `turn.finished` 之后，估算当前 Epoch 事件的 JSON 长度换算成的 token 数。
  - 超过高水位时，取最早 `EPOCH_SUMMARIZE_FRACTION` 的事件，调用一次模型：`phase="summarize"`（扩展 `ChatRequest.phase` 的 Literal），`events` 为这批事件，返回的 `text` 即摘要。
  - 写入 `epoch_summaries`，并追加一个 `epoch.rolled` 事件（`trust="core"`，payload 含 epoch 和区间）。
  - 摘要失败（模型报错或空文本）时不切换 Epoch，只记一个 `epoch.failed` 事件，不能影响聊天。
  - 只在轮末检查，一轮内不切换。
- **Router 工具输出截断**：
  - 单次工具结果序列化后超过 3000 字时，保留头 2000 和尾 1000，中间换成 `…[truncated, full: <path>]`，全文写到 `<workspace>/.lavender/tool-outputs/<uuid>.json`。
  - 单轮累计按每次原始结果的 JSON 字符数计算（含已落盘结果），超过 10000 字的当次及后续结果只给路径；恰好达到上限时，后续结果也只给路径。超限状态在本轮保持。
  - 快慢工具使用同一裁剪逻辑，慢工具将裁剪值持久化到 handle 和完成事件。外部文件读取成功后先记录读取状态，再裁剪或落盘，落盘失败也不能绕过后续联网审批。
  - 截断后的值在本 Epoch 内保持不变，不重新生成。

## 4. 记忆目录（Dreaming 级，只读部分）

- 路径：环境变量 `LAVENDER_MEMORY_DIR`，默认 `<workspace>/memory`。
  - 启动时若不存在，创建 `PROFILE.md`、`INDEX.md`、`topics/`、`.dream_watermark.json`（内容 `{}`）。
  - 用 `git` 子进程 `git init` 并做首个提交（作者用环境变量 `LAVENDER_GIT_AUTHOR`，默认 `Lavender <lavender@localhost>`）。
  - 没有 git 时只记 warning，不失败。
- 新模块 `lavender/memory/store.py`：`MemoryStore(root)`，提供：
  - `profile()`、`index()`：读取，文件不存在时返回空串。
  - `topic(name)`：name 只允许 `[\w\-一-龥]+`，路径必须落在 `topics/` 内，否则抛 ValueError。
  - `list_topics()`。
  - `watermark()`：读 `.dream_watermark.json`。
- Router 快工具 `read_topic(name)`：只读档位；结果按截断规则进入上下文。主题文件不常驻。
- 这一步 Router 和任何工具都**不写**记忆目录（写是 Dreaming 的事）。

## 5. 测试（`tests/test_memory.py`）

- **FTS**：中文和英文都能搜到；用 `"` `*` `NEAR` 等 FTS 语法作输入不报错，且按字面量匹配；2 字查询走 LIKE；迁移会回填旧消息。
- **Epoch**：用 FakeModelClient 和一个很小的高水位（经构造参数或 monkeypatch 常量）：
  - 超过高水位后，下一次请求的 `events` 起点前移。
  - `context.memory.summaries` 含新摘要。
  - 出现 `epoch.rolled` 事件。
  - 摘要阶段报错时不切换、出现 `epoch.failed`，聊天回复照常。
- **截断**：超长工具结果被截断，全文文件存在；单轮超限后只给路径。
- **记忆目录**：首次启动会初始化；`read_topic` 拒绝 `../x` 和带斜杠的名字；不存在的主题返回错误而不是崩溃。
- 现有测试全部保持通过。

## 不做

- Dreaming、写 PROFILE 和 topics、生成 INDEX（放在 06c）。
- 真实 DeepSeek 客户端（单独一步）。
- 别名表、jieba 分词。
