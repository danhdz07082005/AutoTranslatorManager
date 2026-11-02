import pytest
from fastapi.testclient import TestClient
from atm.config.schema import GameProfile
from atm.ui.api import BackendApi
from atm.ui.fastapi_app import create_fastapi_app
from atm.core.translation.cache_manager import TranslationCache


class TestUnityRealtimeGateway:
    def test_gateway_glossary_and_global_cache_hit_records_to_game_lines(self):
        api = BackendApi()
        prof = GameProfile(
            id="unity_gw_game",
            game_name="UnityGW",
            exe_path="C:/GW/Game.exe",
            engine="Unity IL2CPP",
            input_lang="en",
            output_lang="vi",
            glossary={"Excalibur": "Kiếm Thánh Excalibur"},
        )
        api.profile_repo.save(prof)

        # 1. Case-insensitive Glossary hit -> must return glossary value and record to game_lines
        res_gloss = api.translate_unity_text("excalibur", from_lang="en", to_lang="vi", game_id=prof.id)
        assert res_gloss == "Kiếm Thánh Excalibur"

        # 2. Pre-populated Global Cache hit -> must return cached translation AND record to game_lines for Editor
        cache = TranslationCache()
        cache.set("en", "vi", "Main Menu", "Menu Chính", category="dialogue")

        res_cache = api.translate_unity_text("Main Menu", from_lang="en", to_lang="vi", game_id=prof.id)
        assert res_cache == "Menu Chính"

        gl_repo = api.game_service._get_game_lines_repo()
        all_lines = gl_repo.get_all_by_game(prof.id)
        assert "Main Menu" in all_lines, "Global Cache hit was NOT recorded into game_lines for the active game!"
        assert all_lines["Main Menu"] == "Menu Chính"

    def test_gateway_llm_fallback_protects_glossary_and_google_does_not_double_retry(self, monkeypatch):
        api = BackendApi()
        prof = GameProfile(
            id="unity_fb_game",
            game_name="UnityFB",
            exe_path="C:/FB/Game.exe",
            engine="Unity IL2CPP",
            translator="gemini",
            input_lang="en",
            output_lang="vi",
            glossary={"Aldebaran": "Sao Aldebaran"},
        )
        api.profile_repo.save(prof)

        # Make LLMTranslator raise an error so it falls back to GoogleTranslator
        from atm.core.translation.translators import LLMTranslator, GoogleTranslator
        monkeypatch.setattr(
            LLMTranslator,
            "translate_batch",
            lambda self, *a, **kw: (_ for _ in ()).throw(RuntimeError("LLM quota exceeded")),
        )

        google_calls = []

        def fake_google_batch(self, texts, target_lang, source_lang="auto", **kwargs):
            google_calls.append(texts[0])
            # Simulate Google translating text while preserving placeholder token
            return [texts[0].replace("Welcome to", "Chào mừng đến")]

        monkeypatch.setattr(GoogleTranslator, "translate_batch", fake_google_batch)

        out = api.translate_unity_text("Welcome to Aldebaran", from_lang="en", to_lang="vi", game_id=prof.id)
        assert "Sao Aldebaran" in out, f"Fallback to Google did not protect/restore glossary term! Got: {out}"
        assert len(google_calls) == 1

        # Now test when translator IS 'google' and Google fails: it must NOT call GoogleTranslator twice!
        prof.translator = "google"
        api.profile_repo.save(prof)
        google_fail_calls = []

        def failing_google_batch(self, texts, *a, **kw):
            google_fail_calls.append(texts[0])
            raise RuntimeError("Network down")

        monkeypatch.setattr(GoogleTranslator, "translate_batch", failing_google_batch)
        res_fail = api.translate_unity_text("Uncached line", from_lang="en", to_lang="vi", game_id=prof.id)
        assert res_fail == "Uncached line"
        assert len(google_fail_calls) == 1, f"GoogleTranslator was called {len(google_fail_calls)} times on failure!"


class TestEditorGlossaryAndAiConfigServices:
    def test_editor_service_validation_and_optimistic_locking(self):
        api = BackendApi()
        prof = GameProfile(id="ed_game", game_name="EdGame", exe_path="C:/Ed/Game.exe", output_lang="vi")
        api.profile_repo.save(prof)

        gl_repo = api.game_service._get_game_lines_repo()
        gl_repo.insert_or_ignore(prof.id, "Sword", "Kiếm", category="ui")
        items = gl_repo.list_by_game(prof.id)["items"]
        item_id = items[0]["id"]

        # Valid update
        res_ok = api.update_game_translation(prof.id, item_id, "Thanh Kiếm", expected_version=1)
        assert res_ok["status"] == "success"
        assert res_ok["version"] == 2

        # Conflict on old version
        res_conf = api.update_game_translation(prof.id, item_id, "Outdated", expected_version=1)
        assert res_conf["status"] == "conflict"
        assert res_conf["code"] == 409

        # Batch update with malformed non-dict elements must return clean error, not TypeError
        res_bad_batch = api.batch_update_game_translations(prof.id, [None, 123])
        assert res_bad_batch["status"] == "error"

    def test_ai_config_service_validates_language_keys_and_ssrf_urls(self):
        api = BackendApi()

        # Invalid API key format
        res_bad_key = api.update_settings(gemini_api_key="invalid_short_key")
        assert res_bad_key["status"] == "error"
        assert res_bad_key["code"] == "error.invalid_api_key_format"

        # Invalid ui_language must be rejected
        res_bad_lang = api.update_settings(ui_language="invalid_lang")
        assert res_bad_lang["status"] == "error"

        # Unsafe SSRF base_url in update_settings must be rejected
        res_ssrf_save = api.update_settings(custom_llm_base_url="file:///C:/Windows/System32/drivers/etc/hosts")
        assert res_ssrf_save["status"] == "error"

        # Unsafe SSRF base_url in fetch_available_models must be rejected
        res_ssrf_fetch = api.fetch_available_models("custom_llm", base_url="file:///C:/Windows/win.ini")
        assert res_ssrf_fetch["status"] == "error"


class TestFastAPITransportAndAdversarialRequests:
    def test_fastapi_routes_and_malformed_json_resilience(self):
        api = BackendApi()
        app = create_fastapi_app(api)
        client = TestClient(app)

        # GET routes
        assert client.get("/api/games").status_code == 200
        assert client.get("/api/languages").status_code == 200
        assert client.get("/api/settings").status_code == 200
        assert client.get("/api/data/stats").status_code == 200

        # Unity Gateway plain-text contract
        gw_resp = client.get("/api/translate/unity?text=&from=auto&to=vi")
        assert gw_resp.status_code == 200
        assert "text/plain" in gw_resp.headers["content-type"]

        # Adversarial POST bodies (null, array, invalid JSON) must NOT cause unhandled 500 AttributeError
        for endpoint in [
            "/api/games/start",
            "/api/games/stop",
            "/api/games/delete",
            "/api/settings",
            "/api/data/clear",
            "/api/qa/validate",
        ]:
            r_null = client.post(endpoint, content="null", headers={"Content-Type": "application/json"})
            assert r_null.status_code < 500, f"{endpoint} crashed with 500 on 'null' JSON body!"

            r_bad = client.post(endpoint, content="{bad json", headers={"Content-Type": "application/json"})
            assert r_bad.status_code < 500, f"{endpoint} crashed with 500 on malformed JSON body!"
