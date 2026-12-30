import ast
import re
import traceback
from typing import Optional, Tuple

from sandbox.config import _sanitize_error_text

# Defense-in-depth AST deny-list (real OS isolation is enforced by remote container + fail-closed fallback)
BANNED_MODULES = {
    "os", "subprocess", "socket", "requests", "urllib",
    "shutil", "pty", "ctypes", "importlib", "pathlib",
    "multiprocessing", "signal", "http",
    "ftplib", "smtplib", "webbrowser", "pickle", "marshal",
    "runpy", "tempfile", "glob", "builtins", "inspect", "gc",
    "sysconfig", "linecache", "pkgutil", "zipimport", "code",
    "codeop", "compileall", "mmap", "fcntl", "resource",
    "posix", "nt", "_io", "_thread", "asyncio",
    "concurrent", "ssl", "httpx", "aiohttp", "fileinput",
    "shelve", "dbm", "tarfile", "zipfile", "gzip", "bz2", "lzma",
}

_SQLITE_ATTACH_RE = re.compile(r"\battach\b.*\bdatabase\b", re.IGNORECASE)
_SQLITE_DANGEROUS_ATTRS = {
    "enable_load_extension",
    "load_extension",
    "backup",
    "set_authorizer",
}

BANNED_CALLS = {
    "__import__", "eval", "exec", "compile", "open", "breakpoint",
    "getattr", "setattr", "delattr", "globals", "locals", "vars",
}

BANNED_ATTRS = {
    "__subclasses__", "__builtins__", "__globals__", "__class__",
    "__base__", "__bases__", "__mro__", "__dict__", "__getattribute__",
    "__reduce__", "__reduce_ex__", "func_globals", "func_code",
    "__import__", "__loader__", "__spec__", "__code__", "__closure__",
    "_getframe", "_current_frames", "f_locals", "f_globals", "f_back",
    "gi_frame", "cr_frame", "ag_frame", "environ",
}


def _check_python_syntax(code_str: str) -> Optional[str]:
    """Catches Python SyntaxError/IndentationError/ValueError locally before spending a remote API call."""
    try:
        compile(code_str, "solution.py", "exec")
        return None
    except (SyntaxError, ValueError) as exc:
        raw = "".join(traceback.format_exception_only(type(exc), exc)).strip()
        return _sanitize_error_text(raw)


def _validate_sqlite3_ast(tree: ast.AST, code_str: str) -> Optional[str]:
    """Allows sqlite3 strictly for literal ':memory:' connections without disk file or ATTACH access."""
    uses_sqlite = False
    sqlite_aliases: set[str] = set()
    connect_aliases: set[str] = {"connect"}

    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                if alias.name.split(".")[0] == "sqlite3":
                    uses_sqlite = True
                    sqlite_aliases.add(alias.asname or "sqlite3")
        elif isinstance(node, ast.ImportFrom) and node.module:
            if node.module.split(".")[0] == "sqlite3":
                uses_sqlite = True
                for alias in node.names:
                    if alias.name == "*":
                        return "Security Alert: Wildcard import from 'sqlite3' is disabled in the arcade sandbox."
                    if alias.name in ("Connection", "connect"):
                        if alias.name == "Connection":
                            return "Security Alert: Direct 'sqlite3.Connection' is disabled in the arcade sandbox."
                        connect_aliases.add(alias.asname or alias.name)

    if not uses_sqlite:
        return None

    if _SQLITE_ATTACH_RE.search(code_str):
        return "Security Alert: SQL ATTACH DATABASE is disabled in the arcade sandbox."

    for node in ast.walk(tree):
        if isinstance(node, ast.Attribute) and node.attr in _SQLITE_DANGEROUS_ATTRS:
            return f"Security Alert: Accessing '{node.attr}' is disabled in the arcade sandbox."
        if isinstance(node, ast.Call):
            fn = node.func
            is_connect = (
                (isinstance(fn, ast.Attribute) and fn.attr == "connect" and isinstance(fn.value, ast.Name) and fn.value.id in sqlite_aliases)
                or (isinstance(fn, ast.Name) and fn.id in connect_aliases)
            )
            if isinstance(fn, ast.Attribute) and fn.attr in ("Connection", "connect") and not is_connect:
                is_connect = fn.attr == "connect"
                if fn.attr == "Connection":
                    return "Security Alert: Direct 'sqlite3.Connection' is disabled in the arcade sandbox."
            if is_connect:
                if (
                    len(node.args) != 1
                    or node.keywords
                    or not isinstance(node.args[0], ast.Constant)
                    or node.args[0].value != ":memory:"
                ):
                    return "Security Alert: Only sqlite3.connect(':memory:') is allowed in the arcade sandbox."
    return None


def _check_python_security(code_str: str) -> Tuple[bool, str]:
    """Static AST check (defense-in-depth) to block dangerous imports, calls, and dunders."""
    try:
        tree = ast.parse(code_str)
        sqlite_err = _validate_sqlite3_ast(tree, code_str)
        if sqlite_err:
            return False, sqlite_err
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    root_pkg = alias.name.split(".")[0]
                    if root_pkg in BANNED_MODULES:
                        return False, f"Security Alert: Importing '{root_pkg}' is disabled in the arcade sandbox."
            elif isinstance(node, ast.ImportFrom):
                if node.module:
                    root_pkg = node.module.split(".")[0]
                    if root_pkg in BANNED_MODULES:
                        return False, f"Security Alert: Importing from '{root_pkg}' is disabled in the arcade sandbox."
            elif isinstance(node, ast.Call):
                if isinstance(node.func, ast.Name) and node.func.id in BANNED_CALLS:
                    return False, f"Security Alert: Calling '{node.func.id}()' is disabled in the arcade sandbox."
            elif isinstance(node, ast.Attribute):
                if node.attr in BANNED_ATTRS:
                    return False, f"Security Alert: Accessing '{node.attr}' is disabled in the arcade sandbox."
    except SyntaxError:
        pass
    return True, ""
