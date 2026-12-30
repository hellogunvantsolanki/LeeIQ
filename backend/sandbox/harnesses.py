# Single-call Python batch harness with per-run cryptographic markers, isolated test namespaces,
# builtins/sys restoration, and copy.deepcopy test inputs (blocks stdout spoofing & cross-test tampering)
_PYTHON_BATCH_HARNESS = r'''
import builtins
import copy
import io
import sys
import json
import time
import linecache
import traceback


def _run_batch():
    orig_stdin = sys.stdin
    orig_stdout = sys.stdout
    orig_stderr = sys.stderr
    orig_dunder_stdout = getattr(sys, "__stdout__", orig_stdout)
    orig_dunder_stderr = getattr(sys, "__stderr__", orig_stderr)

    real_write = orig_stdout.write
    real_json_dumps = json.dumps
    real_deepcopy = copy.deepcopy
    real_StringIO = io.StringIO
    real_BytesIO = io.BytesIO
    real_TextIOWrapper = io.TextIOWrapper
    real_perf_counter = time.perf_counter
    real_format_exc = traceback.format_exception
    real_format_exc_only = traceback.format_exception_only
    real_isinstance = isinstance
    real_dict = dict
    real_list = list
    real_set = set
    real_str = str
    real_int = int
    real_len = len
    real_max = max
    real_round = round
    real_vars = vars

    orig_builtins = real_dict(real_vars(builtins))
    orig_module_set = real_set(sys.modules.keys())

    try:
        raw_payload = orig_stdin.read()
        payload = json.loads(raw_payload)
    except Exception:
        return

    start_tag = real_str(payload.get("start_tag", ""))
    end_tag = real_str(payload.get("end_tag", ""))
    report_token = real_str(payload.get("report_token", ""))
    user_code = real_str(payload.get("code", ""))
    tests = real_deepcopy(payload.get("tests", []))
    del payload
    del raw_payload

    if not start_tag or not end_tag or not report_token:
        return

    def _emit(obj):
        out_obj = real_dict(obj)
        out_obj["token"] = report_token
        real_write(start_tag + real_json_dumps(out_obj) + end_tag)

    try:
        linecache.cache["solution.py"] = (
            real_len(user_code),
            None,
            user_code.splitlines(True),
            "solution.py",
        )
        compiled = compile(user_code, "solution.py", "exec")
    except SyntaxError as exc:
        err_text = "".join(real_format_exc_only(type(exc), exc)).strip()
        _emit({
            "status": "runtime_error",
            "failed_index": 0,
            "stderr": err_text[:3000],
            "runtime_ms": 1,
        })
        return

    total_ms = 0.0

    for idx, tc in enumerate(tests):
        tc_copy = real_deepcopy(tc)
        tc_input = real_str(tc_copy.get("input", ""))
        expected = real_str(tc_copy.get("expected_output", "")).strip()

        out_buf = real_StringIO()
        err_buf = real_StringIO()
        in_buf = real_TextIOWrapper(real_BytesIO(tc_input.encode("utf-8")), encoding="utf-8")

        exit_code = 0
        runtime_err = None

        sys.stdin = in_buf
        sys.stdout = out_buf
        sys.stderr = err_buf
        sys.__stdout__ = out_buf
        sys.__stderr__ = err_buf
        sys.argv = ["solution.py"]

        ns = {
            "__name__": "__main__",
            "__file__": "solution.py",
            "__builtins__": real_dict(orig_builtins),
        }

        t0 = real_perf_counter()
        try:
            exec(compiled, ns)
        except SystemExit as exc:
            if exc.code is None or exc.code == 0:
                exit_code = 0
            elif real_isinstance(exc.code, real_int):
                exit_code = exc.code
            else:
                err_buf.write(real_str(exc.code) + "\n")
                exit_code = 1
        except BaseException as exc:
            tb = exc.__traceback__
            user_tb = tb.tb_next if (tb and tb.tb_next) else tb
            runtime_err = "".join(real_format_exc(type(exc), exc, user_tb)).strip()
            exit_code = 1
        finally:
            total_ms += (real_perf_counter() - t0) * 1000.0
            sys.stdin = orig_stdin
            sys.stdout = orig_stdout
            sys.stderr = orig_stderr
            sys.__stdout__ = orig_dunder_stdout
            sys.__stderr__ = orig_dunder_stderr
            sys.argv = ["solution.py"]
            b_dict = real_vars(builtins)
            b_dict.clear()
            b_dict.update(orig_builtins)
            for mod_name in real_list(sys.modules.keys()):
                if mod_name not in orig_module_set:
                    sys.modules.pop(mod_name, None)

        actual = out_buf.getvalue().strip()
        stderr_val = err_buf.getvalue().strip()

        if exit_code != 0 or runtime_err is not None:
            detail = runtime_err or stderr_val or f"Exited with code {exit_code}"
            _emit({
                "status": "runtime_error",
                "failed_index": idx,
                "stderr": detail[:3000],
                "runtime_ms": real_max(1, real_int(real_round(total_ms))),
            })
            return

        if actual != expected:
            _emit({
                "status": "wrong_answer",
                "failed_index": idx,
                "actual": actual[:2000],
                "expected": expected[:2000],
                "runtime_ms": real_max(1, real_int(real_round(total_ms))),
            })
            return

    _emit({
        "status": "passed",
        "tests_passed": real_len(tests),
        "runtime_ms": real_max(1, real_int(real_round(total_ms))),
    })


if __name__ == "__main__":
    _run_batch()
'''

