"""
Unity Realtime Gateway
Xử lý các yêu cầu dịch thuật thời gian thực từ XUnity.AutoTranslator (CustomTranslate endpoint).
Đóng gói logic tra cứu Glossary O(1), Cache Hit/Miss, điều phối LLM/Google Translator,
chuỗi fallback tự động và lưu vết vào SQLite game_lines.
"""
import threading
from typing import Optional, Dict, Any, Callable, Union

from atm.storage.repositories.profile_repository import ProfileRepository
from atm.storage.repositories.settings_repository import SettingsRepository
from atm.storage.repositories.sqlite_game_lines import SQLiteGameLinesRepository
from atm.core.translation.cache_manager import TranslationCache
from atm.utils.logger import get_logger

logger = get_logger(__name__, "unity_gateway.log")


class UnityRealtimeGateway:
    """Gateway chuyên trách cho dịch thuật thời gian thực Unity XUnity hook."""

    def __init__(
        self,
        profile_repo: Union[ProfileRepository, Callable[[], ProfileRepository]],
        settings_repo: Union[SettingsRepository, Callable[[], SettingsRepository]],
        game_lines_repo_getter: Callable[[], SQLiteGameLinesRepository],
        active_deployers_ref: Dict[str, Any],
        lock: threading.RLock,
    ):
        self._profile_repo_source = profile_repo
        self._settings_repo_source = settings_repo
        self._get_game_lines_repo = game_lines_repo_getter
        self.active_deployers = active_deployers_ref
        self._lock = lock

    @property
    def profile_repo(self) -> ProfileRepository:
        if callable(self._profile_repo_source):
            return self._profile_repo_source()
        return self._profile_repo_source

    @property
    def settings_repo(self) -> SettingsRepository:
        if callable(self._settings_repo_source):
            return self._settings_repo_source()
        return self._settings_repo_source

    def translate(
        self,
        text: str,
        from_lang: str = "auto",
        to_lang: str = "vi",
        game_id: Optional[str] = None
    ) -> str:
        """Xử lý yêu cầu dịch một đoạn văn bản thời gian thực từ game Unity."""
        if not text or not text.strip():
            return text

        # 1. Xác định profile của game đang chạy
        active_profile = None
        with self._lock:
            if game_id:
                if hasattr(self.profile_repo, "get_snapshot"):
                    active_profile = self.profile_repo.get_snapshot(game_id)
                if not active_profile:
                    active_profile = self.profile_repo.get_by_id(game_id)

            if not active_profile:
                for g_id, dep in self.active_deployers.items():
                    target_id = getattr(dep, "current_game_id", None) or g_id
                    if hasattr(self.profile_repo, "get_snapshot"):
                        active_profile = self.profile_repo.get_snapshot(target_id)
                    if not active_profile:
                        active_profile = self.profile_repo.get_by_id(target_id)
                    if active_profile:
                        break

        source_lang = from_lang or (active_profile.input_lang if active_profile else "auto") or "auto"
        target_lang = to_lang or (active_profile.output_lang if active_profile else "vi") or "vi"

        # 2. Kiểm tra Glossary riêng của game TRƯỚC TIÊN (Game Glossary Priority)
        if active_profile and hasattr(active_profile, "glossary") and isinstance(active_profile.glossary, dict):
            glossary_val = active_profile.glossary.get(text)

            if not glossary_val:
                cache_valid = (
                    hasattr(active_profile, "_lower_glossary") and
                    getattr(active_profile, "_last_glossary_id", None) == id(active_profile.glossary) and
                    getattr(active_profile, "_last_glossary_len", -1) == len(active_profile.glossary)
                )
                if not cache_valid:
                    try:
                        active_profile._lower_glossary = {k.lower(): v for k, v in active_profile.glossary.items() if isinstance(k, str)}
                        active_profile._last_glossary_id = id(active_profile.glossary)
                        active_profile._last_glossary_len = len(active_profile.glossary)
                    except RuntimeError:
                        pass

                if hasattr(active_profile, "_lower_glossary"):
                    glossary_val = active_profile._lower_glossary.get(text.lower())

            if glossary_val and isinstance(glossary_val, str) and glossary_val.strip():
                try:
                    gl_repo = self._get_game_lines_repo()
                    gl_repo.insert_or_ignore(
                        game_id=active_profile.id,
                        original=text,
                        translated=glossary_val,
                        category="glossary",
                        source_file="Unity_Runtime [Glossary]"
                    )
                except Exception as ge:
                    logger.debug(f"Failed to record unity runtime glossary line in game_lines: {ge}")
                return glossary_val

        # 3. Kiểm tra Cache toàn cục (O(1))
        cache = TranslationCache()
        cached = cache.get(source_lang, target_lang, text, category="dialogue")
        if not cached:
            cached = cache.get(source_lang, target_lang, text, category="default")
        if cached:
            if active_profile:
                try:
                    gl_repo = self._get_game_lines_repo()
                    gl_repo.insert_or_ignore(
                        game_id=active_profile.id,
                        original=text,
                        translated=cached,
                        category="dialogue",
                        source_file="Unity_Runtime [Cache]"
                    )
                except Exception as ge:
                    logger.debug(f"Failed to record unity runtime cached line in game_lines: {ge}")
            return cached

        # 4. Xác định Translator phù hợp
        translator_id = (getattr(active_profile, "translator", "google") if active_profile else "google") or "google"
        translator = None
        settings = self.settings_repo.load()

        if translator_id in ("gemini", "deepseek", "openai", "claude", "kimi", "custom_llm"):
            from atm.core.translation.translators import LLMTranslator
            api_key = getattr(settings, f"{translator_id}_api_key", "")
            base_url = getattr(settings, f"{translator_id}_base_url", "")
            model = getattr(settings, f"{translator_id}_model", "")
            glossary = getattr(active_profile, "glossary", {}) if active_profile else {}
            translator = LLMTranslator(
                provider=translator_id,
                api_key=api_key,
                base_url=base_url,
                model=model,
                glossary=glossary
            )
        elif translator_id == "deepl":
            from atm.core.translation.translators import DeepLTranslator
            translator = DeepLTranslator(api_key=settings.deepl_api_key)
        else:
            from atm.core.translation.translators import GoogleTranslator
            translator = GoogleTranslator()

        # 5. Dịch câu
        original_text = text
        glossary_maps = {}
        if translator_id not in ("gemini", "deepseek", "openai", "claude", "kimi", "custom_llm") and active_profile and getattr(active_profile, "glossary", None):
            try:
                from atm.core.translation.pipeline import protect_glossary_terms, restore_glossary_terms
                text, glossary_maps = protect_glossary_terms(text, active_profile.glossary)
            except Exception as e:
                logger.debug(f"Failed to protect glossary terms: {e}")

        try:
            results = translator.translate_batch([text], target_lang, source_lang, category="dialogue", is_realtime=True)
            if results and results[0]:
                translated = results[0]
                if glossary_maps:
                    try:
                        from atm.core.translation.pipeline import restore_glossary_terms
                        translated = restore_glossary_terms(translated, glossary_maps)
                    except Exception as e:
                        logger.debug(f"Failed to restore glossary terms: {e}")

                cache.set(source_lang, target_lang, original_text, translated, category="dialogue")
                if active_profile:
                    try:
                        gl_repo = self._get_game_lines_repo()
                        gl_repo.insert_or_ignore(
                            game_id=active_profile.id,
                            original=original_text,
                            translated=translated,
                            category="dialogue",
                            source_file=f"Unity_Runtime [{translator_id}]"
                        )
                    except Exception as ge:
                        logger.debug(f"Failed to record unity runtime line in game_lines: {ge}")
                return translated
        except Exception as e:
            logger.error(f"Error translating unity text '{original_text[:30]}...': {e}")

        # 6. Fallback sang Google Translator nếu LLM/DeepL thất bại
        if translator_id != "google":
            try:
                from atm.core.translation.translators import GoogleTranslator
                fb_text = text
                fb_glossary_maps = glossary_maps
                if not fb_glossary_maps and active_profile and getattr(active_profile, "glossary", None):
                    try:
                        from atm.core.translation.pipeline import protect_glossary_terms
                        fb_text, fb_glossary_maps = protect_glossary_terms(original_text, active_profile.glossary)
                    except Exception as e:
                        logger.debug(f"Failed to protect glossary terms on fallback: {e}")

                fb = GoogleTranslator()
                fb_res = fb.translate_batch([fb_text], target_lang, source_lang, category="dialogue", is_realtime=True)
                if fb_res and fb_res[0]:
                    translated = fb_res[0]
                    if fb_glossary_maps:
                        try:
                            from atm.core.translation.pipeline import restore_glossary_terms
                            translated = restore_glossary_terms(translated, fb_glossary_maps)
                        except Exception as e:
                            logger.debug(f"Failed to restore glossary terms: {e}")
                    cache.set(source_lang, target_lang, original_text, translated, category="dialogue")
                    if active_profile:
                        try:
                            gl_repo = self._get_game_lines_repo()
                            gl_repo.insert_or_ignore(
                                game_id=active_profile.id,
                                original=original_text,
                                translated=translated,
                                category="dialogue",
                                source_file=f"Unity_Runtime [{translator_id}_fallback_to_google]"
                            )
                        except Exception as ge:
                            logger.debug(f"Failed to record unity runtime fallback line in game_lines: {ge}")
                    return translated
            except Exception:
                pass

        return original_text
