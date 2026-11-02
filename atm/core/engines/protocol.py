from dataclasses import dataclass
from typing import Protocol, runtime_checkable, Dict, Any, List, Optional
from atm.config.schema import GameProfile

@dataclass(frozen=True)
class EngineCapabilities:
    """Describes capabilities of a game engine without hardcoding strings across the app."""
    is_realtime_hook: bool = False
    supports_offline: bool = False
    supports_sync: bool = False
    supports_play_vanilla: bool = True
    supports_persistent_mod: bool = False

    @property
    def realtime_hook(self) -> bool:
        return self.is_realtime_hook

    def to_dict(self) -> Dict[str, Any]:
        return {
            "realtime_hook": self.is_realtime_hook,
            "supports_offline": self.supports_offline,
            "supports_sync": self.supports_sync,
            "supports_play_vanilla": self.supports_play_vanilla,
            "supports_persistent_mod": self.supports_persistent_mod,
            "is_realtime_hook": self.is_realtime_hook,
        }

@runtime_checkable
class EngineDefinition(Protocol):
    """Protocol for game engine implementations."""
    name: str

    @property
    def capabilities(self) -> EngineCapabilities:
        ...

    def prepare_deployment(self, profile: GameProfile, payload_dir: str, game_dir: str) -> List[str]:
        """Prepare engine-specific files, configs, and pre-population before launching."""
        ...

    def clean_injection(self, profile: GameProfile, game_dir: str) -> None:
        """Remove engine-specific injections, temporary configs, or restore backups."""
        ...

    def uninstall_translation(self, profile: GameProfile, game_dir: str) -> None:
        """Completely remove translation and restore vanilla game files (called on Game Delete)."""
        ...

    def sync_data(self, profile: GameProfile, game_dir: str, to_lang: str) -> int:
        """Sync runtime translation logs/cache back into storage on game exit."""
        ...

    def inject_translation(self, profile: GameProfile, game_dir: str, **kwargs) -> Dict[str, Any]:
        """Apply/inject translations into the game directory."""
        ...

    def get_stats(self, profile: GameProfile, game_dir: str) -> Dict[str, Any]:
        """Retrieve translation progress and line statistics for the game."""
        ...

    def prepare_launch(self, profile: GameProfile, game_dir: str, vanilla: bool = False) -> None:
        """Any preparatory steps before game process is started."""
        ...

    def validate_environment(self, profile: GameProfile, game_dir: str) -> Optional[Dict[str, Any]]:
        """Validate game directory constraints (e.g. non-ASCII path checks)."""
        ...

    def get_destination_dir(self, profile: GameProfile, game_dir: str) -> str:
        """Return destination directory for payload files."""
        ...

    def get_payload_dir(self, base_dir: str, engine_name: str, profile: Optional[GameProfile] = None) -> str:
        """Return the payload directory for hook-based engines."""
        ...

    def get_core_files(self, profile: GameProfile, game_dir: str) -> List[str]:
        """Return key engine files for checksum/fingerprint calculation."""
        ...

    def sync_workspace(self, profile: GameProfile, settings: Optional[Any] = None) -> Dict[str, Any]:
        """Sync workspace translation data to disk."""
        ...

    def install_persistent(self, profile: GameProfile, payload_dir: str, game_dir: str, lines_dict: Optional[Dict[str, str]] = None) -> Any:
        """Installs persistent offline mod translation into game directory."""
        ...

    def uninstall_persistent(self, profile: GameProfile, game_dir: str) -> bool:
        """Reverts persistent offline mod translation safely."""
        ...

