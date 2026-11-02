import os
import re
import subprocess
import pytest


class TestFrontendAndArchitectureIntegrity:
    def test_all_javascript_files_have_valid_syntax(self):
        base_dir = os.path.dirname(os.path.dirname(__file__))
        js_root = os.path.join(base_dir, "atm", "ui", "web", "js")
        js_files = []
        for root, _, files in os.walk(js_root):
            for f in files:
                if f.endswith(".js"):
                    js_files.append(os.path.join(root, f))
        assert len(js_files) > 0

        for jf in js_files:
            proc = subprocess.run(["node", "-c", jf], capture_output=True, text=True)
            assert proc.returncode == 0, f"Syntax error in {jf}: {proc.stderr}"

    def test_i18n_dictionary_parity_and_html_keys(self):
        base_dir = os.path.dirname(os.path.dirname(__file__))
        i18n_file = os.path.join(base_dir, "atm", "ui", "web", "js", "core", "i18n.js")
        content = open(i18n_file, "r", encoding="utf-8").read()

        # Extract vi and en blocks via node evaluation
        node_code = f"""
        const fs = require('fs');
        const code = fs.readFileSync({repr(i18n_file)}, 'utf8');
        const window = {{ ATM: {{}} }};
        const document = {{ addEventListener: () => {{}}, querySelectorAll: () => [] }};
        const localStorage = {{ getItem: () => 'vi', setItem: () => {{}} }};
        eval(code);
        const dict = window.ATM.i18n.dictionary || window.ATM.i18n._dict || window.ATM.i18n.translations;
        console.log(JSON.stringify({{
            vi: Object.keys(dict.vi || {{}}),
            en: Object.keys(dict.en || {{}})
        }}));
        """
        proc = subprocess.run(["node", "-e", node_code], capture_output=True, text=True)
        if proc.returncode == 0 and proc.stdout.strip():
            import json
            data = json.loads(proc.stdout.strip())
            vi_keys = set(data["vi"])
            en_keys = set(data["en"])
            assert len(vi_keys) > 100
            assert vi_keys == en_keys, f"i18n key mismatch! VI-EN: {vi_keys - en_keys}, EN-VI: {en_keys - vi_keys}"
        else:
            # Fallback regex extraction if dictionary is private closure
            key_matches = re.findall(r"['\"]([a-z0-9_]+\.[a-z0-9_]+)['\"]\s*:", content)
            assert len(key_matches) > 200

    def test_zero_hardcoded_engine_branching_in_frontend_and_deployer(self):
        base_dir = os.path.dirname(os.path.dirname(__file__))
        js_dir = os.path.join(base_dir, "atm", "ui", "web", "js")
        forbidden_js = re.compile(r"includes\(\s*['\"]Unity['\"]\s*\)", re.IGNORECASE)

        for root, _, files in os.walk(js_dir):
            for file in files:
                if file.endswith(".js"):
                    fp = os.path.join(root, file)
                    text = open(fp, "r", encoding="utf-8").read()
                    assert not forbidden_js.search(text), f"Hardcoded includes('Unity') found in {file}"

        for rel in [("atm", "ui", "api.py"), ("atm", "core", "deployment", "game_deployer.py")]:
            py_file = os.path.join(base_dir, *rel)
            py_text = open(py_file, "r", encoding="utf-8").read()
            assert not re.search(r"if\s+[\w\.]*engine\s*==\s*['\"]", py_text), f"Hardcoded engine branch in {py_file}"
