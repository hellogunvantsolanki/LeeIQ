import logging
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from typing import Any, Callable, Dict, List, Optional, Tuple

from sandbox.config import (
    _COMPILE_TIMEOUT_SEC,
    _EXEC_TIMEOUT_SEC,
    _allow_local_sandbox,
    normalize_language_key,
)

logger = logging.getLogger(__name__)

_NODE_MAJOR_MINOR_CACHE: Optional[Tuple[int, int]] = None


def _set_linux_limits(mem_limit_mb: int = 128) -> None:
    """Applies bounded RAM ceiling and 4-second CPU limit on Linux."""
    try:
        import resource
        mem_limit = mem_limit_mb * 1024 * 1024
        resource.setrlimit(resource.RLIMIT_AS, (mem_limit, mem_limit))
        resource.setrlimit(resource.RLIMIT_CPU, (4, 4))
    except Exception:
        pass


def _build_safe_env(tmpdir: str) -> Dict[str, str]:
    """Builds a stripped environment with ZERO secret keys for container/local execution."""
    safe_env: Dict[str, str] = {
        "PATH": os.environ.get("PATH", ""),
        "PYTHONDONTWRITEBYTECODE": "1",
        "PYTHONIOENCODING": "utf-8",
        "PYTHONUTF8": "1",
        "LANG": "C.UTF-8",
        "LC_ALL": "C.UTF-8",
        "TEMP": tmpdir,
        "TMP": tmpdir,
        "TMPDIR": tmpdir,
        "HOME": tmpdir,
        "GOCACHE": os.path.join(tmpdir, ".gocache"),
        "GOPATH": os.path.join(tmpdir, ".gopath"),
        "GOMEMLIMIT": "192MiB",
    }
    if os.name == "nt":
        for key in ("SYSTEMROOT", "COMSPEC", "PATHEXT", "WINDIR"):
            if key in os.environ:
                safe_env[key] = os.environ[key]
    return safe_env


def _resolve_node_ts_cmd(node_bin: str, sol_file: str) -> List[str]:
    """Uses native TypeScript execution on Node >= 22.18 / 23+ or --experimental-strip-types on earlier Node 22."""
    global _NODE_MAJOR_MINOR_CACHE
    if _NODE_MAJOR_MINOR_CACHE is None:
        try:
            ver_proc = subprocess.run(
                [node_bin, "--version"],
                capture_output=True,
                text=True,
                timeout=3,
            )
            match = re.match(r"v?(\d+)\.(\d+)", (ver_proc.stdout or "").strip())
            _NODE_MAJOR_MINOR_CACHE = (int(match.group(1)), int(match.group(2))) if match else (22, 18)
        except Exception:
            _NODE_MAJOR_MINOR_CACHE = (22, 18)

    major, minor = _NODE_MAJOR_MINOR_CACHE
    if major > 22 or (major == 22 and minor >= 18):
        return [node_bin, sol_file]
    return [node_bin, "--experimental-strip-types", sol_file]


