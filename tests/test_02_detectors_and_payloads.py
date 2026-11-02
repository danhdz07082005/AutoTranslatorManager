import os
import json
import struct
import configparser
import pytest
from atm.config.schema import GameProfile
from atm.core.detectors.game_detector import GameDetector
from atm.core.detectors.unity_metadata import UnityMetadataInspector
from atm.core.engines.unity_payload_resolver import UnityPayloadResolver


class TestGameDetector:
    def test_detect_non_existent_or_unknown(self, tmp_path):
        assert GameDetector.detect_engine(str(tmp_path / "missing.exe")) == "Unknown"
        unk_dir = tmp_path / "UnknownGame"
        unk_dir.mkdir()
        exe = unk_dir / "game.exe"
        exe.touch()
        assert GameDetector.detect_engine(str(exe)) == "Unknown"

    def test_detect_unity_mono_and_il2cpp(self, tmp_path):
        # Mono
        mono_dir = tmp_path / "MonoGame"
        (mono_dir / "Game_Data" / "Managed").mkdir(parents=True)
        mono_exe = mono_dir / "Game.exe"
        mono_exe.touch()
        assert GameDetector.detect_engine(str(mono_exe)) == "Unity Mono"

        # IL2CPP via GameAssembly.dll
        il2_dir = tmp_path / "IL2CPPGame"
        (il2_dir / "Game_Data").mkdir(parents=True)
        (il2_dir / "GameAssembly.dll").touch()
        il2_exe = il2_dir / "Game.exe"
        il2_exe.touch()
        assert GameDetector.detect_engine(str(il2_exe)) == "Unity IL2CPP"

    def test_detect_unity_steam_launcher_mismatch(self, tmp_path):
        steam_dir = tmp_path / "SteamUnity"
        steam_dir.mkdir()
        # Fake non-Unity _Data folder should be ignored
        (steam_dir / "Save_Data").mkdir()
        # Real Unity _Data folder with different name than Launcher.exe
        real_data = steam_dir / "ActualGame_Data"
        real_data.mkdir()
        (real_data / "globalgamemanagers").touch()
        launcher_exe = steam_dir / "Launcher.exe"
        launcher_exe.touch()
        assert GameDetector.detect_engine(str(launcher_exe)) == "Unity Mono"

    def test_detect_renpy_rpgmaker_and_bakin(self, tmp_path):
        # RenPy
        renpy_dir = tmp_path / "RenpyGame"
        (renpy_dir / "game").mkdir(parents=True)
        (renpy_dir / "game" / "script.rpyc").touch()
        renpy_exe = renpy_dir / "VN.exe"
        renpy_exe.touch()
        assert GameDetector.detect_engine(str(renpy_exe)) == "RenPy"

        # RPG Maker MZ
        rpg_dir = tmp_path / "RPGGame"
        (rpg_dir / "data").mkdir(parents=True)
        (rpg_dir / "data" / "System.json").write_text("{}", encoding="utf-8")
        rpg_exe = rpg_dir / "Game.exe"
        rpg_exe.touch()
        assert GameDetector.detect_engine(str(rpg_exe)) == "RPG Maker"

        # Bakin
        bakin_dir = tmp_path / "BakinGame"
        bakin_dir.mkdir()
        (bakin_dir / "bakinengine.dll").touch()
        bakin_exe = bakin_dir / "Game.exe"
        bakin_exe.touch()
        assert GameDetector.detect_engine(str(bakin_exe)) == "Bakin"