# Single-call verification harness for AI-generated problems (also uses per-run cryptographic markers)
_PYTHON_AI_VERIFY_HARNESS = r'''
import builtins
import copy
import io
import sys
import json


def _exec_one(
    compiled,
    tc_input,
    orig_stdin,
    orig_stdout,
    orig_stderr,
    orig_d_out,
    orig_d_err,
    orig_builtins,
    orig_module_set,
):
    out_buf = io.StringIO()
    err_buf = io.StringIO()
    in_buf = io.TextIOWrapper(io.BytesIO(tc_input.encode("utf-8")), encoding="utf-8")
    exit_code = 0
    failed = False

    sys.stdin = in_buf
    sys.stdout = out_buf
    sys.stderr = err_buf
    sys.__stdout__ = out_buf
    sys.__stderr__ = err_buf
    sys.argv = ["solution.py"]
    ns = {
        "__name__": "__main__",
        "__file__": "solution.py",
        "__builtins__": dict(orig_builtins),
    }

    try:
        exec(compiled, ns)
    except SystemExit as exc:
        if exc.code not in (None, 0):
            failed = True
            exit_code = exc.code if isinstance(exc.code, int) else 1
    except BaseException:
        failed = True
        exit_code = 1
    finally:
        sys.stdin = orig_stdin
        sys.stdout = orig_stdout
        sys.stderr = orig_stderr
        sys.__stdout__ = orig_d_out
        sys.__stderr__ = orig_d_err
        b_dict = vars(builtins)
        b_dict.clear()
        b_dict.update(orig_builtins)
        for mod_name in list(sys.modules.keys()):
            if mod_name not in orig_module_set:
                sys.modules.pop(mod_name, None)

    return (not failed and exit_code == 0), out_buf.getvalue().strip()


def _verify():
    orig_stdin = sys.stdin
    orig_stdout = sys.stdout
    orig_stderr = sys.stderr
    orig_d_out = getattr(sys, "__stdout__", orig_stdout)
    orig_d_err = getattr(sys, "__stderr__", orig_stderr)

    real_write = orig_stdout.write
    real_json_dumps = json.dumps
    real_deepcopy = copy.deepcopy
    orig_builtins = dict(vars(builtins))
    orig_module_set = set(sys.modules.keys())

    try:
        payload = json.loads(orig_stdin.read())
    except Exception:
        return

    start_tag = str(payload.get("start_tag", ""))
    end_tag = str(payload.get("end_tag", ""))
    report_token = str(payload.get("report_token", ""))
    if not start_tag or not end_tag or not report_token:
        return

    def _emit(obj):
        out_obj = dict(obj)
        out_obj["token"] = report_token
        real_write(start_tag + real_json_dumps(out_obj) + end_tag)

    buggy_code = str(payload.get("buggy_code", ""))
    fixed_code = str(payload.get("fixed_code", ""))
    inputs = real_deepcopy(payload.get("inputs", []))
    del payload

    try:
        compiled_fixed = compile(fixed_code, "fixed.py", "exec")
        compiled_buggy = compile(buggy_code, "buggy.py", "exec")
    except SyntaxError:
        _emit({"status": "syntax_error"})
        return

    verified_tests = []
    bug_reproduced = False

    for inp in inputs:
        inp_str = str(inp)
        ok_fixed, fixed_out = _exec_one(
            compiled_fixed, inp_str, orig_stdin, orig_stdout, orig_stderr, orig_d_out, orig_d_err, orig_builtins, orig_module_set
        )
        if not ok_fixed or fixed_out == "":
            _emit({"status": "fixed_failed"})
            return

        verified_tests.append({"input": inp_str, "expected_output": fixed_out})

        ok_buggy, buggy_out = _exec_one(
            compiled_buggy, inp_str, orig_stdin, orig_stdout, orig_stderr, orig_d_out, orig_d_err, orig_builtins, orig_module_set
        )
        if (not ok_buggy) or (buggy_out != fixed_out):
            bug_reproduced = True

    _emit({
        "status": "ok" if bug_reproduced else "bug_not_reproduced",
        "tests": verified_tests,
    })


if __name__ == "__main__":
    _verify()
'''