def _prepare_local_runtime(
    code_to_run: str,
    tmpdir: str,
    lang_key: str,
    safe_env: Dict[str, str],
) -> Tuple[Optional[List[str]], Optional[Dict[str, Any]]]:
    """Writes source file, compiles once if compiled language, and returns exec argv or structured error/compile response."""
    norm = normalize_language_key(lang_key)
    exe_suffix = ".exe" if os.name == "nt" else ""

    if norm == "python":
        sol_file = os.path.join(tmpdir, "solution.py")
        with open(sol_file, "w", encoding="utf-8") as f:
            f.write(code_to_run)
        return [sys.executable, "-I", sol_file], None

    if norm == "javascript":
        node_bin = shutil.which("node")
        if not node_bin:
            return None, {"error": True, "message": "JavaScript runtime (node) is unavailable in this environment."}
        sol_file = os.path.join(tmpdir, "solution.js")
        with open(sol_file, "w", encoding="utf-8") as f:
            f.write(code_to_run)
        return [node_bin, sol_file], None

    if norm == "typescript":
        node_bin = shutil.which("node")
        if not node_bin:
            return None, {"error": True, "message": "TypeScript runtime (node) is unavailable in this environment."}
        sol_file = os.path.join(tmpdir, "solution.ts")
        with open(sol_file, "w", encoding="utf-8") as f:
            f.write(code_to_run)
        return _resolve_node_ts_cmd(node_bin, sol_file), None

    if norm == "cpp":
        gpp_bin = shutil.which("g++")
        if not gpp_bin:
            return None, {"error": True, "message": "C++ compiler (g++) is unavailable in this environment."}
        sol_file = os.path.join(tmpdir, "solution.cpp")
        out_bin = os.path.join(tmpdir, f"solution{exe_suffix}")
        with open(sol_file, "w", encoding="utf-8") as f:
            f.write(code_to_run)
        compile_cmd = [gpp_bin, "-O2", "-std=c++20", sol_file, "-o", out_bin]
        exec_cmd = [out_bin]
    elif norm == "java":
        javac_bin = shutil.which("javac")
        java_bin = shutil.which("java")
        if not javac_bin or not java_bin:
            return None, {"error": True, "message": "Java compiler/runtime (javac/java) is unavailable in this environment."}
        sol_file = os.path.join(tmpdir, "Solution.java")
        with open(sol_file, "w", encoding="utf-8") as f:
            f.write(code_to_run)
        compile_cmd = [javac_bin, sol_file]
        exec_cmd = [java_bin, "-Xmx256m", "-cp", tmpdir, "Solution"]
    elif norm == "go":
        go_bin = shutil.which("go")
        if not go_bin:
            return None, {"error": True, "message": "Go compiler (go) is unavailable in this environment."}
        sol_file = os.path.join(tmpdir, "solution.go")
        out_bin = os.path.join(tmpdir, f"solution{exe_suffix}")
        with open(sol_file, "w", encoding="utf-8") as f:
            f.write(code_to_run)
        os.makedirs(safe_env.get("GOCACHE", os.path.join(tmpdir, ".gocache")), exist_ok=True)
        os.makedirs(safe_env.get("GOPATH", os.path.join(tmpdir, ".gopath")), exist_ok=True)
        compile_cmd = [go_bin, "build", "-o", out_bin, sol_file]
        exec_cmd = [out_bin]
    else:
        return None, {"error": True, "message": f"Unsupported local runtime '{norm}'."}

    try:
        comp_proc = subprocess.run(
            compile_cmd,
            text=True,
            encoding="utf-8",
            errors="replace",
            capture_output=True,
            timeout=_COMPILE_TIMEOUT_SEC,
            cwd=tmpdir,
            env=safe_env,
        )
    except subprocess.TimeoutExpired:
        return None, {
            "compile": {
                "code": 124,
                "stderr": f"Compilation timed out ({_COMPILE_TIMEOUT_SEC}s limit).",
                "output": "",
            }
        }
    except FileNotFoundError:
        return None, {"error": True, "message": f"Compiler binary for '{norm}' could not be executed."}

    if comp_proc.returncode != 0:
        err_out = comp_proc.stderr or comp_proc.stdout or "Compilation failed."
        return None, {
            "compile": {
                "code": comp_proc.returncode,
                "stderr": err_out[:8192],
                "output": err_out[:8192],
            }
        }

    return exec_cmd, None


