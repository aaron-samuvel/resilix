"""Runtime configuration from environment / .env. Invalid values stop the process at startup (exit 2)."""

from __future__ import annotations

from functools import lru_cache
from urllib.parse import urlparse

from pydantic import field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

MODES = ("auto", "approval", "dry_run", "off")
DIAGNOSERS = ("rules", "llm", "hybrid")


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    host: str = "127.0.0.1"
    port: int = 7100  # control plane; demo services use RESILIX_DEMO_BASE_PORT + 1..4
    resilix_data_dir: str = "data/run"
    resilix_demo_base_port: int = 7100
    enable_chaos: bool = True  # expose /api/chaos/* (fault injection) ; turn off outside test/game days
    loadgen_rps: float = 8.0  # synthetic user traffic (0 = off)

    mode: str = "auto"  # auto | approval | dry_run | off (observe only = no healing)
    diagnoser: str = "rules"  # rules | llm | hybrid (LLM only when rules are unsure); LLM failure -> rules
    llm_base_url: str = "http://127.0.0.1:11434"  # Ollama
    llm_model: str = "llama3.2:3b"
    llm_timeout_s: float = 40.0

    poll_s: float = 1.0
    window_s: float = 4.0
    warmup_ticks: int = 8
    z_threshold: float = 3.0
    consecutive: int = 2
    max_actions_per_incident: int = 3
    max_actions_per_hour: int = 30
    cooldown_s: float = 30.0
    verify_timeout_s: float = 20.0
    verify_ticks: int = 3
    verify_fail_fast_s: float = 10.0  # still anomalous this long after an action -> give up on it early
    approval_timeout_s: float = 900.0
    good_config_after_s: float = 15.0
    regroup_s: float = 3.0  # anomalies within this many seconds after a resolution join no new incident

    api_keys: str = ""  # "key:admin,key2:viewer" ; empty = open reads, writes only from localhost
    service_token: str = ""  # token for the services' admin API; empty = random per start
    max_body_bytes: int = 65536
    log_format: str = "json"
    log_level: str = "INFO"

    @field_validator("mode")
    @classmethod
    def _mode(cls, v):
        if v not in MODES:
            raise ValueError(f"MODE must be one of {MODES}, got {v!r}")
        return v

    @field_validator("diagnoser")
    @classmethod
    def _diag(cls, v):
        if v not in DIAGNOSERS:
            raise ValueError(f"DIAGNOSER must be one of {DIAGNOSERS}, got {v!r}")
        return v

    @field_validator("llm_base_url")
    @classmethod
    def _url(cls, v):
        if urlparse(v).scheme not in ("http", "https"):
            raise ValueError(f"LLM_BASE_URL must be an http(s) URL, got {v!r}")
        return v.rstrip("/")

    @field_validator("log_format")
    @classmethod
    def _fmt(cls, v):
        if v not in ("json", "text"):
            raise ValueError("LOG_FORMAT must be json or text")
        return v

    @model_validator(mode="after")
    def _ranges(self):
        pos = ("poll_s", "window_s", "z_threshold", "verify_timeout_s", "llm_timeout_s")
        for k in pos:
            if getattr(self, k) <= 0:
                raise ValueError(f"{k.upper()} must be > 0")
        for k in ("consecutive", "verify_ticks", "max_actions_per_incident"):
            if getattr(self, k) < 1:
                raise ValueError(f"{k.upper()} must be >= 1")
        if self.cooldown_s < 0 or self.max_actions_per_hour < 0 or self.loadgen_rps < 0:
            raise ValueError("COOLDOWN_S, MAX_ACTIONS_PER_HOUR and LOADGEN_RPS must be >= 0")
        if not 1 <= self.port <= 65535 or not 1024 <= self.resilix_demo_base_port <= 65000:
            raise ValueError("PORT / RESILIX_DEMO_BASE_PORT out of range")
        for item in filter(None, (x.strip() for x in self.api_keys.split(","))):
            key, _, role = item.partition(":")
            if len(key) < 8 or role not in ("admin", "viewer"):
                raise ValueError("API_KEYS entries must be 'key:admin' or 'key:viewer' with keys of >= 8 chars")
        return self

    def keys(self) -> dict[str, str]:
        return dict(x.strip().split(":", 1) for x in self.api_keys.split(",") if x.strip())


@lru_cache
def get_settings() -> Settings:
    return Settings()
