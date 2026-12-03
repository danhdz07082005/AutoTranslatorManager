import os
import uuid
import threading
import time
import json
from datetime import datetime, timezone
from typing import Optional, Dict, Any, List

from atm.storage.repositories.profile_repository import ProfileRepository
from atm.storage.repositories.settings_repository import SettingsRepository
from atm.storage.repositories.job_repository import JobRepository, TranslationJob
from atm.storage.repositories.sqlite_game_lines import SQLiteGameLinesRepository
from atm.storage.repositories.translation_repository import TranslationRepository
from atm.config.schema import GameProfile
from atm.core.detectors.game_detector import GameDetector
from atm.utils.logger import get_logger
from atm.core.translation.translators import RateLimitError
from atm.core.jobs.manager import JobManager, JobStatus
from atm.core.deployment.game_deployer import GameDeployer
from atm.core.deployment.process_monitor import ProcessMonitor
from atm.core.engines.registry import EngineRegistry
from atm.core.events.event_bus import EventBus, SystemEvents
from atm.core.platform.steam import SteamIntegration
from atm.core.platform.diagnostics import is_current_process_admin, is_game_requiring_admin
from atm.utils.security import is_valid_id
from atm.services.unity_gateway import UnityRealtimeGateway
from atm.services.license_service import LicenseService, UNITY_MIN_LINES_COMPLETED

logger = get_logger(__name__, "game_service.log")

