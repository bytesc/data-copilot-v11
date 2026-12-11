import os

import yaml


class ConfigError(RuntimeError):
    """Raised when a required (structural) config setting is missing/malformed.

    Structural settings -- database URLs, the bind host/port, ``static_path`` and
    the LLM model definitions -- have no safe default, so an invalid value aborts
    startup with a clear message instead of degrading silently at run time.
    """


# Resolve the config file relative to this file so the server can be started
# from any working directory (previously a './config/config.yaml' path that
# depended on the current working directory).
#
# ``CODE_EXEC_CONFIG`` is the single deliberate exception to "no environment
# variables": the main process writes a per-run config (a copy of this one whose
# database URLs are replaced by the read-only account) to a temp file and passes
# its path here when spawning the sandbox subprocess, so the child's in-memory
# database identity is read-only and the privileged password never reaches it.
# It has no effect on the main server process unless explicitly set.
_CONFIG_PATH = os.environ.get("CODE_EXEC_CONFIG") or os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
    "config",
    "config.yaml",
)


def load_config(path=_CONFIG_PATH):
    with open(path, "r", encoding="utf-8") as stream:
        try:
            return yaml.safe_load(stream)
        except yaml.YAMLError as exc:
            raise RuntimeError(f"Failed to parse config file '{path}': {exc}") from exc


def _is_nonempty_str(value):
    return isinstance(value, str) and bool(value.strip())


def _valid_port(value):
    """Return the port as an int, or None when it is missing/malformed."""
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        port = value
    elif isinstance(value, str) and value.strip().isdigit():
        port = int(value.strip())
    else:
        return None
    return port if 1 <= port <= 65535 else None


def _validate_config(cfg, path=_CONFIG_PATH):
    """Fail fast on missing/malformed structural settings.

    Only settings that have NO safe default are checked; optional toggles and
    tunables keep their in-code defaults elsewhere. ``mysql_readonly`` is
    intentionally NOT required (it is optional by design: absent => read-only
    queries are disabled, warned about at use time). Every problem is collected
    and reported through a single :class:`ConfigError` so one startup lists all
    of them instead of failing on the first.
    """
    problems = []
    if not isinstance(cfg, dict):
        problems.append(
            "the file is empty or does not contain a YAML mapping (key: value)"
        )
    else:
        for key in ("server_host", "static_path", "mysql", "mysql_sys"):
            if key not in cfg:
                problems.append(f"missing required key '{key}'")
            elif not _is_nonempty_str(cfg.get(key)):
                problems.append(f"'{key}' must be a non-empty string")

        if "server_port" not in cfg:
            problems.append("missing required key 'server_port'")
        elif _valid_port(cfg.get("server_port")) is None:
            problems.append("'server_port' must be an integer between 1 and 65535")

        models = cfg.get("llm_models")
        if not models:
            problems.append("'llm_models' must contain at least one model")
        elif not isinstance(models, list):
            problems.append("'llm_models' must be a list")
        else:
            for index, model in enumerate(models):
                if not isinstance(model, dict):
                    problems.append(f"llm_models[{index}] must be a mapping")
                    continue
                for field in ("model", "url"):
                    if not _is_nonempty_str(model.get(field)):
                        problems.append(
                            f"llm_models[{index}].{field} must be a non-empty string"
                        )

        # When auth is enabled, the auth block is structural: without it the
        # backend cannot verify tokens or reach the authserver.
        if cfg.get("enable_auth", True):
            auth = cfg.get("auth")
            if not isinstance(auth, dict):
                problems.append("'auth' must be a mapping when enable_auth is true")
            else:
                for field in ("jwks_url", "issuer", "audience", "service_token_file"):
                    if not _is_nonempty_str(auth.get(field)):
                        problems.append(
                            f"'auth.{field}' must be a non-empty string "
                            "(required while enable_auth is true)"
                        )

    if problems:
        message = (
            f"Invalid configuration in '{path}':\n  - " + "\n  - ".join(problems)
        )
        print(f"[FATAL] {message}", flush=True)
        raise ConfigError(message)


