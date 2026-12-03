"""Shared Worker/Watchdog thresholds. Values marked pending come from TASK-03."""

from __future__ import annotations

from collections.abc import Mapping
import os
import sys

# Tool output limits for the built-in LLM Worker (used in step 3b).
TOOL_OUTPUT_LIMIT = 3000
TURN_OUTPUT_LIMIT = 10000

# Infinite-loop and fingerprint limits (used in step 3b).
FINGERPRINT_STUCK_TURNS = 8
REPEAT_LIMIT = 3

# Run policy.
MAX_RETRIES = 2
HEARTBEAT_S = 60.0
# W5z: after a normal Pi agent_end only; independent of wrapper liveness.
PI_SETTLEMENT_STALL_S = 60.0
OUTLINE_SECONDS = 300.0  # W4m: experimental first-Run planning threshold.
OUTLINE_TOOL = "lead_outline"
WORKSPACE_DELIVERY_TOOL = "workspace_delivery"
RESULT_SUMMARY_LIMIT = 4000
VERIFY_TIMEOUT_S = 60.0

# The built-in Worker is the default command for the next step. This step's
# tests and Router calls pass an external command explicitly.
DEFAULT_WORKER_ARGV = [sys.executable, "-m", "lavender.worker"]

# Descriptive aliases kept together so the 3b experiment can change one place.
N = FINGERPRINT_STUCK_TURNS
K = REPEAT_LIMIT
TOOL_OUTPUT_CHARS = TOOL_OUTPUT_LIMIT
TURN_OUTPUT_CHARS = TURN_OUTPUT_LIMIT
FINGERPRINT_TURNS = FINGERPRINT_STUCK_TURNS
REPEAT_COUNT = REPEAT_LIMIT
MAX_WORKER_RETRIES = MAX_RETRIES
HEARTBEAT_SECONDS = HEARTBEAT_S

# Router memory (TASK-06a). Token counts are rough: characters / CHARS_PER_TOKEN.
EPOCH_HIGH_WATER_TOKENS = 24000
CHARS_PER_TOKEN = 2
EPOCH_SUMMARIZE_FRACTION = 0.5
EPOCH_SUMMARIES_IN_CONTEXT = 5
ROUTER_TOOL_OUTPUT_LIMIT = TOOL_OUTPUT_LIMIT
ROUTER_TURN_OUTPUT_LIMIT = TURN_OUTPUT_LIMIT
TOOL_OUTPUT_HEAD = 2000
TOOL_OUTPUT_TAIL = 1000

# W5h Router turn watchdog (待实验). No wall-clock deadline.
ROUTER_WATCHDOG_REPEAT_LIMIT = 3
ROUTER_WATCHDOG_SEVERE_LIMIT = 2
ROUTER_WATCHDOG_WINDOW = 12
ROUTER_WATCHDOG_CALL_LIMIT = 32

# Router on-the-spot workspace tools (TASK-19).
ROUTER_WORKSPACE_NAME = "router-workspace"
ROUTER_WS_LIST_LIMIT = 200
ROUTER_WS_READ_LIMIT = 200_000     # bytes read from one file before clipping
ROUTER_WS_READ_LINES = 2000        # default line window for ws_read
ROUTER_COMMAND_TIMEOUT_S = 120.0   # hard ceiling for run_command
ROUTER_COMMAND_OUTPUT_LIMIT = 20_000  # bytes kept per stream after the run
ROUTER_FETCH_TIMEOUT_S = 15.0
ROUTER_FETCH_BYTES = 2_000_000     # 2 MB body cap for web_fetch
ROUTER_NETWORK_FRONT_WAIT_S = 1.0  # 待实验：超出前台等待阈值后交接给 HandleManager。
ROUTER_SOURCE_BATCH_QUIET_S = 5
ROUTER_SOURCE_BATCH_MAX_WAIT_S = 15
ROUTER_CHAT_QUIET_S = 0.35
ROUTER_CHAT_MAX_WAIT_S = 1.0
ROUTER_RESULT_QUIET_S = 0.65
ROUTER_RESULT_MAX_WAIT_S = 2.0
THREAD_ACCEPTANCE_TOOLS = frozenset({
    "thread_detail", "thread_history", "thread_usage", "thread_files", "thread_diff", "thread_git",
})
THREAD_ACCEPTANCE_MAX_CALLS = 12
ROUTER_SEARCH_LIMIT = 10

# Router live activity (TASK-20). Transient, in-memory only: never in core.db.
ACTIVITY_BUFFER = 500             # ring-buffer entries kept for reconnect catch-up
ACTIVITY_SUMMARY_LIMIT = 80       # characters in the one-line activity summary
ACTIVITY_RESULT_LIMIT = 240       # characters in the collapsed short_result line
ACTIVITY_OUTPUT_THROTTLE_S = 0.3  # merge streamed chunks for at most this long
ACTIVITY_OUTPUT_CHUNK = 4096      # bytes per emitted activity.output chunk
ACTIVITY_OUTPUT_TOTAL = 65536     # bytes per activity before "…(已截断)"
ACTIVITY_TRUNCATED = "…(已截断)"

# Layered security (TASK-22).
SNAPSHOT_META_KIND = "snapshot_meta"
TRASH_PURGE_INTERVAL_S = 3600.0   # hourly trash sweep; a startup purge runs first

# Global model accounting (W5s). USD admission is opt-in per period.
USAGE_TIMEZONE = "Asia/Shanghai"
DEFAULT_DAILY_USD_LIMIT = None
DEFAULT_WEEKLY_USD_LIMIT = None

