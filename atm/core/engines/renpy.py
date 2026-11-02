import os
import shutil
from typing import Dict, Any, List, Optional

from atm.config.schema import GameProfile
from atm.core.engines.protocol import EngineCapabilities, EngineDefinition
from atm.core.engines.default import DefaultEngineStrategy
from atm.utils.logger import get_logger

logger = get_logger(__name__, "renpy_engine.log")


class RenPyEngineStrategy(DefaultEngineStrategy):
    """Strategy for Ren'Py visual novel engine."""

    def __init__(self, name: str = "RenPy"):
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
        dest_dir = os.path.join(game_dir, "game")
        os.makedirs(dest_dir, exist_ok=True)
        return dest_dir

    def prepare_deployment(self, profile: GameProfile, payload_dir: str, game_dir: str) -> List[str]:
        """Clean junk old scripts from game/ folder."""
        dest_dir = os.path.join(game_dir, "game")
        os.makedirs(dest_dir, exist_ok=True)
        try:
            for junk in ["realtimetrans_old.rpy", "realtimetrans_old.rpyc", "transconfig_old.rpy", "transconfig_old.rpyc"]:
                junk_path = os.path.join(dest_dir, junk)
                if os.path.exists(junk_path):
                    os.remove(junk_path)
        except Exception as e:
            logger.warning(f"Failed to remove junk scripts in {dest_dir}: {e}")
        return []

    def clean_injection(self, profile: GameProfile, game_dir: str) -> None:
        """RenPy offline translation is persistent. No cleanup required on game exit."""
        pass

    def uninstall_translation(self, profile: GameProfile, game_dir: str) -> None:
        """Completely remove translation and restore vanilla game files (called on Game Delete)."""
        if not game_dir or not os.path.isdir(game_dir):
            return

        output_lang = getattr(profile, "output_lang", "vi") or "vi"
        game_sub = os.path.join(game_dir, "game")
        for d in [os.path.join(game_sub, "tl", output_lang), os.path.join(game_sub, "tl", f"atm_{output_lang}")]:
            if os.path.isdir(d):
                try:
                    shutil.rmtree(d)
                    logger.info(f"[Uninstall] Successfully removed RenPy tl folder: {d}")
                except Exception as e:
                    logger.error(f"[Uninstall] Failed to remove {d}: {e}")

        for f in ["atm_language_config.rpy", "atm_language_config.rpyc"]:
            fp = os.path.join(game_sub, f)
            if os.path.exists(fp):
                try:
                    os.remove(fp)
                except Exception:
                    pass

    def sync_data(self, profile: GameProfile, game_dir: str, to_lang: str) -> int:
        return 0

    def get_translator(self, settings: Optional[Any] = None):
        from atm.core.translation.renpy_translator import RenPyTranslator
        from atm.core.translation.cache_manager import TranslationCache
        from atm.core.translation.translation_memory import TranslationMemory
        return RenPyTranslator(settings=settings, cache=TranslationCache(), translation_memory=TranslationMemory())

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
        pass

    def validate_environment(self, profile: GameProfile, game_dir: str) -> Optional[Dict[str, Any]]:
        return None

    def get_payload_dir(self, base_dir: str, engine_name: str, profile: Optional[GameProfile] = None) -> str:
        return ""

    def get_core_files(self, profile: GameProfile, game_dir: str) -> List[str]:
        core_files = []
        renpy_game_dir = os.path.join(game_dir, "game")
        if os.path.isdir(renpy_game_dir):
            for item in os.listdir(renpy_game_dir):
                if item.endswith(".rpa"):
                    core_files.append(os.path.join(renpy_game_dir, item))
        return core_files
