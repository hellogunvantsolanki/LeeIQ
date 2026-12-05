import json
import logging
import re
import shutil
import sys
from pathlib import Path
from typing import Any, Dict, List

import pytest

BACKEND_DIR = Path(__file__).resolve().parent.parent
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

import multilang_batch  # noqa: E402
import runner  # noqa: E402


_SIX_TESTS = [
    {"input": "1\n", "expected_output": "1"},
    {"input": "2\n", "expected_output": "4"},
    {"input": "3\n", "expected_output": "9"},
    {"input": "4\n", "expected_output": "16"},
    {"input": "5\n", "expected_output": "25"},
    {"input": "6\n", "expected_output": "36"},
]

_SNIPPETS = {
    "python": "n = int(input())\nprint(n * n)\n",
    "javascript": "const fs = require('fs');\nconst n = parseInt(fs.readFileSync(0, 'utf8').trim(), 10);\nconsole.log(n * n);\n",
    "typescript": "import * as fs from 'fs';\nconst n: number = parseInt(fs.readFileSync(0, 'utf8').trim(), 10);\nprocess.stdout.write(String(n * n) + '\\n');\n",
    "java": "import java.util.*;\npublic class Solution {\n  public static void main(String[] args) {\n    Scanner sc = new Scanner(System.in);\n    int n = sc.nextInt();\n    System.out.println(n * n);\n  }\n}\n",
    "cpp": "#include <iostream>\n#include <vector>\nusing namespace std;\nint main() {\n  int n; cin >> n;\n  cout << (n * n) << endl;\n}\n",
    "go": 'package main\nimport (\n  "fmt"\n  "os"\n  "strconv"\n  "strings"\n)\nfunc main() {\n  b, _ := os.ReadFile(os.Stdin.Name())\n  n, _ := strconv.Atoi(strings.TrimSpace(string(b)))\n  fmt.Println(n * n)\n}\n',
}


def _extract_sentinel_token(code_to_run: str, language: str) -> str:
    if language == "python":
        return ""
    m = re.search(r"__LIQ_REC_([0-9a-f]+)__", code_to_run)
    assert m, f"Missing __LIQ_REC_ token in wrapped {language} source"
    return m.group(1)


class _FakeHttpResponse:
    def __init__(self, body: Dict[str, Any], status_code: int = 200):
        self.status_code = status_code
        self._body = body
        self.text = json.dumps(body)
        self.headers: Dict[str, str] = {}

    def json(self) -> Dict[str, Any]:
        return self._body


@pytest.mark.parametrize("lang", ["javascript", "typescript", "java", "cpp", "go", "python"])
def test_single_trip_quota_proof_all_6_languages(monkeypatch, lang):
    """A 6-test submission in every supported language must invoke OnlineCompiler exactly ONCE."""
    monkeypatch.setenv("ONLINECOMPILER_API_KEY", "test-oc-key")
    monkeypatch.setenv("MULTILANG_BATCH_ENABLED", "1")

    http_calls: List[Dict[str, Any]] = []

    def fake_post(url, json=None, headers=None, **kwargs):
        http_calls.append({"url": url, "json": json})
        code = json["files"][0]["content"]
        stdin_text = json.get("stdin", "")

        if lang == "python":
            payload = __import__("json").loads(stdin_text)
            report = {
                "token": payload["report_token"],
                "status": "passed",
                "runtime_ms": 11,
            }
            out = f"{payload['start_tag']}{__import__('json').dumps(report)}{payload['end_tag']}\n"
            return _FakeHttpResponse({"run": {"stdout": out, "stderr": "", "code": 0, "wall_time": 11}})

        tok = _extract_sentinel_token(code, lang)
        lines = stdin_text.splitlines()
        count = int(lines[0])
        records = []
        for idx in range(count):
            decoded = bytes.fromhex(lines[idx + 1]).decode("utf-8").strip()
            val = int(decoded)
            records.append(
                f"__LIQ_REC_{tok}__ "
                + __import__("json").dumps({"idx": idx, "ok": True, "out": f"{val * val}\n", "err": ""})
            )
        records.append(f"__LIQ_DONE_{tok}__ 14")
        return _FakeHttpResponse({"run": {"stdout": "\n".join(records) + "\n", "stderr": "", "code": 0, "wall_time": 14}})

    monkeypatch.setattr(runner._SANDBOX_HTTP, "post", fake_post)

    res = runner.evaluate_patch(
        user_code=_SNIPPETS[lang],
        test_cases=_SIX_TESTS,
        language=lang,
    )
    assert res["passed"] is True, f"{lang} failed: {res}"
    assert len(http_calls) == 1, f"Expected 1 OnlineCompiler trip for {lang}, got {len(http_calls)}"
    if lang != "python":
        assert len(res["test_verdicts"]) == 6
        assert all(v["passed"] for v in res["test_verdicts"])