class TestUnityMetadataInspector:
    def test_pe_arch_and_corrupted_binary_handling(self, tmp_path):
        # Corrupted / tiny file should safely default to x64 without raising
        corrupt_exe = tmp_path / "corrupt.exe"
        corrupt_exe.write_bytes(b"MZ_BROKEN")
        assert UnityMetadataInspector._detect_pe_arch(str(corrupt_exe)) == "x64"

        # Valid x86 PE header
        pe_x86 = bytearray(128)
        pe_x86[:2] = b"MZ"
        pe_x86[0x3C:0x40] = struct.pack("<I", 0x40)
        pe_x86[0x40:0x44] = b"PE\0\0"
        pe_x86[0x44:0x46] = struct.pack("<H", 0x014C)
        exe_x86 = tmp_path / "x86.exe"
        exe_x86.write_bytes(pe_x86)
        assert UnityMetadataInspector._detect_pe_arch(str(exe_x86)) == "x86"

    def test_full_inspect_unity6_il2cpp_and_corrupt_metadata(self, tmp_path):
        game_dir = tmp_path / "U6Game"
        meta_dir = game_dir / "U6_Data" / "il2cpp_data" / "Metadata"
        meta_dir.mkdir(parents=True)
        exe = game_dir / "U6.exe"
        exe.write_bytes(b"MZ" + b"\0" * 126)
        (game_dir / "GameAssembly.dll").touch()
        (game_dir / "UnityPlayer.dll").write_bytes(b"header...6000.0.50f1...footer")

        # Valid metadata v31
        meta_file = meta_dir / "global-metadata.dat"
        meta_file.write_bytes(struct.pack("<II", 0xFAB11BAF, 31))

        info = UnityMetadataInspector.inspect(str(exe))
        assert info.is_unity is True
        assert info.backend == "il2cpp"
        assert info.unity_version == "6000.0.50f1"
        assert info.unity_major == 6000
        assert info.metadata_version == 31

        # Corrupted magic in global-metadata.dat must return None for metadata_version
        meta_file.write_bytes(struct.pack("<II", 0xDEADBEEF, 99))
        info_bad = UnityMetadataInspector.inspect(str(exe))
        assert info_bad.metadata_version is None