# Task usage guard (W5ad). Daily usage is advisory, never admission control.
DEFAULT_TASK_TOKEN_WINDOW_S = 3600
DEFAULT_TASK_TOKEN_LIMIT = 20_000_000
DEFAULT_TASK_REQUEST_WINDOW_S = 3600
DEFAULT_TASK_REQUEST_LIMIT = 300
DEFAULT_DAILY_TOKEN_WARNING = 200_000_000

# Provider admission (W5ac). No RPM is assumed without explicit configuration.
PROVIDER_RATE_WINDOW_S = 60.0
DEFAULT_PROVIDER_RATE_LIMITS = {"chatflowsai": {"concurrency": 1}}

# Dreaming (TASK-06c).
DREAM_SUMMARY_THRESHOLD = 5      # undigested Epoch summaries that trigger an early run
DREAM_TIMEZONE = "Asia/Shanghai"
DREAM_NIGHT_HOUR = 3             # nightly run after 03:00 local (off-peak pricing)
DREAM_CHECK_S = 600.0
DREAM_INPUT_CHARS = 30000        # cap for user messages and for loaded topics, each
DREAM_ATTEMPTS = 2
PROFILE_LIMIT = 4000
TOPIC_LIMIT = 8000
INDEX_LIMIT = 3000

# Dossier lifecycle (W4d).
HOT_HOURS = 24
WARM_DAYS = 7

# Machine-wide worker slots (W4j).
MIN_ACTIVE_WORKERS = 3
MAX_ACTIVE_WORKERS_LIMIT = 5
MAX_ACTIVE_WORKERS = 4


def validate_max_active_workers(value: int) -> int:
    """Validate the global worker slot cap (allowed range: 3-5)."""
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError(
            f"MAX_ACTIVE_WORKERS must be an integer between {MIN_ACTIVE_WORKERS} and {MAX_ACTIVE_WORKERS_LIMIT}, "
            f"got {value!r}"
        )
    if not (MIN_ACTIVE_WORKERS <= value <= MAX_ACTIVE_WORKERS_LIMIT):
        raise ValueError(
            f"MAX_ACTIVE_WORKERS must be between {MIN_ACTIVE_WORKERS} and {MAX_ACTIVE_WORKERS_LIMIT}, got {value}"
        )
    return value


def max_active_workers(env: Mapping[str, str] | None = None) -> int:
    """Resolve and validate the machine-wide worker slot cap from env or MAX_ACTIVE_WORKERS."""
    values = os.environ if env is None else env
    raw = values.get("LAVENDER_MAX_ACTIVE_WORKERS", "").strip()
    if not raw:
        return validate_max_active_workers(MAX_ACTIVE_WORKERS)
    try:
        parsed = int(raw)
    except ValueError as exc:
        raise ValueError(
            f"LAVENDER_MAX_ACTIVE_WORKERS must be an integer between {MIN_ACTIVE_WORKERS} and "
            f"{MAX_ACTIVE_WORKERS_LIMIT}, got {raw!r}"
        ) from exc
    return validate_max_active_workers(parsed)


# Lead delegation fanout cap (W4k).
MIN_DELEGATE_FANOUT = 1
MAX_DELEGATE_FANOUT_LIMIT = 16
MAX_DELEGATE_FANOUT = 5


def validate_max_delegate_fanout(value: int) -> int:
    """Validate the Lead delegation fanout cap (positive integer up to MAX_DELEGATE_FANOUT_LIMIT)."""
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError(
            f"MAX_DELEGATE_FANOUT must be an integer between {MIN_DELEGATE_FANOUT} and {MAX_DELEGATE_FANOUT_LIMIT}, "
            f"got {value!r}"
        )
    if not (MIN_DELEGATE_FANOUT <= value <= MAX_DELEGATE_FANOUT_LIMIT):
        raise ValueError(
            f"MAX_DELEGATE_FANOUT must be between {MIN_DELEGATE_FANOUT} and {MAX_DELEGATE_FANOUT_LIMIT}, got {value}"
        )
    return value


def max_delegate_fanout(env: Mapping[str, str] | None = None) -> int:
    """Resolve and validate the Lead delegation fanout cap from env or MAX_DELEGATE_FANOUT."""
    values = os.environ if env is None else env
    raw = values.get("LAVENDER_MAX_DELEGATE_FANOUT", "").strip()
    if not raw:
        return validate_max_delegate_fanout(MAX_DELEGATE_FANOUT)
    try:
        parsed = int(raw)
    except ValueError as exc:
        raise ValueError(
            f"LAVENDER_MAX_DELEGATE_FANOUT must be an integer between {MIN_DELEGATE_FANOUT} and "
            f"{MAX_DELEGATE_FANOUT_LIMIT}, got {raw!r}"
        ) from exc
    return validate_max_delegate_fanout(parsed)


# W5j provisional defaults; tune with desktop responsiveness measurements.
ROUTER_SERVICE_BACKOFF_S = (0.25, 0.5, 1.0, 2.0)
ROUTER_SERVICE_STABLE_S = 60.0
CORE_HEARTBEAT_INTERVAL_S = 1.0
CORE_LOOP_STALL_S = 1.0


# Same-dossier wake batching (W5g).
DOSSIER_WAKE_QUIET_S = 3
DOSSIER_WAKE_MAX_WAIT_S = 10

