import os
import shutil
import re
import json
from typing import Dict, Any, List, Optional
from pathlib import Path

from atm.config.schema import GameProfile
from atm.core.engines.font_injector import FontInjector
from atm.core.engines.protocol import EngineCapabilities, EngineDefinition
from atm.core.engines.default import DefaultEngineStrategy
from atm.utils.logger import get_logger

logger = get_logger(__name__, "rpgmaker_engine.log")


class RPGMakerEngineStrategy(DefaultEngineStrategy):
    """Strategy for RPG Maker MV, MZ, XP, VX, VX Ace engines."""

    def __init__(self, name: str = "RPG Maker"):
        self.name = name

    @property
    def capabilities(self) -> EngineCapabilities:
        return EngineCapabilities(
            is_realtime_hook=False,
            supports_offline=True,
            supports_sync=False,
            supports_play_vanilla=True
        )

    def get_destination_dir(self, profile: GameProfile, game_dir: str) -> str:
        return game_dir

    def prepare_deployment(self, profile: GameProfile, payload_dir: str, game_dir: str) -> List[str]:
        return []

    def clean_injection(self, profile: GameProfile, game_dir: str) -> None:
        """RPG Maker offline translation is persistent. No cleanup required on game exit."""
        pass

    def uninstall_translation(self, profile: GameProfile, game_dir: str) -> None:
        """Completely remove translation and restore vanilla game files (called on Game Delete)."""
        if not game_dir or not os.path.isdir(game_dir):
            return

        g_path = Path(game_dir)

        # 1. Transactional rollback: Restore any data*_backup or data*-backup folders
        for backup_dir in g_path.glob("**/data*[-_]backup"):
            if not backup_dir.is_dir():
                continue
            suffix = "_backup" if backup_dir.name.endswith("_backup") else "-backup"
            target_name = backup_dir.name[:-len(suffix)]
            target_dir = backup_dir.parent / target_name
            try:
                # Safely restore all original files from backup into target directory
                if target_dir.is_dir():
                    for src_item in backup_dir.rglob("*"):
                        if src_item.is_file():
                            rel_path = src_item.relative_to(backup_dir)
                            dest_item = target_dir / rel_path
                            dest_item.parent.mkdir(parents=True, exist_ok=True)
                            shutil.copy2(src_item, dest_item)
                else:
                    shutil.copytree(backup_dir, target_dir)

                # Only delete backup directory once restore has succeeded completely
                shutil.rmtree(backup_dir)
                logger.info(f"[Uninstall] Successfully restored original data from {backup_dir} to {target_dir}")
            except Exception as e:
                logger.error(f"[Uninstall] Failed to restore backup {backup_dir}: {e}", exc_info=True)

        # 2. Remove overlay files from all data* folders
        for data_dir in g_path.glob("**/data*"):
            if not data_dir.is_dir() or data_dir.name.endswith(("_backup", "-backup")):
                continue
            for overlay_name in ("translation_overlay.json", "ATM_Overlay.json"):
                overlay_file = data_dir / overlay_name
                if overlay_file.is_file():
                    try:
                        overlay_file.unlink()
                        logger.info(f"[Uninstall] Removed overlay {overlay_file}")
                    except Exception:
                        pass

        # 3. Remove ATM_Overlay.js plugin files
        for plugin_file in g_path.glob("**/js/plugins/ATM_Overlay.js"):
            if plugin_file.is_file():
                try:
                    plugin_file.unlink()
                except Exception:
                    pass

        # 4. Unpatch plugins.js
        for plugins_js in g_path.glob("**/js/plugins.js"):
            if plugins_js.is_file():
                backup_file = plugins_js.parent / f"{plugins_js.name}.atm_backup"
                if backup_file.is_file():
                    try:
                        shutil.copy2(backup_file, plugins_js)
                        backup_file.unlink()
                        logger.info(f"[Uninstall] Successfully restored plugins.js from {backup_file}")
                        continue
                    except Exception as be:
                        logger.warning(f"Failed to restore plugins.js backup: {be}")
                try:
                    p_content = plugins_js.read_text(encoding="utf-8-sig")
                    marker = "/*:\n * @plugindesc AutoTranslatorManager display overlay"
                    if marker in p_content:
                        clean_content = p_content.split(marker)[0].rstrip()
                        plugins_js.write_text(clean_content, encoding="utf-8-sig")
                        logger.info(f"[Uninstall] Successfully removed appended ATM_Overlay code from {plugins_js}")
                    elif "ATM_Overlay" in p_content:
                        match = re.search(r'(?s)var\s+\$plugins\s*=\s*(\[.*\])\s*;', p_content)
                        if match:
                            plugins_arr = json.loads(match.group(1))
                            clean_arr = [x for x in plugins_arr if x.get("name") != "ATM_Overlay"]
                            new_content = p_content[:match.start(1)] + json.dumps(clean_arr, indent=0, ensure_ascii=False) + p_content[match.end(1):]
                            plugins_js.write_text(new_content, encoding="utf-8-sig")
                            logger.info(f"[Uninstall] Successfully removed ATM_Overlay JSON object from {plugins_js}")
                except Exception as pe:
                    logger.error(f"[Uninstall] Failed to unpatch {plugins_js}: {pe}")

        # 5. Revert injected Unicode fonts
        FontInjector.revert_rpgmaker(game_dir)

    def sync_data(self, profile: GameProfile, game_dir: str, to_lang: str) -> int:
        return 0

    def get_translator(self, settings: Optional[Any] = None):
        from atm.core.translation.rpgmaker_translator import RPGMakerTranslator
        return RPGMakerTranslator(settings=settings)

    def sync_workspace(self, profile: GameProfile, settings: Optional[Any] = None) -> Dict[str, Any]:
        translator = self.get_translator(settings=settings)
        return translator.sync_workspace(profile)

    def inject_translation(self, profile: GameProfile, game_dir: str, **kwargs) -> Dict[str, Any]:
        translator = self.get_translator(settings=kwargs.get("settings"))
        return translator.sync_workspace(profile)

    def get_stats(self, profile: GameProfile, game_dir: str) -> Dict[str, Any]:
        translator = self.get_translator()
        return translator.get_stats(profile)

    def prepare_launch(self, profile: GameProfile, game_dir: str, vanilla: bool = False) -> None:
        """RPG Maker Safety Guard: ensure missing ATM_Overlay.js doesn't cause game crash."""
        if not game_dir or not os.path.isdir(game_dir):
            return

        g_path = Path(game_dir)

        # 1. Auto-heal plugins.js if ATM_Overlay.js was removed
        for plugins_js in g_path.glob("**/js/plugins.js"):
            if plugins_js.is_file():
                plugin_file = plugins_js.parent / "plugins" / "ATM_Overlay.js"
                if not plugin_file.exists():
                    try:
                        pjs_content = plugins_js.read_text(encoding="utf-8-sig")
                        if "ATM_Overlay" in pjs_content:
                            logger.warning(f"Detected dangling ATM_Overlay reference in {plugins_js} without plugin file. Healing...")
                            marker = "/*:\n * @plugindesc AutoTranslatorManager display overlay"
                            if marker in pjs_content:
                                clean_content = pjs_content.split(marker)[0].rstrip()
                                plugins_js.write_text(clean_content, encoding="utf-8-sig")
                            else:
                                match = re.search(r'(?s)var\s+\$plugins\s*=\s*(\[.*\])\s*;', pjs_content)
                                if match:
                                    plugins_arr = json.loads(match.group(1))
                                    clean_arr = [x for x in plugins_arr if x.get("name") != "ATM_Overlay"]
                                    new_content = pjs_content[:match.start(1)] + json.dumps(clean_arr, indent=0, ensure_ascii=False) + pjs_content[match.end(1):]
                                    plugins_js.write_text(new_content, encoding="utf-8-sig")
                    except Exception as e:
                        logger.error(f"Failed to auto-heal plugins.js before launch: {e}")

        # 2. Ensure translation_overlay.json is mirrored across all data* folders if present
        source_overlay = next(
            (p for p in g_path.glob("**/data*/translation_overlay.json") if p.is_file() and not p.parent.name.endswith(("_backup", "-backup"))),
            None
        )
        if source_overlay:
            for data_dir in g_path.glob("**/data*"):
                if not data_dir.is_dir() or data_dir.name.endswith(("_backup", "-backup")):
                    continue
                target_overlay = data_dir / "translation_overlay.json"
                if not target_overlay.is_file():
                    try:
                        shutil.copy2(source_overlay, target_overlay)
                        logger.info(f"Mirrored overlay to {target_overlay} on launch")
                    except Exception as e:
                        logger.warning(f"Could not mirror overlay to {target_overlay}: {e}")

        # 3. Automated Unicode Font Injector (Phase 4)
        if not vanilla:
            FontInjector.inject_rpgmaker(game_dir)
        else:
            FontInjector.revert_rpgmaker(game_dir)

    def validate_environment(self, profile: GameProfile, game_dir: str) -> Optional[Dict[str, Any]]:
        return None

    def get_payload_dir(self, base_dir: str, engine_name: str, profile: Optional[GameProfile] = None) -> str:
        return ""

    def get_core_files(self, profile: GameProfile, game_dir: str) -> List[str]:
        core_files = []
        if os.path.isdir(game_dir):
            www_data = os.path.join(game_dir, "www", "data", "System.json")
            data_system = os.path.join(game_dir, "data", "System.json")
            rgss_arch = os.path.join(game_dir, "Game.rgss3a")
            if os.path.exists(www_data):
                core_files.append(www_data)
            elif os.path.exists(data_system):
                core_files.append(data_system)
            elif os.path.exists(rgss_arch):
                core_files.append(rgss_arch)
        return core_files
