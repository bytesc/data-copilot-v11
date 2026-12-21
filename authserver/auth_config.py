"""authserver configuration loading and validation.

Mirrors the main project's convention: structural settings (database DSN, key
paths, server bind) abort startup when missing/malformed; optional tunables have
defaults. Environment variables are not consulted.
"""

import os

import yaml


class ConfigError(RuntimeError):
    """Raised when a required config setting is missing or malformed."""


_BASE_DIR = os.path.dirname(os.path.abspath(__file__))
CONFIG_PATH = os.path.join(_BASE_DIR, "auth_config.yaml")

_JWT_DEFAULTS = {
    "algorithm": "RS256",
    "issuer": "data-copilot-auth",
    "audience": "data-copilot-api",
    "access_ttl": 900,
    "refresh_ttl": 604800,
    "private_key_file": "keys/jwt_private.pem",
    "public_key_file": "keys/jwt_public.pem",
}
_SERVER_DEFAULTS = {"host": "0.0.0.0"}
_EMAIL_DEFAULTS = {
    # Master switch: when false the authserver behaves EXACTLY as before (no code
    # required, no blacklist consulted); the SMTP fields below are then unused.
    "enabled": False,
    # Mail-send failure policy:
    #   "allow" - fall back to disabled (registration proceeds without a code)
    #   "block" - refuse registration while the mail service is unavailable
    "on_smtp_error": "allow",
    "smtp_host": "",
    "smtp_port": 465,
    "smtp_encryption": "ssl",          # ssl | starttls | none
    "smtp_username": "",
    "smtp_from_address": "",
    "smtp_from_name": "Data-Copilot",
    # SMTP password / authorization code, read from this file (never from YAML).
    "smtp_password_file": "auth_smtp_password.txt",
    "code_ttl_seconds": 600,
    "code_length": 6,
    "max_send_per_email": 5,
    "send_window_seconds": 3600,
    "max_verify_attempts": 5,
    # Public base URL (the /auth/* proxy edge, i.e. the main backend) used to
    # build the unsubscribe link embedded in verification mail.
    "unsubscribe_base_url": "",
}
_DEFAULTS = {
    "service_token_file": "auth_service_token.txt",
    "login_max_failures": 8,
    "login_lockout_seconds": 300,
    "register_max_requests": 20,
    "register_window_seconds": 3600,
    # Trust a reverse proxy's X-Forwarded-For when keying the per-client
    # registration throttle. Default OFF (secure): a directly exposed authserver
    # would otherwise let a client spoof the header to evade the throttle.
    "trust_proxy": False,
}


def _is_nonempty_str(value):
    return isinstance(value, str) and bool(value.strip())


def _valid_port(value):
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        port = value
    elif isinstance(value, str) and value.strip().isdigit():
        port = int(value.strip())
    else:
        return None
    return port if 1 <= port <= 65535 else None


def _resolve(relative):
    """Resolve a config-declared path relative to the authserver directory."""
    if os.path.isabs(relative):
        return relative
    return os.path.join(_BASE_DIR, relative)


