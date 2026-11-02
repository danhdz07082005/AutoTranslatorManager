import os
import re
import sys
import subprocess
from pathlib import Path
from typing import Dict, Any, List, Optional
from atm.core.platform.contracts import SteamGameMetadata, SteamLaunchMode
from atm.utils.logger import get_logger

logger = get_logger(__name__, "steam_platform.log")


def parse_vdf(text: str) -> Dict[str, Any]:
    """
    Lightweight, robust Valve KeyValues (VDF/ACF) parser.
    Handles quotes, nested blocks, and comments (//).
    """
    # Strip comments
    lines = []
    for line in text.splitlines():
        comment_idx = line.find("//")
        if comment_idx != -1:
            line = line[:comment_idx]
        stripped = line.strip()
        if stripped:
            lines.append(stripped)
    clean_text = "\n".join(lines)

    # Tokenize: quoted strings or braces
    token_pattern = re.compile(r'"([^"\\]*(?:\\.[^"\\]*)*)"|([{}])')
    tokens = []
    for match in token_pattern.finditer(clean_text):
        if match.group(1) is not None:
            # Unescape
            s = match.group(1).replace(r'\"', '"').replace(r'\\', '\\')
            tokens.append(s)
        elif match.group(2) is not None:
            tokens.append(match.group(2))

    idx = 0
    total = len(tokens)

    def parse_object() -> Dict[str, Any]:
        nonlocal idx
        res: Dict[str, Any] = {}
        while idx < total:
            token = tokens[idx]
            if token == "}":
                idx += 1
                return res
            elif token == "{":
                idx += 1
                continue
            else:
                # Key
                key = token
                idx += 1
                if idx >= total:
                    break
                next_tok = tokens[idx]
                if next_tok == "{":
                    idx += 1
                    res[key] = parse_object()
                else:
                    res[key] = next_tok
                    idx += 1
        return res

    parsed = parse_object()
    return parsed


