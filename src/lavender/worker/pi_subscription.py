"""Trusted Pi subscription selection and validated provider failure hints."""
from dataclasses import dataclass
from datetime import datetime
import json
import math
import re


@dataclass(frozen=True)
class Subscription:
    provider: str
    profile: str
    reset_at: datetime | None
    cooldown_s: float | None

    @property
    def identity(self):
        return ["pi_rpc", self.provider, self.profile]


def utc_time(value):
    if not isinstance(value, str) or len(value) > 64:
        return None
    try:
        timestamp = datetime.fromisoformat(value)
        return timestamp if timestamp.utcoffset() is not None else None
    except ValueError:
        return None


def model_selection_from_env(env) -> tuple[str, str]:
    """Read the explicit Pi route; trusted argv flags override env defaults."""
    flags = {flag: env.get(key, "").strip() for flag, key in (
        ("--provider", "LAVENDER_PI_PROVIDER"), ("--model", "LAVENDER_PI_MODEL"),
    )}
    raw = env.get("LAVENDER_PI_RPC_ARGV")
    if raw is not None:
        args = json.loads(raw)
        if not isinstance(args, list) or not args or not all(isinstance(a, str) for a in args):
            raise ValueError("Invalid LAVENDER_PI_RPC_ARGV")
        for index, arg in enumerate(args[1:], start=1):
            flag, equal, value = arg.partition("=")
            if flag in flags:
                flags[flag] = value if equal else args[index + 1] if index + 1 < len(args) else ""
    return flags["--provider"], flags["--model"]


def subscription_from_env(env):
    profile = env.get("LAVENDER_PI_SUBSCRIPTION_PROFILE", "").strip()
    if not profile:
        return None
    provider, model = model_selection_from_env(env)
    if not all(re.fullmatch(r"[A-Za-z0-9._-]{1,100}", value) for value in (provider, profile)):
        raise ValueError("Pi subscription requires a trusted profile name and explicit provider")
    if (not model or model.startswith("-") or any(c.isspace() or c in "*?" for c in model)
            or ("/" in model and model.partition("/")[0].casefold() != provider.casefold())):
        raise ValueError("Pi subscription requires an explicit model for its provider")
    reset = env.get("LAVENDER_PI_SUBSCRIPTION_RESET_AT", "").strip()
    reset_at = utc_time(reset)
    if reset and reset_at is None:
        raise ValueError("LAVENDER_PI_SUBSCRIPTION_RESET_AT needs an ISO-8601 timezone")
    duration = env.get("LAVENDER_PI_SUBSCRIPTION_COOLDOWN_S", "").strip()
    if not duration:
        cooldown = None
    else:
        try:
            cooldown = float(duration)
        except ValueError:
            cooldown = math.nan
        if not 0 < cooldown <= 365 * 86400:
            raise ValueError("LAVENDER_PI_SUBSCRIPTION_COOLDOWN_S must be positive and at most one year")
    return Subscription(provider, profile, reset_at, cooldown)


_STATUS = re.compile(
    r'''\b(?:http(?:\s+(?:error|status))?|status(?:\s+code)?)["']?[:=\s]+["']?(401|402|403|429)\b'''
    r"|\(\s*(401|402|403|429)\s*\)"
    r"|\b(401|402|403|429)\b(?=\s*(?:[:({-]|unauthorized\b|payment required\b|forbidden\b|$))", re.I)
_RATE_LIMIT = re.compile(r"\brate[\s_-]*limit|too many requests|requests.per.minute limit", re.I)


def provider_failure(error, detail=None):
    """Return only a normalized reason and timestamp, not a provider payload."""
    text = error if isinstance(error, str) else ""
    data = error if isinstance(error, dict) else detail if isinstance(detail, dict) else {}
    nested = data.get("error") if isinstance(data.get("error"), dict) else {}
    message = data.get("message") or nested.get("message")
    if isinstance(message, str):
        text += " " + message
    if "insufficient_quota" in text.casefold() or any(
            str(item.get("code", "")).casefold() == "insufficient_quota" for item in (data, nested)):
        reason = "insufficient_quota"
    else:
        match = _STATUS.search(text)
        status = next((str(item[key]) for item in (data, nested) for key in ("status", "statusCode", "code")
                       if key in item and str(item[key]) in {"401", "402", "403", "429"}), None)
        reason = status or (next(value for value in match.groups() if value) if match else None)
        if reason is None and _RATE_LIMIT.search(text):
            reason = "429"
    if reason is None:
        return None
    hint = next((utc_time(item.get(key)) for item in (data, nested) for key in ("reset_at", "resetAt")
                 if utc_time(item.get(key)) is not None), None)
    return reason, hint.isoformat() if hint is not None else None