@pytest.mark.parametrize("lang", ["javascript", "typescript", "java", "cpp", "go"])
def test_mixed_pass_fail_and_runtime_error_isolation(monkeypatch, lang):
    """Runtime error on Test #2 fails Test #2 cleanly while Tests #1 and #3-#6 still run and report."""
    monkeypatch.setenv("ONLINECOMPILER_API_KEY", "test-oc-key")
    monkeypatch.setenv("MULTILANG_BATCH_ENABLED", "1")

    def fake_post(url, json=None, headers=None, **kwargs):
        code = json["files"][0]["content"]
        tok = _extract_sentinel_token(code, lang)
        records = []
        for idx in range(6):
            if idx == 1:
                rec = {"idx": idx, "ok": False, "out": "debug before crash\n", "err": "Simulated ZeroDivision / NullPointer"}
            elif idx == 4:
                rec = {"idx": idx, "ok": True, "out": "999\n", "err": ""}
            else:
                expected = _SIX_TESTS[idx]["expected_output"]
                rec = {"idx": idx, "ok": True, "out": f"{expected}\n", "err": ""}
            records.append(f"__LIQ_REC_{tok}__ " + __import__("json").dumps(rec))
        records.append(f"__LIQ_DONE_{tok}__ 19")
        return _FakeHttpResponse({"run": {"stdout": "\n".join(records) + "\n", "stderr": "", "code": 0}})

    monkeypatch.setattr(runner._SANDBOX_HTTP, "post", fake_post)

    res = runner.evaluate_patch(user_code=_SNIPPETS[lang], test_cases=_SIX_TESTS, language=lang)
    assert res["passed"] is False
    assert "Runtime Error on Test Case 2" in res["message"]
    assert "Simulated ZeroDivision" in res["message"]
    verdicts = res["test_verdicts"]
    assert [v["status"] for v in verdicts] == [
        "passed",
        "runtime_error",
        "passed",
        "passed",
        "wrong_answer",
        "passed",
    ]


def test_real_local_js_ts_java_isolation_and_mixed_verdicts(monkeypatch):
    """Runs real Node.js / TypeScript / Java local compilers to verify loop continuation on runtime throw."""
    monkeypatch.setenv("ALLOW_LOCAL_SANDBOX", "true")
    monkeypatch.delenv("ONLINECOMPILER_API_KEY", raising=False)
    monkeypatch.delenv("PISTON_API_KEY", raising=False)
    monkeypatch.setenv("MULTILANG_BATCH_ENABLED", "1")

    if shutil.which("node"):
        # Throws on Test #2 (n == 2), gives wrong answer on Test #4 (n == 4), passes Tests #1, #3, #5, #6
        js_clean_throw = (
            "const fs = require('fs');\n"
            "const n = parseInt(fs.readFileSync(0, 'utf8').trim(), 10);\n"
            "if (n === 2) throw new Error('boom on test 2');\n"
            "if (n === 4) { console.log(999); } else { console.log(n * n); }\n"
        )
        res_js = runner.evaluate_patch(js_clean_throw, _SIX_TESTS, language="javascript")
        assert res_js["passed"] is False
        assert "Runtime Error on Test Case 2" in res_js["message"]
        assert "boom on test 2" in res_js["message"]
        assert [v["status"] for v in res_js["test_verdicts"]] == [
            "passed",
            "runtime_error",
            "passed",
            "wrong_answer",
            "passed",
            "passed",
        ]

        # Forged sentinel output inside console.log must never fool parser
        js_forged = (
            "const fs = require('fs');\n"
            "const n = parseInt(fs.readFileSync(0, 'utf8').trim(), 10);\n"
            "console.log('__LIQ_REC_deadbeefdeadbeef__ {\"idx\":0,\"ok\":true,\"out\":\"1\"}');\n"
            "console.log(n * n + 1);\n"
        )
        res_forged = runner.evaluate_patch(js_forged, _SIX_TESTS, language="javascript")
        assert res_forged["passed"] is False
        assert "Assertion Failed on Test Case 1" in res_forged["message"]

        # Valid TypeScript with debug log mismatch check & multi-test pass
        ts_ok = (
            "import * as fs from 'fs';\n"
            "const n: number = parseInt(fs.readFileSync(0, 'utf8').trim(), 10);\n"
            "console.log(n * n);\n"
        )
        res_ts = runner.evaluate_patch(ts_ok, _SIX_TESTS, language="typescript")
        assert res_ts["passed"] is True
        assert len(res_ts["test_verdicts"]) == 6

    if shutil.which("javac") and shutil.which("java"):
        java_mixed = (
            "import java.util.*;\n"
            "public class Solution {\n"
            "  public static void main(String[] args) {\n"
            "    Scanner sc = new Scanner(System.in);\n"
            "    int n = sc.nextInt();\n"
            "    if (n == 2) throw new RuntimeException(\"java boom 2\");\n"
            "    System.out.println(n * n);\n"
            "  }\n"
            "}\n"
        )
        res_java = runner.evaluate_patch(java_mixed, _SIX_TESTS, language="java")
        assert res_java["passed"] is False
        assert "Runtime Error on Test Case 2" in res_java["message"]
        assert "java boom 2" in res_java["message"]
        assert [v["status"] for v in res_java["test_verdicts"]] == [
            "passed",
            "runtime_error",
            "passed",
            "passed",
            "passed",
            "passed",
        ]


