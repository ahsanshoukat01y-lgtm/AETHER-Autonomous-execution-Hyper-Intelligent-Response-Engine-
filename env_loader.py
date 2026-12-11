"""
AETHER - Autonomous Execution & Hyper-Intelligent Response Engine
env_loader.py — Loads .env file and wires all AETHER_ variables into AetherConfig.

This module must be imported BEFORE core.py creates an AetherKernel instance.
The cleanest place to call it is the very first line of main.py (already handled).

How it works:
    1. python-dotenv loads the .env file into os.environ.
    2. _apply_env_to_config() reads each AETHER_* variable and patches the
       AetherConfig dataclass defaults so every subsequent AetherConfig.load()
       picks them up without any code change in core.py.

Usage (already wired into main.py — no manual call needed):
    from env_loader import load_env
    load_env()          # call once, before AetherKernel()

Author  : Senior Principal Software Architect
Version : 2.0.0
Python  : 3.12+
"""

from __future__ import annotations

import logging
import os
from pathlib import Path

log = logging.getLogger("AETHER")

# ─────────────────────────────────────────────
#  DOTENV LOADER
# ─────────────────────────────────────────────

def _load_dotenv(env_path: Path) -> bool:
    """Load .env file into os.environ. Returns True on success."""
    try:
        from dotenv import load_dotenv  # pip install python-dotenv
        loaded = load_dotenv(dotenv_path=env_path, override=False)
        # override=False means environment variables already set in the shell
        # take priority over the .env file — correct production behaviour.
        if loaded:
            log.info(f".env loaded from: {env_path}")
        else:
            log.warning(f".env file found at {env_path} but no variables were loaded.")
        return loaded
    except ImportError:
        log.warning(
            "python-dotenv not installed — reading .env manually.\n"
            "  Install with: pip install python-dotenv"
        )
        return _manual_dotenv_parse(env_path)


def _manual_dotenv_parse(env_path: Path) -> bool:
    """
    Minimal .env parser — fallback when python-dotenv is not installed.
    Handles: KEY=VALUE, KEY="VALUE", KEY='VALUE', and comment lines (#).
    Does NOT support multi-line values or variable substitution.
    """
    if not env_path.exists():
        return False

    count = 0
    for raw_line in env_path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        if "=" not in line:
            continue
        key, _, value = line.partition("=")
        key   = key.strip()
        value = value.strip().strip('"').strip("'")
        if key and key not in os.environ:   # don't override existing shell vars
            os.environ[key] = value
            count += 1

    log.info(f"Manual .env parse: {count} variable(s) loaded from {env_path}")
    return count > 0


# ─────────────────────────────────────────────
#  CONFIG PATCHER
# ─────────────────────────────────────────────

