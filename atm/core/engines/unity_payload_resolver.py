import os
import json
from typing import Optional, Dict, Any
from atm.config.schema import GameProfile
from atm.core.detectors.unity_metadata import UnityMetadataInspector, UnityGameMetadata
from atm.utils.logger import get_logger

logger = get_logger(__name__, "payload_resolver.log")


class UnityPayloadResolver:
    """
    Resolves the appropriate BepInEx payload directory dynamically using declarative
    payload manifests and game metadata (Open/Closed Principle).
    """

    @classmethod
    def resolve(
        cls,
        base_dir: str,
        engine_name: str,
        profile: Optional[GameProfile] = None
    ) -> str:
        """
        Determines the optimal payload directory for a given game profile or engine name.
        """
        payloads_root = os.path.join(base_dir, "atm", "resources", "payloads")
        if not os.path.isdir(payloads_root):
            return payloads_root

        # 1. Inspect game metadata if exe_path is present
        exe_path = getattr(profile, "exe_path", None) if profile else None
        meta = UnityMetadataInspector.inspect(exe_path) if exe_path else None

        # 2. Determine target backend and architecture
        is_mono = (meta and meta.backend == "mono") or ("mono" in engine_name.lower())
        target_backend = "mono" if is_mono else "il2cpp"
        target_arch = meta.arch if meta else "x64"
        meta_ver = meta.metadata_version if meta else None
        unity_major = meta.unity_major if meta else None

        # 3. Discover declarative manifests
        manifests = cls._load_all_manifests(payloads_root)

        # 4. Score and match candidates
        best_candidate: Optional[str] = None
        best_score = -1

        for folder_name, manifest in manifests.items():
            if manifest.get("backend") != target_backend:
                continue

            supported_arch = manifest.get("arch")
            if supported_arch and target_arch not in supported_arch:
                continue

            score = 10
            min_meta = manifest.get("min_metadata_version")
            max_meta = manifest.get("max_metadata_version")
            min_major = manifest.get("min_unity_major")
            max_major = manifest.get("max_unity_major")

            # Check metadata version constraints
            if meta_ver is not None:
                if min_meta is not None and meta_ver < min_meta:
                    continue
                if max_meta is not None and meta_ver > max_meta:
                    continue
                if min_meta is not None or max_meta is not None:
                    score += 50

            # Check Unity major version constraints
            if unity_major is not None:
                if min_major is not None and unity_major < min_major:
                    continue
                if max_major is not None and unity_major > max_major:
                    continue
                if min_major is not None or max_major is not None:
                    score += 20

            if score > best_score:
                best_score = score
                best_candidate = folder_name

        if best_candidate:
            resolved_dir = os.path.join(payloads_root, best_candidate)
            logger.info(
                f"Resolved payload for {profile.game_name if profile else engine_name} "
                f"({target_backend}, meta={meta_ver}, unity={unity_major}) -> {best_candidate}"
            )
            return resolved_dir

        # 5. Default convention fallback if manifests are missing or unconfigured
        if target_backend == "mono":
            return os.path.join(payloads_root, "bepinex_mono")

        # For IL2CPP, prefer modern if metadata is >= 30 or unity major >= 2022
        if (meta_ver is not None and meta_ver >= 30) or (unity_major is not None and unity_major >= 2022):
            modern_dir = os.path.join(payloads_root, "bepinex_il2cpp_modern")
            if os.path.isdir(modern_dir):
                return modern_dir

        return os.path.join(payloads_root, "bepinex_il2cpp")

    @classmethod
    def _load_all_manifests(cls, payloads_root: str) -> Dict[str, Dict[str, Any]]:
        """Scans payload directories for payload_manifest.json."""
        manifests: Dict[str, Dict[str, Any]] = {}
        try:
            for entry in os.listdir(payloads_root):
                folder = os.path.join(payloads_root, entry)
                if not os.path.isdir(folder):
                    continue
                manifest_path = os.path.join(folder, "payload_manifest.json")
                if os.path.isfile(manifest_path):
                    try:
                        with open(manifest_path, "r", encoding="utf-8") as f:
                            manifests[entry] = json.load(f)
                    except Exception as e:
                        logger.warning(f"Failed to read manifest at {manifest_path}: {e}")
        except Exception as e:
            logger.error(f"Failed to scan payloads directory: {e}")
        return manifests
