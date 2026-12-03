import http.server
import json
import os
import subprocess
import threading
import pytest
from fastapi.testclient import TestClient

from atm.config.schema import GameProfile
from atm.services.license_service import (
    FREE_GAME_LIMIT,
    UNITY_MIN_LINES_COMPLETED,
    LicenseService,
    compute_activation_signature,
    compute_key_checksum,
    verify_key_format,
)
from atm.ui.api import BackendApi
from atm.ui.fastapi_app import create_fastapi_app
from scripts.generate_license_keys import generate_batch, generate_single_key


class TestLicensePaywallAndAppsScriptParity:
    def test_key_generator_and_offline_checksum_validation(self):
        secret = "UNIT_TEST_SECRET_2026"
        keys = generate_batch(20, secret=secret)
        assert len(keys) == 20

        for k in keys:
            assert verify_key_format(k, secret=secret) == k
            assert verify_key_format(f"  {k.lower()}  ", secret=secret) == k

        # Tamper 1 character -> immediately rejected offline without hitting server
        sample = keys[0]
        tampered = sample[:-1] + ("A" if sample[-1] != "A" else "B")
        assert verify_key_format(tampered, secret=secret) is None
        assert verify_key_format("INVALID-KEY", secret=secret) is None
        assert verify_key_format("", secret=secret) is None

    def test_apps_script_js_crypto_matches_python_byte_for_byte(self):
        """Verify Google Apps Script signed-byte HMAC & key checksum logic matches Python 100%."""
        base_dir = os.path.dirname(os.path.dirname(__file__))
        gs_path = os.path.join(base_dir, "scripts", "google_apps_script_license.gs")
        assert os.path.isfile(gs_path)

        secret = "ATM_PRO_2026_TEST_PARITY_SECRET"
        body = "ATM-7K9P-3M2X-Q8WN"
        full_key = f"{body}-{compute_key_checksum(body, secret=secret)}"
        machine_id = "ATM-8F3A-91C2"

        # Simulate Apps Script's Java signed byte[] (-128..127) inside Node.js
        node_script = f"""
        const crypto = require('crypto');
        const fs = require('fs');
        const gsCode = fs.readFileSync({repr(gs_path)}, 'utf8');

        const Utilities = {{
            Charset: {{ UTF_8: 'utf8' }},
            computeHmacSha256Signature: (value, key) => {{
                const buf = crypto.createHmac('sha256', Buffer.from(key, 'utf8'))
                                  .update(Buffer.from(value, 'utf8'))
                                  .digest();
                // Convert unsigned 0..255 into Java signed byte -128..127 just like Apps Script!
                return Array.from(buf).map(b => (b >= 128 ? b - 256 : b));
            }}
        }};

        eval(gsCode);
        const chk = computeKeyChecksum({repr(body)}, {repr(secret)});
        const sig = computeHmacHex({repr(full_key + ':' + machine_id + ':ACTIVE')}, {repr(secret)});
        console.log(JSON.stringify({{ chk, sig }}));
        """
        proc = subprocess.run(["node", "-e", node_script], capture_output=True, text=True)
        assert proc.returncode == 0, f"Node evaluation of .gs failed: {proc.stderr}"
        out = json.loads(proc.stdout.strip())

        assert out["chk"] == compute_key_checksum(body, secret=secret)
        assert out["sig"] == compute_activation_signature(full_key, machine_id, secret=secret)

    def test_apps_script_doPost_blocks_manually_marked_used_without_machine_id(self):
        """Regression test: changing status column to USED manually (empty machine_id) MUST block redemption."""
        base_dir = os.path.dirname(os.path.dirname(__file__))
        gs_path = os.path.join(base_dir, "scripts", "google_apps_script_license.gs")

        node_script = f"""
        const crypto = require('crypto');
        const fs = require('fs');
        const gsCode = fs.readFileSync({repr(gs_path)}, 'utf8');

        const rows = [
            ['license_key', 'status', 'machine_id', 'activated_at', 'note'],
            ['ATM-1111-2222-3333-4444', 'UNUSED', '', '', ''],
            ['ATM-AAAA-BBBB-CCCC-DDDD', 'USED', '', '', 'manually disabled by owner'],
            ['ATM-EEEE-FFFF-GGGG-HHHH', 'REVOKED', 'ATM-1234-5678', '', 'banned'],
        ];

        const LockService = {{
            getScriptLock: () => ({{ waitLock: () => {{}}, releaseLock: () => {{}} }})
        }};
        const ContentService = {{
            MimeType: {{ JSON: 'application/json' }},
            createTextOutput: (txt) => ({{
                setMimeType: () => JSON.parse(txt)
            }})
        }};
        const SpreadsheetApp = {{
            flush: () => {{}},
            getActiveSpreadsheet: () => ({{
                getSheets: () => [{{
                    getDataRange: () => ({{ getValues: () => rows }}),
                    getRange: (r, c, nr, nc) => ({{
                        setValues: (vals) => {{
                            rows[r - 1][1] = vals[0][0];
                            rows[r - 1][2] = vals[0][1];
                            rows[r - 1][3] = vals[0][2];
                        }}
                    }})
                }}]
            }})
        }};
        const Utilities = {{
            Charset: {{ UTF_8: 'utf8' }},
            computeHmacSha256Signature: (value, key) => {{
                const buf = crypto.createHmac('sha256', Buffer.from(key, 'utf8'))
                                  .update(Buffer.from(value, 'utf8'))
                                  .digest();
                return Array.from(buf).map(b => (b >= 128 ? b - 256 : b));
            }}
        }};

        eval(gsCode);
        const call = (key, hw) => doPost({{ postData: {{ contents: JSON.stringify({{ key, machine_id: hw }}) }} }});

        console.log(JSON.stringify({{
            manualUsed: call('ATM-AAAA-BBBB-CCCC-DDDD', 'ATM-9999-0001'),
            revoked: call('ATM-EEEE-FFFF-GGGG-HHHH', 'ATM-1234-5678'),
            unusedFirst: call('ATM-1111-2222-3333-4444', 'ATM-9999-0001'),
            unusedSecondOtherPc: call('ATM-1111-2222-3333-4444', 'ATM-9999-0002'),
            unusedSamePc: call('ATM-1111-2222-3333-4444', 'ATM-9999-0001'),
        }}));
        """
        proc = subprocess.run(["node", "-e", node_script], capture_output=True, text=True)
        assert proc.returncode == 0, f"Node doPost simulation failed: {proc.stderr}"
        out = json.loads(proc.stdout.strip())

        assert out["manualUsed"]["status"] == "error"
        assert out["manualUsed"]["code"] == "license.key_already_used"
        assert out["revoked"]["status"] == "error"
        assert out["revoked"]["code"] == "license.key_already_used"
        assert out["unusedFirst"]["status"] == "success"
        assert out["unusedSecondOtherPc"]["status"] == "error"
        assert out["unusedSecondOtherPc"]["code"] == "license.key_already_used"
        assert out["unusedSamePc"]["status"] == "success"

    def test_three_free_games_quota_retranslate_and_anti_delete_bypass(self, tmp_path):
        api = BackendApi()

        # Create 4 distinct game profiles
        profiles = []
        for idx in range(1, 5):
            gdir = tmp_path / f"Game_{idx}"
            gdir.mkdir()
            exe = gdir / f"Game_{idx}.exe"
            exe.write_bytes(b"MZ")
            p = GameProfile(
                game_name=f"Game {idx}",
                exe_path=str(exe),
                engine="RenPy",
                translator="google",
                input_lang="en",
                output_lang="vi",
            )
            api.profile_repo.save(p)
            profiles.append(p)

        # Before any game finishes, even Game 4 is not blocked yet (only completed games count!)
        assert api.game_service.license_service.check_can_start(profiles[3].id, profiles[3].exe_path) is None

        # Complete first 3 games
        for p in profiles[:FREE_GAME_LIMIT]:
            api.game_service.license_service.mark_game_completed(p.id, p.exe_path)

        status = api.get_license_status()
        assert status["used_games"] == 3
        assert status["remaining_free"] == 0
        assert status["is_pro"] is False

        # Re-translating any of the first 3 games is STILL allowed!
        for p in profiles[:FREE_GAME_LIMIT]:
            assert api.game_service.license_service.check_can_start(p.id, p.exe_path) is None

        # Deleting Game 1 and re-adding the SAME exe with a brand-new UUID is STILL allowed!
        readded_game_1 = GameProfile(
            game_name="Game 1 Readded",
            exe_path=profiles[0].exe_path,
            engine="RenPy",
            translator="google",
            input_lang="en",
            output_lang="vi",
        )
        assert api.game_service.license_service.check_can_start(readded_game_1.id, readded_game_1.exe_path) is None

        # Starting the 4th NEW game via BackendApi.start_game returns payment_required!
        res_4th = api.start_game(profiles[3].id, auto_launch=False)
        assert res_4th["status"] == "payment_required"
        assert res_4th["code"] == "license.limit_reached"
        assert res_4th["used_games"] == 3

    def test_unity_realtime_counts_only_after_line_threshold(self, tmp_path):
        api = BackendApi()
        exe = tmp_path / "UnityGame" / "Game.exe"
        exe.parent.mkdir()
        exe.write_bytes(b"MZ")
        p = GameProfile(game_name="Unity Test", exe_path=str(exe), engine="Unity IL2CPP")
        api.profile_repo.save(p)

        gl_repo = api._get_game_lines_repo()
        for i in range(UNITY_MIN_LINES_COMPLETED - 1):
            gl_repo.insert_or_ignore(p.id, f"Line {i}", f"Dòng {i}", category="dialogue")

        # Below 20 lines -> should NOT consume a free slot
        api.game_service._record_realtime_completion_if_eligible(p.id, p)
        assert api.get_license_status()["used_games"] == 0

        # Reach 20 lines -> consumes 1 slot
        gl_repo.insert_or_ignore(p.id, "Line 20", "Dòng 20", category="dialogue")
        api.game_service._record_realtime_completion_if_eligible(p.id, p)
        assert api.get_license_status()["used_games"] == 1

    def test_one_time_key_redeem_302_redirect_and_anti_copy_protection(self, monkeypatch):
        secret = "E2E_APPS_SCRIPT_SECRET"
        valid_key = generate_single_key(secret=secret)

        # In-memory simulated Google Sheet registry + 302 redirect (exact Apps Script behavior)
        sheet_db = {valid_key: {"status": "UNUSED", "machine_id": ""}}
        echo_store = {}

        class MockAppsScriptHandler(http.server.BaseHTTPRequestHandler):
            def log_message(self, format, *args):
                pass

            def do_POST(self):
                length = int(self.headers.get("Content-Length", "0"))
                payload = json.loads(self.rfile.read(length).decode("utf-8"))
                k = payload["key"]
                hw = payload["machine_id"]

                if k not in sheet_db:
                    resp = {"status": "error", "code": "license.key_not_found", "message": "Not found"}
                elif sheet_db[k]["status"] == "UNUSED":
                    sheet_db[k] = {"status": "USED", "machine_id": hw}
                    sig = compute_activation_signature(k, hw, secret=secret)
                    resp = {"status": "success", "signature": sig}
                elif sheet_db[k]["machine_id"] == hw:
                    sig = compute_activation_signature(k, hw, secret=secret)
                    resp = {"status": "success", "signature": sig}
                else:
                    resp = {"status": "error", "code": "license.key_already_used", "message": "Already used"}

                echo_store["last"] = json.dumps(resp).encode("utf-8")
                # Simulate Google Apps Script 302 redirect to echo GET endpoint
                self.send_response(302)
                self.send_header("Location", f"http://127.0.0.1:{self.server.server_port}/macros/echo")
                self.end_headers()

            def do_GET(self):
                if self.path == "/macros/echo":
                    body = echo_store.get("last", b"{}")
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.end_headers()
                    self.wfile.write(body)

        server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), MockAppsScriptHandler)
        port = server.server_address[1]
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()

        try:
            # Allow http://127.0.0.1 in test by patching startswith check or testing https check separately
            svc = LicenseService(verify_url="http://insecure.example/exec", secret=secret)
            assert svc.activate_key(valid_key)["code"] == "license.server_not_configured"

            # Patch verify_url to local mock server (bypassing https-only guard via monkeypatch onurlopen target)
            import urllib.request
            real_urlopen = urllib.request.urlopen

            def redirect_https_to_local(req, timeout=15):
                url = req.full_url.replace("https://script.google.com/macros/s/test/exec", f"http://127.0.0.1:{port}/exec")
                new_req = urllib.request.Request(url, data=req.data, headers=dict(req.header_items()), method=req.get_method())
                return real_urlopen(new_req, timeout=timeout)

            monkeypatch.setattr(urllib.request, "urlopen", redirect_https_to_local)

            # Machine A activates the one-time key
            monkeypatch.setattr("atm.services.license_service.get_machine_id", lambda: "ATM-AAAA-1111")
            svc_a = LicenseService(verify_url="https://script.google.com/macros/s/test/exec", secret=secret)

            for i in range(3):
                svc_a.mark_game_completed(f"game_{i}")
            assert svc_a.check_can_start("game_4") is not None

            act_res = svc_a.activate_key(valid_key)
            assert act_res["status"] == "success"
            assert act_res["is_pro"] is True
            assert svc_a.check_can_start("game_4") is None  # 4th game now unlocked!

            # Copying license.json to Machine B -> offline signature verification FAILS
            monkeypatch.setattr("atm.services.license_service.get_machine_id", lambda: "ATM-BBBB-2222")
            assert svc_a.is_pro() is False
            assert svc_a.check_can_start("game_4")["status"] == "payment_required"

            # Machine B tries to redeem the SAME key -> BLOCKED by one-time server registry!
            act_b = svc_a.activate_key(valid_key)
            assert act_b["status"] == "error"
            assert act_b["code"] == "license.key_already_used"

            # Machine A wipes local license.json and re-enters its own key -> ALLOWED!
            monkeypatch.setattr("atm.services.license_service.get_machine_id", lambda: "ATM-AAAA-1111")
            os.remove(svc_a._license_file_path())
            assert svc_a.is_pro() is False
            re_act = svc_a.activate_key(valid_key)
            assert re_act["status"] == "success"
            assert re_act["is_pro"] is True
        finally:
            server.shutdown()

    def test_fastapi_license_endpoints(self):
        api = BackendApi()
        app = create_fastapi_app(api)
        with TestClient(app) as client:
            st = client.get("/api/license/status")
            assert st.status_code == 200
            body = st.json()
            assert body["is_pro"] is False
            assert body["free_limit"] == 3

            bad = client.post("/api/license/activate", json={"key": "WRONG-KEY"})
            assert bad.status_code == 200
            assert bad.json()["code"] == "license.invalid_key"
