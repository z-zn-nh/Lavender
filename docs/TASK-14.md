# TASK-14 Router voice, plain text, Inbox without memory

- Router system prompt: Lavender persona, conversational, conclusion first, short sentences. No IDs, status codes, tool names, or paths in chat. Retell results in its own words; never narrate memory mechanics.
- Deterministic fallback replies (corrections, approvals, errors, slow-task acks) are natural Chinese/English chosen by the user's language.
- Status lines appended after a reply are natural sentences.
- router/text.py plain_reply strips headings, bullets, bold and inline code from chat replies. Fenced and indented code is kept; requests that mention code, literal text or 原样 pass through untouched.
- Inbox: memory_changes and profile_revert_event_id removed from API and client; the default list only shows tasks that need the user or have a result. POST /memory/profile/revert is kept as API only (no UI).
- Tests: 545 passed, 3 skipped (Codex run and an independent run outside the sandbox). Client typecheck and build pass.
