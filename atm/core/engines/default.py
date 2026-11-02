import os
from typing import Dict, Any, List, Optional

from atm.config.schema import GameProfile
from atm.core.engines.protocol import EngineCapabilities, EngineDefinition


class DefaultEngineStrategy(EngineDefinition):
    """Fallback engine strategy for unrecognized game engines."""

    def __init__(self, name: str = "Unknown"):
        self.name = name

    @property
    def capabilities(self) -> EngineCapabilities:
        return EngineCapabilities(
            is_realtime_hook=False,
            supports_offline=False,
            supports_sync=False,
            supports_play_vanilla=True
        )

    def get_destination_dir(self, profile: GameProfile, game_dir: str) -> str:
        return game_dir

    def prepare_deployment(self, profile: GameProfile, payload_dir: str, game_dir: str) -> List[str]:
        return []

    def uninstall_translation(self, profile: GameProfile, game_dir: str) -> None:
        pass

    def clean_injection(self, profile: GameProfile, game_dir: str) -> None:
        pass

    def sync_data(self, profile: GameProfile, game_dir: str, to_lang: str) -> int:
        return 0

    def sync_workspace(self, profile: GameProfile, settings: Optional[Any] = None) -> Dict[str, Any]:
        return {"status": "error", "error": f"Workspace sync not supported for engine {self.name}"}

    def inject_translation(self, profile: GameProfile, game_dir: str, **kwargs) -> Dict[str, Any]:
        return {"status": "error", "error": f"Injection not supported for engine {self.name}"}

    def get_stats(self, profile: GameProfile, game_dir: str) -> Dict[str, Any]:
        return {"total_lines": 0, "translated_lines": 0, "progress_percent": 0.0}

    def prepare_launch(self, profile: GameProfile, game_dir: str, vanilla: bool = False) -> None:
        pass

    def validate_environment(self, profile: GameProfile, game_dir: str) -> Optional[Dict[str, Any]]:
        return None

    def get_payload_dir(self, base_dir: str, engine_name: str, profile: Optional[GameProfile] = None) -> str:
        return ""

    def get_core_files(self, profile: GameProfile, game_dir: str) -> List[str]:
        return []

    def install_persistent(self, profile: GameProfile, payload_dir: str, game_dir: str, lines_dict: Optional[Dict[str, str]] = None) -> Any:
        return None

    def uninstall_persistent(self, profile: GameProfile, game_dir: str) -> bool:
        return False
