import os
from typing import Optional, Dict, Any, List, Tuple
from atm.storage.repositories.profile_repository import ProfileRepository
from atm.storage.repositories.sqlite_game_lines import SQLiteGameLinesRepository
from atm.core.translation.translation_memory import TranslationMemory
from atm.core.translation.cache_manager import TranslationCache
from atm.utils.logger import get_logger
from atm.utils.security import is_valid_id

logger = get_logger(__name__, "editor_service.log")

class GameEditorService:
    """Service chịu trách nhiệm xem, sửa, cập nhật hàng loạt và kiểm tra QA cho các câu dịch trong game."""
    def __init__(self, api=None, profile_repo: Optional[ProfileRepository] = None):
        self.api = api
        self._profile_repo = profile_repo or ProfileRepository()

    @property
    def profile_repo(self) -> ProfileRepository:
        if self.api is not None and hasattr(self.api, "profile_repo"):
            return self.api.profile_repo
        return self._profile_repo

    def _get_game_lines_repo(self) -> SQLiteGameLinesRepository:
        if self.api is not None and hasattr(self.api, "_get_game_lines_repo"):
            return self.api._get_game_lines_repo()
        from atm.storage.repositories.translation_repository import TRANSLATIONS_DIR
        return SQLiteGameLinesRepository(os.path.join(TRANSLATIONS_DIR, "translation_cache.db"))

    def get_game_translations(self, game_id: str, page: int = 1, limit: int = 50, query: Optional[str] = None) -> Dict[str, Any]:
        if not is_valid_id(game_id):
            return {"status": "error", "error": "Invalid game_id", "code": "error.invalid_input"}
        try:
            repo = self._get_game_lines_repo()
            result = repo.list_by_game(game_id, page, limit, query)

            profile = self.profile_repo.get_by_id(game_id)
            if profile and hasattr(profile, "glossary") and profile.glossary:
                glossary = profile.glossary
                lower_glossary = {k.lower(): str(v) for k, v in glossary.items() if isinstance(k, str)}
                from atm.core.translation.rpgmaker_translator import _transfer_casing
                if "items" in result:
                    for item in result["items"]:
                        orig = item.get("original", "")
                        if orig in glossary:
                            item["translated"] = str(glossary[orig])
                            item["is_glossary_override"] = True
                        elif orig.lower() in lower_glossary:
                            item["translated"] = _transfer_casing(orig, lower_glossary[orig.lower()])
                            item["is_glossary_override"] = True
                        else:
                            t = orig.strip()
                            if (t.startswith('"') and t.endswith('"') and len(t) >= 2) or (t.startswith("'") and t.endswith("'") and len(t) >= 2):
                                quote = t[0]
                                inner = t[1:-1]
                                if inner in glossary:
                                    item["translated"] = f"{quote}{glossary[inner]}{quote}"
                                    item["is_glossary_override"] = True
                                elif inner.lower() in lower_glossary:
                                    item["translated"] = f"{quote}{_transfer_casing(inner, lower_glossary[inner.lower()])}{quote}"
                                    item["is_glossary_override"] = True

            return {"status": "success", "data": result}
        except Exception as e:
            logger.error(f"Failed to get game translations: {e}")
            return {"status": "error", "error": str(e)}

    def update_game_translation(self, game_id: str, item_id: int, translated: str, expected_version: int) -> Dict[str, Any]:
        if not is_valid_id(game_id):
            return {"status": "error", "error": "Invalid game_id", "code": "error.invalid_input"}
        try:
            repo = self._get_game_lines_repo()
            item = repo.get_by_id(item_id)
            if not item or item.get("game_id") != game_id:
                return {"status": "error", "error": "Item not found or game mismatch.", "code": 404}
                
            success = repo.update(item_id, game_id, translated, expected_version)
            if success:
                profile = self.profile_repo.get_by_id(game_id)
                if profile and profile.output_lang:
                    tm = TranslationMemory()
                    cache = TranslationCache()
                    sl, tl = profile.input_lang or "auto", profile.output_lang
                    try:
                        tm.remember(item["original"], translated, sl, tl, category="user")
                        cache.set(sl, tl, item["original"], translated, category=TranslationCache.MANUAL_CATEGORY)
                        cache.save_to_disk()
                    except Exception as e:
                        logger.error(f"Failed to update cache/TM: {e}")
                return {"status": "success", "version": expected_version + 1}
            else:
                current_item = repo.get_by_id(item_id)
                return {"status": "conflict", "server_state": current_item, "code": 409}
        except Exception as e:
            logger.error(f"Failed to update translation: {e}")
            return {"status": "error", "error": str(e)}

    def batch_update_game_translations(self, game_id: str, items: list) -> Dict[str, Any]:
        if not is_valid_id(game_id):
            return {"status": "error", "error": "Invalid game_id", "code": "error.invalid_input"}
        try:
            if not isinstance(items, list):
                return {"status": "error", "error": "Items must be a list."}
                
            repo = self._get_game_lines_repo()
            batch_data = []
            for i in items:
                if not isinstance(i, dict) or "id" not in i or "translated" not in i:
                    return {"status": "error", "error": "Missing id or translated field."}
                try:
                    _id = int(i["id"])
                    _translated = str(i["translated"])
                    _version = int(i.get("version") or 1)
                    batch_data.append((_id, _translated, _version))
                except (ValueError, TypeError):
                    return {"status": "error", "error": "Invalid data types for id or version."}
                
            result = repo.batch_update(game_id, batch_data)
            
            if result.get("saved"):
                profile = self.profile_repo.get_by_id(game_id)
                if profile and profile.output_lang:
                    tm = TranslationMemory()
                    cache = TranslationCache()
                    sl, tl = profile.input_lang or "auto", profile.output_lang
                    try:
                        tm_items = [
                            {"source_text": s["original"], "translated_text": s["translated"]}
                            for s in result["saved"]
                            if s.get("original") and s.get("translated")
                        ]
                        if tm_items:
                            tm.batch_remember(tm_items, sl, tl, category="user")
                        
                        texts = [s["original"] for s in result["saved"] if s.get("original") and s.get("translated")]
                        translations = [s["translated"] for s in result["saved"] if s.get("original") and s.get("translated")]
                        if texts:
                            cache.set_batch(sl, tl, texts, translations, category=TranslationCache.MANUAL_CATEGORY)
                    except Exception as e:
                        logger.error(f"Failed to batch cache items: {e}")
                                
            return {"status": "success", "data": result}
        except Exception as e:
            logger.error(f"Failed to batch update translations: {e}")
            return {"status": "error", "error": str(e)}

    def review_qa(self, entries: list) -> Dict[str, Any]:
        try:
            from atm.core.qa.registry import QARuleRegistry
            from atm.core.qa.engine import QAEngine
            from atm.utils.paths import get_qa_dir
            
            if not isinstance(entries, list):
                return {"status": "error", "error": "Entries must be a list", "code": "error.invalid_payload"}

            qa_dir = get_qa_dir()
            sys_rules = os.path.join(qa_dir, "system_rules.json")
            user_rules = os.path.join(qa_dir, "user_rules.json")
            
            registry = QARuleRegistry(sys_rules, user_rules)
            engine = QAEngine(registry)
            
            results = engine.review_batch(entries)
            return {"status": "success", "data": results}
        except Exception as e:
            logger.error(f"Failed to review QA: {e}", exc_info=True)
            return {"status": "error", "error": str(e)}
