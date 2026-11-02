import os
import shutil
from typing import Optional, Dict, Any, List
from atm.storage.repositories.profile_repository import ProfileRepository
from atm.storage.repositories.settings_repository import SettingsRepository
from atm.storage.repositories.sqlite_game_lines import SQLiteGameLinesRepository
from atm.core.translation.cache_manager import TranslationCache
from atm.core.translation.translation_memory import TranslationMemory
from atm.utils.logger import get_logger
from atm.utils.security import is_valid_id

logger = get_logger(__name__, "data_service.log")

class DataMaintenanceService:
    """Service chịu trách nhiệm quản lý, thống kê và dọn dẹp Cache, Translation Memory, Game Lines."""
    def __init__(self, api=None, profile_repo: Optional[ProfileRepository] = None, settings_repo: Optional[SettingsRepository] = None):
        self.api = api
        self._profile_repo = profile_repo or ProfileRepository()
        self._settings_repo = settings_repo or SettingsRepository()

    @property
    def profile_repo(self) -> ProfileRepository:
        if self.api is not None and hasattr(self.api, "profile_repo"):
            return self.api.profile_repo
        return self._profile_repo

    @property
    def settings_repo(self) -> SettingsRepository:
        if self.api is not None and hasattr(self.api, "settings_repo"):
            return self.api.settings_repo
        return self._settings_repo

    def _get_game_lines_repo(self) -> SQLiteGameLinesRepository:
        if self.api is not None and hasattr(self.api, "_get_game_lines_repo"):
            return self.api._get_game_lines_repo()
        from atm.storage.repositories.translation_repository import TRANSLATIONS_DIR
        return SQLiteGameLinesRepository(os.path.join(TRANSLATIONS_DIR, "translation_cache.db"))

    def update_cache_entry(self, game_id: str, key: str, value: str) -> Dict[str, Any]:
        if not is_valid_id(game_id):
            return {"status": "error", "error": "Invalid game_id", "code": "error.invalid_input"}
        if not key or not str(key).strip() or not value or not str(value).strip():
            return {"status": "error", "error": "Key and value must not be empty", "code": "error.invalid_input"}
        profile = self.profile_repo.get_by_id(game_id)
        if not profile: 
            return {"status": "error", "error": "Game not found", "code": "error.game_not_found"}
            
        source_lang = profile.input_lang
        target_lang = profile.output_lang
        if not target_lang:
            return {"status": "error", "error": "Target language not configured (output_lang).", "code": "error.target_lang_missing"}
            
        cache = TranslationCache()
        cache.set(
            source_lang,
            target_lang,
            key,
            value,
            TranslationCache.MANUAL_CATEGORY,
        )
        cache.save_to_disk()
        try:
            TranslationMemory().remember(
                key,
                value,
                source_lang=source_lang,
                target_lang=target_lang,
                category=TranslationCache.MANUAL_CATEGORY,
                source="user",
                confidence="confirmed",
            )
        except Exception as e:
            logger.warning(f"Could not record manual cache update to TranslationMemory: {e}")
        logger.info(f"Updated cache manually: {key} -> {value}")
        return {"status": "success"}

    def get_translation_memory_suggestions(self, game_id: str, text: str, category: str = "unknown") -> Dict[str, Any]:
        if not is_valid_id(game_id):
            return {"status": "error", "error": "Invalid game_id", "code": "error.invalid_input"}
        profile = self.profile_repo.get_by_id(game_id)
        if not profile:
            return {"status": "error", "error": "Game not found", "code": "error.game_not_found"}
        if not profile.output_lang:
            return {"status": "error", "error": "Target language not configured (output_lang).", "code": "error.target_lang_missing"}
        if not isinstance(text, str) or not text.strip():
            return {"status": "error", "error": "Text is required"}

        from dataclasses import asdict
        threshold = self.settings_repo.load().translation_memory_threshold
        suggestions = TranslationMemory().suggest(
            text,
            source_lang=profile.input_lang or "auto",
            target_lang=profile.output_lang,
            category=category or "unknown",
            threshold=threshold,
        )
        return {
            "status": "success",
            "threshold": threshold,
            "suggestions": [asdict(suggestion) for suggestion in suggestions],
        }

    def search_cache(self, q: str, page: int, limit: int) -> Dict[str, Any]:
        cache = TranslationCache()
        result = cache.search(q, page, limit)
        return {"status": "success", "data": result}

    def get_data_stats(self) -> Dict[str, Any]:
        from atm.storage.repositories.translation_repository import TRANSLATIONS_DIR
        cache = TranslationCache()
        memory = TranslationMemory()
        
        try:
            total_cache = cache.repo.count()
        except Exception:
            total_cache = 0
            
        wal_path = cache.db_path + "-wal"
        if os.path.exists(wal_path) and os.path.getsize(wal_path) > 0:
            try:
                import sqlite3
                conn = sqlite3.connect(cache.db_path, timeout=5.0, isolation_level=None)
                conn.execute("PRAGMA wal_checkpoint(TRUNCATE);")
                conn.close()
            except Exception as e:
                logger.debug(f"WAL checkpoint non-critical error: {e}")

        try:
            if total_cache == 0:
                cache_size = 0
            else:
                cache_size = os.path.getsize(cache.db_path)
                if os.path.exists(wal_path):
                    cache_size += os.path.getsize(wal_path)
        except OSError:
            cache_size = 0
            
        try:
            game_lines_repo = self._get_game_lines_repo()
            game_lines_stats = { item["game_id"]: item["count"] for item in game_lines_repo.get_stats_by_game() }
        except Exception:
            game_lines_stats = {}

        profiles = self.profile_repo.get_all()
        known_game_ids = set()
        games_stats = []
        for p in profiles:
            known_game_ids.add(p.id)
            count = game_lines_stats.get(p.id, 0)
            terms = len(p.glossary) if (hasattr(p, "glossary") and isinstance(p.glossary, dict)) else 0
            is_deleted = bool(getattr(p, "is_deleted", False))
            if is_deleted and not count and not terms:
                continue
            games_stats.append({
                "id": p.id,
                "name": p.game_name,
                "engine": p.engine,
                "folder": os.path.basename(os.path.dirname(p.exe_path)) if p.exe_path else "Unknown",
                "entries": count,
                "terms": terms,
                "is_deleted": is_deleted
            })
            
        for g_id, count in game_lines_stats.items():
            if g_id not in known_game_ids and count > 0:
                games_stats.append({
                    "id": g_id,
                    "name": "",
                    "engine": "Unknown",
                    "folder": g_id,
                    "entries": count,
                    "terms": 0,
                    "is_deleted": True
                })
            
        memory_entries = list(memory.entries())
        total_memory = len(memory_entries)
        try:
            memory_size = os.path.getsize(memory.repository.memory_file)
        except OSError:
            memory_size = 0

        return {
            "status": "success",
            "global_cache": {
                "count": total_cache,
                "size_bytes": cache_size
            },
            "global_memory": {
                "count": total_memory,
                "size_bytes": memory_size
            },
            "games": games_stats
        }

    def clear_global_cache(self, keep_count: Optional[int] = None) -> Dict[str, Any]:
        cache = TranslationCache()
        should_clear_lines = (keep_count is None or keep_count <= 0)
        cache.clear(keep_count, clear_game_lines=should_clear_lines)
        logger.info(f"Cleared global cache. Kept: {keep_count if keep_count else 0} entries. (Lines cleared: {should_clear_lines})")
        return {"status": "success"}

    def clear_global_memory(self) -> Dict[str, Any]:
        memory = TranslationMemory()
        memory.clear()
        logger.info("Cleared global translation memory.")
        return {"status": "success"}

    def clear_game_lines(self, game_id: str, keep_count: int = 0, delete_from_cache: bool = True) -> Dict[str, Any]:
        if not is_valid_id(game_id):
            return {"status": "error", "error": "Invalid game_id", "code": "error.invalid_input"}
        try:
            game_lines_repo = self._get_game_lines_repo()
            deleted_originals = game_lines_repo.clear_by_game(game_id, keep_count)
            
            if deleted_originals and delete_from_cache:
                cache = TranslationCache()
                cache.batch_delete_exact(deleted_originals)
                logger.info(f"Cleared {len(deleted_originals)} global cache entries for game {game_id}.")
                try:
                    TranslationMemory().batch_forget(deleted_originals)
                except Exception as tme:
                    logger.warning(f"Failed to remove cleared lines from TM for {game_id}: {tme}")
                
            logger.info(f"Cleared game lines for {game_id}. Kept: {keep_count}")
            return {"status": "success"}
        except Exception as e:
            return {"status": "error", "error": str(e)}

    def clear_game_full_internal(self, game_id: str, profile=None) -> None:
        if not profile:
            profile = self.profile_repo.get_by_id(game_id)
        if not profile:
            return
            
        try:
            game_lines_repo = self._get_game_lines_repo()
            deleted_originals = game_lines_repo.clear_by_game(game_id, keep_count=0)
            if deleted_originals:
                cache = TranslationCache()
                cache.batch_delete_exact(deleted_originals)
                try:
                    TranslationMemory().batch_forget(deleted_originals)
                except Exception as tme:
                    logger.warning(f"Failed to remove game lines from TM for {game_id}: {tme}")
        except Exception as e:
            logger.error(f"Error clearing game lines for {game_id}: {e}")
            
        glossary_terms = list((profile.glossary or {}).keys())
        profile.glossary = {}
        self.profile_repo.save(profile)
        
        if glossary_terms:
            try:
                TranslationMemory().batch_forget(glossary_terms, category="glossary")
            except Exception as e:
                logger.error(f"Error removing terms from TM for {game_id}: {e}")
                
        from atm.storage.repositories.translation_repository import TranslationRepository, TRANSLATIONS_DIR
        repo = TranslationRepository()
        game_dir = repo.get_game_translation_dir(profile.game_name)
        if os.path.exists(game_dir):
            try:
                abs_dir = os.path.abspath(game_dir)
                abs_trans = os.path.abspath(TRANSLATIONS_DIR)
                if abs_dir != abs_trans and os.path.commonpath([abs_trans, abs_dir]) == abs_trans:
                    shutil.rmtree(game_dir)
            except OSError:
                pass
                
        logger.info(f"Cleared all game data (lines + glossary) for {profile.game_name}.")

    def clear_game_full(self, game_id: str, is_translating: bool = False) -> Dict[str, Any]:
        if not is_valid_id(game_id):
            return {"status": "error", "error": "Invalid game_id", "code": "error.invalid_input"}
        if is_translating:
            return {"status": "error", "error": "Cannot clear data while translation is running. Stop it first.", "code": "toast.clear_running_error"}
        
        profile = self.profile_repo.get_by_id(game_id)
        if not profile:
            return self.clear_game_lines(game_id, keep_count=0)

        self.clear_game_full_internal(game_id, profile)
        if getattr(profile, "is_deleted", False):
            self.profile_repo.delete(game_id)
        return {"status": "success"}

    def open_data_folder(self) -> Dict[str, Any]:
        import platform
        import subprocess
        from atm.utils.paths import get_app_data_dir
        
        data_dir = get_app_data_dir()
        if platform.system() == "Windows":
            os.startfile(data_dir)
        elif platform.system() == "Darwin":
            subprocess.Popen(["open", data_dir])
        else:
            subprocess.Popen(["xdg-open", data_dir])
            
        return {"status": "success"}