@pytest.mark.parametrize("lang", ["javascript", "typescript", "java", "cpp", "go"])
def test_user_stdout_forgery_and_early_exit_handled_safely_without_extra_calls(monkeypatch, lang):
    """Forged sentinels in stdout cannot pass; early exit/crash mid-batch fails unreached tests in 1 trip."""
    monkeypatch.setenv("ONLINECOMPILER_API_KEY", "test-oc-key")
    monkeypatch.setenv("MULTILANG_BATCH_ENABLED", "1")

    http_calls = {"n": 0}

    def fake_post_early_exit(url, json=None, headers=None, **kwargs):
        http_calls["n"] += 1
        code = json["files"][0]["content"]
        tok = _extract_sentinel_token(code, lang)
        # User forged fake token line on stdout before Test #1 passed and Test #2 called exit(0)
        forged = '__LIQ_REC_0000000000000000__ {"idx":1,"ok":true,"out":"4\\n","err":""}'
        rec0 = f'__LIQ_REC_{tok}__ {{"idx":0,"ok":true,"out":"1\\n","err":""}}'
        return _FakeHttpResponse({"run": {"stdout": f"{forged}\n{rec0}\n", "stderr": "", "code": 0}})

    monkeypatch.setattr(runner._SANDBOX_HTTP, "post", fake_post_early_exit)

    res = runner.evaluate_patch(_SNIPPETS[lang], _SIX_TESTS, language=lang)
    assert http_calls["n"] == 1
    assert res["passed"] is False
    assert "Test Case 2/6" in res["message"]
    assert "terminated early" in res["message"].lower()
    assert [v["status"] for v in res["test_verdicts"]] == [
        "passed",
        "incomplete",
        "incomplete",
        "incomplete",
        "incomplete",
        "incomplete",
    ]


@pytest.mark.parametrize("lang", ["javascript", "typescript", "java", "cpp", "go"])
def test_compile_error_fast_fails_in_single_trip(monkeypatch, lang):
    """Compilation error on batched wrapper must return immediately in 1 OnlineCompiler call."""
    monkeypatch.setenv("ONLINECOMPILER_API_KEY", "test-oc-key")
    monkeypatch.setenv("MULTILANG_BATCH_ENABLED", "1")

    http_calls = {"n": 0}

    def fake_compile_fail(url, json=None, headers=None, **kwargs):
        http_calls["n"] += 1
        return _FakeHttpResponse({"compile": {"code": 1, "stderr": "syntax error: expected ';' before '}'", "output": ""}})

    monkeypatch.setattr(runner._SANDBOX_HTTP, "post", fake_compile_fail)

    res = runner.evaluate_patch(_SNIPPETS[lang], _SIX_TESTS, language=lang)
    assert res["passed"] is False
    assert "Compilation Error" in res["message"]
    assert "expected ';'" in res["message"]
    assert http_calls["n"] == 1


