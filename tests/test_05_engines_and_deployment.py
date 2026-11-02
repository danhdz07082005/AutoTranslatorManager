import os
import json
import pytest
from atm.config.schema import GameProfile
from atm.core.engines.registry import EngineRegistry
from atm.core.engines.unity import UnityEngineStrategy
from atm.core.engines.rpgmaker import RPGMakerEngineStrategy
from atm.core.engines.renpy import RenPyEngineStrategy
from atm.core.engines.bakin_engine import BakinEngineStrategy
from atm.core.engines.default import DefaultEngineStrategy
from atm.core.engines.font_injector import FontInjector
from atm.core.deployment.game_deployer import GameDeployer
from atm.utils.file_system import copy_payload, cleanup_items


class TestEngineRegistryAndCapabilities:
    def test_registry_resolution_and_capabilities(self):
        u = EngineRegistry.get_engine("Unity IL2CPP")
        assert isinstance(u, UnityEngineStrategy)
        assert u.capabilities.is_realtime_hook is True
        assert u.capabilities.supports_persistent_mod is True

        r = EngineRegistry.get_engine("RPG Maker MZ")
        assert isinstance(r, RPGMakerEngineStrategy)
        assert r.capabilities.supports_offline is True

        ren = EngineRegistry.get_engine("RenPy")
        assert isinstance(ren, RenPyEngineStrategy)

        bak = EngineRegistry.get_engine("Bakin")
        assert isinstance(bak, BakinEngineStrategy)

        unk = EngineRegistry.get_engine("NonExistentEngine")
        assert isinstance(unk, DefaultEngineStrategy)


class TestUnityEngineValidationAndDeployment:
    def test_validate_environment_unicode_anticheat_and_permissions(self, tmp_path, monkeypatch):
        strategy = UnityEngineStrategy()
        prof = GameProfile(game_name="Test", exe_path="C:/Test/Game.exe", engine="Unity IL2CPP")

        # 1. Non-ASCII path (non-Steam) -> unicode_error with can_auto_fix
        unicode_dir = tmp_path / "Game_Tiếng_Việt"
        unicode_dir.mkdir()
        res_uni = strategy.validate_environment(prof, str(unicode_dir))
        assert res_uni is not None
        assert res_uni["status"] == "unicode_error"
        assert res_uni["can_auto_fix"] is True

        # 2. Non-ASCII path inside steamapps/common -> error.steam_unicode_path
        steam_uni = tmp_path / "steamapps" / "common" / "Game_Tiếng_Việt"
        steam_uni.mkdir(parents=True)
        res_steam = strategy.validate_environment(prof, str(steam_uni))
        assert res_steam is not None
        assert res_steam["code"] == "error.steam_unicode_path"

        # 3. Anti-cheat detected -> error.anti_cheat_detected
        ac_dir = tmp_path / "ACGame"
        ac_dir.mkdir()
        (ac_dir / "EasyAntiCheat_x64.dll").touch()
        res_ac = strategy.validate_environment(prof, str(ac_dir))
        assert res_ac is not None
        assert res_ac["code"] == "error.anti_cheat_detected"

        # 4. Permission Denied (check_directory_permissions returns False)
        # MUST NOT raise TypeError or return None!
        clean_dir = tmp_path / "ProtectedGame"
        clean_dir.mkdir()
        monkeypatch.setattr("atm.core.platform.diagnostics.check_directory_permissions", lambda d: False)
        res_perm = strategy.validate_environment(prof, str(clean_dir))
        assert res_perm is not None, "validate_environment swallowed permission denied check!"
        assert res_perm["status"] == "error"
        assert res_perm["code"] == "error.cleanup_permission_denied"

    def test_prepare_deployment_config_backup_and_clean_injection(self, tmp_path):
        strategy = UnityEngineStrategy()
        game_dir = tmp_path / "UnityGame"
        cfg_dir = game_dir / "BepInEx" / "config"
        cfg_dir.mkdir(parents=True)
        cfg_file = cfg_dir / "AutoTranslatorConfig.ini"
        cfg_file.write_text("[Service]\nEndpoint=GoogleTranslate\n", encoding="utf-8")

        prof = GameProfile(
            id="unity_test_1",
            game_name="UnityGame",
            exe_path=str(game_dir / "Game.exe"),
            engine="Unity IL2CPP",
            input_lang="ja",
            output_lang="vi",
        )

        strategy.prepare_deployment(prof, "", str(game_dir))
        updated_cfg = cfg_file.read_text(encoding="utf-8")
        assert "Endpoint=CustomTranslate" in updated_cfg
        assert "FallbackFontTextMeshPro=arial" in updated_cfg
        assert (cfg_dir / "AutoTranslatorConfig.ini.atm_backup").is_file()

        # Clean injection must restore the original GoogleTranslate config
        strategy.clean_injection(prof, str(game_dir))
        restored_cfg = cfg_file.read_text(encoding="utf-8")
        assert "Endpoint=GoogleTranslate" in restored_cfg
        assert not (cfg_dir / "AutoTranslatorConfig.ini.atm_backup").exists()

    def test_persistent_mod_install_excludes_manifest_and_reads_dynamic_versions(self, tmp_path):
        strategy = UnityEngineStrategy()
        game_dir = tmp_path / "PersistGame"
        game_dir.mkdir()
        exe = game_dir / "Game.exe"
        exe.write_bytes(b"MZ_FAKE_EXE")

        # User's pre-existing third-party mod that must survive uninstall
        user_mod = game_dir / "BepInEx" / "plugins" / "ThirdPartyMod" / "CustomMod.dll"
        user_mod.parent.mkdir(parents=True)
        user_mod.write_bytes(b"USER_MOD_BYTES")

        # Mock payload with payload_manifest.json containing dynamic versions
        payload_dir = tmp_path / "mock_payload"
        (payload_dir / "BepInEx" / "core").mkdir(parents=True)
        (payload_dir / "winhttp.dll").write_bytes(b"WINHTTP")
        (payload_dir / "BepInEx" / "core" / "BepInEx.Unity.IL2CPP.dll").write_bytes(b"CORE")
        (payload_dir / "payload_manifest.json").write_text(json.dumps({
            "id": "bepinex_il2cpp_modern",
            "backend": "il2cpp",
            "bepinex_version": "6.0.0-be.788",
            "xunity_version": "5.6.3.1",
        }), encoding="utf-8")

        prof = GameProfile(
            id="persist_game_01",
            game_name="PersistGame",
            exe_path=str(exe),
            engine="Unity IL2CPP",
            glossary={"Guild": "Bang hội"},
        )

        manifest = strategy.install_persistent(prof, str(payload_dir), str(game_dir), {"Start": "Bắt đầu"})
        # 1. payload_manifest.json MUST NOT be copied into game_dir
        assert not (game_dir / "payload_manifest.json").exists(), "payload_manifest.json leaked into game directory!"
        # 2. Versions in InstallManifestSchema must come dynamically from payload_manifest.json, not hardcoded
        assert manifest.bepinex_version == "6.0.0-be.788"
        assert manifest.xunity_version == "5.6.3.1"

        # 3. Uninstall persistent mod must remove ATM files but preserve user's third-party mod
        assert strategy.uninstall_persistent(prof, str(game_dir)) is True
        assert not (game_dir / "winhttp.dll").exists()
        assert user_mod.is_file()


