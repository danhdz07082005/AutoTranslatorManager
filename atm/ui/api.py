import os
from typing import Optional, Dict, Any, List

from atm.storage.repositories.profile_repository import ProfileRepository
from atm.storage.repositories.settings_repository import SettingsRepository
from atm.storage.repositories.job_repository import JobRepository
from atm.core.jobs.manager import JobManager
from atm.core.deployment.game_deployer import GameDeployer
from atm.core.events.event_bus import EventBus, SystemEvents
from atm.utils.logger import get_logger

from atm.services.ai_config_service import (
    AiConfigService,
    SUPPORTED_LANGUAGES,
    detect_key_mismatch,
    detect_model_mismatch,
    validate_api_key,
)
from atm.services.glossary_service import GlossaryService
from atm.services.data_service import DataMaintenanceService
from atm.services.editor_service import GameEditorService
from atm.services.game_service import GameLifecycleService

logger = get_logger(__name__, "api.log")

class BackendApi:
    """
    API Facade chuẩn Clean Architecture & SOLID:
    Đóng vai trò Gateway điều phối mỏng (Thin Orchestrator), ủy quyền nghiệp vụ
    cho các Domain Services chuyên trách (SRP), đồng thời bảo toàn 100% API contract.
    """
    def __init__(self, event_bus: Optional[EventBus] = None):
        self.event_bus = event_bus or EventBus()
        self.profile_repo = ProfileRepository()
        self.settings_repo = SettingsRepository()
        self.job_repo = JobRepository()
        self.job_manager = JobManager(max_workers=4)
        from atm.storage.repositories.sqlite_game_lines import SQLiteGameLinesRepository
        from atm.storage.repositories.translation_repository import TRANSLATIONS_DIR
        self.game_lines_repo = SQLiteGameLinesRepository(os.path.join(TRANSLATIONS_DIR, "translation_cache.db"))

        # Domain Services
        self.ai_service = AiConfigService(api=self, settings_repo=self.settings_repo)
        self.glossary_service = GlossaryService(api=self, profile_repo=self.profile_repo)
        self.data_service = DataMaintenanceService(api=self, profile_repo=self.profile_repo, settings_repo=self.settings_repo)
        self.editor_service = GameEditorService(api=self, profile_repo=self.profile_repo)
        self.game_service = GameLifecycleService(
            api=self,
            profile_repo=self.profile_repo,
            settings_repo=self.settings_repo,
            job_repo=self.job_repo,
            job_manager=self.job_manager,
            event_bus=self.event_bus,
            data_service=self.data_service
        )
        self.clearing_games: set[str] = set()

        self._recover_jobs()

    # --- Properties backward-compatible with legacy tests ---
    @property
    def active_deployers(self):
        return self.game_service.active_deployers

    @property
    def translation_status(self):
        return self.game_service.translation_status

    @property
    def translation_threads(self):
        return self.game_service.translation_threads

    @property
    def cancel_flags(self):
        return self.game_service.cancel_flags

    @property
    def _lock(self):
        return self.game_service._lock

    @property
    def _fingerprint_cache(self):
        return self.game_service._fingerprint_cache

    @property
    def deployer(self):
        return GameDeployer(event_bus=self.event_bus)

    def _recover_jobs(self):
        try:
            self.job_repo.recover_interrupted_jobs()
            self.job_manager.interrupt_running_jobs()
        except Exception as e:
            logger.error(f"Failed to recover jobs: {e}")

    def is_idle(self) -> bool:
        return self.game_service.is_idle()

    def _get_game_lines_repo(self):
        return self.game_lines_repo

    def _revert_game_directory(self, profile, game_dir: str):
        return self.game_service._revert_game_directory(profile, game_dir)

    def _calculate_fingerprint(self, profile) -> str:
        return self.game_service._calculate_fingerprint(profile)

    def _compute_fingerprint_raw(self, profile) -> str:
        return self.game_service._compute_fingerprint_raw(profile)

    def _invalidate_fingerprint_cache(self, game_id: str):
        return self.game_service._invalidate_fingerprint_cache(game_id)

    # --- AI & Settings Service Endpoints ---
    def get_languages(self) -> Dict[str, str]:
        return self.ai_service.get_languages()

    def get_settings(self) -> Dict[str, Any]:
        return self.ai_service.get_settings()

    def update_settings(self, **kwargs) -> Dict[str, Any]:
        return self.ai_service.update_settings(**kwargs)

    def detect_key_mismatch(self, provider: str, api_key: str):
        return self.ai_service.detect_key_mismatch(provider, api_key)

    def detect_model_mismatch(self, provider: str, model: str):
        return self.ai_service.detect_model_mismatch(provider, model)

    def validate_api_key(self, provider: str, api_key: str):
        return self.ai_service.validate_api_key(provider, api_key)

    def test_ai_connection(self, provider: str, api_key: Optional[str] = None, model: Optional[str] = None, base_url: Optional[str] = None) -> Dict[str, Any]:
        return self.ai_service.test_ai_connection(provider, api_key, model, base_url)

    def fetch_available_models(self, provider: str, api_key: Optional[str] = None, base_url: Optional[str] = None) -> Dict[str, Any]:
        return self.ai_service.fetch_available_models(provider, api_key, base_url)

    # --- Game Lifecycle Service Endpoints ---
    def get_games(self) -> Dict[str, Any]:
        return self.game_service.get_games()

    def add_game(self) -> Dict[str, Any]:
        return self.game_service.add_game()

    def update_game_settings(self, game_id: str, input_lang=None, output_lang=None, translator=None, glossary=None) -> Dict[str, Any]:
        return self.game_service.update_game_settings(game_id, input_lang, output_lang, translator, glossary)

    def start_game(self, game_id: str, auto_launch: bool = True) -> Dict[str, Any]:
        with self._lock:
            if game_id in self.clearing_games:
                return {"status": "error", "error": "Game data is being cleared. Please wait.", "code": "toast.game_clearing"}
        return self.game_service.start_game(game_id, auto_launch)

    def stop_game(self, game_id: str) -> Dict[str, Any]:
        return self.game_service.stop_game(game_id)

    def play_game(self, game_id: str, vanilla: bool = False) -> Dict[str, Any]:
        return self.game_service.play_game(game_id, vanilla)

    def sync_game(self, game_id: str) -> Dict[str, Any]:
        return self.game_service.sync_game(game_id)

    def self_heal_game(self, game_id: str) -> Dict[str, Any]:
        return self.game_service.self_heal_game(game_id)

    def install_persistent_mod(self, game_id: str) -> Dict[str, Any]:
        return self.game_service.install_persistent_mod(game_id)

    def uninstall_persistent_mod(self, game_id: str) -> Dict[str, Any]:
        return self.game_service.uninstall_persistent_mod(game_id)

    def get_delete_info(self, game_id: str) -> Dict[str, Any]:
        return self.game_service.get_delete_info(game_id)

    def delete_game(self, game_id: str, purge_data: bool = False) -> Dict[str, Any]:
        return self.game_service.delete_game(game_id, purge_data)

    def fix_game_unicode_path(self, game_id: str) -> Dict[str, Any]:
        res = self.game_service.fix_game_unicode_path(game_id)
        if res.get("status") == "success":
            p = self.profile_repo.get_by_id(game_id)
            if p:
                p.steam_checked = False
                self.profile_repo.save(p)
        return res

    def get_translation_status(self, game_id: str) -> Dict[str, Any]:
        return self.game_service.get_translation_status(game_id)

    def translate_unity_text(self, text: str, from_lang: str = "auto", to_lang: str = "vi", game_id: Optional[str] = None) -> str:
        return self.game_service.translate_unity_text(text, from_lang, to_lang, game_id)

    # --- Glossary Service Endpoints ---
    def export_glossary(self, game_id: str, format_type: str = 'csv') -> Dict[str, Any]:
        return self.glossary_service.export_glossary(game_id, format_type)

    def preview_glossary_import(self, game_id: str, content: str, format_type: str, base64_content: str = "") -> Dict[str, Any]:
        return self.glossary_service.preview_glossary_import(game_id, content, format_type, base64_content)

    def apply_glossary_import(self, game_id: str, parsed_data: list, strategy: str = 'merge') -> Dict[str, Any]:
        return self.glossary_service.apply_glossary_import(game_id, parsed_data, strategy)

    def delete_glossary_term(self, game_id: str, term: str) -> Dict[str, Any]:
        return self.glossary_service.delete_glossary_term(game_id, term)

    def delete_glossary_terms(self, game_id: str, terms: list) -> Dict[str, Any]:
        return self.glossary_service.delete_glossary_terms(game_id, terms)

    # --- Game Editor & QA Service Endpoints ---
    def get_game_translations(self, game_id: str, page: int = 1, limit: int = 50, query: Optional[str] = None) -> Dict[str, Any]:
        return self.editor_service.get_game_translations(game_id, page, limit, query)

    def update_game_translation(self, game_id: str, item_id: int, translated: str, expected_version: int) -> Dict[str, Any]:
        return self.editor_service.update_game_translation(game_id, item_id, translated, expected_version)

    def batch_update_game_translations(self, game_id: str, items: list) -> Dict[str, Any]:
        return self.editor_service.batch_update_game_translations(game_id, items)

    def review_qa(self, entries: list) -> Dict[str, Any]:
        return self.editor_service.review_qa(entries)

    # --- Data Maintenance Service Endpoints ---
    def get_data_stats(self) -> Dict[str, Any]:
        return self.data_service.get_data_stats()

    def search_cache(self, q: str, page: int, limit: int) -> Dict[str, Any]:
        return self.data_service.search_cache(q, page, limit)

    def update_cache_entry(self, game_id: str, key: str, value: str) -> Dict[str, Any]:
        return self.data_service.update_cache_entry(game_id, key, value)

    def get_translation_memory_suggestions(self, game_id: str, text: str, category: str = "unknown") -> Dict[str, Any]:
        return self.data_service.get_translation_memory_suggestions(game_id, text, category)

    def clear_global_cache(self, keep_count: Optional[int] = None) -> Dict[str, Any]:
        return self.data_service.clear_global_cache(keep_count)

    def clear_global_memory(self) -> Dict[str, Any]:
        return self.data_service.clear_global_memory()

    def clear_game_lines(self, game_id: str, keep_count: int = 0, delete_from_cache: bool = True) -> Dict[str, Any]:
        return self.data_service.clear_game_lines(game_id, keep_count, delete_from_cache)

    def clear_game_full(self, game_id: str) -> Dict[str, Any]:
        with self._lock:
            # 1. Dọn dẹp deployer không hoạt động (idle/dead) nếu có
            if game_id in self.active_deployers:
                deployer = self.active_deployers[game_id]
                if not getattr(deployer, "is_deploying", False) and getattr(deployer, "monitor", None) and not deployer.monitor.is_monitoring:
                    del self.active_deployers[game_id]

            # 2. Kiểm tra trạng thái đang dịch hoặc đang chạy với khóa mutex
            is_offline_running = (game_id in self.translation_status and not self.translation_status[game_id].get("done", True))
            is_unity_running = (game_id in self.active_deployers)
            
            if is_offline_running or is_unity_running:
                return {
                    "status": "error",
                    "error": "Cannot clear data while game is active or translating. Stop it first.",
                    "code": "toast.clear_running_error"
                }
            self.clearing_games.add(game_id)
            
        try:
            return self.data_service.clear_game_full(game_id, is_translating=False)
        finally:
            with self._lock:
                self.clearing_games.discard(game_id)

    def open_data_folder(self) -> Dict[str, Any]:
        return self.data_service.open_data_folder()

    # --- Job Endpoints ---
    def get_job_status(self, job_id: str) -> Optional[Dict[str, Any]]:
        job = self.job_manager.get_job(job_id)
        if job:
            return {"status": "success", "job": job.to_dict()}
        archived = self.job_repo.load(job_id) or self.job_repo.get_by_game_id(job_id)
        if archived:
            return {"status": "success", "job": archived.to_contract_dict()}
        return None

    def cancel_job(self, job_id: str) -> Dict[str, Any]:
        success = self.job_manager.cancel_job(job_id)
        if not success:
            return {"status": "error", "error": "Job not found or cannot be cancelled"}
        return {"status": "success"}

    # --- System / Process Elevation Endpoints ---
    def is_admin(self) -> Dict[str, Any]:
        from atm.core.platform.diagnostics import is_current_process_admin
        return {"is_admin": is_current_process_admin()}

    def restart_as_admin(self) -> Dict[str, Any]:
        port = getattr(self, "server_port", None)
        from atm.core.platform.diagnostics import restart_as_admin
        return restart_as_admin(target_port=port)

    # --- [PAYWALL HOOK 2/3] License & Quota Endpoints ---
    def get_license_status(self) -> Dict[str, Any]:
        return self.game_service.license_service.get_status()

    def activate_license(self, key: str) -> Dict[str, Any]:
        return self.game_service.license_service.activate_key(key)


