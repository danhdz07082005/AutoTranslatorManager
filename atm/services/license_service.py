"""
Isolated License & Free-Quota Gatekeeper Service (Option A: Google Sheets + Apps Script).

Self-contained module storing state in `<app_data_dir>/license.json` so that:
1. First `FREE_GAME_LIMIT` completed games are 100% free (re-translating/syncing them stays free).
2. Starting from the 4th new game, a one-time License Key is required.
3. Removing this paywall later only requires deleting this file and removing 3 small hooks.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import os
import platform
import re
import threading
import time
import urllib.error
import urllib.request
import uuid
from typing import Any, Dict, Optional

from atm.utils import paths
from atm.utils.logger import get_logger

logger = get_logger(__name__, "license.log")

# ==============================================================================
# CONFIGURATION (Paste your deployed Google Apps Script Web App /exec URL here)
# ==============================================================================
FREE_GAME_LIMIT = 3
UNITY_MIN_LINES_COMPLETED = 20

APPS_SCRIPT_VERIFY_URL = os.environ.get(
    "ATM_LICENSE_VERIFY_URL",
    ""  # Ví dụ: "https://script.google.com/macros/s/AKfycbx.../exec"
)

# Must match SHARED_SECRET inside scripts/google_apps_script_license.gs
LICENSE_SHARED_SECRET = os.environ.get(
    "ATM_LICENSE_SECRET",
    "DANH0708"
)

_KEY_PATTERN = re.compile(r"^ATM-[A-Z2-9]{4}-[A-Z2-9]{4}-[A-Z2-9]{4}-[A-Z2-9]{4}$")
_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"  # Ambiguity-free (no 0/O/1/I)


def compute_key_checksum(body_without_checksum: str, secret: str = LICENSE_SHARED_SECRET) -> str:
    """Compute 4-char ambiguity-free checksum for key body `ATM-XXXX-XXXX-XXXX`."""
    digest = hmac.new(
        secret.encode("utf-8"),
        f"KEYCHK:{body_without_checksum}".encode("utf-8"),
        hashlib.sha256,
    ).digest()
    return "".join(_ALPHABET[b % len(_ALPHABET)] for b in digest[:4])


def verify_key_format(raw_key: str, secret: str = LICENSE_SHARED_SECRET) -> Optional[str]:
    """Normalize and verify offline key syntax + 4-char checksum. Returns normalized key or None."""
    if not isinstance(raw_key, str):
        return None
    cleaned = raw_key.strip().upper()
    if not _KEY_PATTERN.match(cleaned):
        return None
    body, checksum = cleaned.rsplit("-", 1)
    expected = compute_key_checksum(body, secret=secret)
    if not hmac.compare_digest(checksum, expected):
        return None
    return cleaned


def compute_activation_signature(license_key: str, machine_id: str, secret: str = LICENSE_SHARED_SECRET) -> str:
    """Compute HMAC-SHA256 hex certificate binding `license_key` to `machine_id`."""
    msg = f"{license_key.strip().upper()}:{machine_id.strip().upper()}:ACTIVE"
    return hmac.new(secret.encode("utf-8"), msg.encode("utf-8"), hashlib.sha256).hexdigest()


def get_machine_id() -> str:
    """Derive a stable, anonymous hardware fingerprint (`ATM-XXXX-XXXX`) without exposing PII."""
    raw_seed = ""
    if os.name == "nt":
        try:
            import winreg
            with winreg.OpenKey(
                winreg.HKEY_LOCAL_MACHINE,
                r"SOFTWARE\Microsoft\Cryptography",
                0,
                winreg.KEY_READ | getattr(winreg, "KEY_WOW64_64KEY", 0),
            ) as reg_key:
                guid, _ = winreg.QueryValueEx(reg_key, "MachineGuid")
                if guid:
                    raw_seed = str(guid).strip()
        except Exception:
            raw_seed = ""

    if not raw_seed:
        raw_seed = f"{uuid.getnode()}:{platform.node()}:{platform.machine()}"

    digest = hashlib.sha256(f"ATM-HWID:{raw_seed}".encode("utf-8")).hexdigest().upper()
    return f"ATM-{digest[:4]}-{digest[4:8]}"


class LicenseService:
    """Thread-safe quota tracker and one-time License Key verifier."""

    _lock = threading.RLock()

    def __init__(self, verify_url: Optional[str] = None, secret: Optional[str] = None):
        self._verify_url_override = verify_url
        self._secret_override = secret

    @property
    def verify_url(self) -> str:
        if self._verify_url_override is not None:
            return self._verify_url_override.strip()
        return os.environ.get("ATM_LICENSE_VERIFY_URL", APPS_SCRIPT_VERIFY_URL).strip()

    @property
    def secret(self) -> str:
        if self._secret_override is not None:
            return self._secret_override
        return os.environ.get("ATM_LICENSE_SECRET", LICENSE_SHARED_SECRET)

    def _license_file_path(self) -> str:
        return os.path.join(paths.get_app_data_dir(), "license.json")

    def _load_state(self) -> Dict[str, Any]:
        fp = self._license_file_path()
        if not os.path.exists(fp):
            return {"completed_games": [], "license_key": "", "machine_id": "", "signature": "", "activated_at": 0}
        try:
            with open(fp, "r", encoding="utf-8") as f:
                data = json.load(f)
            if not isinstance(data, dict):
                return {"completed_games": [], "license_key": "", "machine_id": "", "signature": "", "activated_at": 0}
            if not isinstance(data.get("completed_games"), list):
                data["completed_games"] = []
            return data
        except Exception as e:
            logger.warning(f"Failed to read license.json, resetting default view: {e}")
            return {"completed_games": [], "license_key": "", "machine_id": "", "signature": "", "activated_at": 0}

    def _save_state(self, state: Dict[str, Any]) -> None:
        fp = self._license_file_path()
        os.makedirs(os.path.dirname(fp), exist_ok=True)
        tmp_fp = fp + ".tmp"
        with open(tmp_fp, "w", encoding="utf-8") as f:
            json.dump(state, f, indent=2, ensure_ascii=False)
        os.replace(tmp_fp, fp)

    @staticmethod
    def _game_slot_token(game_id: str, exe_path: Optional[str] = None) -> str:
        """Canonical slot key using normalized exe_path (prevents delete-and-readd issues)."""
        if exe_path and isinstance(exe_path, str) and exe_path.strip():
            norm = os.path.normcase(os.path.normpath(exe_path.strip()))
            digest = hashlib.sha256(norm.encode("utf-8")).hexdigest()[:16]
            return f"exe:{digest}"
        return f"id:{game_id}"

    def is_pro(self, state: Optional[Dict[str, Any]] = None) -> bool:
        """Verify offline HMAC certificate bound to this machine's hardware ID."""
        st = state if state is not None else self._load_state()
        key = str(st.get("license_key") or "").strip().upper()
        sig = str(st.get("signature") or "").strip().lower()
        if not key or not sig:
            return False
        current_hw = get_machine_id()
        expected_sig = compute_activation_signature(key, current_hw, secret=self.secret).lower()
        return hmac.compare_digest(sig, expected_sig)

    def get_status(self) -> Dict[str, Any]:
        """Return current quota and Pro activation status for UI display."""
        with self._lock:
            st = self._load_state()
            pro = self.is_pro(st)
            used = len(set(st.get("completed_games", [])))
            masked_key = ""
            raw_key = str(st.get("license_key") or "")
            if pro and len(raw_key) >= 8:
                masked_key = f"{raw_key[:8]}••••{raw_key[-4:]}"
            return {
                "status": "success",
                "is_pro": pro,
                "used_games": used,
                "free_limit": FREE_GAME_LIMIT,
                "remaining_free": max(0, FREE_GAME_LIMIT - used),
                "license_key_masked": masked_key,
            }

    def check_can_start(self, game_id: str, exe_path: Optional[str] = None) -> Optional[Dict[str, Any]]:
        """Return None if allowed to translate, or a `payment_required` response dict if blocked."""
        with self._lock:
            st = self._load_state()
            if self.is_pro(st):
                return None

            completed = set(st.get("completed_games", []))
            slot_exe = self._game_slot_token(game_id, exe_path)
            slot_id = f"id:{game_id}"

            # Already one of the user's completed free games -> always allow re-translate / play
            if slot_exe in completed or slot_id in completed or game_id in completed:
                return None

            if len(completed) >= FREE_GAME_LIMIT:
                return {
                    "status": "payment_required",
                    "code": "license.limit_reached",
                    "used_games": len(completed),
                    "free_limit": FREE_GAME_LIMIT,
                }
            return None

    def mark_game_completed(self, game_id: str, exe_path: Optional[str] = None) -> None:
        """Record a game as completed toward the free quota (idempotent)."""
        if not game_id:
            return
        with self._lock:
            st = self._load_state()
            completed = list(st.get("completed_games", []))
            slot = self._game_slot_token(game_id, exe_path)
            if slot not in completed and f"id:{game_id}" not in completed:
                completed.append(slot)
                st["completed_games"] = completed
                self._save_state(st)
                logger.info(f"Recorded completed game slot {slot} ({len(completed)}/{FREE_GAME_LIMIT} used).")

    def activate_key(self, raw_key: str) -> Dict[str, Any]:
        """Validate key syntax locally, then redeem one-time key via Google Apps Script."""
        normalized_key = verify_key_format(raw_key, secret=self.secret)
        if not normalized_key:
            return {"status": "error", "code": "license.invalid_key", "error": "Invalid License Key format."}

        url = self.verify_url
        if not url or not url.startswith("https://"):
            return {
                "status": "error",
                "code": "license.server_not_configured",
                "error": "Activation server URL is not configured.",
            }

        hw_id = get_machine_id()
        payload = json.dumps({
            "action": "activate",
            "key": normalized_key,
            "machine_id": hw_id,
        }).encode("utf-8")

        try:
            req = urllib.request.Request(
                url,
                data=payload,
                headers={"Content-Type": "application/json", "Accept": "application/json"},
                method="POST",
            )
            with urllib.request.urlopen(req, timeout=15) as resp:
                raw_body = resp.read().decode("utf-8", errors="replace")
            data = json.loads(raw_body)
        except urllib.error.URLError as e:
            logger.error(f"Network error activating license key: {e}")
            return {"status": "error", "code": "license.network_error", "error": str(e)}
        except Exception as e:
            logger.error(f"Unexpected response from license server: {e}")
            return {"status": "error", "code": "license.server_error", "error": str(e)}

        if not isinstance(data, dict) or data.get("status") != "success":
            err_code = (data.get("code") if isinstance(data, dict) else None) or "license.activation_failed"
            err_msg = (data.get("message") if isinstance(data, dict) else None) or "Activation failed."
            return {"status": "error", "code": err_code, "error": err_msg}

        server_sig = str(data.get("signature") or "").strip().lower()
        expected_sig = compute_activation_signature(normalized_key, hw_id, secret=self.secret).lower()
        if not hmac.compare_digest(server_sig, expected_sig):
            logger.error("Server signature mismatch during license activation!")
            return {"status": "error", "code": "license.invalid_signature", "error": "Invalid server signature."}

        with self._lock:
            st = self._load_state()
            st.update({
                "license_key": normalized_key,
                "machine_id": hw_id,
                "signature": expected_sig,
                "activated_at": int(time.time()),
            })
            self._save_state(st)

        logger.info(f"Pro license activated successfully on {hw_id}.")
        return self.get_status()
