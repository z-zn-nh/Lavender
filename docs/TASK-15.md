# TASK-15 Worker summary shows a literal \n

- Root cause: the model double-escaped newlines in the finish summary. tests/test_task15.py drives the real SSE and tool-argument parser, redaction, event serialization and storage, and none of them add escapes.
- Fix (worker/loop.py): `_normalize_display_text` runs only on the built-in Worker's finish summary and progress messages. It decodes \n, \r\n and \t only when the text has no real newline, contains an escaped newline followed by a list marker, and has no code fences, backticks, indented code, drive paths or UNC paths. Otherwise the text is left unchanged.
- Untouched: artifacts, handoff_ref, tool arguments, and write_file content.
- Client: `.card-summary` gets `white-space: pre-wrap`, so multi-line result cards in the chat show line breaks. The Inbox `.summary` already had it.
- Codex wrote the code and tests and lost its connection during visual checks; the doc and the CSS line were finished outside the sandbox.
