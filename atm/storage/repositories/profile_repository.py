import json
import os
import threading
import time
from typing import List, Optional
from pydantic import ValidationError
from atm.config.schema import GameProfile
from atm.utils.logger import get_logger
from atm.storage.repositories.json_storage import atomic_write
from atm.utils.paths import get_profiles_dir

logger = get_logger(__name__, "launcher.log")
PROFILES_DIR = get_profiles_dir()

class ProfileRepository:
    """Quản lý Game Profiles (.json) với Write-Through RAM Cache và Snapshot Isolation."""
    
    def __init__(self, storage_dir: Optional[str] = None) -> None:
        self.storage_dir = storage_dir or PROFILES_DIR
        os.makedirs(self.storage_dir, exist_ok=True)
        self._cache: dict[str, tuple[float, GameProfile]] = {}
        self._cache_lock = threading.RLock()
        self._load_all_to_cache()

    def _load_all_to_cache(self) -> None:
        with self._cache_lock:
            self._cache.clear()
            if not os.path.exists(self.storage_dir):
                return
            for filename in os.listdir(self.storage_dir):
                if filename.endswith(".json"):
                    filepath = os.path.join(self.storage_dir, filename)
                    try:
                        with open(filepath, "r", encoding="utf-8") as f:
                            data = json.load(f)
                        p = GameProfile(**data)
                        mtime = os.path.getmtime(filepath)
                        self._cache[p.id] = (mtime, p)
                    except (json.JSONDecodeError, ValidationError) as e:
                        logger.error(f"Error loading profile {filename}: {e}")
                    except Exception as e:
                        logger.warning(f"Unexpected error caching {filename}: {e}")

    def get_all(self) -> List[GameProfile]:
        """Lấy tất cả profile từ RAM Cache sắp xếp theo mtime ascending, triệt tiêu đọc đĩa N+1."""
        with self._cache_lock:
            # Sort by modification time ascending (FIFO - Oldest first)
            items = sorted(self._cache.values(), key=lambda x: x[0], reverse=False)
            return [p.model_copy(deep=True) for _, p in items]
        
    def load(self, filename: str) -> Optional[GameProfile]:
        """Tương thích ngược: load profile theo tên file."""
        game_id = filename[:-5] if filename.endswith(".json") else filename
        return self.get_by_id(game_id)
            
    def get_by_id(self, game_id: str) -> Optional[GameProfile]:
        """Lấy bản sao độc lập (Copy-on-Write) của GameProfile để chống dirty reads."""
        with self._cache_lock:
            if game_id in self._cache:
                return self._cache[game_id][1].model_copy(deep=True)
            
            filepath = os.path.join(self.storage_dir, f"{game_id}.json")
            if not os.path.exists(filepath):
                return None
            try:
                with open(filepath, "r", encoding="utf-8") as f:
                    data = json.load(f)
                p = GameProfile(**data)
                mtime = os.path.getmtime(filepath)
                self._cache[game_id] = (mtime, p)
                return p.model_copy(deep=True)
            except (json.JSONDecodeError, Exception) as e:
                logger.error(f"Error reading profile {game_id}: {e}")
                if isinstance(e, json.JSONDecodeError):
                    corrupted_path = filepath + ".corrupted"
                    try:
                        os.replace(filepath, corrupted_path)
                        logger.warning(f"Backed up corrupted profile {filepath} to {corrupted_path}")
                    except Exception:
                        pass
                return None

    def get_snapshot(self, game_id: str) -> Optional[GameProfile]:
        """Hot-path read-only snapshot phục vụ gateway dịch realtime của Unity không tốn deepcopy."""
        with self._cache_lock:
            entry = self._cache.get(game_id)
            return entry[1] if entry else None

    def save(self, profile: GameProfile) -> None:
        """Ghi đĩa atomic và cập nhật đồng bộ vào RAM cache."""
        with self._cache_lock:
            filename = f"{profile.id}.json"
            filepath = os.path.join(self.storage_dir, filename)
            
            if atomic_write(filepath, profile.model_dump_json(indent=4)):
                mtime = os.path.getmtime(filepath) if os.path.exists(filepath) else time.time()
                self._cache[profile.id] = (mtime, profile.model_copy(deep=True))
                logger.info(f"Saved profile to {filename}")
            else:
                logger.error(f"Failed to save profile {filename}")
            
    def delete(self, game_id: str) -> bool:
        """Xóa profile trên đĩa và giải phóng trong RAM cache."""
        with self._cache_lock:
            filename = f"{game_id}.json"
            filepath = os.path.join(self.storage_dir, filename)
            deleted = False
            if os.path.exists(filepath):
                try:
                    os.remove(filepath)
                    logger.info(f"Deleted profile {filename}")
                    deleted = True
                except Exception as e:
                    logger.error(f"Failed to delete profile {filename}: {e}")
            self._cache.pop(game_id, None)
            return deleted
