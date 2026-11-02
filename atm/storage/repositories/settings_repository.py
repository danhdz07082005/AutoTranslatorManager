import json
import os
import threading
from typing import Optional
from pydantic import ValidationError
from atm.config.schema import AppSettings
from atm.utils.logger import get_logger
from atm.storage.repositories.json_storage import atomic_write
from atm.utils.paths import get_app_data_dir

logger = get_logger(__name__, "launcher.log")
CONFIG_PATH = os.path.join(get_app_data_dir(), "config.json")

class SettingsRepository:
    """Quản lý việc lưu trữ và nạp cấu hình Launcher an toàn với In-Memory Cache."""
    
    def __init__(self, config_path: Optional[str] = None) -> None:
        self.config_path = config_path or CONFIG_PATH
        self._lock = threading.RLock()
        self._cached_settings: Optional[AppSettings] = None

    def load(self) -> AppSettings:
        with self._lock:
            if self._cached_settings is not None:
                return self._cached_settings.model_copy(deep=True)
                
            if not os.path.exists(self.config_path):
                logger.info("Config file not found. Creating default settings.")
                settings = self._create_default()
                self._cached_settings = settings.model_copy(deep=True)
                return settings
                
            try:
                with open(self.config_path, "r", encoding="utf-8") as f:
                    data = json.load(f)
                settings = AppSettings(**data)
                self._cached_settings = settings.model_copy(deep=True)
                return settings.model_copy(deep=True)
            except (json.JSONDecodeError, ValidationError) as e:
                logger.error(f"Config is corrupted: {e}. Recovering default settings.")
                self._backup_corrupted_config()
                settings = self._create_default()
                self._cached_settings = settings.model_copy(deep=True)
                return settings

    def get_snapshot(self) -> AppSettings:
        """Fast read-only snapshot phục vụ hot-path của Unity."""
        with self._lock:
            if self._cached_settings is None:
                self.load()
            return self._cached_settings

    def save(self, settings: AppSettings) -> None:
        with self._lock:
            if atomic_write(self.config_path, settings.model_dump_json(indent=4)):
                self._cached_settings = settings.model_copy(deep=True)
                logger.info("Settings saved successfully.")
            else:
                logger.error("Failed to save settings.")

    def _create_default(self) -> AppSettings:
        default_settings = AppSettings()
        atomic_write(self.config_path, default_settings.model_dump_json(indent=4))
        return default_settings

    def _backup_corrupted_config(self) -> None:
        if os.path.exists(self.config_path):
            backup_path = self.config_path + ".bak"
            try:
                os.replace(self.config_path, backup_path)
                logger.info(f"Corrupted config backed up to {backup_path}")
            except Exception as e:
                logger.warning(f"Failed to backup corrupted config: {e}")
