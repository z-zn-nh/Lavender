"""Admission policy for API-key-only registered Pi threads."""

import json
from pathlib import Path
import re


class PiThreadAuthError(ValueError):
    pass


# These provider identifiers are subscription/login routes, not API-key providers.
OAUTH_PROVIDERS = frozenset({"openai-codex", "openai-chatgpt", "chatgpt", "anthropic-oauth",
                             "anthropic-subscription", "claude-code", "github-copilot",
                             "google-gemini-cli", "google-antigravity"})
ENV_KEYS = {"google": "GEMINI_API_KEY", "deepseek": "DEEPSEEK_API_KEY",
            "kimi-coding": "KIMI_API_KEY", "opencode": "OPENCODE_API_KEY",
            "vercel-ai-gateway": "AI_GATEWAY_API_KEY", "zai": "ZAI_API_KEY"}
API_KEY_ENV = frozenset(ENV_KEYS.values()) | frozenset({
    "ANTHROPIC_API_KEY", "OPENAI_API_KEY", "OPENROUTER_API_KEY", "NVIDIA_API_KEY", "MISTRAL_API_KEY",
    "GROQ_API_KEY", "CEREBRAS_API_KEY", "XAI_API_KEY", "FIREWORKS_API_KEY", "TOGETHER_API_KEY",
    "BASETEN_API_KEY", "MINIMAX_API_KEY", "MINIMAX_CN_API_KEY", "MOONSHOT_API_KEY",
})
PI_API_KEY_PREFIX = "PI_API_KEY_"


def agent_source(env) -> Path:
    configured = env.get("LAVENDER_PI_SEED_HOME") or env.get("PI_CODING_AGENT_DIR")
    return Path(configured).expanduser() if configured else Path.home() / ".pi" / "agent"


def _object(path: Path) -> dict:
    try:
        value = json.loads(path.read_text(encoding="utf-8-sig"))
    except FileNotFoundError:
        return {}
    except (OSError, ValueError):
        raise PiThreadAuthError("Pi thread authentication configuration could not be read") from None
    if not isinstance(value, dict):
        raise PiThreadAuthError("Invalid Pi thread authentication configuration")
    return value


def _valid_api_key(value) -> bool:
    return (isinstance(value, str) and bool(value.strip()) and not value.lstrip().startswith("!")
            and not value.startswith("sk-ant-oat"))


def validate_api_key_route(source: Path, env, provider: str, model: str) -> str:
    if env.get("LAVENDER_PI_SUBSCRIPTION_PROFILE"):
        raise PiThreadAuthError("Pi threads do not support subscription OAuth; configure an API-key provider")
    settings = _object(source / "settings.json")
    models = _object(source / "models.json").get("providers", {})
    if not isinstance(models, dict):
        raise PiThreadAuthError("Invalid Pi model-provider configuration")
    if not provider and "/" in model and model.partition("/")[0] in (OAUTH_PROVIDERS | models.keys()):
        provider = model.partition("/")[0]
    provider = provider or settings.get("defaultProvider") or ""
    if not isinstance(provider, str) or (provider and not re.fullmatch(r"[a-zA-Z0-9._-]{1,100}", provider)):
        raise PiThreadAuthError("Invalid Pi thread provider; select an API-key provider")
    auth = _object(source / "auth.json")
    credentials = auth.get(provider, {})
    oauth = isinstance(credentials, dict) and credentials.get("type") == "oauth"
    if provider.casefold() in OAUTH_PROVIDERS or oauth or (not provider and any(
            isinstance(value, dict) and value.get("type") == "oauth" for value in auth.values())):
        raise PiThreadAuthError("Pi threads do not support subscription OAuth; configure an API-key provider")
    if not provider:
        raise PiThreadAuthError("Pi threads require an explicit API-key provider (LAVENDER_PI_PROVIDER)")
    config = models.get(provider, {})
    configured_key = config.get("apiKey") if isinstance(config, dict) else None
    env_key = ENV_KEYS.get(provider, provider.upper().replace("-", "_") + "_API_KEY")
    if configured_key is not None and not _valid_api_key(configured_key):
        raise PiThreadAuthError("Pi threads require a direct API key, not an OAuth token or key command")
    if not (_valid_api_key(configured_key) or _valid_api_key(env.get(env_key))):
        raise PiThreadAuthError("Pi threads require an explicitly configured API key; Pi login credentials are not imported")
    return provider