# --- Optional settings: format check with warning + in-place default -------
#
# Unlike the structural settings above, every key below has a safe default, so
# a missing value is normal. A value that is PRESENT but has the wrong FORMAT
# must not abort startup either: it is reported as a warning and replaced by the
# default, so the server still starts and the operator sees exactly which key
# was ignored. Formats are declared per key by ``_OPTIONAL_SPECS``:
#
#   "bool"          -> a real YAML boolean (true / false)
#   "int"           -> an integer (not a boolean)
#   "number"        -> an integer or float (not a boolean)
#   ("a", "b", ...) -> a string, matched case-insensitively; the stored value is
#                      normalized to lower case
#
# These defaults are the canonical values and match the in-code fallbacks the
# consumers already use (db_conn, image_input, main, ...), which keep working
# for a key that is absent.
_OPTIONAL_SPECS = {
    # Feature toggles
    "enable_mcp": ("bool", True),
    "enable_base_knowledge": ("bool", True),
    "enable_web_search": ("bool", True),
    "enable_fetch_url": ("bool", True),
    "enable_target_knowledge": ("bool", False),
    "enable_edit": ("bool", True),
    "enable_auth": ("bool", True),
    "allow_guest": ("bool", True),
    "enable_code_sandbox": ("bool", True),
    "enable_llm_log": ("bool", True),
    "enable_llm_token_limit": ("bool", False),
    "enable_perf_log": ("bool", False),
    "enable_sandbox_log": ("bool", True),
    "enable_web_access_log": ("bool", True),
    # Numeric tunables
    "sql_query_timeout": ("number", 0),
    "sql_socket_timeout": ("number", 300),
    "image_max_dimension": ("int", 1568),
    "max_steps": ("int", 0),
    # Per-user / guest LLM token limits over the rolling 24h window (see
    # enable_llm_token_limit). A deliberately large default so enabling the
    # switch does not throttle anyone until an operator sets a real value.
    # 0 means unlimited.
    "llm_token_limit_default": ("int", 1000000000),
    "llm_token_limit_guest": ("int", 1000000000),
    # Enumerations
    "image_downsample": (("all", "except_observe", "generated_only", "none"), "except_observe"),
}


def _kind_label(kind):
    """Human-readable description of an ``_OPTIONAL_SPECS`` format."""
    if kind == "bool":
        return "boolean (true/false)"
    if kind == "int":
        return "integer"
    if kind == "number":
        return "number"
    return "one of " + ", ".join(repr(option) for option in kind)


def _normalize_optional(value, kind):
    """Return ``(ok, normalized)`` for one optional setting.

    ``ok`` is False when ``value`` does not match ``kind``; the caller then
    warns and falls back to the default. On success ``normalized`` is the value
    to store (enums are lower-cased, everything else is returned unchanged).
    """
    if kind == "bool":
        return (True, value) if isinstance(value, bool) else (False, None)
    if kind == "int":
        if isinstance(value, int) and not isinstance(value, bool):
            return True, value
        return False, None
    if kind == "number":
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            return True, value
        return False, None
    if isinstance(value, str):
        candidate = value.strip().lower()
        if candidate in kind:
            return True, candidate
    return False, None


def _apply_optional_defaults(cfg, path=_CONFIG_PATH):
    """Warn about malformed optional settings and replace them with defaults.

    Mutates ``cfg`` in place so every consumer (which shares this object) reads
    the corrected value. A key that is absent is left untouched: the consumers'
    in-code defaults already cover that case. Only a key that is PRESENT with
    the wrong format is warned about and overwritten.
    """
    if not isinstance(cfg, dict):
        return
    for key, (kind, default) in _OPTIONAL_SPECS.items():
        if key not in cfg:
            continue
        ok, normalized = _normalize_optional(cfg[key], kind)
        if ok:
            cfg[key] = normalized
            continue
        print(
            f"[WARNING] Invalid value for '{key}' in '{path}': "
            f"{cfg[key]!r} is not a valid {_kind_label(kind)}; "
            f"using default {default!r}",
            flush=True,
        )
        cfg[key] = default


# Single source of truth for the whole project: config/config.yaml only.
# Environment variables are deliberately NOT consulted, so a running instance is
# fully described by this file (edit it, then restart / rebuild the image).
# Other modules re-export this object instead of re-reading the file, and it is
# never printed so credentials (e.g. the database password) do not leak to logs.
config_data = load_config()

# The sandbox child process is spawned with a deliberately minimal, machine-
# generated config (only the keys its whitelisted tools read) and is not a server
# startup, so it is exempt from the checks below. In the main server process
# every structural key must be present or startup aborts with a clear message
# listing what is missing/malformed, and every malformed optional setting is
# reported as a warning and replaced by its default (see
# :func:`_apply_optional_defaults`).
if not os.environ.get("CODE_EXEC_CONFIG"):
    _apply_optional_defaults(config_data)
    _validate_config(config_data)
