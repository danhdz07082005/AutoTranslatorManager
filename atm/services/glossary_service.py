from typing import List, Dict, Any, Optional
from atm.storage.repositories.profile_repository import ProfileRepository
from atm.utils.logger import get_logger
from atm.utils.security import is_valid_id

logger = get_logger(__name__, "glossary_service.log")

class GlossaryService:
    """Service chuyên trách quản lý thuật ngữ (Glossary) của từng game và đồng bộ Cache/TM."""
    def __init__(self, api=None, profile_repo: Optional[ProfileRepository] = None):
        self.api = api
        self._profile_repo = profile_repo or ProfileRepository()

    @property
    def profile_repo(self) -> ProfileRepository:
        if self.api is not None and hasattr(self.api, "profile_repo"):
            return self.api.profile_repo
        return self._profile_repo

    def export_glossary(self, game_id: str, format_type: str = 'csv') -> Dict[str, Any]:
        if not is_valid_id(game_id):
            return {"status": "error", "error": "Invalid game_id", "code": "error.invalid_input"}
        from atm.core.translation.glossary_manager import GlossaryManager
        try:
            manager = GlossaryManager(self.profile_repo)
            data = manager.export_glossary(game_id, format_type)
            return {"status": "success", "data": data, "format": format_type}
        except Exception as e:
            logger.error(f"Failed to export glossary for {game_id}: {e}")
            return {"status": "error", "error": str(e)}

    def preview_glossary_import(self, game_id: str, content: str, format_type: str, base64_content: str = "") -> Dict[str, Any]:
        if not is_valid_id(game_id):
            return {"status": "error", "error": "Invalid game_id", "code": "error.invalid_input"}
        from atm.core.translation.glossary_manager import GlossaryManager
        try:
            manager = GlossaryManager(self.profile_repo)
            preview = manager.preview_import(game_id, content, format_type, base64_content=base64_content)
            return {"status": "success", "data": preview}
        except Exception as e:
            logger.error(f"Failed to preview glossary import for {game_id}: {e}")
            return {"status": "error", "error": str(e)}

    def apply_glossary_import(self, game_id: str, parsed_data: list, strategy: str = 'merge') -> Dict[str, Any]:
        if not is_valid_id(game_id):
            return {"status": "error", "error": "Invalid game_id", "code": "error.invalid_input"}
        from atm.core.translation.glossary_manager import GlossaryManager
        try:
            manager = GlossaryManager(self.profile_repo)
            manager.apply_import(game_id, parsed_data, strategy)

            profile = self.profile_repo.get_by_id(game_id)
            if profile and profile.output_lang:
                src_lang = profile.input_lang or "auto"
                tgt_lang = profile.output_lang
                glossary_dict = getattr(profile, "glossary", {}) or {}
                resolved_pairs = {}
                for item in (parsed_data or []):
                    if not isinstance(item, dict):
                        continue
                    s = str(item.get("source") or item.get("Source") or item.get("source_term") or "").strip()
                    if s and s in glossary_dict and glossary_dict[s]:
                        resolved_pairs[s] = str(glossary_dict[s])

                if resolved_pairs:
                    terms = list(resolved_pairs.keys())
                    targets = list(resolved_pairs.values())

                    # 1. Batch-invalidate stale sentence cache entries and store exact glossary pairs in cache
                    try:
                        from atm.core.translation.cache_manager import TranslationCache
                        cache = TranslationCache()
                        deleted = cache.batch_invalidate_by_terms(src_lang, tgt_lang, terms)
                        cache.set_batch(src_lang, tgt_lang, terms, targets, category="glossary")
                        logger.info(f"Batch-invalidated {deleted} cache entries and stored {len(terms)} glossary terms.")
                    except Exception as e:
                        logger.error(f"Failed to update cache after glossary import: {e}")

                    # 2. Immediately persist glossary terms to TranslationMemory
                    try:
                        from atm.core.translation.translation_memory import TranslationMemory
                        tm_items = [{"source_text": k, "translated_text": v} for k, v in resolved_pairs.items()]
                        TranslationMemory().batch_remember(
                            tm_items,
                            source_lang=src_lang,
                            target_lang=tgt_lang,
                            category="glossary",
                            source="user",
                            confidence="confirmed",
                        )
                    except Exception as tme:
                        logger.warning(f"Failed to sync glossary to TranslationMemory: {tme}")

                    # 3. Immediately update matching game_lines for Editor consistency without requiring Refresh
                    try:
                        import os
                        from atm.storage.repositories.translation_repository import TRANSLATIONS_DIR
                        from atm.storage.repositories.sqlite_game_lines import SQLiteGameLinesRepository
                        db_path = os.path.join(TRANSLATIONS_DIR, "translation_cache.db")
                        if os.path.exists(db_path):
                            SQLiteGameLinesRepository(db_path).apply_glossary_overrides(game_id, resolved_pairs)
                    except Exception as gle:
                        logger.warning(f"Failed to sync glossary overrides to game_lines: {gle}")

            return {"status": "success"}
        except Exception as e:
            logger.error(f"Failed to apply glossary import for {game_id}: {e}")
            return {"status": "error", "error": str(e)}

    def delete_glossary_term(self, game_id: str, term: str) -> Dict[str, Any]:
        if not is_valid_id(game_id):
            return {"status": "error", "error": "Invalid game_id", "code": "error.invalid_input"}
        profile = self.profile_repo.get_by_id(game_id)
        if not profile:
            return {"status": "error", "error": "Game not found", "code": "error.game_not_found"}
        if not profile.output_lang:
            return {"status": "error", "error": "Target language not configured (output_lang).", "code": "error.target_lang_missing"}
        if hasattr(profile, "glossary") and isinstance(profile.glossary, dict):
            if term in profile.glossary:
                del profile.glossary[term]
                self.profile_repo.save(profile)
                
                try:
                    from atm.core.translation.cache_manager import TranslationCache
                    cache = TranslationCache()
                    count = cache.invalidate_by_term(profile.input_lang or "auto", profile.output_lang, term)
                    logger.info(f"Invalidated {count} cache entries containing term '{term}'")
                except Exception as e:
                    logger.error(f"Failed to invalidate cache for term {term}: {e}")
                    
                try:
                    from atm.core.translation.translation_memory import TranslationMemory
                    TranslationMemory().forget(term, category="glossary")
                except Exception as tme:
                    logger.warning(f"Failed to remove term '{term}' from TranslationMemory: {tme}")
                    
        return {"status": "success"}

    def delete_glossary_terms(self, game_id: str, terms: list) -> Dict[str, Any]:
        if not is_valid_id(game_id):
            return {"status": "error", "error": "Invalid game_id", "code": "error.invalid_input"}
        if not isinstance(terms, (list, tuple, set)):
            return {"status": "error", "error": "Terms must be a list", "code": "error.invalid_input"}
        profile = self.profile_repo.get_by_id(game_id)
        if not profile:
            return {"status": "error", "error": "Game not found", "code": "error.game_not_found"}
        if not profile.output_lang:
            return {"status": "error", "error": "Target language not configured (output_lang).", "code": "error.target_lang_missing"}
        if hasattr(profile, "glossary") and isinstance(profile.glossary, dict):
            deleted_terms = []
            for term in terms:
                if term in profile.glossary:
                    del profile.glossary[term]
                    deleted_terms.append(term)
            
            if deleted_terms:
                self.profile_repo.save(profile)
                
                try:
                    from atm.core.translation.cache_manager import TranslationCache
                    cache = TranslationCache()
                    count = cache.batch_invalidate_by_terms(profile.input_lang or "auto", profile.output_lang, deleted_terms)
                    logger.info(f"Batch invalidated {count} cache entries for {len(deleted_terms)} terms")
                except Exception as e:
                    logger.error(f"Failed to batch invalidate cache: {e}")
                    
                try:
                    from atm.core.translation.translation_memory import TranslationMemory
                    tm = TranslationMemory()
                    for term in deleted_terms:
                        tm.forget(term, category="glossary")
                except Exception as tme:
                    logger.warning(f"Failed to remove terms from TranslationMemory: {tme}")
                    
        return {"status": "success", "count": len(deleted_terms) if 'deleted_terms' in locals() else 0}
