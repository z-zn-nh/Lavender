"""Registered thread adapter identifiers shared by Core and transports."""

CODEX = "codex_app_server"
CLAUDE = "claude_agent_sdk"
GEMINI = "gemini_acp"
LIVE_SESSIONLESS_APPROVALS = frozenset({CLAUDE, GEMINI})
LIVE_THREAD_BACKENDS = frozenset({CODEX, CLAUDE, GEMINI})
THREAD_BACKENDS = LIVE_THREAD_BACKENDS | {"pi_rpc"}
