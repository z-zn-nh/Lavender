"""Registered thread adapter identifiers shared by Core and transports."""

CODEX = "codex_app_server"
CLAUDE = "claude_agent_sdk"
LIVE_THREAD_BACKENDS = frozenset({CODEX, CLAUDE})
THREAD_BACKENDS = LIVE_THREAD_BACKENDS | {"pi_rpc"}