class SteamIntegration:
    """
    Platform service responsible for discovering Steam libraries,
    resolving AppIDs with exact normalized path matching, and dispatching protocol launches.
    """

    @classmethod
    def get_steam_install_path(cls) -> Optional[Path]:
        """Detect the main Steam installation folder via Windows Registry or standard paths."""
        if sys.platform == "win32":
            try:
                import winreg
                key = winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Software\Valve\Steam")
                path_str, _ = winreg.QueryValueEx(key, "SteamPath")
                winreg.CloseKey(key)
                if path_str and os.path.isdir(path_str):
                    return Path(os.path.normpath(path_str))
            except Exception:
                pass

        # Fallback to standard locations
        standard_locations = [
            Path(r"C:\Program Files (x86)\Steam"),
            Path(r"C:\Program Files\Steam"),
            Path(r"D:\Steam"),
            Path(r"E:\Steam"),
        ]
        for loc in standard_locations:
            if loc.is_dir():
                return loc

        return None

    @classmethod
    def get_library_folders(cls, steam_path: Optional[Path] = None) -> List[Path]:
        """
        Discovers all configured Steam library root folders across all drives
        by parsing steamapps/libraryfolders.vdf.
        """
        if not steam_path:
            steam_path = cls.get_steam_install_path()

        if not steam_path or not steam_path.is_dir():
            return []

        libraries: List[Path] = [steam_path]
        vdf_path = steam_path / "steamapps" / "libraryfolders.vdf"
        if not vdf_path.is_file():
            return libraries

        try:
            content = vdf_path.read_text(encoding="utf-8", errors="replace")
            data = parse_vdf(content)

            # Modern format: "libraryfolders" -> { "0": {"path": "..."}, "1": {"path": "..."} }
            root_dict = data.get("libraryfolders") or data.get("LibraryFolders") or data
            if isinstance(root_dict, dict):
                for k, v in root_dict.items():
                    if isinstance(v, dict) and "path" in v:
                        lib_dir = Path(os.path.normpath(v["path"]))
                        if lib_dir not in libraries and lib_dir.is_dir():
                            libraries.append(lib_dir)
                    elif isinstance(v, str) and k.isdigit():
                        # Legacy format: "1" "D:\\SteamLibrary"
                        lib_dir = Path(os.path.normpath(v))
                        if lib_dir not in libraries and lib_dir.is_dir():
                            libraries.append(lib_dir)

        except Exception as e:
            logger.warning(f"Failed to parse libraryfolders.vdf at {vdf_path}: {e}")

        return libraries

    @classmethod
    def resolve_game(cls, game_dir: str, steam_path: Optional[Path] = None) -> SteamGameMetadata:
        """
        Resolves Steam metadata for a given game directory.
        Uses exact normalized path matching against appmanifest_<appid>.acf files.
        Falls back to Script.vdf and steam_appid.txt heuristics if no manifest matches.
        """
        norm_game_dir = Path(os.path.normpath(game_dir))
        default_meta = SteamGameMetadata(
            app_id=None,
            install_dir=norm_game_dir,
            is_steam_managed=False,
            manifest_path=None,
            game_name=None,
        )

        if not norm_game_dir.is_dir():
            return default_meta

        # 1. Exact Path Matching with Steam Manifests
        libraries = cls.get_library_folders(steam_path)

        # Also add parent steamapps folder if game_dir is inside a steamapps directory
        # e.g., D:\SteamLibrary\steamapps\common\MyGame -> candidate lib is D:\SteamLibrary
        parts = norm_game_dir.parts
        for i in range(len(parts) - 1):
            if parts[i].lower() == "steamapps":
                candidate_lib = Path(*parts[:i])
                if candidate_lib not in libraries and candidate_lib.is_dir():
                    libraries.append(candidate_lib)

        for lib_root in libraries:
            steamapps_dir = lib_root / "steamapps"
            if not steamapps_dir.is_dir():
                continue

            for acf_file in steamapps_dir.glob("appmanifest_*.acf"):
                try:
                    content = acf_file.read_text(encoding="utf-8", errors="replace")
                    parsed = parse_vdf(content)
                    app_state = parsed.get("AppState") or parsed.get("appstate") or parsed
                    if not isinstance(app_state, dict):
                        continue

                    installdir_name = app_state.get("installdir")
                    if not installdir_name:
                        continue

                    # Exact normalized path check: library_root / steamapps / common / installdir == game_dir
                    expected_dir = Path(os.path.normpath(steamapps_dir / "common" / installdir_name))
                    if expected_dir == norm_game_dir:
                        app_id_str = str(app_state.get("appid", "")).strip()
                        app_id = int(app_id_str) if app_id_str.isdigit() else None
                        game_name = app_state.get("name")
                        logger.info(f"Resolved Steam AppID {app_id} for {norm_game_dir} via manifest {acf_file}")
                        return SteamGameMetadata(
                            app_id=app_id,
                            install_dir=norm_game_dir,
                            is_steam_managed=True,
                            manifest_path=acf_file,
                            game_name=game_name,
                        )
                except Exception as e:
                    logger.debug(f"Error inspecting manifest {acf_file}: {e}")

        # 2. Fallback Heuristic: Script.vdf (e.g. Kagura Games, publisher scripts)
        script_vdf = norm_game_dir / "Script.vdf"
        if script_vdf.is_file():
            try:
                content = script_vdf.read_text(encoding="utf-8", errors="replace")
                parsed = parse_vdf(content)
                # Script.vdf presence confirms it's a Steam release
                return SteamGameMetadata(
                    app_id=None,
                    install_dir=norm_game_dir,
                    is_steam_managed=True,
                    manifest_path=None,
                    game_name=norm_game_dir.name,
                )
            except Exception:
                pass

        # 3. Fallback Heuristic: steam_appid.txt
        appid_txt = norm_game_dir / "steam_appid.txt"
        if appid_txt.is_file():
            try:
                val = appid_txt.read_text(encoding="utf-8").strip()
                if val.isdigit():
                    return SteamGameMetadata(
                        app_id=int(val),
                        install_dir=norm_game_dir,
                        is_steam_managed=True,
                        manifest_path=None,
                        game_name=norm_game_dir.name,
                    )
            except Exception:
                pass

        return default_meta

    @classmethod
    def launch_game(cls, app_id: int) -> bool:
        """
        Dispatches game execution through Canonical Steam Protocol (steam://run/<app_id>).
        Falls back to steam://rungameid/<app_id> if needed.
        """
        uri = f"steam://run/{app_id}"
        logger.info(f"Launching game via Steam protocol: {uri}")

        try:
            if sys.platform == "win32":
                os.startfile(uri)
                return True
            else:
                subprocess.Popen(["xdg-open", uri])
                return True
        except Exception as e:
            logger.warning(f"os.startfile failed for {uri}: {e}. Trying cmd.exe fallback...")
            try:
                subprocess.Popen(["cmd.exe", "/c", "start", uri], shell=True)
                return True
            except Exception as e2:
                logger.error(f"Failed to launch Steam protocol {uri}: {e2}")
                return False
