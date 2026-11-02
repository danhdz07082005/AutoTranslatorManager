import json
import threading
import pytest
from atm.config.schema import GameProfile
from atm.core.translation.placeholders import PlaceholderManager
from atm.core.translation.limiter import ProviderLimiter
from atm.core.translation.translators import LLMTranslator
from atm.core.translation.rpgmaker_translator import RPGMakerTranslator


class TestPlaceholderManager:
    def test_protect_and_restore_all_token_types(self):
        raw = r"\C[1]Hello\C[0] %s, welcome to {city} <color=#ff0000>[player]</color>!"
        protected, ph_list = PlaceholderManager.protect(raw)

        assert "<PH_1>" in protected
        assert len(ph_list) == 7
        assert PlaceholderManager.validate(protected, ph_list) is True

        # Simulate LLM altering case and spacing of placeholder tags
        mutated = protected.replace("<PH_1>", "<ph_1>").replace("<PH_2>", "< PH_2 >")
        assert PlaceholderManager.validate(mutated, ph_list) is True

        restored = PlaceholderManager.restore(mutated, ph_list)
        assert restored == raw

    def test_validate_handles_missing_tokens_and_none_text(self):
        raw = r"HP: \V[10]"
        _, ph_list = PlaceholderManager.protect(raw)

        assert PlaceholderManager.validate("HP: 100 (missing token)", ph_list) is False
        assert PlaceholderManager.validate("", ph_list) is False
        assert PlaceholderManager.validate(None, ph_list) is False
        assert PlaceholderManager.validate(None, []) is True


class TestProviderLimiter:
    def test_limiter_policy_and_cancellation(self):
        limiter = ProviderLimiter()
        pol = limiter.get_policy("gemini")
        assert pol.max_concurrent >= 1

        ev = threading.Event()
        assert limiter.acquire("gemini", cancel_token=ev) is True
        ev.set()
        assert limiter.acquire("gemini", cancel_token=ev) is False
        assert limiter.acquire("gemini", cancel_token=lambda: True) is False


class TestLLMTranslatorJsonAndBatching:
    def test_parse_llm_json_anchor_id_out_of_order_and_salvage(self):
        translator = LLMTranslator(provider="gemini", api_key="AIzaSyDummyKeyForTesting1234567890")

        # 1. Out-of-order Anchor ID JSON inside markdown code fence
        raw_fence = """```json
        [
          {"id": 2, "dst": "Ba"},
          {"id": 0, "dst": "Một"},
          {"id": 1, "dst": "Hai"}
        ]
        ```"""
        parsed = translator._parse_llm_json(raw_fence, expected_len=3)
        assert parsed == ["Một", "Hai", "Ba"]

        # 2. Truncated JSON salvage
        truncated = '[{"id": 0, "dst": "Dòng 1"}, {"id": 1, "dst": "Dòng 2"'
        salvaged = translator._parse_llm_json(truncated, expected_len=2, allow_partial=True)
        assert salvaged is not None
        assert salvaged[0] == "Dòng 1"

    def test_translate_batch_with_speaker_and_context(self, monkeypatch):
        translator = LLMTranslator(provider="gemini", api_key="AIzaSyDummyKeyForTesting1234567890")
        captured_payloads = []

        def fake_call_api(endpoint: str, system_prompt: str, user_content: str) -> str:
            items = json.loads(user_content)
            captured_payloads.extend(items)
            out = [{"id": it["id"], "dst": f"VI:{it['src']}"} for it in items]
            return json.dumps(out, ensure_ascii=False)

        monkeypatch.setattr(translator, "_call_openai_compatible_api", fake_call_api)

        texts = ["Good morning!", "Where are we going?"]
        meta = [
            {"speaker": "Alice", "context_prev": []},
            {"speaker": "Bob", "context_prev": ["Good morning!"]},
        ]
        res = translator._do_translate_batch(texts, "vi", "en", chunk_metadata=meta, disable_fallback=True)
        assert res == ["VI:Good morning!", "VI:Where are we going?"]
        assert captured_payloads[0].get("speaker") == "Alice"
        assert captured_payloads[1].get("speaker") == "Bob"
        assert captured_payloads[1].get("context_prev") == ["Good morning!"]


class TestRPGMakerExtractionAndRevert:
    def test_rpgmaker_speaker_tracking_and_scene_reset(self, tmp_path):
        game_dir = tmp_path / "RPGGame"
        data_dir = game_dir / "data"
        data_dir.mkdir(parents=True)

        map_data = {
            "events": [
                None,
                {
                    "id": 1,
                    "pages": [
                        {
                            "list": [
                                {"code": 101, "parameters": ["Actor1", 0, 0, 2, "HeroName"]},
                                {"code": 401, "parameters": ["Hello there!"]},
                                {"code": 201, "parameters": [0, 2, 10, 10, 0, 0]},  # Transfer player -> resets speaker
                                {"code": 401, "parameters": ["Narrator line after transfer."]},
                                {"code": 0, "parameters": []},
                            ]
                        }
                    ],
                },
            ]
        }
        (data_dir / "Map001.json").write_text(json.dumps(map_data), encoding="utf-8")
        (data_dir / "System.json").write_text(json.dumps({"gameTitle": "TestRPG"}), encoding="utf-8")

        from atm.core.translation.rpgmaker_translator import visit
        entries = list(visit(map_data, source_file="Map001.json"))

        hello_entry = next((e for e in entries if e.original_text == "Hello there!"), None)
        narrator_entry = next((e for e in entries if e.original_text == "Narrator line after transfer."), None)

        assert hello_entry is not None
        assert hello_entry.speaker == "HeroName"
        assert narrator_entry is not None
        assert narrator_entry.speaker is None
