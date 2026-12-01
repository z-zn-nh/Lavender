# Runtime integration compliance

| Integration | Executable or endpoint | Authentication |
| --- | --- | --- |
| Claude threads | Install the unmodified official Anthropic Claude Code CLI. Lavender resolves `claude` (native `claude.exe` on Windows) from absolute host `PATH` entries, not the registered folder. It uses the documented stream-JSON and `PreToolUse` interfaces. | Sign in with Claude Code itself. Optionally provide your own `ANTHROPIC_API_KEY` explicitly in the Core environment. Lavender does not read or copy Claude login state and does not forward `ANTHROPIC_AUTH_TOKEN` or `CLAUDE_CODE_OAUTH_TOKEN`. |
| Pi threads | Install Pi from its upstream distribution and add it to `PATH`. Any host-side Pi launcher configuration must point to a trusted installation. | Select an API-key provider using `LAVENDER_PI_PROVIDER` or the Pi default provider, and configure an appropriate provider key in the environment or in trusted `models.json`. Pi login credentials in `auth.json` are not imported or copied. Subscription OAuth, including Anthropic subscription credentials and OpenAI Codex/ChatGPT login, cannot start a registered Pi thread. |
| Codex threads | Install the unmodified official OpenAI Codex CLI. Lavender resolves `codex` on host `PATH`, including the native executable in the official Windows npm platform package, and runs `app-server --listen stdio://`. | Authenticate using the CLI's supported login and configured `CODEX_HOME`. The thread bridge does not extract login tokens. `LAVENDER_CODEX_APP_SERVER_ARGV` is ignored. |
| Gemini ACP (optional, not in the runtime picker) | Use the upstream Gemini CLI, resolved by the ACP adapter. New threads require explicit opt-in. | Authenticate with the Gemini CLI using its supported account or API credential. Do not transfer credentials from another product. |
| R (Core's OpenAI-compatible router) | No provider CLI. Set `LAVENDER_MODEL_BASE_URL` to the authorized OpenAI-compatible endpoint. | Provide the endpoint's own `LAVENDER_MODEL_API_KEY`. This outbound key is separate from Core listener authentication. |

## Core listener

`lavender` (also `python -m lavender.server`) defaults to `127.0.0.1`. Binding any non-loopback host requires both `LAVENDER_ALLOW_REMOTE=1` and a randomly generated `LAVENDER_SERVER_TOKEN` of 32–256 URL-safe characters. HTTP and WebSocket clients must send `Authorization: Bearer <token>`; query-string tokens are not accepted. This does not relax routes restricted to trusted local clients. Keep direct ASGI/uvicorn invocations on loopback; use the Lavender entry point for remote binding. Use HTTPS/WSS via a trusted TLS proxy or tunnel, and do not expose a plaintext listener to an untrusted network.

## Prohibited

- Do not import, copy, relay, or log another CLI's login tokens or subscription credentials. Do not put credentials in tasks, prompts, command arguments, screenshots, or Git.
- Do not point runtime resolution at task-local binaries, modified vendor executables, or unofficial wrappers that impersonate vendor CLIs. Keep host `PATH` and runtime configuration under operator control.
- Do not use subscription OAuth as an API key, change endpoints to bypass a provider's access controls, or bypass Lavender's approval flow. Claude file reads require the registered-folder policy and the Lavender approval hook; do not concurrently modify files awaiting approval.
- Do not expose Core through an unauthenticated non-loopback listener or proxy.