class GameLifecycleService:
    """
    Service quản lý toàn bộ vòng đời game: khởi chạy, dừng, chơi game, đồng bộ,
    cài/gỡ Mod vĩnh viễn, tự phục hồi bản dịch và xóa game.
    """
    def __init__(
        self,
        api=None,
        profile_repo: Optional[ProfileRepository] = None,
        settings_repo: Optional[SettingsRepository] = None,
        job_repo: Optional[JobRepository] = None,
        job_manager: Optional[JobManager] = None,
        event_bus: Optional[EventBus] = None,
        data_service=None
    ):
        self.api = api
        self._profile_repo = profile_repo or ProfileRepository()
        self._settings_repo = settings_repo or SettingsRepository()
        self._job_repo = job_repo or JobRepository()
        self._event_bus = event_bus or EventBus()
        self._job_manager = job_manager or JobManager(max_workers=4)
        self.data_service = data_service
        self.license_service = LicenseService()
        self.base_dir = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

        self.active_deployers: Dict[str, GameDeployer] = {}
        self.translation_status: Dict[str, Dict[str, Any]] = {}
        self.translation_threads: Dict[str, threading.Thread] = {}
        self.cancel_flags: Dict[str, bool] = {}
        self._lock = threading.RLock()
        self._fingerprint_cache: Dict[str, tuple[str, float]] = {}

        self._subscribe_events()
        self.unity_gateway = UnityRealtimeGateway(
            profile_repo=lambda: self.profile_repo,
            settings_repo=lambda: self.settings_repo,
            game_lines_repo_getter=self._get_game_lines_repo,
            active_deployers_ref=self.active_deployers,
            lock=self._lock
        )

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

    @property
    def job_repo(self) -> JobRepository:
        if self.api is not None and hasattr(self.api, "job_repo"):
            return self.api.job_repo
        return self._job_repo

    @property
    def job_manager(self) -> JobManager:
        if self.api is not None and hasattr(self.api, "job_manager"):
            return self.api.job_manager
        return self._job_manager

    @property
    def event_bus(self) -> EventBus:
        if self.api is not None and hasattr(self.api, "event_bus"):
            return self.api.event_bus
        return self._event_bus

    def _subscribe_events(self):
        def on_error(data):
            if data and isinstance(data, dict) and "game_id" in data:
                g_id = data["game_id"]
                err_code = data.get("error_code", "translation.failed")
                err_details = data.get("error_details", data.get("error", "Unknown error"))
                with self._lock:
                    if g_id not in self.translation_status:
                        self.translation_status[g_id] = {}
                    self.translation_status[g_id].update({
                        "done": True,
                        "error": True,
                        "code": err_code,
                        "params": {"details": err_details}
                    })
        self.event_bus.subscribe(SystemEvents.ERROR_OCCURRED, on_error)

    def _get_game_dir(self, profile) -> str:
        if not profile:
            return ""
        if getattr(profile, "path", None) and os.path.isdir(profile.path):
            return profile.path
        if getattr(profile, "exe_path", None):
            return os.path.dirname(profile.exe_path)
        return ""

    def _get_game_lines_repo(self) -> SQLiteGameLinesRepository:
        if self.api is not None and hasattr(self.api, "_get_game_lines_repo"):
            return self.api._get_game_lines_repo()
        from atm.storage.repositories.translation_repository import TRANSLATIONS_DIR
        return SQLiteGameLinesRepository(os.path.join(TRANSLATIONS_DIR, "translation_cache.db"))

    def is_idle(self) -> bool:
        with self._lock:
            for job in list(self.job_manager.jobs.values()):
                if job.status in ("running", "queued"):
                    return False
            for status in self.translation_status.values():
                if not status.get("done", True):
                    return False
            for deployer in self.active_deployers.values():
                if getattr(deployer, "is_deploying", False) or deployer.monitor.is_monitoring:
                    return False
            for t in self.translation_threads.values():
                if t and t.is_alive():
                    return False
            for job in getattr(self.job_manager, "jobs", {}).values():
                if getattr(job, "status", None) in ("queued", "running"):
                    return False
            return True

    def get_games(self) -> Dict[str, Any]:
        profiles = self.profile_repo.get_all()
        result = []
        for p in profiles:
            if getattr(p, 'is_deleted', False):
                continue
            p_dict = p.model_dump()
            p_dict.pop('glossary', None)

            # Lazy resolve Steam AppID if not yet resolved
            needs_steam_scan = (
                not getattr(p, "steam_checked", False)
                and getattr(p, "steam_app_id", None) is None
                and bool(getattr(p, "exe_path", None))
            )
            if needs_steam_scan:
                try:
                    game_dir = os.path.dirname(p.exe_path)
                    if os.path.isdir(game_dir):
                        steam_meta = SteamIntegration.resolve_game(game_dir)
                        if steam_meta and steam_meta.app_id:
                            p.steam_app_id = steam_meta.app_id
                        p.steam_checked = True
                        self.profile_repo.save(p)
                        if p.steam_app_id:
                            p_dict["steam_app_id"] = p.steam_app_id
                except Exception as scan_err:
                    logger.warning(f"Temporary error resolving Steam for {p.game_name}: {scan_err}")

            job = self.job_repo.load(p.id)
            if job:
                if job.status == JobStatus.INTERRUPTED or (job.status in ("failed", "error") and job.message_code == "INTERRUPTED_BY_RESTART"):
                    p_dict["runtime_state"] = "INTERRUPTED"
                elif job.status in (JobStatus.COMPLETED, "completed"):
                    p_dict["runtime_state"] = "COMPLETE"
                else:
                    p_dict["runtime_state"] = "READY"
            else:
                p_dict["runtime_state"] = "READY"
            
            is_monitoring = False
            with self._lock:
                if p.id in self.translation_status:
                    live_status = self.translation_status[p.id]
                    if not live_status.get("done", True):
                        p_dict["runtime_state"] = "TRANSLATING"
                        
                if p.id in self.active_deployers:
                    deployer = self.active_deployers[p.id]
                    if getattr(deployer, "is_deploying", False) or deployer.monitor.is_monitoring:
                        p_dict["runtime_state"] = "TRANSLATING"
                        is_monitoring = True
            
            if is_monitoring:
                try:
                    gl_repo = self._get_game_lines_repo()
                    p_dict["runtime_lines"] = gl_repo.count_by_game(p.id)
                except Exception:
                    p_dict["runtime_lines"] = 0
                
            engine_handler = EngineRegistry.get_engine(p.engine)
            if p_dict["runtime_state"] == "COMPLETE":
                if not engine_handler.capabilities.supports_offline:
                    p_dict["runtime_state"] = "READY"
                else:
                    try:
                        game_dir = os.path.dirname(p.exe_path)
                        marker_path = os.path.join(game_dir, '.atm_translated')
                        if not os.path.exists(marker_path):
                            p_dict["runtime_state"] = "READY"
                        else:
                            with open(marker_path, 'r', encoding='utf-8') as f:
                                marker_data = json.load(f)
                            expected_fingerprint = self._calculate_fingerprint(p)
                            if marker_data.get("game_fingerprint") != expected_fingerprint:
                                p_dict["runtime_state"] = "READY"
                            elif marker_data.get("source_language") != p.input_lang or marker_data.get("target_language") != p.output_lang:
                                p_dict["runtime_state"] = "READY"
                    except Exception as e:
                        logger.warning(f"Failed to check marker for {p.id}: {e}")
                    
            if job:
                p_dict["runtime_progress"] = job.progress
                p_dict["runtime_total"] = job.total

            caps = engine_handler.capabilities.to_dict()
            p_dict["capabilities"] = caps
            p_dict["is_realtime_hook"] = engine_handler.capabilities.is_realtime_hook
            result.append(p_dict)
        return {"games": result}

    def add_game(self) -> Dict[str, Any]:
        try:
            import tkinter as tk
            from tkinter import filedialog
            root = tk.Tk()
            try:
                root.withdraw()
                root.attributes('-topmost', True)
                file_path = filedialog.askopenfilename(
                    title="Select game executable (.exe)",
                    filetypes=[("Executable Files", "*.exe"), ("All files", "*.*")]
                )
            finally:
                root.destroy()
        except Exception as e:
            logger.error(f"File dialog error: {e}")
            return {"status": "error", "error": str(e)}

        if file_path:
            existing_profiles = self.profile_repo.get_all()
            for existing in existing_profiles:
                if existing.exe_path and os.path.normpath(existing.exe_path) == os.path.normpath(file_path):
                    if getattr(existing, 'is_deleted', False):
                        existing.is_deleted = False
                        self.profile_repo.save(existing)
                        return {"status": "success", "game": existing.model_dump()}
                    logger.warning(f"Game already exists: {file_path}")
                    return {"status": "error", "error": "Game already exists in the system!", "code": "toast.duplicate_game"}

            game_name = os.path.basename(os.path.dirname(file_path))
            if not game_name:
                game_name = os.path.splitext(os.path.basename(file_path))[0]

            engine = GameDetector.detect_engine(file_path)

            steam_app_id = None
            try:
                steam_meta = SteamIntegration.resolve_game(os.path.dirname(file_path))
                if steam_meta:
                    steam_app_id = steam_meta.app_id
            except Exception as e:
                logger.warning(f"Could not resolve Steam AppID for {file_path}: {e}")

            profile = GameProfile(
                id=str(uuid.uuid4()),
                game_name=game_name,
                exe_path=file_path,
                engine=engine,
                translator="google",
                input_lang="auto",
                output_lang=self.settings_repo.load().ui_language or "vi",
                steam_app_id=steam_app_id
            )

            self.profile_repo.save(profile)
            logger.info(f"Added game profile: {profile.game_name} [{profile.id}]")
            return {"status": "success", "game": profile.model_dump()}

        return {"status": "cancelled"}

    def update_game_settings(self, game_id: str, input_lang=None, output_lang=None, translator=None, glossary=None) -> Dict[str, Any]:
        if not is_valid_id(game_id):
            return {"status": "error", "error": "Invalid game_id", "code": "error.invalid_input"}
        profile = self.profile_repo.get_by_id(game_id)
        if not profile:
            return {"status": "error", "error": "Game not found", "code": "error.game_not_found"}
        effective_output_lang = output_lang if output_lang is not None else profile.output_lang
        if not effective_output_lang:
            return {"status": "error", "error": "Target language not configured (output_lang).", "code": "error.target_lang_missing"}

        if input_lang is not None:
            profile.input_lang = input_lang
        if output_lang is not None:
            profile.output_lang = output_lang
        if translator is not None:
            profile.translator = translator
        if glossary is not None:
            profile.glossary = glossary
        self.profile_repo.save(profile)
        logger.info(f"Updated settings for {profile.game_name}: {input_lang} -> {output_lang}, engine: {translator}")
        return {"status": "success"}

    def start_game(self, game_id: str, auto_launch: bool = True) -> Dict[str, Any]:
        if not is_valid_id(game_id):
            return {"status": "error", "error": "Invalid game_id", "code": "error.invalid_input"}
        profile = self.profile_repo.get_by_id(game_id)
        if not profile:
            return {"status": "error", "error": "Game profile not found", "code": "error.game_not_found"}
        if not profile.output_lang:
            return {"status": "error", "error": "Please select target language (output_lang) before starting translation.", "code": "error.target_lang_missing"}

        # [PAYWALL HOOK 1/3] Gatekeeper from the 4th new game onwards
        paywall = self.license_service.check_can_start(game_id, getattr(profile, "exe_path", None))
        if paywall:
            return paywall

        translator_id = (getattr(profile, "translator", "google") or "google").lower()
        if translator_id in ("gemini", "deepseek", "openai", "claude", "kimi", "deepl"):
            settings = self.settings_repo.load()
            key_attr = f"{translator_id}_api_key"
            api_key = getattr(settings, key_attr, "")
            if not api_key:
                provider_display = {
                    "gemini": "Google Gemini",
                    "deepseek": "DeepSeek",
                    "openai": "OpenAI",
                    "claude": "Anthropic Claude",
                    "kimi": "Kimi Moonshot",
                    "deepl": "DeepL",
                }.get(translator_id, translator_id.upper())
                return {
                    "status": "error",
                    "error": f"API Key for {provider_display} is not configured. Please configure it in AI Hub (Settings) before starting.",
                    "code": "toast.no_ai_key",
                    "params": {"provider": provider_display}
                }

        # Nạp glossary của game vào TranslationMemory
        if getattr(profile, "glossary", None):
            try:
                from atm.core.translation.translation_memory import TranslationMemory
                items = [{"source_text": k, "translated_text": v} for k, v in profile.glossary.items() if k and v]
                if items:
                    TranslationMemory().batch_remember(
                        items,
                        source_lang=profile.input_lang or "auto",
                        target_lang=profile.output_lang or "vi",
                        category="glossary",
                        source="user",
                        confidence="confirmed",
                    )
            except Exception as e:
                logger.warning(f"Failed to sync glossary to TranslationMemory on start_game: {e}")

        engine_handler = EngineRegistry.get_engine(profile.engine)
        
        # Check if the game binary strictly requires Administrator privileges
        if profile.exe_path and is_game_requiring_admin(profile.exe_path) and not is_current_process_admin():
            logger.info(f"Game {profile.game_name} ({profile.exe_path}) requires Administrator privileges, but ATM is running as standard user.")
            return {
                "status": "admin_required",
                "code": "games.admin_required_msg",
                "message": "Game yêu cầu quyền Administrator để hoạt động. Bạn có muốn khởi động lại ATM với quyền Administrator không?"
            }

        if engine_handler.capabilities.supports_offline:
            if ProcessMonitor.is_game_running(profile.exe_path):
                logger.warning(f"Cannot start offline translation for {profile.game_name}: game is already running.")
                return {
                    "status": "busy",
                    "error": f"Game '{profile.game_name}' is currently running. Please close the game before starting offline translation.",
                    "code": "toast.game_running_close_first",
                    "params": {"game": profile.game_name}
                }
            if self.job_manager.is_job_running(game_id, "translation"):
                with self._lock:
                    is_cancelled_old = self.cancel_flags.get(game_id, False)
                if is_cancelled_old:
                    logger.info(f"Waiting for previously cancelled translation job of {game_id} to terminate...")
                    self.job_manager.wait_for_game_jobs(game_id, timeout=5.0)
                    if self.job_manager.is_job_running(game_id, "translation"):
                        logger.warning(f"Previous translation job for {game_id} did not terminate within timeout.")
                        return {"status": "busy", "message": "Previous translation is still shutting down, please wait a moment.", "code": "toast.game_busy"}
                else:
                    return {"status": "translating", "message": "Already translating"}

        with self._lock:
            if game_id in self.active_deployers:
                dep = self.active_deployers[game_id]
                if not getattr(dep, "is_deploying", False) and not dep.monitor.is_monitoring:
                    del self.active_deployers[game_id]
                    
            if game_id in self.translation_status and not self.translation_status[game_id].get("done", True):
                return {"status": "translating", "message": "Already translating"}
            if game_id in self.active_deployers:
                return {"status": "translating", "message": "Already translating"}

        if engine_handler.capabilities.supports_offline:
            with self._lock:
                self.translation_status[game_id] = {
                    "progress": 0, 
                    "total": 100, 
                    "code": "translation.preparing", 
                    "params": {"engine": profile.engine},
                    "done": False,
                    "error": False
                }
                self.cancel_flags[game_id] = False
            
            def run_offline_translate(**kwargs):
                cancel_token = kwargs.get('cancel_token')
                job = kwargs.get('job')
                translator = engine_handler.get_translator()
                
                def progress_cb(current, total, code, params=None):
                    is_err = code in ("translation.failed", "translation.rate_limited")
                    is_done = (current >= total) or is_err
                    status_str = "failed" if is_err else ("completed" if is_done else "running")
                    with self._lock:
                        self.translation_status[game_id] = {
                            "status": status_str,
                            "progress": current, 
                            "total": total, 
                            "code": code,
                            "params": params or {},
                            "done": is_done,
                            "error": is_err
                        }
                    if job:
                        job.update_progress(current=current, total=total, message=code, code=code, params=params)
                    if current % 10 == 0 or is_done:
                        self.job_repo.save(TranslationJob(
                            game_id=game_id,
                            status=status_str,
                            progress=current,
                            total=total,
                            message_code=code,
                            code=code,
                            params=params or {}
                        ))
                
                def is_cancelled():
                    with self._lock:
                        if cancel_token and cancel_token.is_set():
                            return True
                        return self.cancel_flags.get(game_id, False)

                try:
                    success = translator.translate_game(profile, progress_callback=progress_cb, is_cancelled=is_cancelled)
                    if is_cancelled():
                        with self._lock:
                            self.translation_status[game_id] = {
                                "status": "cancelled",
                                "progress": 0, "total": 1, 
                                "code": "translation.cancelled", 
                                "params": {},
                                "done": True, 
                                "error": True
                            }
                        self.job_repo.save(TranslationJob(game_id=game_id, status="cancelled", message_code="translation.cancelled", code="translation.cancelled", error_details="Cancelled by user"))
                        return

                    if success:
                        with self._lock:
                            self.translation_status[game_id]["status"] = "completed"
                            self.translation_status[game_id]["done"] = True
                            self.translation_status[game_id]["code"] = "translation.success"
                            self.translation_status[game_id]["params"] = {}
                        self.job_repo.save(TranslationJob(game_id=game_id, status="completed", message_code="translation.success", code="translation.success"))
                        self.license_service.mark_game_completed(game_id, getattr(profile, "exe_path", None))
                        
                        self._invalidate_fingerprint_cache(game_id)
                        
                        game_dir = self._get_game_dir(profile)
                        if game_dir and os.path.isdir(game_dir):
                            marker_path = os.path.join(game_dir, '.atm_translated')
                            try:
                                with open(marker_path, 'w', encoding='utf-8') as f:
                                    json.dump({
                                        "version": 1,
                                        "translation_id": game_id,
                                        "game_fingerprint": self._calculate_fingerprint(profile),
                                        "source_language": profile.input_lang,
                                        "target_language": profile.output_lang,
                                        "completed_at": datetime.now(timezone.utc).isoformat()
                                    }, f, indent=2)
                            except Exception as me:
                                logger.warning(f"Could not write .atm_translated marker: {me}")

                        if auto_launch:
                            if not ProcessMonitor.is_game_running(profile.exe_path):
                                deployer = GameDeployer(event_bus=self.event_bus)
                                with self._lock:
                                    self.active_deployers[game_id] = deployer
                                try:
                                    deployer.deploy_and_launch(profile, None)
                                except Exception as e:
                                    logger.error(f"Failed to auto-launch {game_id}: {e}")
                                    if self.event_bus:
                                        self.event_bus.publish("game:launch_failed", {"game_id": game_id, "error": str(e)})
                            else:
                                logger.info(f"Skipping auto-launch for {game_id}: game is already running.")
                    else:
                        with self._lock:
                            self.translation_status[game_id] = {
                                "status": "failed",
                                "progress": 0, "total": 1, 
                                "code": "translation.failed", 
                                "params": {},
                                "done": True, 
                                "error": True
                            }
                        self.job_repo.save(TranslationJob(game_id=game_id, status="failed", message_code="translation.failed", code="translation.failed"))
                        
                except RateLimitError:
                    logger.warning(f"{profile.engine} translation paused due to rate limit.")
                    with self._lock:
                        self.translation_status[game_id] = {
                            "status": "paused",
                            "progress": 0, "total": 1, 
                            "code": "translation.rate_limited", 
                            "params": {},
                            "details": "API rate limited (HTTP 429). Paused.",
                            "done": True, 
                            "error": True,
                            "error_code": "RATE_LIMITED"
                        }
                    self.job_repo.save(TranslationJob(game_id=game_id, status="paused", message_code="translation.rate_limited", code="translation.rate_limited", error_details="HTTP 429"))
                    return

                except Exception as e:
                    logger.error(f"{profile.engine} translate error: {e}")
                    with self._lock:
                        self.translation_status[game_id] = {
                            "status": "failed",
                            "progress": 0, "total": 1, 
                            "code": "translation.error", 
                            "params": {},
                            "details": str(e),
                            "done": True, 
                            "error": True
                        }
                    self.job_repo.save(TranslationJob(game_id=game_id, status="failed", message_code="translation.error", code="translation.error", error_details=str(e)))

            self.job_manager.submit_job("translation", game_id, run_offline_translate)
            return {"status": "translating"}
            
        if engine_handler.capabilities.is_realtime_hook:
            folder_path = self._get_game_dir(profile)
            env_err = engine_handler.validate_environment(profile, folder_path)
            if env_err:
                return env_err
            payload_dir = engine_handler.get_payload_dir(self.base_dir, profile.engine, profile=profile)
        else:
            return {"status": "error", "error": "Unsupported engine: " + profile.engine, "code": "error.engine_not_supported"}

        deployer = GameDeployer(event_bus=self.event_bus)
        with self._lock:
            self.active_deployers[game_id] = deployer
        
        def _run_unity_deploy():
            try:
                deployer.deploy_and_launch(profile, payload_dir)
                if deployer.monitor and deployer.monitor.monitor_thread:
                    deployer.monitor.monitor_thread.join()
            except Exception as e:
                logger.error(f"Unity deployer crashed for {game_id}: {e}", exc_info=True)
                is_admin_req = "WinError 740" in str(e) or "Administrator privileges" in str(e)
                with self._lock:
                    self.translation_status[game_id] = {
                        "progress": 0, "total": 1,
                        "status": "admin_required" if is_admin_req else "failed",
                        "code": "games.admin_required_msg" if is_admin_req else "translation.failed",
                        "params": {"error": str(e)},
                        "done": True, "error": True
                    }
            finally:
                with self._lock:
                    if self.active_deployers.get(game_id) == deployer:
                        self.active_deployers.pop(game_id, None)
                self._record_realtime_completion_if_eligible(game_id, profile)
                self._invalidate_fingerprint_cache(game_id)

        t = threading.Thread(target=_run_unity_deploy, daemon=True)
        t.start()
        return {"status": "success"}

    def translate_unity_text(self, text: str, from_lang: str = "auto", to_lang: str = "vi", game_id: Optional[str] = None) -> str:
        """Local Gateway endpoint xử lý yêu cầu dịch thời gian thực từ XUnity CustomTranslate."""
        return self.unity_gateway.translate(text, from_lang, to_lang, game_id)

    def get_translation_status(self, game_id: str) -> Dict[str, Any]:
        with self._lock:
            if game_id in self.translation_status:
                res = self.translation_status[game_id].copy()
                if "status" not in res:
                    if res.get("error"):
                        res["status"] = "cancelled" if res.get("code") == "translation.cancelled" else "failed"
                    elif res.get("done"):
                        res["status"] = "completed"
                    else:
                        res["status"] = "running"
                return res
                
            if game_id in self.active_deployers:
                deployer = self.active_deployers[game_id]
                if getattr(deployer, "is_deploying", False) or deployer.monitor.is_monitoring:
                    count = 0
                    try:
                        gl_repo = self._get_game_lines_repo()
                        count = gl_repo.count_by_game(game_id)
                    except Exception:
                        pass
                    return {
                        "status": "running",
                        "progress": 50,
                        "total": 100,
                        "code": "translation.realtime_running",
                        "translated_lines": count,
                        "done": False,
                        "error": False
                    }
                else:
                    del self.active_deployers[game_id]
                    self._record_realtime_completion_if_eligible(game_id)
                    return {
                        "status": "completed",
                        "progress": 100,
                        "total": 100,
                        "code": "translation.realtime_finished",
                        "done": True,
                        "error": False
                    }
                    
        return {"status": "completed", "done": True, "error": False, "code": "translation.not_running"}

    def stop_game(self, game_id: str) -> Dict[str, Any]:
        with self._lock:
            if game_id in self.translation_status and not self.translation_status[game_id].get("done"):
                self.cancel_flags[game_id] = True
                for job in list(self.job_manager.jobs.values()):
                    if job.game_id == game_id and job.status in ("running", "queued"):
                        self.job_manager.cancel_job(job.job_id)
                logger.info(f"Cancelled translation for: {game_id}")
                
            if game_id in self.active_deployers:
                deployer = self.active_deployers[game_id]
                deployer.monitor.stop()
                del self.active_deployers[game_id]
                self._record_realtime_completion_if_eligible(game_id)
                logger.info(f"Stopped game: {game_id}")
        return {"status": "success"}

    def _record_realtime_completion_if_eligible(self, game_id: str, profile=None) -> None:
        try:
            gl_repo = self._get_game_lines_repo()
            if gl_repo.count_by_game(game_id) >= UNITY_MIN_LINES_COMPLETED:
                if profile is None:
                    profile = self.profile_repo.get_by_id(game_id)
                self.license_service.mark_game_completed(game_id, getattr(profile, "exe_path", None))
        except Exception as e:
            logger.debug(f"Failed checking realtime quota completion for {game_id}: {e}")

    def install_persistent_mod(self, game_id: str) -> Dict[str, Any]:
        if not is_valid_id(game_id):
            return {"status": "error", "error": "Invalid game_id", "code": "error.invalid_input"}
        profile = self.profile_repo.get_by_id(game_id)
        if not profile:
            return {"status": "error", "error": "Game not found", "code": "error.game_not_found"}

        game_dir = os.path.dirname(profile.exe_path)
        engine_handler = EngineRegistry.get_engine(profile.engine)
        if not getattr(engine_handler.capabilities, "supports_persistent_mod", False):
            return {"status": "error", "error": "Engine does not support persistent mod", "code": "error.unsupported_engine"}

        lines_dict = {}
        try:
            gl_repo = self._get_game_lines_repo()
            lines_dict = gl_repo.get_all_by_game(game_id)
        except Exception as e:
            logger.warning(f"Could not load stored lines for persistent mod install: {e}")

        payload_dir = engine_handler.get_payload_dir(self.base_dir, profile.engine, profile=profile)
        manifest = engine_handler.install_persistent(profile, payload_dir, game_dir, lines_dict)

        profile.persistent_mod = True
        self.profile_repo.save(profile)
        self.event_bus.publish(SystemEvents.GAMES_UPDATED, profile)

        return {"status": "success", "manifest": manifest.model_dump() if manifest else {}}

    def uninstall_persistent_mod(self, game_id: str) -> Dict[str, Any]:
        if not is_valid_id(game_id):
            return {"status": "error", "error": "Invalid game_id", "code": "error.invalid_input"}
        profile = self.profile_repo.get_by_id(game_id)
        if not profile:
            return {"status": "error", "error": "Game not found", "code": "error.game_not_found"}

        game_dir = os.path.dirname(profile.exe_path)
        engine_handler = EngineRegistry.get_engine(profile.engine)
        success = engine_handler.uninstall_persistent(profile, game_dir)

        profile.persistent_mod = False
        self.profile_repo.save(profile)
        self.event_bus.publish(SystemEvents.GAMES_UPDATED, profile)

        return {"status": "success" if success else "error"}

    def self_heal_game(self, game_id: str) -> Dict[str, Any]:
        if not is_valid_id(game_id):
            return {"status": "error", "error": "Invalid game_id", "code": "error.invalid_input"}
        profile = self.profile_repo.get_by_id(game_id)
        if not profile:
            return {"status": "error", "error": "Game not found", "code": "error.game_not_found"}

        engine_handler = EngineRegistry.get_engine(profile.engine)
        try:
            res = engine_handler.sync_workspace(profile)
            return {"status": "success", "result": res}
        except Exception as e:
            logger.error(f"Self-heal failed for {game_id}: {e}")
            return {"status": "error", "error": str(e)}

    def sync_game(self, game_id: str) -> Dict[str, Any]:
        if not is_valid_id(game_id):
            return {"status": "error", "error": "Invalid game_id", "code": "error.invalid_input"}
        profile = self.profile_repo.get_by_id(game_id)
        if not profile:
            return {"status": "error", "error": "Game not found", "code": "error.game_not_found"}
        if not profile.output_lang:
            return {"status": "error", "error": "Target language not configured (output_lang).", "code": "error.target_lang_missing"}
            
        logger.info(f"Syncing translation data for game: {game_id}")
        
        if getattr(profile, "glossary", None):
            try:
                from atm.core.translation.translation_memory import TranslationMemory
                items = [{"source_text": k, "translated_text": v} for k, v in profile.glossary.items() if k and v]
                if items:
                    TranslationMemory().batch_remember(
                        items,
                        source_lang=profile.input_lang or "auto",
                        target_lang=profile.output_lang or "vi",
                        category="glossary",
                        source="user",
                        confidence="confirmed",
                    )
            except Exception as e:
                logger.warning(f"Failed to sync glossary to TranslationMemory on sync_game: {e}")
        
        engine_handler = EngineRegistry.get_engine(profile.engine)
        if engine_handler.capabilities.supports_offline:
            with self._lock:
                is_running = game_id in self.translation_status and not self.translation_status[game_id].get("done", True)
                if is_running:
                    self.cancel_flags[game_id] = True
            
            if is_running:
                logger.info(f"[Smart Sync] Stopping current offline thread for {game_id}...")
                for _ in range(50):
                    with self._lock:
                        if self.translation_status[game_id].get("done", True):
                            break
                    time.sleep(0.1)
                
                with self._lock:
                    is_done = self.translation_status.get(game_id, {}).get("done", True)
                if not is_done:
                    return {"status": "error", "error": "Timeout waiting for translation thread to stop."}
                
                self.job_manager.wait_for_game_jobs(game_id, timeout=5.0)
                
                with self._lock:
                    self.cancel_flags[game_id] = False
                start_fn = self.api.start_game if self.api else self.start_game
                res = start_fn(game_id, auto_launch=True)
                if res.get("status") == "error":
                    return res
                return {"status": "success", "message": "Smart re-scan triggered for offline engine.", "is_running": True}
            else:
                logger.info(f"[Smart Sync] Offline game {game_id} is stopped. Running fast workspace sync to disk...")
                try:
                    sync_result = engine_handler.sync_workspace(profile, settings=self.settings_repo.load())
                    if sync_result.get("status") == "error":
                        return sync_result
                    return {
                        "status": "success",
                        "message": "Đã đồng bộ dữ liệu dịch & thuật ngữ vào game thành công!",
                        "code": "workspace.sync_success",
                        "is_running": False,
                        "data": sync_result,
                    }
                except Exception as e:
                    logger.error(f"Failed to fast-sync offline game {game_id}: {e}", exc_info=True)
                    return {"status": "error", "error": f"Lỗi đồng bộ vào game: {str(e)}", "code": "error.sync_failed"}
                
        elif engine_handler.capabilities.is_realtime_hook:
            logger.info(f"[Smart Sync] Writing updated cache for {game_id}...")
            try:
                game_dir = self._get_game_dir(profile)
                return engine_handler.inject_translation(profile, game_dir)
            except Exception as e:
                logger.error(f"Failed to sync cache: {e}", exc_info=True)
                return {"status": "error", "error": f"Failed to write cache: {e}", "code": "error.sync_failed"}
        
        return {"status": "success", "message": "Glossary and Cache synced successfully", "code": "workspace.sync_success", "is_running": False}

    def play_game(self, game_id: str, vanilla: bool = False) -> Dict[str, Any]:
        if not is_valid_id(game_id):
            return {"status": "error", "error": "Invalid game_id", "code": "error.invalid_input"}
        profile = self.profile_repo.get_by_id(game_id)
        if not profile:
            return {"status": "error", "error": "Game profile not found", "code": "error.game_not_found"}

        with self._lock:
            is_running_deployer = (
                game_id in getattr(self, "active_deployers", {})
                and (
                    getattr(self.active_deployers[game_id], "is_deploying", False)
                    or getattr(self.active_deployers[game_id].monitor, "is_monitoring", False)
                )
            )
            is_running_offline = (
                game_id in getattr(self, "translation_status", {})
                and not self.translation_status[game_id].get("done", True)
            )
            is_running_job = self.job_manager.is_job_running(game_id, "translation")
            if is_running_offline or is_running_job or is_running_deployer:
                return {
                    "status": "error",
                    "error": "Game is currently translating. Please wait or stop translation before playing.",
                    "code": "toast.game_translating"
                }

        if not profile.exe_path or not os.path.isfile(profile.exe_path):
            return {
                "status": "error",
                "error": f"Executable not found: {profile.exe_path}",
                "code": "error.exe_not_found"
            }

        engine_handler = EngineRegistry.get_engine(profile.engine)
        if not vanilla and engine_handler.capabilities.is_realtime_hook:
            start_fn = self.api.start_game if self.api else self.start_game
            return start_fn(game_id, auto_launch=True)

        game_dir = self._get_game_dir(profile)
        if not vanilla and engine_handler.capabilities.supports_offline:
            if os.path.exists(os.path.join(game_dir, ".atm_translated")):
                try:
                    engine_handler.sync_workspace(profile, settings=self.settings_repo.load())
                except Exception as se:
                    logger.warning(f"Auto-sync before play_game failed for {game_id}: {se}")
        engine_handler.prepare_launch(profile, game_dir, vanilla)

        try:
            if getattr(profile, "steam_app_id", None) and not vanilla:
                from atm.core.platform.steam import SteamIntegration
                if SteamIntegration.launch_game(profile.steam_app_id):
                    return {"status": "success"}

            import subprocess
            popen_kwargs = {"cwd": game_dir, "close_fds": True}
            if os.name == 'nt':
                DETACHED_PROCESS = 0x00000008
                CREATE_NEW_PROCESS_GROUP = 0x00000200
                popen_kwargs["creationflags"] = DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP
            else:
                popen_kwargs["start_new_session"] = True
            subprocess.Popen([profile.exe_path], **popen_kwargs)
            return {"status": "success"}
        except OSError as e:
            if getattr(e, 'winerror', None) == 740 or "740" in str(e):
                logger.info(f"Executable requires elevation (WinError 740) in play_game. Launching via runas...")
                try:
                    if hasattr(os, 'startfile'):
                        os.startfile(profile.exe_path, "runas")
                    else:
                        import ctypes
                        ret = ctypes.windll.shell32.ShellExecuteW(None, "runas", profile.exe_path, None, game_dir, 1)
                        if ret <= 32:
                            raise OSError(f"ShellExecute failed with code {ret}")
                    return {"status": "success"}
                except OSError as uac_err:
                    if getattr(uac_err, 'winerror', None) == 1223:
                        return {"status": "error", "error": "User cancelled Administrator elevation", "code": "toast.uac_cancelled"}
                    return {"status": "error", "error": str(uac_err)}
            logger.error(f"Failed to play game {game_id}: {e}")
            return {"status": "error", "error": str(e)}
        except Exception as e:
            logger.error(f"Failed to play game {game_id}: {e}")
            return {"status": "error", "error": str(e)}

    def get_delete_info(self, game_id: str) -> Dict[str, Any]:
        if not is_valid_id(game_id):
            return {"status": "error", "error": "Invalid game_id", "code": "error.invalid_input"}
        profile = self.profile_repo.get_by_id(game_id)
        if not profile:
            return {"status": "error", "error": "Game not found"}
            
        size_bytes = 0
        try:
            from atm.storage.repositories.translation_repository import TRANSLATIONS_DIR
            db_path = os.path.join(TRANSLATIONS_DIR, "translation_cache.db")
            if os.path.exists(db_path):
                repo = self._get_game_lines_repo()
                import contextlib
                with contextlib.closing(repo._get_connection()) as conn:
                    cursor = conn.cursor()
                    cursor.execute("SELECT COUNT(*) FROM game_lines WHERE game_id = ?", (game_id,))
                    game_count = cursor.fetchone()[0] or 0
                    if game_count > 0:
                        cursor.execute("SELECT COUNT(*) FROM game_lines")
                        total_count = cursor.fetchone()[0] or 1
                        total_size = os.path.getsize(db_path)
                        wal_path = db_path + "-wal"
                        if os.path.exists(wal_path):
                            total_size += os.path.getsize(wal_path)
                        size_bytes += int((game_count / total_count) * total_size)
        except Exception as e:
            logger.debug(f"Error calculating DB size: {e}")
            
        try:
            repo = TranslationRepository()
            game_dir = repo.get_game_translation_dir(profile.game_name)
            if os.path.exists(game_dir):
                for dirpath, _, filenames in os.walk(game_dir):
                    for f in filenames:
                        fp = os.path.join(dirpath, f)
                        if not os.path.islink(fp):
                            size_bytes += os.path.getsize(fp)
        except Exception as e:
            logger.debug(f"Error calculating folder size: {e}")
            
        size_mb = size_bytes / (1024 * 1024)
        return {"status": "success", "size_mb": round(size_mb, 2)}

    def delete_game(self, game_id: str, purge_data: bool = False) -> Dict[str, Any]:
        if not is_valid_id(game_id):
            return {"status": "error", "error": "Invalid game_id", "code": "error.invalid_input"}
        try:
            with self._lock:
                if game_id in self.active_deployers:
                    dep = self.active_deployers[game_id]
                    if not getattr(dep, "is_deploying", False) and not dep.monitor.is_monitoring:
                        del self.active_deployers[game_id]
                
                is_running_job = self.job_manager.is_job_running(game_id)
                is_running_offline = (game_id in self.translation_status and not self.translation_status[game_id].get("done", True)) or is_running_job
                is_running_unity = game_id in self.active_deployers
                is_cancelled = self.cancel_flags.get(game_id, False)
            
            if is_running_offline and is_cancelled:
                logger.info(f"[Delete] Waiting for cancelled translation of {game_id} to terminate...")
                self.job_manager.wait_for_game_jobs(game_id, timeout=5.0)
                with self._lock:
                    is_running_offline = (game_id in self.translation_status and not self.translation_status[game_id].get("done", True)) or self.job_manager.is_job_running(game_id)

            if is_running_offline or is_running_unity:
                return {"status": "error", "error": "Game is currently running or translating. Please stop it before deleting.", "code": "toast.delete_running_error"}
            
            profile = self.profile_repo.get_by_id(game_id)
            game_dir = None
            if profile:
                if getattr(profile, "path", None) and os.path.isdir(profile.path):
                    game_dir = profile.path
                elif getattr(profile, "exe_path", None):
                    parent = os.path.dirname(profile.exe_path)
                    if os.path.isdir(parent):
                        game_dir = parent
            
            if game_dir and os.path.isdir(game_dir):
                marker_file = os.path.join(game_dir, ".atm_translated")
                if os.path.exists(marker_file):
                    try: os.remove(marker_file)
                    except Exception: pass
                    
            try:
                self._revert_game_directory(profile, game_dir)
            except Exception as revert_err:
                logger.error(f"Error reverting game directory for {game_id}: {revert_err}")

            if purge_data and self.data_service:
                try:
                    self.data_service.clear_game_full_internal(game_id, profile)
                except Exception as e:
                    logger.error(f"Error clearing full game data on delete: {e}")
            else:
                logger.info(f"Retaining translation data for {game_id} (purge_data=False).")

            try:
                self.job_repo.delete(game_id)
            except Exception: pass

            if purge_data:
                self.profile_repo.delete(game_id)
            elif profile:
                profile.is_deleted = True
                self.profile_repo.save(profile)

            logger.info(f"Deleted game: {game_id}")
            return {"status": "success"}
        except Exception as e:
            logger.error(f"Delete error: {e}")
            return {"status": "error", "error": str(e)}

    def _revert_game_directory(self, profile, game_dir: str):
        if not profile or not game_dir or not os.path.isdir(game_dir):
            return
        engine_handler = EngineRegistry.get_engine(getattr(profile, "engine", ""))
        if hasattr(engine_handler, "uninstall_translation"):
            engine_handler.uninstall_translation(profile, game_dir)
        else:
            engine_handler.clean_injection(profile, game_dir)

    def _calculate_fingerprint(self, profile) -> str:
        cache_key = profile.id
        now = time.time()
        
        with self._lock:
            if cache_key in self._fingerprint_cache:
                cached_fp, cached_at = self._fingerprint_cache[cache_key]
                if now - cached_at < 300:
                    return cached_fp

        fp = self._compute_fingerprint_raw(profile)
        with self._lock:
            self._fingerprint_cache[cache_key] = (fp, now)
        return fp

    def _invalidate_fingerprint_cache(self, game_id: str):
        with self._lock:
            self._fingerprint_cache.pop(game_id, None)

    def _compute_fingerprint_raw(self, profile) -> str:
        try:
            import hashlib
            game_dir = self._get_game_dir(profile)
            if not os.path.exists(game_dir):
                return "sha256:missing_dir"
                
            core_files = [profile.exe_path]
            engine_handler = EngineRegistry.get_engine(profile.engine)
            core_files.extend(engine_handler.get_core_files(profile, game_dir))

            fingerprint_data = ""
            for f in core_files:
                if os.path.exists(f):
                    stat = os.stat(f)
                    fingerprint_data += f"{os.path.basename(f)}:{stat.st_size}:{int(stat.st_mtime)};"
            
            return "sha256:" + hashlib.sha256(fingerprint_data.encode('utf-8')).hexdigest()
        except Exception as e:
            logger.error(f"Error calculating fingerprint: {e}")
            return "sha256:error"

    def fix_game_unicode_path(self, game_id: str) -> Dict[str, Any]:
        """Safely renames non-ASCII game folder and executable to ASCII for Unity Mono/BepInEx compatibility."""
        profile = self.profile_repo.get_by_id(game_id)
        if not profile:
            return {"status": "error", "error": "Game not found", "code": "error.game_not_found"}

        exe_path = profile.exe_path
        if not exe_path or not os.path.exists(exe_path):
            return {"status": "error", "error": "Game executable not found", "code": "error.game_not_found"}

        game_dir = os.path.dirname(exe_path)
        norm_path = os.path.normpath(game_dir).lower()
        is_official_steam = ("steamapps" in norm_path and "common" in norm_path)
        if is_official_steam:
            return {
                "status": "error",
                "error": "Game Steam không thể tự động đổi tên thư mục.",
                "code": "error.steam_unicode_path"
            }

        parent_dir = os.path.dirname(game_dir)
        folder_name = os.path.basename(game_dir)

        # Check if parent_dir contains non-ASCII
        if not all(ord(c) < 128 for c in parent_dir):
            return {
                "status": "error",
                "error": "Thư mục cha chứa ký tự non-ASCII. Vui lòng di chuyển thư mục game sang đường dẫn thuần ASCII (ví dụ: D:\\Games).",
                "code": "error.parent_dir_unicode"
            }

        # Generate safe ASCII folder name
        import re
        safe_name = re.sub(r'[^a-zA-Z0-9_\-]', '', folder_name).strip()
        if not safe_name:
            safe_name = f"Game_{profile.id[:8]}"
        else:
            safe_name = f"{safe_name}_{profile.id[:6]}"

        new_game_dir = os.path.join(parent_dir, safe_name)

        try:
            os.rename(game_dir, new_game_dir)
        except Exception as e:
            logger.error(f"Failed to rename directory from {game_dir} to {new_game_dir}: {e}")
            return {"status": "error", "error": f"Không thể đổi tên thư mục: {e}", "code": "games.auto_fix_error"}

        # Check executable name for non-ASCII
        exe_name = os.path.basename(exe_path)
        new_exe_name = exe_name
        if not all(ord(c) < 128 for c in exe_name):
            base_exe, ext = os.path.splitext(exe_name)
            safe_exe_base = re.sub(r'[^a-zA-Z0-9_\-]', '', base_exe).strip() or "Game"
            new_exe_name = f"{safe_exe_base}{ext}"
            old_exe_in_new = os.path.join(new_game_dir, exe_name)
            new_exe_in_new = os.path.join(new_game_dir, new_exe_name)
            try:
                os.rename(old_exe_in_new, new_exe_in_new)
            except Exception as e:
                logger.warning(f"Could not rename exe: {e}")
                new_exe_name = exe_name

            # Also rename Unity Data directory if it exists (<ExeName>_Data)
            old_data_dir = os.path.join(new_game_dir, f"{base_exe}_Data")
            new_data_dir = os.path.join(new_game_dir, f"{safe_exe_base}_Data")
            if os.path.isdir(old_data_dir) and old_data_dir != new_data_dir:
                try:
                    os.rename(old_data_dir, new_data_dir)
                    logger.info(f"Renamed Unity data folder from {old_data_dir} to {new_data_dir}")
                except Exception as e:
                    logger.warning(f"Could not rename Unity data folder: {e}")

        new_exe_path = os.path.join(new_game_dir, new_exe_name)
        profile.exe_path = new_exe_path
        self.profile_repo.save(profile)
        self._invalidate_fingerprint_cache(game_id)

        return {
            "status": "success",
            "message": "Đã đổi tên thư mục sang ký tự ASCII an toàn thành công.",
            "code": "games.auto_fix_success",
            "new_exe_path": new_exe_path
        }
