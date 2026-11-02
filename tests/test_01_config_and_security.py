import os
import pytest
from pydantic import ValidationError
from atm.config.schema import AppSettings, GameProfile
from atm.utils.security import is_valid_id, is_safe_path
from atm.core.translation.translators import validate_llm_base_url
from atm.core.platform.diagnostics import (
    detect_anti_cheat,
    check_directory_permissions,
    is_game_requiring_admin,
)


class TestConfigSchema:
    def test_app_settings_defaults_and_bounds(self):
        s = AppSettings()
        assert s.ui_language in ("vi", "en")
        assert 0.0 <= s.translation_memory_threshold <= 1.0

        with pytest.raises(ValidationError):
            AppSettings(ui_language="fr")

        with pytest.raises(ValidationError):
            AppSettings(translation_memory_threshold=1.5)

        with pytest.raises(ValidationError):
            AppSettings(translation_memory_threshold=-0.1)

    def test_game_profile_defaults_and_required_fields(self):
        p = GameProfile(game_name="Test Game", exe_path="C:/Games/Test/Game.exe")
        assert p.id and len(p.id) > 8
        assert p.engine == "Unity IL2CPP"
        assert p.glossary == {}
        assert p.persistent_mod is False

        with pytest.raises(ValidationError):
            GameProfile(exe_path="C:/Games/Test/Game.exe")


class TestSecurityValidation:
    @pytest.mark.parametrize("valid_id", [
        "df1e2158-9ac8-4513-ae79-128c90d11f4b",
        "game_01",
        "SimpleID123",
    ])
    def test_is_valid_id_accepts_clean_ids(self, valid_id):
        assert is_valid_id(valid_id) is True

    @pytest.mark.parametrize("invalid_id", [
        None,
        "",
        "   ",
        "../etc/passwd",
        "game/id",
        "game\\id",
        "game id",
        "  leading_space",
        "trailing_space  ",
        "newline_id\n",
        "id;rm -rf",
        12345,
    ])
    def test_is_valid_id_rejects_malformed_or_padded_ids(self, invalid_id):
        assert is_valid_id(invalid_id) is False

    def test_is_safe_path_valid_and_invalid(self, tmp_path):
        base = tmp_path / "safe_root"
        base.mkdir()
        sub = base / "nested" / "file.txt"
        sub.parent.mkdir(parents=True)
        sub.write_text("ok", encoding="utf-8")

        outside = tmp_path / "safe_root_sibling" / "evil.txt"
        outside.parent.mkdir(parents=True)
        outside.write_text("no", encoding="utf-8")

        assert is_safe_path(str(base), str(sub)) is True
        assert is_safe_path(str(base), str(base)) is True
        assert is_safe_path(str(base), str(outside)) is False
        assert is_safe_path(str(base), str(base / ".." / "evil.txt")) is False
        # Empty or invalid inputs must be rejected even if cwd is inside base
        assert is_safe_path(str(base), "") is False
        assert is_safe_path("", str(sub)) is False
        assert is_safe_path(None, str(sub)) is False
        assert is_safe_path(str(base), None) is False

    @pytest.mark.parametrize("safe_url", [
        "https://api.openai.com/v1",
        "http://localhost:11434/v1",
        "http://127.0.0.1:8080/v1",
    ])
    def test_validate_llm_base_url_accepts_safe_urls(self, safe_url):
        assert validate_llm_base_url(safe_url) == safe_url

    @pytest.mark.parametrize("unsafe_url", [
        "file:///C:/Windows/System32/drivers/etc/hosts",
        "ftp://example.com/resource",
        "javascript:alert(1)",
        "http://169.254.169.254/latest/meta-data/",
    ])
    def test_validate_llm_base_url_blocks_ssrf_and_bad_schemes(self, unsafe_url):
        with pytest.raises(ValueError):
            validate_llm_base_url(unsafe_url)


class TestPlatformDiagnostics:
    def test_detect_anti_cheat_signatures(self, tmp_path):
        clean_dir = tmp_path / "CleanGame"
        clean_dir.mkdir()
        (clean_dir / "Game.exe").touch()
        assert detect_anti_cheat(str(clean_dir)) is None

        eac_dir = tmp_path / "EACGame"
        eac_dir.mkdir()
        (eac_dir / "EasyAntiCheat_x64.dll").touch()
        assert detect_anti_cheat(str(eac_dir)) == "EasyAntiCheat"

        be_dir = tmp_path / "BEGame"
        (be_dir / "BattlEye").mkdir(parents=True)
        assert detect_anti_cheat(str(be_dir)) == "BattlEye"

        assert detect_anti_cheat("") is None
        assert detect_anti_cheat(str(tmp_path / "NonExistent")) is None

    def test_check_directory_permissions(self, tmp_path):
        writable_dir = tmp_path / "Writable"
        writable_dir.mkdir()
        assert check_directory_permissions(str(writable_dir)) is True
        # Ensure temp probe file is cleaned up
        assert list(writable_dir.iterdir()) == []
        assert check_directory_permissions(str(tmp_path / "MissingDir")) is False

    def test_is_game_requiring_admin(self, tmp_path):
        normal_exe = tmp_path / "normal.exe"
        normal_exe.write_bytes(b"MZ\x00\x00asInvoker")
        assert is_game_requiring_admin(str(normal_exe)) is False

        admin_exe = tmp_path / "admin.exe"
        admin_exe.write_bytes(b"MZ\x00\x00<requestedExecutionLevel level=\"requireAdministrator\" />")
        assert is_game_requiring_admin(str(admin_exe)) is True
        assert is_game_requiring_admin(str(tmp_path / "missing.exe")) is False