class TestFileSystemAndFontInjector:
    def test_copy_payload_excludes_payload_manifest_and_cleans_up_safely(self, tmp_path):
        src = tmp_path / "payload"
        (src / "BepInEx" / "plugins").mkdir(parents=True)
        (src / "winhttp.dll").write_bytes(b"PROXY")
        (src / "payload_manifest.json").write_text("{}", encoding="utf-8")
        (src / "BepInEx" / "plugins" / "XUnity.dll").write_bytes(b"XUNITY")

        dest = tmp_path / "game"
        (dest / "BepInEx" / "plugins").mkdir(parents=True)
        user_file = dest / "BepInEx" / "plugins" / "UserPlugin.dll"
        user_file.write_bytes(b"USER")

        res = copy_payload(str(src), str(dest))
        assert res.success is True
        assert not (dest / "payload_manifest.json").exists(), "copy_payload copied payload_manifest.json into game folder!"
        assert (dest / "winhttp.dll").is_file()
        assert (dest / "BepInEx" / "plugins" / "XUnity.dll").is_file()

        cleanup_items(res)
        assert not (dest / "winhttp.dll").exists()
        assert not (dest / "BepInEx" / "plugins" / "XUnity.dll").exists()
        assert user_file.is_file()

    def test_font_injector_rpgmaker_mv_and_mz_roundtrip(self, tmp_path):
        g_dir = tmp_path / "RPGFontGame"
        fonts_dir = g_dir / "fonts"
        data_dir = g_dir / "data"
        fonts_dir.mkdir(parents=True)
        data_dir.mkdir(parents=True)

        orig_css = '@font-face { font-family: GameFont; src: url("mplus-1m-regular.ttf"); }'
        css_file = fonts_dir / "gamefont.css"
        css_file.write_text(orig_css, encoding="utf-8")

        orig_sys = json.dumps({"advanced": {"fallbackFonts": "Verdana"}}, indent=2)
        sys_file = data_dir / "System.json"
        sys_file.write_text(orig_sys, encoding="utf-8")

        assert FontInjector.inject_rpgmaker(g_dir) is True
        assert 'local("Segoe UI")' in css_file.read_text(encoding="utf-8")
        assert "Segoe UI" in json.loads(sys_file.read_text(encoding="utf-8"))["advanced"]["fallbackFonts"]

        assert FontInjector.revert_rpgmaker(g_dir) is True
        assert css_file.read_text(encoding="utf-8") == orig_css
        assert json.loads(sys_file.read_text(encoding="utf-8"))["advanced"]["fallbackFonts"] == "Verdana"

    def test_deployer_crash_recovery(self, tmp_path):
        game_dir = tmp_path / "CrashGame"
        game_dir.mkdir()
        orphan = game_dir / "ATM_IS_RUNNING.txt"
        orphan.write_text("running", encoding="utf-8")
        manifest = game_dir / "atm_transient_manifest.json"
        manifest.write_text(json.dumps({"deployed_items": [str(orphan)]}), encoding="utf-8")

        assert GameDeployer.recover_orphaned_transient_deployments(str(game_dir)) is True
        assert not orphan.exists()
        assert not manifest.exists()
