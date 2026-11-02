import os
import shutil
import threading

from typing import List, Optional
from atm.core.events.event_bus import EventBus, SystemEvents
from atm.core.deployment.process_monitor import ProcessMonitor
from atm.core.platform.contracts import SteamProcessState
from atm.storage.repositories.settings_repository import SettingsRepository
from atm.utils.file_system import copy_payload, cleanup_items, atomic_write
from atm.utils.logger import get_logger
from atm.config.schema import GameProfile
from atm.core.engines.registry import EngineRegistry

logger = get_logger(__name__, "deploy.log")

class GameDeployer:
    """Xử lý sao chép/deploy payload vào thư mục game."""
    def __init__(self, event_bus: Optional[EventBus] = None) -> None:
        self.event_bus = event_bus or EventBus()
        self.monitor = ProcessMonitor()
        self._deployed_items: List[str] = []
        self.is_deploying = False
        self.current_game_id = None
        self._config_backup_file: Optional[str] = None
        self._created_config_file: Optional[str] = None
        self.current_profile: Optional[GameProfile] = None
        self.engine_handler = None
        self._cleanup_lock = threading.Lock()
        self._has_cleaned_up = False

    def deploy_and_launch(self, profile: GameProfile, payload_dir: str) -> None:
        with self._cleanup_lock:
            self._has_cleaned_up = False
        self.is_deploying = True
        self.current_profile = profile
        self.current_game_id = profile.id
        self.current_output_lang = getattr(profile, 'output_lang', 'vi') or 'vi'
        try:
            game_dir = os.path.dirname(profile.exe_path)
            self.current_game_dir = game_dir
            logger.info(f"Preparing deployment for {profile.game_name} at {game_dir}")
            self.event_bus.publish(SystemEvents.GAME_STARTING, profile)

            engine_handler = EngineRegistry.get_engine(profile.engine)
            self.engine_handler = engine_handler

            if payload_dir:
                if not os.path.exists(payload_dir):
                    logger.error(f"Payload directory not found: {payload_dir}")
                    self.event_bus.publish(SystemEvents.ERROR_OCCURRED, "Payload not found!")
                    return
                dest_dir = engine_handler.get_destination_dir(profile, game_dir)
                copy_res = copy_payload(payload_dir, dest_dir)
                self._deployed_items = copy_res.copied_items
                if not copy_res.success:
                    err_text = str(copy_res.error or "")
                    logger.error(f"Failed to copy payload: {err_text}")
                    cleanup_items(self._deployed_items)
                    self._deployed_items = []
                    self.is_deploying = False
                    if self.monitor:
                        self.monitor.is_monitoring = False

                    if "WinError 5" in err_text or "Access is denied" in err_text or "PermissionError" in err_text or "permission" in err_text.lower():
                        raise RuntimeError(
                            f"Permission Denied (WinError 5): Cannot copy BepInEx into protected folder '{dest_dir}'. "
                            f"Please run AutoTranslatorManager as Administrator (Run as Administrator) to translate Steam games in Program Files."
                        )
                    else:
                        raise RuntimeError(f"Failed to copy payload to game directory: {err_text}")
            else:
                self._deployed_items = []
            
            info_file = os.path.join(game_dir, "ATM_IS_RUNNING.txt")
            try:
                msg = "==== AUTO TRANSLATOR MANAGER ====\nLauncher dang chay...\n"
                atomic_write(info_file, msg)
                self._deployed_items.append(info_file)
            except Exception:
                pass

            extra_items = engine_handler.prepare_deployment(profile, payload_dir, game_dir)
            if extra_items:
                self._deployed_items.extend(extra_items)
    
            # Save transient manifest for ungraceful crash recovery
            transient_manifest = os.path.join(game_dir, "atm_transient_manifest.json")
            try:
                import json
                with open(transient_manifest, "w", encoding="utf-8") as f:
                    json.dump({"deployed_items": self._deployed_items}, f, indent=2)
                self._deployed_items.append(transient_manifest)
            except Exception:
                pass

            self.event_bus.publish(SystemEvents.DEPLOYMENT_FINISHED, self._deployed_items)
    
            steam_app_id = getattr(profile, "steam_app_id", None)
            logger.info(f"Launching game: {profile.exe_path} (Steam AppID: {steam_app_id})")
            success = self.monitor.start_and_monitor(
                exe_path=profile.exe_path,
                cwd=game_dir,
                on_exit_callback=self._on_game_exited,
                app_id=steam_app_id,
            )
            if success:
                logger.info("Game launched successfully. Monitoring...")
            else:
                logger.error("Failed to launch game. Cleanup triggered early.")
                error_msg = self.monitor.last_error or "Unknown error"
                if "User cancelled Administrator elevation" in error_msg:
                    raise RuntimeError("Yêu cầu cấp quyền Administrator đã bị hủy.")
                elif "WinError 740" in error_msg:
                    raise RuntimeError("Game requires Administrator privileges (WinError 740). Please restart ATM as Administrator.")
                else:
                    raise RuntimeError(f"Failed to launch game: {error_msg}")
        finally:
            self.is_deploying = False

    def _on_game_exited(self) -> None:
        with self._cleanup_lock:
            if self._has_cleaned_up:
                return
            self._has_cleaned_up = True

        self.event_bus.publish(SystemEvents.GAME_EXITED)
        logger.info("Starting cleanup and log sync process...")

        # Notify UI if launch timed out or failed
        monitor_state = getattr(self.monitor, "state", None)
        if monitor_state == SteamProcessState.LAUNCH_TIMEOUT:
            logger.warning(f"Game launch timed out for {getattr(self, 'current_game_id', 'unknown')}")
            self.event_bus.publish(SystemEvents.ERROR_OCCURRED, {
                "game_id": getattr(self, 'current_game_id', 'unknown'),
                "error_code": "toast.steam_launch_timeout",
                "error_details": "Launch timeout (60s)"
            })
        elif monitor_state == SteamProcessState.FAILED:
            logger.warning(f"Game launch failed for {getattr(self, 'current_game_id', 'unknown')}")
            self.event_bus.publish(SystemEvents.ERROR_OCCURRED, {
                "game_id": getattr(self, 'current_game_id', 'unknown'),
                "error_code": "translation.failed",
                "error_details": getattr(self.monitor, "last_error", None) or "Launch failed"
            })
        
        to_lang = getattr(self, 'current_output_lang', 'vi') or 'vi'
        profile = getattr(self, 'current_profile', None)
        if hasattr(self, 'current_game_dir') and self.current_game_dir:
            engine_handler = getattr(self, 'engine_handler', None)
            if not engine_handler and profile:
                engine_handler = EngineRegistry.get_engine(profile.engine)
            elif not engine_handler:
                engine_handler = EngineRegistry.get_engine("Unity")

            if not profile:
                profile = GameProfile(id=getattr(self, 'current_game_id', 'unknown') or 'unknown', game_name="", exe_path="")

            try:
                engine_handler.sync_data(profile, self.current_game_dir, to_lang)
            except Exception as e:
                logger.error(f"Failed to sync runtime data for {profile.id}: {e}")

            # If persistent mod is active, preserve all deployed files
            if getattr(profile, "persistent_mod", False):
                logger.info(f"Persistent mod enabled for {profile.id}. Preserving deployed files on exit.")
                self._deployed_items.clear()
                self.event_bus.publish(SystemEvents.CLEANUP_FINISHED)
                return

            try:
                engine_handler.clean_injection(profile, self.current_game_dir)
            except Exception as e:
                logger.error(f"Failed to clean engine injection: {e}")
                self.event_bus.publish(SystemEvents.ERROR_OCCURRED, {
                    "game_id": getattr(self, 'current_game_id', 'unknown'),
                    "error_code": "error.cleanup_permission_denied",
                    "error_details": str(e)
                })

        cleanup_items(self._deployed_items)
        self._deployed_items.clear()
        self.event_bus.publish(SystemEvents.CLEANUP_FINISHED)
        logger.info("Cleanup complete. Game directory is pristine.")

    @staticmethod
    def recover_orphaned_transient_deployments(game_dir: str) -> bool:
        """
        Scans for leftover atm_transient_manifest.json from previous ungraceful crashes/shutdowns
        and cleans up any orphaned deployed files.
        """
        if not game_dir or not os.path.isdir(game_dir):
            return False
        transient_manifest = os.path.join(game_dir, "atm_transient_manifest.json")
        if not os.path.isfile(transient_manifest):
            return False
        try:
            import json
            with open(transient_manifest, "r", encoding="utf-8") as f:
                data = json.load(f)
            items = data.get("deployed_items", [])
            cleanup_items(items)
            if os.path.exists(transient_manifest):
                os.remove(transient_manifest)
            logger.info(f"Successfully recovered and cleaned orphaned transient deployment in {game_dir}")
            return True
        except Exception as e:
            logger.warning(f"Failed to recover orphaned transient manifest in {game_dir}: {e}")
            return False


