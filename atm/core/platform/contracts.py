from enum import Enum
from pathlib import Path
from typing import List, Optional
from pydantic import BaseModel, Field


class SteamLaunchMode(str, Enum):
    """Execution launch mode for games."""
    DIRECT_EXE = "direct_exe"
    STEAM_PROTOCOL = "steam_protocol"


class SteamProcessState(str, Enum):
    """Canonical lifecycle states for process monitoring."""
    IDLE = "idle"
    LAUNCH_REQUESTED = "launch_requested"
    HANDOFF_PENDING = "handoff_pending"
    GAME_RUNNING = "game_running"
    GAME_EXITED = "game_exited"
    LAUNCH_TIMEOUT = "launch_timeout"
    FAILED = "failed"


class SteamGameMetadata(BaseModel):
    """Metadata resolved for a Steam-distributed game."""
    app_id: Optional[int] = Field(default=None, description="Steam AppID if resolved")
    install_dir: Path = Field(..., description="Absolute path to game installation directory")
    is_steam_managed: bool = Field(default=False, description="Whether game is managed by Steam")
    manifest_path: Optional[Path] = Field(default=None, description="Path to appmanifest_<appid>.acf")
    game_name: Optional[str] = Field(default=None, description="Game title from Steam manifest if available")


class InstalledFileEntry(BaseModel):
    """Single file record tracked in persistent mod manifest."""
    relative_path: str = Field(..., description="Path relative to game root directory")
    sha256: str = Field(..., description="SHA-256 hash of installed file")
    action: str = Field(default="created", description="'created' or 'modified'")
    layer: str = Field(default="bepinex", description="'bepinex', 'translation', or 'config'")


class BackupFileEntry(BaseModel):
    """Record of original file backed up before modification."""
    original_relative_path: str = Field(..., description="Relative path of file before edit")
    backup_relative_path: str = Field(..., description="Relative path to stored backup")


class InstallManifestSchema(BaseModel):
    """Structured manifest tracking all files injected during Persistent Mod installation."""
    manifest_version: int = Field(default=1, description="Schema version")
    atm_version: str = Field(default="4.0.0", description="ATM version that created this manifest")
    installed_at: str = Field(..., description="ISO 8601 creation timestamp")
    game_profile_id: str = Field(..., description="ID of the associated GameProfile")
    game_fingerprint: str = Field(..., description="Hash/fingerprint of key game binaries at install time")
    engine_type: str = Field(..., description="Engine type string (e.g. Unity Mono, Unity IL2CPP)")
    bepinex_version: str = Field(default="5.4.21", description="BepInEx version deployed")
    xunity_version: str = Field(default="5.6.2", description="XUnity.AutoTranslator version deployed")
    installed_files: List[InstalledFileEntry] = Field(default_factory=list, description="Files installed or overwritten")
    backup_files: List[BackupFileEntry] = Field(default_factory=list, description="Backups of pre-existing user files")