def load_config(path=CONFIG_PATH):
    with open(path, "r", encoding="utf-8") as stream:
        try:
            cfg = yaml.safe_load(stream)
        except yaml.YAMLError as exc:
            raise ConfigError(f"Failed to parse config file '{path}': {exc}") from exc

    if not isinstance(cfg, dict):
        raise ConfigError(
            f"Invalid configuration in '{path}': the file is empty or does not "
            "contain a YAML mapping"
        )

    problems = []
    if not _is_nonempty_str(cfg.get("auth_mysql")):
        problems.append("'auth_mysql' must be a non-empty connection string")

    server = cfg.get("server")
    if server is None:
        server = {}
    if not isinstance(server, dict):
        problems.append("'server' must be a mapping")
        server = {}
    if "host" in server and not _is_nonempty_str(server.get("host")):
        problems.append("'server.host' must be a non-empty string")
    if _valid_port(server.get("port")) is None:
        problems.append("'server.port' is required (an integer between 1 and 65535)")

    jwt_cfg = cfg.get("jwt")
    if jwt_cfg is not None and not isinstance(jwt_cfg, dict):
        problems.append("'jwt' must be a mapping")
        jwt_cfg = {}

    email_cfg = cfg.get("email_verification")
    if email_cfg is not None and not isinstance(email_cfg, dict):
        problems.append("'email_verification' must be a mapping")
        email_cfg = None

    if problems:
        message = f"Invalid configuration in '{path}':\n  - " + "\n  - ".join(problems)
        print(f"[FATAL] {message}", flush=True)
        raise ConfigError(message)

    # Merge nested defaults (missing keys only; malformed handled below).
    merged = dict(_DEFAULTS)
    merged.update({k: v for k, v in cfg.items() if k not in ("server", "jwt")})
    server_cfg = dict(_SERVER_DEFAULTS)
    server_cfg.update(server or {})
    jwt_final = dict(_JWT_DEFAULTS)
    if isinstance(jwt_cfg, dict):
        jwt_final.update({k: v for k, v in jwt_cfg.items() if v is not None})
    merged["server"] = server_cfg
    merged["jwt"] = jwt_final
    email_final = dict(_EMAIL_DEFAULTS)
    if isinstance(email_cfg, dict):
        email_final.update({k: v for k, v in email_cfg.items() if v is not None})
    merged["email_verification"] = email_final

    # Validate/normalize jwt numeric fields.
    for key in ("access_ttl", "refresh_ttl"):
        value = jwt_final.get(key)
        if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
            print(
                f"[WARNING] Invalid 'jwt.{key}' {value!r}; using default "
                f"{_JWT_DEFAULTS[key]}",
                flush=True,
            )
            jwt_final[key] = _JWT_DEFAULTS[key]

    # The auto-generated key pair is RSA, so only RSA signature algorithms are
    # supported here (RS256 recommended).
    algorithm = jwt_final.get("algorithm")
    if algorithm not in ("RS256", "RS384", "RS512"):
        print(
            f"[WARNING] Unsupported 'jwt.algorithm' {algorithm!r}; using 'RS256'",
            flush=True,
        )
        jwt_final["algorithm"] = "RS256"

    for key in ("login_max_failures", "login_lockout_seconds",
                "register_max_requests", "register_window_seconds"):
        value = merged.get(key)
        if isinstance(value, bool) or not isinstance(value, int) or value < 0:
            print(
                f"[WARNING] Invalid '{key}' {value!r}; using default "
                f"{_DEFAULTS[key]}",
                flush=True,
            )
            merged[key] = _DEFAULTS[key]

    if not isinstance(merged.get("trust_proxy"), bool):
        print(
            f"[WARNING] Invalid 'trust_proxy' {merged.get('trust_proxy')!r}; "
            "using default False",
            flush=True,
        )
        merged["trust_proxy"] = False

    # email_verification: normalize types/values, then require a complete SMTP
    # block only when the feature is switched on (so an existing config keeps
    # loading unchanged while the feature stays off).
    if not isinstance(email_final.get("enabled"), bool):
        print(
            f"[WARNING] Invalid 'email_verification.enabled' "
            f"{email_final.get('enabled')!r}; using False",
            flush=True,
        )
        email_final["enabled"] = False
    if email_final.get("on_smtp_error") not in ("allow", "block"):
        print(
            f"[WARNING] Invalid 'email_verification.on_smtp_error' "
            f"{email_final.get('on_smtp_error')!r}; using 'allow'",
            flush=True,
        )
        email_final["on_smtp_error"] = "allow"
    if email_final.get("smtp_encryption") not in ("ssl", "starttls", "none"):
        print(
            f"[WARNING] Invalid 'email_verification.smtp_encryption' "
            f"{email_final.get('smtp_encryption')!r}; using 'ssl'",
            flush=True,
        )
        email_final["smtp_encryption"] = "ssl"
    for key in ("code_ttl_seconds", "code_length", "max_send_per_email",
                "send_window_seconds", "max_verify_attempts"):
        value = email_final.get(key)
        if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
            print(
                f"[WARNING] Invalid 'email_verification.{key}' {value!r}; "
                f"using default {_EMAIL_DEFAULTS[key]}",
                flush=True,
            )
            email_final[key] = _EMAIL_DEFAULTS[key]
    smtp_port = _valid_port(email_final.get("smtp_port"))
    if smtp_port is not None:
        email_final["smtp_port"] = smtp_port
    if email_final["enabled"]:
        email_problems = []
        if not _is_nonempty_str(email_final.get("smtp_host")):
            email_problems.append(
                "'email_verification.smtp_host' is required when enabled"
            )
        if smtp_port is None:
            email_problems.append(
                "'email_verification.smtp_port' must be a port (1-65535) when enabled"
            )
        if not _is_nonempty_str(email_final.get("smtp_username")):
            email_problems.append(
                "'email_verification.smtp_username' is required when enabled"
            )
        if not _is_nonempty_str(email_final.get("smtp_from_address")):
            email_problems.append(
                "'email_verification.smtp_from_address' is required when enabled"
            )
        if not _is_nonempty_str(email_final.get("unsubscribe_base_url")):
            email_problems.append(
                "'email_verification.unsubscribe_base_url' is required when enabled"
            )
        if email_problems:
            message = (
                f"Invalid configuration in '{path}':\n  - "
                + "\n  - ".join(email_problems)
            )
            print(f"[FATAL] {message}", flush=True)
            raise ConfigError(message)

    # Resolve file paths relative to the authserver directory.
    merged["service_token_path"] = _resolve(merged["service_token_file"])
    jwt_final["private_key_path"] = _resolve(jwt_final["private_key_file"])
    jwt_final["public_key_path"] = _resolve(jwt_final["public_key_file"])
    email_final["smtp_password_path"] = _resolve(email_final["smtp_password_file"])

    bootstrap = merged.get("bootstrap_admin")
    if bootstrap is not None and not isinstance(bootstrap, dict):
        print("[WARNING] Invalid 'bootstrap_admin'; ignoring", flush=True)
        merged["bootstrap_admin"] = None

    return merged


config = load_config()
