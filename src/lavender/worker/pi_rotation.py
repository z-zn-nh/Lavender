"""Opt-in experimental context thresholds for the Pi Worker."""

from dataclasses import dataclass
import math


@dataclass(frozen=True)
class RotationPolicy:
    soft_tokens: int | None
    long_tokens: int | None
    idle_s: float | None
    timeout_s: float

    @property
    def enabled(self):
        return self.soft_tokens is not None or (self.long_tokens is not None and self.idle_s is not None)

    def exceeds(self, tokens, idle_s):
        return tokens is not None and (
            (self.soft_tokens is not None and tokens > self.soft_tokens)
            or (self.long_tokens is not None and self.idle_s is not None
                and idle_s is not None and idle_s >= self.idle_s and tokens >= self.long_tokens)
        )


def rotation_policy(env):
    def number(suffix, convert, default=None):
        key = "LAVENDER_PI_" + suffix
        raw = env.get(key, "").strip()
        if not raw:
            return default
        try:
            value = convert(raw)
            if value > 0 and math.isfinite(value):
                return value
        except (ValueError, OverflowError):
            pass
        raise ValueError(f"{key} must be a positive finite {convert.__name__}")

    return RotationPolicy(number("SESSION_SOFT_TOKENS", int), number("SESSION_LONG_HISTORY_TOKENS", int),
                          number("SESSION_IDLE_S", float), number("COMPACT_TIMEOUT_S", float, 30.0))


def token_estimate(value):
    return value if type(value) is int and value >= 0 else None


def context_tokens(data):
    usage = data.get("contextUsage")
    return token_estimate(usage.get("tokens")) if isinstance(usage, dict) else None