# Maps environment variable name → (AetherConfig field name, type)
_ENV_TO_CONFIG: dict[str, tuple[str, type]] = {
    # LLM
    "ANTHROPIC_API_KEY":            ("anthropic_api_key",        str),
    "OPENAI_API_KEY":               ("openai_api_key",           str),
    "DEEPSEEK_API_KEY":             ("deepseek_api_key",         str),
    "GEMINI_API_KEY":               ("gemini_api_key",           str),
    "AETHER_DEEPSEEK_MODEL":        ("deepseek_model",           str),
    "AETHER_AI_MODE":               ("ai_mode",                  str),
    "AETHER_PRIMARY_MODEL":         ("primary_model",            str),
    "AETHER_FALLBACK_MODEL":        ("fallback_model",           str),
    "AETHER_TEMPERATURE":           ("temperature",              float),
    "AETHER_MAX_TOKENS":            ("max_tokens",               int),
    "AETHER_API_TIMEOUT":           ("api_timeout",              int),
    # Local AI (llama.cpp) — all optional; empty = sensible defaults (see local_llm.py)
    "AETHER_LOCAL_ENGINE":          ("local_engine",             str),
    "AETHER_LOCAL_AI_DIR":          ("local_ai_dir",             str),
    "AETHER_LOCAL_MODEL_PATH":      ("local_model_path",         str),
    "AETHER_LOCAL_MODEL_NAME":      ("local_model_name",         str),
    "AETHER_LOCAL_ENGINE_PATH":     ("local_engine_path",        str),
    "AETHER_LOCAL_SERVER_URL":      ("local_server_url",         str),
    "AETHER_LOCAL_CONTEXT_SIZE":    ("local_context_size",       int),
    "AETHER_LOCAL_TEMPERATURE":     ("local_temperature",        float),
    "AETHER_LOCAL_MAX_TOKENS":      ("local_max_tokens",         int),
    "AETHER_LOCAL_TIMEOUT":         ("local_timeout",            int),
    "AETHER_LOCAL_LOAD_TIMEOUT":    ("local_load_timeout",       int),
    "AETHER_LOCAL_THREADS":         ("local_threads",            int),
    "AETHER_LOCAL_EXTRA_ARGS":      ("local_extra_args",         str),
    "AETHER_LOCAL_IDLE_UNLOAD_MINUTES": ("local_idle_unload_minutes", int),
    "AETHER_LOCAL_RULES_FIRST":     ("local_rules_first",        bool),
    # Voice
    "AETHER_TTS_RATE":              ("tts_rate",                 int),
    "AETHER_TTS_VOLUME":            ("tts_volume",               float),
    "AETHER_TTS_VOICE_INDEX":       ("tts_voice_index",          int),
    "AETHER_TTS_GENDER":            ("tts_voice_gender",         str),
    "AETHER_STT_LANGUAGE":          ("stt_language",             str),
    "AETHER_STT_ENERGY_THRESHOLD":  ("stt_energy_threshold",     int),
    "AETHER_STT_PAUSE_DURATION":    ("stt_pause_duration",       float),
    # Behaviour
    "AETHER_USER_NAME":             ("user_name",                str),
    "AETHER_PERSONALITY_MODE":      ("personality_mode",         str),
    "AETHER_SELF_CORRECTION_RETRIES": ("self_correction_retries", int),
    "AETHER_MEMORY_MAX_ENTRIES":    ("memory_max_entries",       int),
    # System
    "AETHER_SEARCH_DRIVES":         ("search_drives",            list),   # CSV
    "AETHER_HEALTH_CPU_THRESHOLD":  ("health_cpu_threshold",     float),
    "AETHER_HEALTH_RAM_THRESHOLD":  ("health_ram_threshold",     float),
    "AETHER_HEALTH_DISK_THRESHOLD": ("health_disk_threshold",    float),
    "AETHER_SECURITY_SENSITIVITY":  ("security_sensitivity",     str),
    "AETHER_ML_THRESHOLD":          ("ml_confidence_threshold",  float),
    # Logging
    "AETHER_LOG_LEVEL":             ("_log_level",               str),    # handled separately
}


def _apply_env_to_config() -> None:
    """
    Read AETHER_* environment variables and patch AetherConfig dataclass fields.
    Must be called after os.environ is populated (i.e. after _load_dotenv).
    """
    # Patch AetherConfig field defaults so AetherConfig.load() inherits them
    try:
        import core as _core
        cfg_class = _core.AetherConfig
    except ImportError:
        log.error("env_loader: could not import core.AetherConfig — skipping env patch.")
        return

    patched = 0
    for env_key, (field_name, field_type) in _ENV_TO_CONFIG.items():
        raw = os.environ.get(env_key)
        if raw is None or raw.strip() == "":
            continue

        # Skip sentinel placeholder values
        if "REPLACE_WITH" in raw or raw.startswith("sk-ant-api03-REPLACE"):
            log.warning(f"  ⚠  {env_key} still contains placeholder text — skipping.")
            continue

        try:
            if field_type is list:
                # CSV → list[str], e.g. "C:\,D:\" → ["C:\\", "D:\\"]
                value = [v.strip() for v in raw.split(",") if v.strip()]
            elif field_type is float:
                value = float(raw)
            elif field_type is int:
                value = int(raw)
            else:
                value = raw

            if field_name == "_log_level":
                _apply_log_level(raw)
            else:
                # Patch the dataclass field default (works for dataclass fields
                # that use field(default=...) or plain type annotations)
                field_obj = cfg_class.__dataclass_fields__.get(field_name)
                if field_obj is not None:
                    field_obj.default = value
                    patched += 1
                else:
                    log.debug(f"env_loader: no field '{field_name}' in AetherConfig.")

        except (ValueError, TypeError) as exc:
            log.warning(f"env_loader: could not parse {env_key}={raw!r}: {exc}")

    log.info(f"env_loader: {patched} AetherConfig field(s) patched from environment.")


def _parse_value(raw: str, field_type: type):
    if field_type is bool:
        return raw.strip().lower() in ("1", "true", "yes", "on")
    if field_type is list:
        return [v.strip() for v in raw.split(",") if v.strip()]
    if field_type is float:
        return float(raw)
    if field_type is int:
        return int(raw)
    return raw


