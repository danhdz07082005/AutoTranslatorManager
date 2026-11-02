import os
import struct
import re
from dataclasses import dataclass
from typing import Optional, Tuple
from atm.utils.logger import get_logger

logger = get_logger(__name__, "unity_detector.log")


@dataclass(frozen=True)
class UnityGameMetadata:
    """Immutable metadata representing detected Unity runtime properties."""
    is_unity: bool = False
    backend: str = "unknown"             # "mono" | "il2cpp" | "unknown"
    arch: str = "x64"                    # "x64" | "x86"
    unity_version: Optional[str] = None  # e.g. "6000.0.50f1"
    unity_major: Optional[int] = None    # e.g. 6000, 2021
    metadata_version: Optional[int] = None # e.g. 31, 29, or None for Mono


class UnityMetadataInspector:
    """
    Lightweight, dependency-free inspector for Unity executables and data structures.
    Inspects PE headers, UnityPlayer.dll version strings, and IL2CPP metadata versions.
    """
    VERSION_PATTERN = re.compile(rb"(\d{4}\.\d+\.\d+[a-z0-9]*)")
    METADATA_MAGIC = 0xfab11baf

    @classmethod
    def inspect(cls, exe_path: Optional[str]) -> UnityGameMetadata:
        """Inspects executable and game directory to extract Unity architecture & metadata version."""
        if not exe_path or not os.path.isfile(exe_path):
            return UnityGameMetadata()

        game_dir = os.path.dirname(os.path.abspath(exe_path))
        arch = cls._detect_pe_arch(exe_path)
        is_unity, backend = cls._detect_backend(game_dir, exe_path)

        if not is_unity:
            return UnityGameMetadata(is_unity=False, arch=arch)

        version_str, major_ver = cls._detect_unity_version(game_dir)
        meta_ver = cls._detect_metadata_version(game_dir) if backend == "il2cpp" else None

        metadata = UnityGameMetadata(
            is_unity=True,
            backend=backend,
            arch=arch,
            unity_version=version_str,
            unity_major=major_ver,
            metadata_version=meta_ver
        )
        logger.debug(f"Inspected Unity metadata for {exe_path}: {metadata}")
        return metadata

    @staticmethod
    def _detect_pe_arch(exe_path: str) -> str:
        """Reads PE header machine architecture (x64 vs x86) directly in binary."""
        try:
            with open(exe_path, "rb") as f:
                header = f.read(64)
                if len(header) >= 64 and header[:2] == b"MZ":
                    pe_offset = struct.unpack("<I", header[0x3C:0x40])[0]
                    f.seek(pe_offset)
                    pe_sig = f.read(4)
                    if pe_sig == b"PE\0\0":
                        machine = struct.unpack("<H", f.read(2))[0]
                        if machine == 0x8664:
                            return "x64"
                        elif machine == 0x014C:
                            return "x86"
        except Exception as e:
            logger.debug(f"Failed to read PE architecture from {exe_path}: {e}")
        return "x64"

    @staticmethod
    def _detect_backend(game_dir: str, exe_path: str) -> Tuple[bool, str]:
        """Determines if the game is Unity and whether it runs Mono or IL2CPP backend."""
        has_player = os.path.exists(os.path.join(game_dir, "UnityPlayer.dll"))
        has_assembly = os.path.exists(os.path.join(game_dir, "GameAssembly.dll"))

        base_name = os.path.splitext(os.path.basename(exe_path))[0]
        data_dir = os.path.join(game_dir, f"{base_name}_Data")

        is_il2cpp = has_assembly
        has_unity_data = False

        if os.path.isdir(data_dir):
            has_unity_data = True
            if os.path.isdir(os.path.join(data_dir, "il2cpp_data")):
                is_il2cpp = True
        else:
            try:
                for item in os.listdir(game_dir):
                    if item.endswith("_Data") and os.path.isdir(os.path.join(game_dir, item)):
                        has_unity_data = True
                        if os.path.isdir(os.path.join(game_dir, item, "il2cpp_data")):
                            is_il2cpp = True
                        break
            except Exception:
                pass

        is_unity = has_player or has_assembly or has_unity_data
        backend = "il2cpp" if is_il2cpp else ("mono" if is_unity else "unknown")
        return is_unity, backend

    @classmethod
    def _detect_unity_version(cls, game_dir: str) -> Tuple[Optional[str], Optional[int]]:
        """Fast regex scan on UnityPlayer.dll or globalgamemanagers to extract Unity version string."""
        player_dll = os.path.join(game_dir, "UnityPlayer.dll")
        if os.path.exists(player_dll):
            try:
                with open(player_dll, "rb") as f:
                    chunk = f.read(4 * 1024 * 1024)
                    m = cls.VERSION_PATTERN.search(chunk)
                    if m:
                        ver_str = m.group(1).decode("ascii", errors="ignore")
                        major = int(ver_str.split(".")[0])
                        return ver_str, major
            except Exception as e:
                logger.debug(f"Error scanning UnityPlayer.dll: {e}")

        for root, _, files in os.walk(game_dir):
            if "globalgamemanagers" in files:
                try:
                    with open(os.path.join(root, "globalgamemanagers"), "rb") as f:
                        chunk = f.read(2048)
                        m = cls.VERSION_PATTERN.search(chunk)
                        if m:
                            ver_str = m.group(1).decode("ascii", errors="ignore")
                            major = int(ver_str.split(".")[0])
                            return ver_str, major
                except Exception as e:
                    logger.debug(f"Error scanning globalgamemanagers: {e}")
                break
        return None, None

    @classmethod
    def _detect_metadata_version(cls, game_dir: str) -> Optional[int]:
        """Reads global-metadata.dat magic header and uint32 version number."""
        for root, _, files in os.walk(game_dir):
            for file in files:
                if file.lower() == "global-metadata.dat":
                    p = os.path.join(root, file)
                    try:
                        with open(p, "rb") as f:
                            data = f.read(8)
                            if len(data) == 8:
                                magic, ver = struct.unpack("<II", data)
                                if magic == cls.METADATA_MAGIC:
                                    return ver
                    except Exception as e:
                        logger.debug(f"Error reading global-metadata.dat at {p}: {e}")
        return None