class TestUnityPayloadResolverAndRealPayloads:
    def test_resolver_tier_matching_and_ocp_extension(self, tmp_path):
        payloads_dir = tmp_path / "atm" / "resources" / "payloads"
        for name, manifest in [
            ("bepinex_mono", {"id": "bepinex_mono", "backend": "mono", "arch": ["x64", "x86"]}),
            ("bepinex_il2cpp", {"id": "bepinex_il2cpp", "backend": "il2cpp", "arch": ["x64"], "min_metadata_version": 24, "max_metadata_version": 29}),
            ("bepinex_il2cpp_modern", {"id": "bepinex_il2cpp_modern", "backend": "il2cpp", "arch": ["x64"], "min_metadata_version": 30, "max_metadata_version": 32}),
            ("bepinex_il2cpp_unity7", {"id": "bepinex_il2cpp_unity7", "backend": "il2cpp", "arch": ["x64"], "min_metadata_version": 33}),
        ]:
            d = payloads_dir / name
            d.mkdir(parents=True)
            (d / "payload_manifest.json").write_text(json.dumps(manifest), encoding="utf-8")

        def make_il2cpp_game(folder_name: str, meta_ver: int) -> GameProfile:
            g = tmp_path / folder_name
            m = g / "G_Data" / "il2cpp_data" / "Metadata"
            m.mkdir(parents=True)
            exe = g / "G.exe"
            exe.write_bytes(b"MZ" + b"\0" * 126)
            (g / "GameAssembly.dll").touch()
            (m / "global-metadata.dat").write_bytes(struct.pack("<II", 0xFAB11BAF, meta_ver))
            return GameProfile(game_name=folder_name, exe_path=str(exe), engine="Unity IL2CPP")

        p27 = make_il2cpp_game("G27", 27)
        p31 = make_il2cpp_game("G31", 31)
        p33 = make_il2cpp_game("G33", 33)

        assert os.path.basename(UnityPayloadResolver.resolve(str(tmp_path), "Unity Mono")) == "bepinex_mono"
        assert os.path.basename(UnityPayloadResolver.resolve(str(tmp_path), "Unity IL2CPP", p27)) == "bepinex_il2cpp"
        assert os.path.basename(UnityPayloadResolver.resolve(str(tmp_path), "Unity IL2CPP", p31)) == "bepinex_il2cpp_modern"
        assert os.path.basename(UnityPayloadResolver.resolve(str(tmp_path), "Unity IL2CPP", p33)) == "bepinex_il2cpp_unity7"

    def test_real_bundled_payloads_binary_and_manifest_coherence(self):
        """
        CRITICAL VALIDATION: Inspects every real Unity payload in atm/resources/payloads/
        to guarantee:
        1. payload_manifest.json exists and specifies id, backend, bepinex_version, xunity_version.
        2. doorstop_config.ini targetAssembly / target_assembly exists on disk inside the payload.
        3. XUnity plugin DLLs and BepInEx core DLLs are binary-compatible (no Unhollower core
           paired with Il2CppInterop/.NET 6 XUnity plugin!).
        """
        base_dir = os.path.dirname(os.path.dirname(__file__))
        payloads_root = os.path.join(base_dir, "atm", "resources", "payloads")
        assert os.path.isdir(payloads_root)

        unity_payloads = [
            d for d in os.listdir(payloads_root)
            if d.startswith("bepinex_") and os.path.isdir(os.path.join(payloads_root, d))
        ]
        assert len(unity_payloads) >= 2

        for folder_name in unity_payloads:
            p_dir = os.path.join(payloads_root, folder_name)
            manifest_path = os.path.join(p_dir, "payload_manifest.json")
            assert os.path.isfile(manifest_path), f"Missing payload_manifest.json in {folder_name}"

            manifest = json.loads(open(manifest_path, "r", encoding="utf-8").read())
            assert manifest.get("id") == folder_name
            assert manifest.get("backend") in ("mono", "il2cpp")
            assert manifest.get("bepinex_version"), f"{folder_name} manifest missing bepinex_version"
            assert manifest.get("xunity_version"), f"{folder_name} manifest missing xunity_version"

            # Verify Doorstop proxy and target assembly
            assert os.path.isfile(os.path.join(p_dir, "winhttp.dll")), f"Missing winhttp.dll in {folder_name}"
            doorstop_ini = os.path.join(p_dir, "doorstop_config.ini")
            assert os.path.isfile(doorstop_ini), f"Missing doorstop_config.ini in {folder_name}"

            cp = configparser.ConfigParser()
            cp.read(doorstop_ini, encoding="utf-8")
            target_asm = (
                cp.get("General", "target_assembly", fallback=None)
                or cp.get("UnityDoorstop", "targetAssembly", fallback=None)
            )
            assert target_asm, f"No target assembly configured in {doorstop_ini}"
            target_asm_path = os.path.join(p_dir, *target_asm.replace("\\", "/").split("/"))
            assert os.path.isfile(target_asm_path), f"Target assembly {target_asm} missing in {folder_name}"

            # If IL2CPP payload, verify binary compatibility between XUnity plugin and BepInEx core
            if manifest.get("backend") == "il2cpp":
                plugin_dll = os.path.join(
                    p_dir, "BepInEx", "plugins", "XUnity.AutoTranslator",
                    "XUnity.AutoTranslator.Plugin.BepInEx-IL2CPP.dll"
                )
                core_dll = os.path.join(
                    p_dir, "BepInEx", "plugins", "XUnity.AutoTranslator",
                    "XUnity.AutoTranslator.Plugin.Core.dll"
                )
                assert os.path.isfile(plugin_dll), f"Missing XUnity IL2CPP plugin in {folder_name}"
                assert os.path.isfile(core_dll), f"Missing XUnity Core plugin in {folder_name}"

                plugin_bytes = open(plugin_dll, "rb").read()
                core_bytes = open(core_dll, "rb").read()

                if b"BepInEx.Unity.IL2CPP" in plugin_bytes or b"Il2CppInterop" in core_bytes:
                    assert os.path.isfile(os.path.join(p_dir, "BepInEx", "core", "BepInEx.Unity.IL2CPP.dll")), (
                        f"Payload {folder_name} has XUnity compiled for BepInEx.Unity.IL2CPP (Il2CppInterop), "
                        f"but BepInEx/core/BepInEx.Unity.IL2CPP.dll is missing!"
                    )
                    assert os.path.isfile(os.path.join(p_dir, "BepInEx", "core", "Il2CppInterop.Runtime.dll")), (
                        f"Payload {folder_name} requires Il2CppInterop.Runtime.dll in BepInEx/core/!"
                    )
                    assert os.path.isfile(os.path.join(p_dir, "dotnet", "coreclr.dll")), (
                        f"Payload {folder_name} uses .NET 6 Il2CppInterop but dotnet/coreclr.dll is missing!"
                    )
