import os
import json
import threading
from typing import Dict, Any, Optional, Callable, Union

from atm.utils.logger import get_logger

logger = get_logger(__name__, "limiter.log")

SPEC_FILE = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))), "config", "provider_spec.json")

class ProviderPolicy:
    def __init__(self, name: str, max_concurrent: int = 4, requests_per_minute: int = 30, window_seconds: float = 60.0, timeout_seconds: float = 30.0):
        self.name = name
        self.max_concurrent = max_concurrent
        self.requests_per_minute = requests_per_minute
        self.window_seconds = window_seconds
        self.timeout_seconds = timeout_seconds
        self.semaphore = threading.BoundedSemaphore(max_concurrent)

class ProviderLimiter:
    """Simplified Limiter (Lazy Senior Refactor).
    Removed complex sliding window rate-limiting. Concurrency is now purely managed by ThreadPoolExecutor max_workers.
    """
    _instance = None
    _init_lock = threading.Lock()

    def __new__(cls, *args, **kwargs):
        if not cls._instance:
            with cls._init_lock:
                if not cls._instance:
                    cls._instance = super(ProviderLimiter, cls).__new__(cls)
                    cls._instance._initialized = False
        return cls._instance

    def __init__(self, spec_path: Optional[str] = None):
        if getattr(self, "_initialized", False):
            if spec_path and spec_path != self.spec_path:
                self.spec_path = spec_path
                self.policies.clear()
                self._load_specs()
            return
        self.spec_path = spec_path or SPEC_FILE
        self.policies: Dict[str, ProviderPolicy] = {}
        self._load_specs()
        self._initialized = True

    def _load_specs(self):
        specs: Dict[str, Any] = {}
        if os.path.exists(self.spec_path):
            try:
                with open(self.spec_path, "r", encoding="utf-8") as f:
                    specs = json.load(f)
            except Exception as e:
                logger.error(f"Failed to load provider specs from {self.spec_path}: {e}")

        default_spec = specs.get("default", {
            "max_concurrent": 3,
            "requests_per_minute": 60,
            "window_seconds": 60,
            "timeout_seconds": 30
        })

        for prov, conf in specs.items():
            if prov == "default":
                continue
            self.policies[prov.lower()] = ProviderPolicy(
                name=prov.lower(),
                max_concurrent=conf.get("max_concurrent", default_spec["max_concurrent"]),
                requests_per_minute=conf.get("requests_per_minute", default_spec["requests_per_minute"]),
                window_seconds=conf.get("window_seconds", default_spec["window_seconds"]),
                timeout_seconds=conf.get("timeout_seconds", default_spec["timeout_seconds"])
            )

        self.default_policy = ProviderPolicy(
            name="default",
            max_concurrent=default_spec["max_concurrent"],
            requests_per_minute=default_spec["requests_per_minute"],
            window_seconds=default_spec["window_seconds"],
            timeout_seconds=default_spec["timeout_seconds"]
        )

    def get_policy(self, provider: str) -> ProviderPolicy:
        prov = (provider or "default").lower()
        if prov not in self.policies:
            self.policies[prov] = ProviderPolicy(
                name=prov,
                max_concurrent=self.default_policy.max_concurrent,
                requests_per_minute=self.default_policy.requests_per_minute,
                window_seconds=self.default_policy.window_seconds,
                timeout_seconds=self.default_policy.timeout_seconds
            )
        return self.policies[prov]

    def _is_cancelled(self, cancel_token: Optional[Union[threading.Event, Callable[[], bool]]]) -> bool:
        if cancel_token is None: return False
        if isinstance(cancel_token, threading.Event): return cancel_token.is_set()
        if callable(cancel_token):
            try: return bool(cancel_token())
            except Exception: return False
        return False

    def acquire(self, provider: str, cancel_token: Optional[Union[threading.Event, Callable[[], bool]]] = None, timeout: float = 60.0) -> bool:
        """Always acquire immediately. Rate limiting is removed, concurrency is handled by ThreadPoolExecutor."""
        return not self._is_cancelled(cancel_token)

    def release(self, provider: str):
        pass

    def record_429(self, provider: str, backoff_seconds: Optional[float] = None):
        logger.warning(f"Provider '{provider}' rate limited (429). (Limiter is bypassed)")

    def record_success(self, provider: str):
        pass

    def reset(self, provider: Optional[str] = None):
        if provider is None:
            self.spec_path = SPEC_FILE
            self.policies.clear()
            self._load_specs()