def apply_env_overrides(cfg) -> None:
    """
    Apply AETHER_* / API-key environment variables directly onto a live
    AetherConfig instance.

    (Patching dataclass field defaults after class creation has no effect on
    the generated __init__, so this is what actually makes .env work.)
    Called from AetherConfig.load().
    """
    for env_key, (field_name, field_type) in _ENV_TO_CONFIG.items():
        if field_name == "_log_level":
            continue
        raw = os.environ.get(env_key)
        if raw is None or raw.strip() == "":
            continue
        raw = raw.strip()
        if "REPLACE_WITH" in raw or raw.startswith("sk-ant-api03-REPLACE"):
            continue
        if not hasattr(cfg, field_name):
            continue
        try:
            setattr(cfg, field_name, _parse_value(raw, field_type))
        except (ValueError, TypeError) as exc:
            log.warning(f"env_loader: could not parse {env_key}: {exc}")


def _apply_log_level(level_str: str) -> None:
    """Update the AETHER root logger level at runtime."""
    numeric = getattr(logging, level_str.upper(), None)
    if numeric is None:
        log.warning(f"Invalid AETHER_LOG_LEVEL '{level_str}' — using INFO.")
        numeric = logging.INFO
    logging.getLogger("AETHER").setLevel(numeric)
    log.debug(f"Log level set to {level_str.upper()}.")


# ─────────────────────────────────────────────
#  PUBLIC API
# ─────────────────────────────────────────────

def load_env(env_file: str | Path | None = None) -> None:
    """
    One-call setup — load .env and patch AetherConfig.

    Args:
        env_file: Explicit path to .env. If None, searches:
                  1. Current working directory
                  2. Script directory (where main.py lives)
                  3. User home directory (~/.aether.env)
    """
    if env_file:
        path = Path(env_file)
    else:
        candidates = [
            Path.cwd() / ".env",
            Path(__file__).parent / ".env",
            Path.home() / ".aether.env",
        ]
        path = next((p for p in candidates if p.exists()), candidates[0])

    if not path.exists():
        log.warning(
            f"No .env file found (searched {path.parent}).\n"
            "  Create one from the provided template or set environment variables manually.\n"
            "  AETHER will run with defaults — brain will be offline without API keys."
        )
    else:
        _load_dotenv(path)

    _apply_env_to_config()
    _validate_keys()


def _mask(value: str) -> str:
    """Never print key material — only the length and the last 4 characters."""
    return f"…{value[-4:]} ({len(value)} chars)" if len(value) > 8 else "(too short)"


def _validate_keys() -> None:
    """Warn clearly if API keys are missing or look wrong. Never prints key contents."""
    def _present(name: str) -> str:
        v = os.environ.get(name, "").strip()
        return v if v and "REPLACE" not in v else ""

    anthropic = _present("ANTHROPIC_API_KEY")
    openai    = _present("OPENAI_API_KEY")
    deepseek  = _present("DEEPSEEK_API_KEY")
    gemini    = _present("GEMINI_API_KEY")

    if anthropic:
        ok = anthropic.startswith("sk-ant-")
        log.info(f"  ✔  Anthropic API key present {_mask(anthropic)}")
        if not ok:
            log.warning(
                "     ANTHROPIC_API_KEY does not start with 'sk-ant-' — it does not look like an\n"
                "     Anthropic key. If it belongs to another provider, move it to that provider's\n"
                "     variable (e.g. DEEPSEEK_API_KEY)."
            )
    else:
        log.info("  ·  ANTHROPIC_API_KEY not set (Claude unavailable).")

    if openai:
        log.info(f"  ✔  OpenAI API key present {_mask(openai)}")
        if len(openai) < 40:
            log.warning("     OPENAI_API_KEY looks unusually short — please double-check it.")
    else:
        log.info("  ·  OPENAI_API_KEY not set (GPT unavailable).")

    if deepseek:
        log.info(f"  ✔  DeepSeek API key present {_mask(deepseek)}")
    else:
        log.info("  ·  DEEPSEEK_API_KEY not set (DeepSeek unavailable).")

    if gemini:
        log.info("  Gemini API key present (value hidden).")
    else:
        log.info("  GEMINI_API_KEY not set (Gemini unavailable).")

    if not (anthropic or openai or deepseek or gemini):
        log.error(
            "  ✘  NO API KEYS CONFIGURED.\n"
            "     AETHER will operate in offline mode only.\n"
            "     System commands will work; deep intelligence will not."
        )


# ─────────────────────────────────────────────
#  SELF-TEST
# ─────────────────────────────────────────────

if __name__ == "__main__":
    load_env()
    print("\nEnvironment variables visible to AETHER:")
    keys_to_show = [k for k in os.environ if k.startswith("AETHER_")]
    for k in sorted(keys_to_show):
        print(f"  {k} = {os.environ[k]}")