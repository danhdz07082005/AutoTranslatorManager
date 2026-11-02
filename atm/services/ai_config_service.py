import json
import time
import urllib.request
import urllib.error
from typing import Optional, Dict, Any, Tuple
from atm.storage.repositories.settings_repository import SettingsRepository
from atm.utils.logger import get_logger

logger = get_logger(__name__, "ai_config.log")

SUPPORTED_LANGUAGES = {
    "auto": "Auto Detect",
    "ja": "Japanese",
    "en": "English",
    "zh": "Chinese (Simplified)",
    "zh-TW": "Chinese (Traditional)",
    "ko": "Korean",
    "vi": "Vietnamese",
    "th": "Thai",
    "id": "Indonesian",
    "ms": "Malay",
    "fr": "French",
    "de": "German",
    "es": "Spanish",
    "pt": "Portuguese",
    "ru": "Russian",
    "ar": "Arabic",
    "hi": "Hindi",
}

def detect_key_mismatch(provider: str, api_key: str) -> Optional[Dict[str, str]]:
    """Phát hiện nếu người dùng dán nhầm API key của hãng khác."""
    if not api_key:
        return None
    key = api_key.strip()
    provider = (provider or "").lower()

    if key.startswith("AIzaSy"):
        if provider != "gemini":
            return {
                "detected_provider": "gemini",
                "detected_name": "Google Gemini",
                "warning": f"API Key bắt đầu bằng 'AIzaSy' có vẻ là của Google Gemini, không phải của {provider.upper()}."
            }
    elif key.startswith("sk-ant-"):
        if provider != "claude":
            return {
                "detected_provider": "claude",
                "detected_name": "Anthropic Claude",
                "warning": f"API Key bắt đầu bằng 'sk-ant-' có vẻ là của Anthropic Claude, không phải của {provider.upper()}."
            }
    elif key.endswith(":fx"):
        if provider != "deepl":
            return {
                "detected_provider": "deepl",
                "detected_name": "DeepL (Free Tier)",
                "warning": f"API Key kết thúc bằng ':fx' có vẻ là của DeepL Free, không phải của {provider.upper()}."
            }
    return None

def detect_model_mismatch(provider: str, model: str) -> Optional[Dict[str, str]]:
    """Phát hiện nếu người dùng nhập model thuộc hãng khác."""
    if not model:
        return None
    m = model.strip().lower()
    prov = (provider or "").lower()
    if prov == "custom_llm":
        return None

    detected_prov = None
    detected_name = None

    if m.startswith("gemini-") or m.startswith("models/gemini"):
        detected_prov = "gemini"
        detected_name = "Google Gemini"
    elif m.startswith("claude-"):
        detected_prov = "claude"
        detected_name = "Anthropic Claude"
    elif m.startswith("deepseek-"):
        detected_prov = "deepseek"
        detected_name = "DeepSeek"
    elif m.startswith("moonshot-") or m.startswith("kimi-"):
        detected_prov = "kimi"
        detected_name = "Moonshot Kimi"
    elif m.startswith("gpt-") or m.startswith("o1-") or m.startswith("o3-") or m.startswith("o4-") or m.startswith("chatgpt-"):
        detected_prov = "openai"
        detected_name = "OpenAI"

    if detected_prov and detected_prov != prov:
        prov_names = {
            "gemini": "Google Gemini",
            "claude": "Anthropic Claude",
            "openai": "OpenAI",
            "deepseek": "DeepSeek",
            "kimi": "Moonshot Kimi",
        }
        prov_display = prov_names.get(prov, prov.upper())
        return {
            "detected_provider": detected_prov,
            "detected_name": detected_name,
            "warning": f"Mô hình '{model.strip()}' có vẻ là của {detected_name}, không phải của {prov_display}."
        }
    return None