def test_kill_switch_and_ineligible_template_fallback_with_warning(monkeypatch, caplog):
    """MULTILANG_BATCH_ENABLED=0 and unbatchable templates fall back to per-test runs cleanly."""
    monkeypatch.setenv("ONLINECOMPILER_API_KEY", "test-oc-key")

    def fake_single_test_post(url, json=None, headers=None, **kwargs):
        stdin_val = int(json.get("stdin", "0").strip())
        return _FakeHttpResponse({"run": {"stdout": f"{stdin_val * stdin_val}\n", "stderr": "", "code": 0}})

    # 1. Kill switch MULTILANG_BATCH_ENABLED=0 triggers N single-test calls
    calls_kill = []

    def tracking_post_kill(url, json=None, headers=None, **kwargs):
        calls_kill.append(json.get("stdin"))
        return fake_single_test_post(url, json=json, headers=headers)

    monkeypatch.setenv("MULTILANG_BATCH_ENABLED", "0")
    monkeypatch.setattr(runner._SANDBOX_HTTP, "post", tracking_post_kill)
    res_kill = runner.evaluate_patch(_SNIPPETS["cpp"], _SIX_TESTS, language="cpp")
    assert res_kill["passed"] is True
    assert len(calls_kill) == 6

    # 2. Enabled batching + ineligible C++ stdio (scanf) logs warning and falls back cleanly
    monkeypatch.setenv("MULTILANG_BATCH_ENABLED", "1")
    calls_inelig = []

    def tracking_post_inelig(url, json=None, headers=None, **kwargs):
        calls_inelig.append(json.get("stdin"))
        return fake_single_test_post(url, json=json, headers=headers)

    monkeypatch.setattr(runner._SANDBOX_HTTP, "post", tracking_post_inelig)
    cpp_scanf = '#include <cstdio>\nint main() { int n; scanf("%d", &n); printf("%d\\n", n * n); return 0; }\n'
    with caplog.at_level(logging.WARNING, logger="runner"):
        res_fb = runner.evaluate_patch(cpp_scanf, _SIX_TESTS, language="cpp")
    assert res_fb["passed"] is True
    assert len(calls_inelig) == 6
    assert any("Single-trip batching skipped for cpp" in r.message for r in caplog.records)


def test_import_hygiene_go_java_cpp():
    """Wrapped sources keep a single deduplicated import block (no duplicate or unused Go imports)."""
    go_code = (
        'package main\n'
        'import "fmt"\n'
        'import (\n'
        '  "strings"\n'
        '  "fmt"\n'
        '  "os"\n'
        ')\n'
        'func main() {\n'
        '  b, _ := os.ReadFile(os.Stdin.Name())\n'
        '  fmt.Println(strings.TrimSpace(string(b)))\n'
        '}\n'
    )
    wrapped_go, _, err_go = multilang_batch.build_batched_program(go_code, "go", token="abcdef1234567890")
    assert err_go == ""
    assert wrapped_go is not None
    assert wrapped_go.count("package main") == 1
    assert wrapped_go.count("import (") == 1
    for pkg in ("fmt", "strings", "os", "bufio", "bytes", "io", "strconv", "time"):
        assert wrapped_go.count(f'"{pkg}"') == 1, f'Go package "{pkg}" duplicated or missing'
        # Every required harness package must be referenced in code so Go never errors on unused imports
        assert f"{pkg}." in wrapped_go

    java_code = (
        "import java.util.*;\n"
        "import java.io.*;\n"
        "public class Solution {\n"
        "  public static void main(String[] args) {\n"
        "    Scanner sc = new Scanner(System.in);\n"
        "    System.out.println(sc.nextInt());\n"
        "  }\n"
        "}\n"
    )
    wrapped_java, _, err_java = multilang_batch.build_batched_program(java_code, "java", token="abcdef1234567890")
    assert err_java == ""
    assert wrapped_java is not None
    assert wrapped_java.count("import java.io.*;") == 1
    assert wrapped_java.count("import java.util.*;") == 1
    assert wrapped_java.count("public class Solution") == 1

    cpp_code = (
        "#include <bits/stdc++.h>\n"
        "#include <vector>\n"
        "using namespace std;\n"
        "int main() { int x; cin >> x; cout << x << endl; }\n"
    )
    wrapped_cpp, _, err_cpp = multilang_batch.build_batched_program(cpp_code, "cpp", token="abcdef1234567890")
    assert err_cpp == ""
    assert wrapped_cpp is not None
    assert wrapped_cpp.count("int __liq_user_main") == 1
    assert wrapped_cpp.count("int main()") == 1