def _run_prepared_command(
    exec_cmd: List[str],
    stdin_data: str,
    tmpdir: str,
    safe_env: Dict[str, str],
    lang_key: str,
) -> Dict[str, Any]:
    """Executes an already-prepared command once with strict timeout and output caps."""
    norm = normalize_language_key(lang_key)
    mem_mb = 768 if norm in ("java", "go") else 128
    preexec = (lambda: _set_linux_limits(mem_mb)) if sys.platform.startswith("linux") else None

    t0 = time.perf_counter()
    try:
        proc = subprocess.run(
            exec_cmd,
            input=stdin_data,
            text=True,
            encoding="utf-8",
            errors="replace",
            capture_output=True,
            timeout=_EXEC_TIMEOUT_SEC,
            cwd=tmpdir,
            env=safe_env,
            preexec_fn=preexec,
        )
        elapsed_ms = int((time.perf_counter() - t0) * 1000)

        if proc.returncode == -9 or "MemoryError" in (proc.stderr or ""):
            return {
                "run": {
                    "stdout": "",
                    "stderr": "Memory Limit Exceeded (128MB).",
                    "code": 137,
                    "signal": "SIGOM",
                    "wall_time": elapsed_ms,
                }
            }
        return {
            "run": {
                "stdout": (proc.stdout or "")[:16384],
                "stderr": (proc.stderr or "")[:8192],
                "code": proc.returncode,
                "signal": None,
                "wall_time": elapsed_ms,
            }
        }
    except subprocess.TimeoutExpired:
        return {
            "run": {
                "stdout": "",
                "stderr": "Execution timed out",
                "code": 124,
                "signal": "SIGKILL",
                "status": "TO",
                "wall_time": _EXEC_TIMEOUT_SEC * 1000,
            }
        }
    except Exception as exc:
        logger.warning("Local sandbox execution failed: %s", exc)
        return {"error": True, "message": "Local sandbox execution failed."}


def _execute_local_fallback(
    code_to_run: str,
    stdin_data: str,
    lang_key: str,
) -> Dict[str, Any]:
    """Explicit opt-in / dev-only isolated execution for a single run."""
    if not _allow_local_sandbox():
        return {
            "error": True,
            "message": "Sandbox is temporarily unavailable. Please try again shortly.",
        }

    with tempfile.TemporaryDirectory(prefix="lintiq_run_") as tmpdir:
        safe_env = _build_safe_env(tmpdir)
        exec_cmd, prep_err = _prepare_local_runtime(code_to_run, tmpdir, lang_key, safe_env)
        if prep_err is not None or not exec_cmd:
            return prep_err or {"error": True, "message": "Execution preparation failed."}
        return _run_prepared_command(exec_cmd, stdin_data, tmpdir, safe_env, lang_key)


def _evaluate_non_python_local_compiled(
    user_code: str,
    test_cases: List[Dict[str, Any]],
    norm_lang: str,
    check_container_errors_fn: Callable[[Dict[str, Any], str], Optional[str]],
    format_assertion_failure_fn: Callable[[int, int, Any, Any, Any], str],
) -> Dict[str, Any]:
    """Compiles once (if compiled) in one temp directory and runs all test assertions sequentially."""
    with tempfile.TemporaryDirectory(prefix="lintiq_eval_") as tmpdir:
        safe_env = _build_safe_env(tmpdir)
        exec_cmd, prep_err = _prepare_local_runtime(user_code, tmpdir, norm_lang, safe_env)
        if prep_err is not None or not exec_cmd:
            err_msg = check_container_errors_fn(prep_err or {"error": True, "message": "Execution setup failed."}, "Compile")
            return {"passed": False, "message": err_msg or "Compilation failed."}

        total_runtime_ms = 0
        for idx, tc in enumerate(test_cases):
            raw_res = _run_prepared_command(exec_cmd, str(tc.get("input", "")), tmpdir, safe_env, norm_lang)
            container_err = check_container_errors_fn(raw_res, f"Test Case {idx + 1}")
            if container_err:
                return {"passed": False, "message": container_err}

            run_info = raw_res.get("run", {})
            wall_time = run_info.get("wall_time")
            if isinstance(wall_time, (int, float)):
                total_runtime_ms += int(wall_time)

            actual_output = str(run_info.get("stdout", "")).strip()[:2000]
            expected_output = str(tc.get("expected_output", "")).strip()[:2000]
            if actual_output != expected_output:
                test_input = str(tc.get("input", ""))[:500]
                return {
                    "passed": False,
                    "message": format_assertion_failure_fn(
                        idx + 1,
                        len(test_cases),
                        test_input,
                        expected_output,
                        actual_output,
                    ),
                }

        return {
            "passed": True,
            "message": f"All {len(test_cases)} test assertions cleared!",
            "runtime_ms": max(1, total_runtime_ms),
            "execution_mode": "local",
        }
