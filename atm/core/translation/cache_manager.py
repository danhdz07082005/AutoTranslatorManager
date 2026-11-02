import os
import shutil
import threading
from typing import Iterator

from atm.storage.repositories.translation_cache_repository import TranslationCacheRepository
from atm.storage.repositories.sqlite_translation_cache import SQLiteTranslationCache
from atm.utils.logger import get_logger

logger = get_logger(__name__, "translation.log")

class TranslationCache:
    """
    Manages the global translation cache.
    Backed by SQLite Translation Cache for thread safety and high concurrency.
    Supports automatic migration from legacy JSON on first load.
    """
    
    LEGACY_CATEGORY = "default"
    MANUAL_CATEGORY = "manual"
    GLOSSARY_CATEGORY = "glossary"
    
    _instance = None
    _init_lock = threading.Lock()

    def __new__(cls, *args, **kwargs):
        if cls._instance is None:
            with cls._init_lock:
                if cls._instance is None:
                    cls._instance = super().__new__(cls)
                    cls._instance._initialized = False
        return cls._instance

    def __init__(self, data_dir: str = None):
        if getattr(self, "_initialized", False):
            return
        with self._init_lock:
            if getattr(self, "_initialized", False):
                return
            
            if data_dir is None:
                from atm.storage.repositories.translation_repository import TRANSLATIONS_DIR
                data_dir = TRANSLATIONS_DIR
            self.data_dir = data_dir
            os.makedirs(data_dir, exist_ok=True)
            
            self.db_path = os.path.join(data_dir, "translation_cache.db")
            self.legacy_json_path = os.path.join(data_dir, "translation_cache.json")
            self.repo = SQLiteTranslationCache(self.db_path)
            self._write_lock = threading.Lock()
            
            self._migrate_if_needed()
            self._start_background_prune()
            
            self._initialized = True
        
    def _start_background_prune(self):
        """Run pruning in a background thread to avoid blocking startup."""
        def _prune():
            try:
                # Skip write transactions if cache is completely empty
                if self.repo.count() == 0:
                    return
                deleted = self.repo.prune_old_entries(days_old=30)
                if deleted > 0:
                    logger.info(f"Auto-pruned {deleted} old translation cache entries.")
            except Exception as e:
                logger.error(f"Failed to auto-prune cache: {e}")
                
        threading.Thread(target=_prune, daemon=True, name="CachePrunerThread").start()
        
    def _migrate_if_needed(self):
        """Migrate legacy JSON translation cache to SQLite if it exists."""
        if not os.path.exists(self.legacy_json_path):
            return
            
        with self._write_lock:
            if not os.path.exists(self.legacy_json_path):
                return
            
            # If DB is already populated, we just rename the old JSON and skip
            if self.repo.count() > 0:
                logger.info("SQLite cache already populated. Backing up old JSON.")
                shutil.move(self.legacy_json_path, self.legacy_json_path + ".bak")
                return
                
            logger.info("Migrating legacy JSON cache to SQLite...")
            try:
                # Need to use the old TranslationCacheRepository to load the JSON
                old_repo = TranslationCacheRepository(self.legacy_json_path)
                payload = old_repo.load()
                entries = payload.get("entries", {})
                
                batch = []
                for source_lang, target_languages in entries.items():
                    for target_lang, categories in target_languages.items():
                        for category, values in categories.items():
                            for original, translated in values.items():
                                if isinstance(original, str) and isinstance(translated, str):
                                    batch.append((source_lang, target_lang, category, original, translated))
                
                if batch:
                    self.repo.set_batch(batch)
                    logger.info(f"Successfully migrated {len(batch)} entries to SQLite.")
                
                # Free memory immediately and clean up snapshot references
                del batch
                del entries
                del payload
                old_repo._snapshot = {}
                del old_repo
                import gc
                gc.collect()

                # Backup the old JSON file
                shutil.move(self.legacy_json_path, self.legacy_json_path + ".bak")
            except Exception as e:
                logger.error(f"Failed to migrate legacy JSON cache: {e}")

    def get(self, source_lang: str, target_lang: str, text: str, category: str = LEGACY_CATEGORY) -> str | None:
        """Return an exact contextual cache hit from SQLite.
        Manual user overrides (MANUAL_CATEGORY) and glossary terms (GLOSSARY_CATEGORY) take highest priority.
        """
        if category != self.MANUAL_CATEGORY:
            manual_hit = self.repo.get(source_lang, target_lang, self.MANUAL_CATEGORY, text)
            if manual_hit is not None:
                return manual_hit
        if category not in (self.MANUAL_CATEGORY, self.GLOSSARY_CATEGORY):
            glossary_hit = self.repo.get(source_lang, target_lang, self.GLOSSARY_CATEGORY, text)
            if glossary_hit is not None:
                return glossary_hit

        return self.repo.get(source_lang, target_lang, category, text)

    def set(self, source_lang: str, target_lang: str, text: str, translated: str, category: str = LEGACY_CATEGORY) -> None:
        """Store one contextual exact-match translation."""
        if not isinstance(text, str) or not isinstance(translated, str):
            raise TypeError("Translation cache keys and values must be strings.")
        self.repo.set(source_lang, target_lang, category, text, translated)

    def set_batch(self, source_lang: str, target_lang: str, texts: list[str], translated_texts: list[str], category: str = LEGACY_CATEGORY) -> None:
        """Store aligned translations in one category."""
        batch = [
            (source_lang, target_lang, category, t, tr)
            for t, tr in zip(texts, translated_texts)
            if isinstance(t, str) and isinstance(tr, str)
        ]
        if batch:
            self.repo.set_batch(batch)

    def iter_entries(self) -> Iterator[tuple[str, str, str, str, str]]:
        """Yield ``source, target, category, original, translated`` entries without write lock."""
        yield from self.repo.iter_all(chunk_size=1000)

    def save_to_disk(self) -> None:
        """No-op for SQLite, retained for backward compatibility."""
        pass

    def search(self, q: str, page: int = 1, limit: int = 50) -> dict:
        """Search entries in SQLite with pagination and wildcard escaping without write lock."""
        return self.repo.search(q=q, page=page, limit=limit)

    def clear(self, keep_count: int | None = None, clear_game_lines: bool = False) -> None:
        """Clear the cache, optionally keeping `keep_count` newest entries globally."""
        if keep_count is None:
            keep_count = 0
        self.repo.clear(keep_count, clear_game_lines=clear_game_lines)

    def invalidate_by_term(self, source_lang: str, target_lang: str, term: str) -> int:
        """Invalidate cache entries containing a specific term."""
        if not source_lang or not target_lang:
            raise ValueError("source_lang and target_lang are required for cache invalidation")
        return self.repo.invalidate_by_term(source_lang, target_lang, term)

    def batch_invalidate_by_terms(self, source_lang: str, target_lang: str, terms: list) -> int:
        """Batch-invalidate cache for a list of terms in a SINGLE SQLite transaction.
        
        Replaces O(N) sequential calls to invalidate_by_term() with a single transaction,
        which is critical for large glossary imports (10,000+ terms).
        """
        if not source_lang or not target_lang:
            raise ValueError("source_lang and target_lang are required for cache invalidation")
        if not terms:
            return 0
        return self.repo.batch_invalidate_by_terms(source_lang, target_lang, terms)

    def batch_delete_exact(self, originals: list) -> int:
        """Delete exact cache entries based on a list of original strings."""
        if not originals:
            return 0
        return self.repo.batch_delete_exact(originals)
