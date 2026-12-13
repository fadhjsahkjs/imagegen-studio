"""Server settings with explicit overrides for local development and tests."""

import json
import math
import os
from dataclasses import dataclass, field
from pathlib import Path
from types import MappingProxyType
from typing import Mapping, Self
from urllib.parse import urlsplit


@dataclass(frozen=True)
class ModelPolicy:
    concurrency: int = 4
    max_retries: int = 0
    retry_delay_seconds: int = 30
    retry_whitelist: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        for value, minimum in (
            (self.concurrency, 1), (self.max_retries, 0), (self.retry_delay_seconds, 0)
        ):
            if type(value) is not int or value < minimum:
                raise ValueError("Invalid concurrency, retry count or retry delay")
        if not isinstance(self.retry_whitelist, (tuple, list)) or any(
            not isinstance(word, str) or not word.strip() for word in self.retry_whitelist
        ):
            raise ValueError("retry_whitelist must be a list of non-empty strings")
        object.__setattr__(self, "retry_whitelist", tuple(self.retry_whitelist))


@dataclass(frozen=True)
class Settings:
    data_dir: Path = Path("data")
    cpa_origin: str | None = None
    cpa_api_key: str | None = field(default=None, repr=False)
    user_token: str | None = field(default=None, repr=False)
    agent_token: str | None = field(default=None, repr=False)
    default_model_policy: ModelPolicy = field(default_factory=ModelPolicy)
    model_policies: Mapping[str, ModelPolicy] = field(default_factory=dict)
    max_concurrency: int = 6
    cpa_connect_timeout: float = 10.0
    cpa_read_timeout: float = 480.0
    cpa_total_timeout: float = 600.0
    scheduler_poll_interval: float = 0.1
    frontend_dist_dir: Path | None = None
    art_release_dir: Path | None = None
    fft_timeout: float = 20.0
    disable_scheduler: bool = False

    def __post_init__(self) -> None:
        object.__setattr__(self, "data_dir", Path(self.data_dir))
        if self.art_release_dir is not None:
            object.__setattr__(self, "art_release_dir", Path(self.art_release_dir))
        if type(self.max_concurrency) is not int or self.max_concurrency < 1:
            raise ValueError("max_concurrency must be a positive integer")
        if self.frontend_dist_dir is not None:
            object.__setattr__(self, "frontend_dist_dir", Path(self.frontend_dist_dir))
        for interval in (
            self.cpa_connect_timeout, self.cpa_read_timeout,
            self.cpa_total_timeout, self.scheduler_poll_interval, self.fft_timeout,
        ):
            if not math.isfinite(interval) or interval <= 0:
                raise ValueError("Timeouts and poll interval must be finite and positive")
        if self.cpa_origin is not None:
            origin = urlsplit(self.cpa_origin)
            if (
                origin.scheme not in {"http", "https"} or not origin.hostname
                or origin.path not in {"", "/"} or origin.username is not None
                or "?" in self.cpa_origin or "#" in self.cpa_origin
            ):
                raise ValueError("CPA origin must be an HTTP(S) origin without credentials or a path")
            origin.port  # Validate the port, if supplied.
            object.__setattr__(self, "cpa_origin", self.cpa_origin.rstrip("/"))
        if self.user_token and self.user_token == self.agent_token:
            raise ValueError("User and agent tokens must differ")
        policies = dict(self.model_policies)
        if not isinstance(self.default_model_policy, ModelPolicy) or any(
            not isinstance(name, str) or not name.strip() or not isinstance(policy, ModelPolicy)
            for name, policy in policies.items()
        ):
            raise ValueError("Model policies must map non-empty names to ModelPolicy values")
        object.__setattr__(self, "model_policies", MappingProxyType(policies))

    @property
    def db_path(self) -> Path:
        return self.data_dir / "db" / "studio.sqlite"

    @classmethod
    def from_env(cls, environ: Mapping[str, str] | None = None, **overrides: object) -> Self:
        env = os.environ if environ is None else environ
        settings = {
            "data_dir": env.get("STUDIO_DATA_DIR") or "data",
            "cpa_origin": env.get("STUDIO_CPA_ORIGIN") or None,
            "cpa_api_key": env.get("STUDIO_CPA_API_KEY") or None,
            "user_token": env.get("STUDIO_USER_TOKEN") or None,
            "agent_token": env.get("STUDIO_AGENT_TOKEN") or None,
            "frontend_dist_dir": env.get("STUDIO_FRONTEND_DIST_DIR") or None,
            "art_release_dir": env.get("STUDIO_ART_RELEASE_DIR") or None,
            "disable_scheduler": (env.get("STUDIO_DISABLE_SCHEDULER") or "").lower() in {"1", "true", "yes", "on"},
        }
        for name, default in (
            ("cpa_connect_timeout", 10.0), ("cpa_read_timeout", 480.0),
            ("cpa_total_timeout", 600.0), ("scheduler_poll_interval", 0.1), ("fft_timeout", 20.0),
        ):
            if name not in overrides:
                settings[name] = float(env.get(f"STUDIO_{name.upper()}") or default)
        if "max_concurrency" not in overrides:
            settings["max_concurrency"] = int(env.get("STUDIO_MAX_CONCURRENCY") or "6")
        if "default_model_policy" not in overrides:
            settings["default_model_policy"] = ModelPolicy(
                **json.loads(env.get("STUDIO_DEFAULT_MODEL_POLICY") or "{}")
            )
        if "model_policies" not in overrides:
            settings["model_policies"] = {
                name: ModelPolicy(**policy)
                for name, policy in json.loads(env.get("STUDIO_MODEL_POLICIES") or "{}").items()
            }
        return cls(**(settings | overrides))
