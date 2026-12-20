"""Configuration loading and validation (fails loudly with a clear message)."""
from __future__ import annotations

import json
import os
import stat
from dataclasses import dataclass, field

DEFAULT_OPTIONS = {
    "copies": "copies",
    "page_ranges": "page-ranges",
    "color": {"option": "print-color-mode", "color": "color", "mono": "monochrome"},
}


class ConfigError(Exception):
    pass


@dataclass
class Config:
    api_base_url: str
    kiosk_token: str
    printer_name: str
    poll_interval_seconds: float = 5.0
    heartbeat_seconds: float = 30.0
    print_timeout_seconds: float = 300.0
    max_file_mb: int = 20
    state_dir: str = "/var/lib/printkiosk"
    options: dict = field(default_factory=lambda: json.loads(json.dumps(DEFAULT_OPTIONS)))
    extra_options: dict = field(default_factory=dict)
    allow_insecure_http: bool = False
    healthy_heartbeats_to_resume: int = 3
    shutdown_grace_seconds: float = 60.0
    cups_backend: str = "auto"            # auto | pycups | cli | fake (fake only with PRINTKIOSK_DEV=1)
    request_timeout_seconds: float = 20.0
    download_timeout_seconds: float = 90.0
    download_retries: int = 3
    download_retry_base_seconds: float = 2.0
    report_retry_base_seconds: float = 2.0
    cups_poll_seconds: float = 2.0
    fault_grace_seconds: float = 30.0     # tolerate printer error reasons this long during a job
    unauthorized_backoff_seconds: float = 300.0

    @property
    def max_file_bytes(self) -> int:
        return int(self.max_file_mb) * 1024 * 1024


_KNOWN = set(Config.__dataclass_fields__)


def load_config(path: str) -> Config:
    try:
        with open(path, "r", encoding="utf-8") as fh:
            raw = json.load(fh)
    except FileNotFoundError:
        raise ConfigError(f"Config file not found: {path}") from None
    except ValueError as e:
        raise ConfigError(f"Config file is not valid JSON: {e}") from None
    if not isinstance(raw, dict):
        raise ConfigError("Config file must contain a JSON object.")
    return build_config(raw)


def build_config(raw: dict) -> Config:
    errors: list[str] = []
    for key in ("api_base_url", "kiosk_token", "printer_name"):
        if not isinstance(raw.get(key), str) or not raw[key].strip():
            errors.append(f"'{key}' is required")
    unknown = sorted(set(raw) - _KNOWN)
    if unknown:
        errors.append(f"unknown setting(s): {', '.join(unknown)}")
    if errors:
        raise ConfigError("; ".join(errors))

    data = {k: v for k, v in raw.items() if k in _KNOWN}
    cfg = Config(**data)
    cfg.api_base_url = cfg.api_base_url.strip().rstrip("/")
    cfg.kiosk_token = cfg.kiosk_token.strip()
    cfg.printer_name = cfg.printer_name.strip()

    if cfg.api_base_url.startswith("https://"):
        pass
    elif cfg.api_base_url.startswith("http://") and cfg.allow_insecure_http:
        pass
    else:
        errors.append("api_base_url must start with https:// (set allow_insecure_http only for development)")
    if len(cfg.kiosk_token) < 16:
        errors.append("kiosk_token looks too short; copy the full token from the admin page")
    _range(errors, "poll_interval_seconds", cfg.poll_interval_seconds, 0.05, 300)
    _range(errors, "heartbeat_seconds", cfg.heartbeat_seconds, 0.05, 300)
    _range(errors, "print_timeout_seconds", cfg.print_timeout_seconds, 0.1, 3600)
    _range(errors, "max_file_mb", cfg.max_file_mb, 1, 100)
    _range(errors, "healthy_heartbeats_to_resume", cfg.healthy_heartbeats_to_resume, 1, 20)
    _range(errors, "download_retries", cfg.download_retries, 1, 10)
    if cfg.cups_backend not in ("auto", "pycups", "cli", "fake"):
        errors.append("cups_backend must be auto, pycups or cli")
    if not isinstance(cfg.options, dict) or not isinstance(cfg.extra_options, dict):
        errors.append("options and extra_options must be JSON objects")
    else:
        for k, v in cfg.extra_options.items():
            if not isinstance(k, str) or not isinstance(v, (str, int)):
                errors.append("extra_options must map option names to text values")
                break
        color = cfg.options.get("color")
        if color is not None and not (isinstance(color, dict) and {"option", "color", "mono"} <= set(color)):
            errors.append("options.color must be an object with option, color and mono")
    if errors:
        raise ConfigError("; ".join(errors))
    return cfg


def _range(errors: list[str], name: str, value, lo, hi) -> None:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not lo <= value <= hi:
        errors.append(f"'{name}' must be a number between {lo} and {hi}")


def permission_problems(path: str) -> list[str]:
    """Warn if the config (which holds the kiosk token) is readable by everyone."""
    problems = []
    try:
        mode = os.stat(path).st_mode
    except OSError:
        return problems
    if mode & stat.S_IROTH:
        problems.append("config file is world-readable (it contains the kiosk token): chmod 640 and chown root:printkiosk")
    if mode & stat.S_IWOTH or mode & stat.S_IWGRP:
        problems.append("config file is writable by group/others: chmod 640")
    return problems