def validate_api_key(provider: str, api_key: str) -> Tuple[bool, str]:
    """Kiểm tra tính hợp lệ của API key theo từng hãng (định dạng, độ dài tối thiểu).
    Trả về (is_valid, error_message).
    """
    if not api_key:
        return True, ""
    key = api_key.strip()
    if not key:
        return True, ""

    prov = (provider or "").lower()

    # Kiểm tra dán nhầm key của hãng khác (Soft Warning - không chặn)
    mismatch = detect_key_mismatch(prov, key)
    if mismatch:
        return True, mismatch["warning"]

    if prov == "gemini":
        if not key.startswith("AIzaSy"):
            return False, "Khóa Google Gemini không hợp lệ (phải bắt đầu bằng 'AIzaSy')."
        if len(key) < 30:
            return False, "Khóa Google Gemini quá ngắn (độ dài tối thiểu 30 ký tự)."
    elif prov == "claude":
        if not key.startswith("sk-ant-"):
            return False, "Khóa Anthropic Claude không hợp lệ (phải bắt đầu bằng 'sk-ant-')."
        if len(key) < 30:
            return False, "Khóa Anthropic Claude quá ngắn (độ dài tối thiểu 30 ký tự)."
    elif prov in ("openai", "deepseek", "kimi"):
        if not key.startswith("sk-"):
            return False, f"Khóa {prov.upper()} không hợp lệ (phải bắt đầu bằng 'sk-')."
        if len(key) < 20:
            return False, f"Khóa {prov.upper()} quá ngắn (độ dài tối thiểu 20 ký tự)."
    elif prov == "deepl":
        if len(key) < 20:
            return False, "Khóa DeepL API quá ngắn (độ dài tối thiểu 20 ký tự)."
    elif prov == "custom_llm":
        if len(key) < 3:
            return False, "Khóa Custom LLM quá ngắn (tối thiểu 3 ký tự nếu nhập)."
    else:
        if len(key) < 10:
            return False, "Khóa API không hợp lệ (độ dài quá ngắn)."

    return True, ""


class AiConfigService:
    """Service chịu trách nhiệm cấu hình AI, kiểm thử kết nối và danh mục mô hình."""
    def __init__(self, api=None, settings_repo: Optional[SettingsRepository] = None):
        self.api = api
        self._settings_repo = settings_repo or SettingsRepository()

    @property
    def settings_repo(self) -> SettingsRepository:
        if self.api is not None and hasattr(self.api, "settings_repo"):
            return self.api.settings_repo
        return self._settings_repo

    def detect_key_mismatch(self, provider: str, api_key: str) -> Optional[Dict[str, str]]:
        return detect_key_mismatch(provider, api_key)

    def detect_model_mismatch(self, provider: str, model: str) -> Optional[Dict[str, str]]:
        return detect_model_mismatch(provider, model)

    def validate_api_key(self, provider: str, api_key: str) -> Tuple[bool, str]:
        return validate_api_key(provider, api_key)

    def get_languages(self) -> Dict[str, str]:
        return SUPPORTED_LANGUAGES

    def get_settings(self) -> Dict[str, Any]:
        settings = self.settings_repo.load()
        data = settings.model_dump()
        for key_field in [
            "deepl_api_key",
            "gemini_api_key",
            "deepseek_api_key",
            "openai_api_key",
            "claude_api_key",
            "kimi_api_key",
            "custom_llm_api_key",
        ]:
            data[f"{key_field}_configured"] = bool(data.get(key_field))
            data.pop(key_field, None)
        data["custom_llm_configured"] = bool(data.get("custom_llm_model") and data.get("custom_llm_base_url"))
        return data

    def update_settings(self, **kwargs) -> Dict[str, Any]:
        key_warnings = []
        for prov in ["gemini", "deepseek", "openai", "claude", "kimi", "deepl", "custom_llm"]:
            key_name = f"{prov}_api_key"
            if key_name in kwargs and kwargs[key_name]:
                val = str(kwargs[key_name]).strip()
                is_valid, msg = validate_api_key(prov, val)
                if not is_valid:
                    return {
                        "status": "error",
                        "error": msg,
                        "code": "error.invalid_api_key_format",
                        "params": {"provider": prov}
                    }
                elif msg:
                    key_warnings.append(msg)

        for prov in ["gemini", "deepseek", "openai", "claude", "kimi"]:
            m_name = f"{prov}_model"
            if m_name in kwargs and kwargs[m_name]:
                m_val = str(kwargs[m_name]).strip().lower()
                kwargs[m_name] = m_val
                mismatch = detect_model_mismatch(prov, m_val)
                if mismatch:
                    return {
                        "status": "error",
                        "error": mismatch["warning"],
                        "code": "error.invalid_model_format",
                        "params": {"provider": prov, "model": m_val}
                    }

        if "ui_language" in kwargs and kwargs["ui_language"] is not None:
            if kwargs["ui_language"] not in ("vi", "en"):
                return {
                    "status": "error",
                    "error": f"Unsupported UI language: {kwargs['ui_language']}",
                    "code": "error.invalid_ui_language"
                }

        from atm.utils.security import validate_llm_base_url
        for url_key in [
            "gemini_base_url",
            "deepseek_base_url",
            "openai_base_url",
            "claude_base_url",
            "kimi_base_url",
            "custom_llm_base_url",
        ]:
            if url_key in kwargs and kwargs[url_key]:
                try:
                    kwargs[url_key] = validate_llm_base_url(str(kwargs[url_key]))
                except ValueError as ve:
                    return {
                        "status": "error",
                        "error": str(ve),
                        "code": "error.invalid_base_url"
                    }

        settings = self.settings_repo.load()
        for key in [
            "dark_mode",
            "ui_language",
            "deepl_api_key",
            "gemini_api_key",
            "gemini_model",
            "gemini_base_url",
            "deepseek_api_key",
            "deepseek_model",
            "deepseek_base_url",
            "openai_api_key",
            "openai_model",
            "openai_base_url",
            "claude_api_key",
            "claude_model",
            "claude_base_url",
            "kimi_api_key",
            "kimi_model",
            "kimi_base_url",
            "custom_llm_api_key",
            "custom_llm_base_url",
            "custom_llm_model",
        ]:
            if key in kwargs:
                val = kwargs[key]
                if val is not None:
                    setattr(settings, key, val)

        if "translation_memory_threshold" in kwargs:
            try:
                threshold = float(kwargs["translation_memory_threshold"])
                if not 0.0 <= threshold <= 1.0:
                    return {"status": "error", "error": "Translation-memory threshold must be between 0 and 1", "code": "error.invalid_threshold"}
                settings.translation_memory_threshold = threshold
            except (TypeError, ValueError):
                return {"status": "error", "error": "Invalid translation-memory threshold", "code": "error.invalid_threshold"}
        
        self.settings_repo.save(settings)
        res = {"status": "success"}
        if key_warnings:
            res["warning"] = " | ".join(key_warnings)
        return res

    def test_ai_connection(self, provider: str, api_key: Optional[str] = None, model: Optional[str] = None, base_url: Optional[str] = None) -> Dict[str, Any]:
        from atm.core.translation.translators import LLMTranslator
        
        settings = self.settings_repo.load()
        provider = (provider or "gemini").lower()
        
        if not api_key:
            api_key = getattr(settings, f"{provider}_api_key", "")
            
        if not model:
            model = getattr(settings, f"{provider}_model", None)
            
        if not base_url:
            base_url = getattr(settings, f"{provider}_base_url", "")
        if not base_url and provider == "custom_llm":
            base_url = "http://localhost:11434/v1"

        if not api_key and provider != "custom_llm":
            return {"status": "error", "error": "API Key is required", "code": "error.api_key_missing"}

        if api_key:
            is_valid, val_err = validate_api_key(provider, api_key)
            if not is_valid:
                return {
                    "status": "error",
                    "error": val_err,
                    "code": "error.invalid_api_key_format"
                }

        mismatch = detect_key_mismatch(provider, api_key)

        if model:
            if provider in ("gemini", "openai", "deepseek", "claude", "kimi"):
                model = model.strip().lower()
            else:
                model = model.strip()
            model_mismatch = detect_model_mismatch(provider, model)
            if model_mismatch:
                return {
                    "status": "error",
                    "error": model_mismatch["warning"],
                    "code": "error.invalid_model_format"
                }

        if provider == "deepl":
            if not api_key:
                return {"status": "error", "error": "DeepL API Key is required", "code": "error.api_key_missing"}
            from atm.core.translation.translators import DeepLTranslator
            translator = DeepLTranslator(api_key=api_key)
            start_time = time.time()
            try:
                res = translator.translate_batch(["Hello world"], target_lang="VI", source_lang="EN")
                latency_ms = int((time.time() - start_time) * 1000)
                if res and res[0] and res[0].strip():
                    return {
                        "status": "success",
                        "provider": "deepl",
                        "model": "DeepL API",
                        "latency_ms": latency_ms,
                        "result": res[0]
                    }
                else:
                    return {"status": "error", "error": "Empty response received from DeepL", "code": "error.api_empty_response", "latency_ms": latency_ms}
            except Exception as e:
                latency_ms = int((time.time() - start_time) * 1000)
                return {"status": "error", "error": str(e), "code": "error.api_connection_failed", "latency_ms": latency_ms}

        if base_url:
            from atm.utils.security import validate_llm_base_url
            try:
                base_url = validate_llm_base_url(base_url)
            except ValueError as ve:
                return {"status": "error", "error": str(ve), "code": "error.invalid_base_url"}

        translator = LLMTranslator(
            provider=provider,
            api_key=api_key or "",
            model=model,
            base_url=base_url,
            timeout=8.0,
        )

        start_time = time.time()
        try:
            res = translator._do_translate_batch(
                ["Hello world"], 
                target_lang="vi", 
                source_lang="en",
                disable_fallback=True
            )
            latency_ms = int((time.time() - start_time) * 1000)
            if res and res[0] and res[0].strip():
                ret = {
                    "status": "success",
                    "provider": provider,
                    "model": translator.model,
                    "latency_ms": latency_ms,
                    "result": res[0]
                }
                if mismatch:
                    ret["warning"] = mismatch["warning"]
                return ret
            else:
                return {
                    "status": "error",
                    "error": "Empty response received from AI model",
                    "code": "error.api_empty_response",
                    "latency_ms": latency_ms
                }
        except Exception as e:
            latency_ms = int((time.time() - start_time) * 1000)
            logger.error(f"Test AI connection failed for {provider}: {e}")
            err_msg = str(e)
            if "10061" in err_msg or "actively refused" in err_msg:
                target_host = base_url or "http://localhost:11434/v1"
                err_msg = f"Connection refused at {target_host}. Please make sure your local LLM server (e.g. Ollama/LM Studio) is running."
            if mismatch:
                err_msg += f" ({mismatch['warning']})"
            return {
                "status": "error",
                "error": err_msg,
                "code": "error.api_connection_failed",
                "latency_ms": latency_ms
            }

    def fetch_available_models(self, provider: str, api_key: Optional[str] = None, base_url: Optional[str] = None) -> Dict[str, Any]:
        settings = self.settings_repo.load()
        provider = (provider or "gemini").lower()
        if not api_key:
            api_key = getattr(settings, f"{provider}_api_key", "")
        if not base_url:
            base_url = getattr(settings, f"{provider}_base_url", "")

        if base_url:
            from atm.utils.security import validate_llm_base_url
            try:
                base_url = validate_llm_base_url(base_url)
            except ValueError as ve:
                return {"status": "error", "error": str(ve), "code": "error.invalid_base_url"}

        if not api_key and provider != "custom_llm":
            return {
                "status": "error",
                "error": "API Key is required to fetch models",
                "code": "error.api_key_missing"
            }

        try:
            if provider == "gemini":
                url = f"https://generativelanguage.googleapis.com/v1beta/models?key={api_key}"
                req = urllib.request.Request(url, headers={"User-Agent": "ATM-Client/2.0"})
                with urllib.request.urlopen(req, timeout=12.0) as resp:
                    data = json.loads(resp.read().decode("utf-8"))
                    models_list = []
                    for item in data.get("models", []):
                        methods = item.get("supportedGenerationMethods", [])
                        if "generateContent" in methods:
                            name = item.get("name", "")
                            if name.startswith("models/"):
                                name = name[7:]
                            if not any(x in name for x in ("embedding", "aqa", "imagen", "tts", "whisper")):
                                models_list.append(name)
                    models_list.sort(reverse=True)
                    return {"status": "success", "provider": provider, "models": models_list}

            elif provider == "claude":
                endpoint = (base_url or "https://api.anthropic.com/v1").rstrip("/") + "/models"
                headers = {
                    "x-api-key": api_key,
                    "anthropic-version": "2023-06-01",
                    "User-Agent": "ATM-Client/2.0"
                }
                req = urllib.request.Request(endpoint, headers=headers)
                with urllib.request.urlopen(req, timeout=12.0) as resp:
                    data = json.loads(resp.read().decode("utf-8"))
                    raw = data.get("data", [])
                    models_list = [m.get("id") for m in raw if isinstance(m, dict) and m.get("id")]
                    return {"status": "success", "provider": provider, "models": models_list}

            else:
                default_urls = {
                    "openai": "https://api.openai.com/v1",
                    "deepseek": "https://api.deepseek.com",
                    "kimi": "https://api.moonshot.cn/v1",
                    "custom_llm": "http://localhost:11434/v1",
                }
                url_root = (base_url or default_urls.get(provider, "https://api.openai.com/v1")).rstrip("/")
                endpoint = f"{url_root}/models"
                headers = {"User-Agent": "ATM-Client/2.0"}
                if api_key:
                    headers["Authorization"] = f"Bearer {api_key}"
                req = urllib.request.Request(endpoint, headers=headers)
                with urllib.request.urlopen(req, timeout=12.0) as resp:
                    data = json.loads(resp.read().decode("utf-8"))
                    raw_items = data.get("data", []) if isinstance(data, dict) else data
                    models_list = []
                    if isinstance(raw_items, list):
                        for m in raw_items:
                            if isinstance(m, dict) and "id" in m:
                                mid = m["id"]
                                if not any(x in mid.lower() for x in ("whisper", "tts", "dall-e", "embedding", "text-embedding", "babbage", "davinci", "moderation")):
                                    models_list.append(mid)
                            elif isinstance(m, str):
                                models_list.append(m)
                    models_list.sort(reverse=True)
                    return {"status": "success", "provider": provider, "models": models_list}

        except urllib.error.HTTPError as e:
            err_body = ""
            try:
                raw = e.read().decode("utf-8", errors="ignore")
                parsed = json.loads(raw)
                if isinstance(parsed, dict):
                    err_obj = parsed.get("error") or parsed.get("message")
                    if isinstance(err_obj, dict):
                        err_body = err_obj.get("message") or str(err_obj)
                    else:
                        err_body = str(err_obj)
            except Exception:
                pass
            detail = f": {err_body}" if err_body else ""
            if e.code in (401, 403):
                return {"status": "error", "error": f"Invalid API Key or unauthorized account{detail}", "code": "error.api_unauthorized"}
            return {"status": "error", "error": f"Failed to fetch models from provider{detail}", "code": "error.api_connection_failed"}
        except Exception as e:
            return {"status": "error", "error": str(e), "code": "error.api_connection_failed"}
