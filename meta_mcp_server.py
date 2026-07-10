from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import time
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Any

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

try:
    from meta_ppt_agent import __version__ as _meta_version
except Exception:
    _meta_version = "unknown"

try:
    from mcp.server.fastmcp import FastMCP
except Exception:  # pragma: no cover
    FastMCP = None  # type: ignore[assignment]


META_DEFAULT_PATHS = (
    r"D:\Program Files (x86)\BETA_CAE_Systems\meta_post_v25.1.2\meta_post64.bat",
    r"C:\Program Files\BETA CAE Systems\meta_post_v25.1.2\meta_post64.bat",
    r"D:\Program Files\BETA_CAE_Systems\meta_post_v25.1.2\meta_post64.bat",
)


def _candidate_meta_batch_paths() -> list[str]:
    raw = [
        os.getenv("META_POST_BATCH_PATH", ""),
        os.getenv("META_POST_BATCH_PATH_CANDIDATES", ""),
    ]
    candidates: list[str] = []
    for item in raw:
        if not item:
            continue
        for path in item.split(os.pathsep):
            path = path.strip().strip('"')
            if path:
                candidates.append(os.path.expanduser(os.path.expandvars(path)))
    candidates.extend(META_DEFAULT_PATHS)

    dedup: list[str] = []
    seen: set[str] = set()
    for path in candidates:
        if path in seen:
            continue
        seen.add(path)
        dedup.append(path)
    return dedup


@dataclass(frozen=True)
class MetaMcpConfig:
    meta_path: str
    home: Path
    timeout_seconds: int
    max_script_chars: int
    session_prefix: str = "session_"


def to_json(payload: dict[str, Any]) -> str:
    return json.dumps(payload, ensure_ascii=False, indent=2)


def _now_timestamp() -> float:
    return time.time()


def _error_response(message: str, error_type: str, detail: str | None = None, logs: dict[str, Any] | None = None) -> dict[str, Any]:
    return {
        "ok": False,
        "success": False,
        "message": message,
        "data": {},
        "artifacts": [],
        "logs": logs or {},
        "warnings": [],
        "error": {
            "type": error_type,
            "detail": detail or message,
        },
        "timestamp": _now_timestamp(),
    }


def _success_response(message: str, data: dict[str, Any], logs: dict[str, Any] | None = None) -> dict[str, Any]:
    return {
        "ok": True,
        "success": True,
        "message": message,
        "data": data,
        "artifacts": [],
        "logs": logs or {},
        "warnings": [],
        "error": None,
        "timestamp": _now_timestamp(),
    }


def _env_int(name: str, default: int, *, min_value: int = 1) -> int:
    value_text = os.getenv(name)
    if value_text is None:
        return default
    try:
        value = int(value_text)
    except ValueError:
        return default
    if value < min_value:
        return min_value
    return value


def _detect_meta_path() -> str:
    for candidate in _candidate_meta_batch_paths():
        if os.path.exists(candidate):
            return candidate
    return ""


def _load_config() -> MetaMcpConfig:
    repo_root = Path(__file__).resolve().parent.parent
    home = Path(os.getenv("META_MCP_HOME", str(repo_root / ".meta_mcp"))).expanduser()
    home.mkdir(parents=True, exist_ok=True)
    timeout_seconds = _env_int("META_MCP_TIMEOUT_SECONDS", 30, min_value=1)
    max_script_chars = _env_int("META_MCP_MAX_SCRIPT_CHARS", 1024 * 64, min_value=128)
    meta_path = os.getenv("META_POST_BATCH_PATH", "").strip() or _detect_meta_path()
    return MetaMcpConfig(
        meta_path=meta_path,
        home=home,
        timeout_seconds=timeout_seconds,
        max_script_chars=max_script_chars,
    )


def _normalize_session_path(candidate: str | Path, config: MetaMcpConfig) -> Path:
    path = Path(candidate)
    if path.is_absolute():
        return path
    base_candidates = [
        Path.cwd() / path,
        Path(__file__).resolve().parent.parent / path,
        config.home / path,
    ]
    for base_path in base_candidates:
        if base_path.exists():
            return base_path
    return config.home / path


def _check_meta_path(meta_path: str) -> tuple[bool, str, str]:
    if not meta_path:
        return False, "not_configured", "Meta executable path is empty"
    if not os.path.exists(meta_path):
        return False, "not_found", f"Meta executable does not exist: {meta_path}"
    if not os.path.isfile(meta_path):
        return False, "not_file", f"Meta path is not a file: {meta_path}"
    if os.name == "nt":
        if Path(meta_path).suffix.lower() not in {".bat", ".cmd", ".exe", ".ps1"}:
            return False, "not_executable", f"Meta path is not an executable: {meta_path}"
    elif not os.access(meta_path, os.X_OK):
        return False, "not_executable", f"Meta executable path is not executable: {meta_path}"
    return True, "ok", ""


def _extract_version_from_path(meta_path: str) -> str:
    match = re.search(r"meta_post_v(\d+(?:\.\d+)*)", os.path.basename(meta_path))
    if match:
        return match.group(1)
    parent = os.path.basename(os.path.dirname(meta_path))
    match = re.search(r"v(\d+(?:\.\d+)*)", parent, re.IGNORECASE)
    if match:
        return match.group(1)
    return ""


def _probe_meta_version(meta_path: str, timeout_seconds: int = 5) -> tuple[str, str, dict[str, Any]]:
    probe_logs: dict[str, Any] = {
        "probe_command": [meta_path, "-?"],
        "probe_timeout_seconds": timeout_seconds,
    }
    fallback_version = _extract_version_from_path(meta_path)
    start = time.time()
    command = [meta_path, "-?"]
    try:
        process = subprocess.Popen(
            command,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
            cwd=str(Path(meta_path).resolve().parent),
        )
        stdout_text, stderr_text = process.communicate(timeout=timeout_seconds)
        output = (stdout_text or "") + "\n" + (stderr_text or "")
        probe_logs["probe_returncode"] = process.returncode
        probe_logs["probe_stdout_snippet"] = (output or "")[:512]
        match = re.search(r"([0-9]+\.[0-9]+(?:\.[0-9]+)?)", output)
        if match:
            return match.group(1), "", probe_logs
        if fallback_version:
            return fallback_version, "", probe_logs
        if process.returncode == 0:
            return "", "", probe_logs
        return "", (stderr_text or "").strip() or f"exit code {process.returncode}", probe_logs
    except subprocess.TimeoutExpired as exc:
        try:
            _kill_process_tree(process)
        except Exception:
            pass
        return (
            fallback_version,
            f"probe timeout after {timeout_seconds}s: {exc}",
            {**probe_logs, "probe_timeout": True},
        )
    except NameError:
        return (
            fallback_version,
            "probe process failed to start",
            {**probe_logs, "probe_error": "process was not created"},
        )
    except Exception as exc:  # pragma: no cover
        return (
            fallback_version,
            str(exc),
            {**probe_logs, "probe_exception": str(exc)},
        )


def _kill_process_tree(process: subprocess.Popen[Any]) -> None:
    if os.name == "nt":
        subprocess.run(
            ["taskkill", "/F", "/T", "/PID", str(process.pid)],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
        )
    else:
        try:
            process.terminate()
        except ProcessLookupError:
            return


def _atomic_write_session_file(content: str, config: MetaMcpConfig) -> Path:
    script_name = f"{config.session_prefix}{time.strftime('%Y%m%d_%H%M%S')}_{uuid.uuid4().hex[:8]}.ses"
    tmp_path = config.home / f"{script_name}.tmp"
    session_path = config.home / script_name
    config.home.mkdir(parents=True, exist_ok=True)
    with open(tmp_path, "w", encoding="utf-8", newline="\n") as handle:
        handle.write(content)
        handle.flush()
    tmp_path.replace(session_path)
    return session_path


def _run_meta_batch_session(
    meta_path: str,
    session_path: Path,
    timeout_seconds: int,
) -> tuple[dict[str, Any], int | None, str, str]:
    meta_home = str(Path(meta_path).resolve().parent)
    command = [meta_path, "-batch", str(session_path)]
    run_logs: dict[str, Any] = {
        "command": command,
        "cwd": meta_home,
    }
    start = time.time()
    try:
        process = subprocess.Popen(
            command,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
            cwd=meta_home,
        )
    except Exception as exc:
        return {
            "ok": False,
            "returncode": None,
            "stdout": "",
            "stderr": str(exc),
            "duration_seconds": 0.0,
            "session_path": str(session_path),
            "timed_out": False,
            "error": {
                "type": type(exc).__name__,
                "detail": str(exc),
            },
        }, None, "", str(exc)

    try:
        stdout_text, stderr_text = process.communicate(timeout=timeout_seconds)
        elapsed_seconds = round(time.time() - start, 3)
        stdout_text = (stdout_text or "").strip()
        stderr_text = (stderr_text or "").strip()
        run_logs["returncode"] = process.returncode
        run_logs["stdout"] = stdout_text
        run_logs["stderr"] = stderr_text
        run_logs["duration_seconds"] = elapsed_seconds
        return {
            "ok": process.returncode == 0,
            "returncode": process.returncode,
            "stdout": stdout_text,
            "stderr": stderr_text,
            "duration_seconds": elapsed_seconds,
            "session_path": str(session_path),
            "timed_out": False,
        }, process.returncode, stdout_text, stderr_text
    except subprocess.TimeoutExpired as exc:
        try:
            _kill_process_tree(process)
            stdout_text, stderr_text = process.communicate(timeout=3)
        except Exception as cleanup_exc:
            stdout_text = ""
            stderr_text = f"{exc}; cleanup_failed={cleanup_exc}"
        else:
            if stdout_text is None:
                stdout_text = ""
            if stderr_text is None:
                stderr_text = ""
        elapsed_seconds = round(time.time() - start, 3)
        run_logs["timeout"] = True
        run_logs["duration_seconds"] = elapsed_seconds
        run_logs["stdout"] = stdout_text.strip()
        run_logs["stderr"] = stderr_text.strip()
        return {
            "ok": False,
            "returncode": None,
            "stdout": stdout_text.strip(),
            "stderr": stderr_text.strip(),
            "duration_seconds": elapsed_seconds,
            "session_path": str(session_path),
            "timed_out": True,
            "error": {
                "type": "TimeoutExpired",
                "detail": str(exc),
            },
        }, None, stdout_text.strip(), stderr_text.strip()
    except FileNotFoundError as exc:
        return {
            "ok": False,
            "returncode": None,
            "stdout": "",
            "stderr": str(exc),
            "duration_seconds": 0.0,
            "session_path": str(session_path),
            "timed_out": False,
            "error": {
                "type": "FileNotFoundError",
                "detail": str(exc),
            },
        }, None, "", str(exc)
    except Exception as exc:  # pragma: no cover
        return {
            "ok": False,
            "returncode": None,
            "stdout": "",
            "stderr": str(exc),
            "duration_seconds": 0.0,
            "session_path": str(session_path),
            "timed_out": False,
            "error": {
                "type": type(exc).__name__,
                "detail": str(exc),
            },
        }, None, "", str(exc)


def _validate_timeout(timeout_seconds: int | None, default_seconds: int) -> tuple[bool, int, str]:
    if timeout_seconds is None:
        return True, default_seconds, ""
    if timeout_seconds < 1:
        return False, 0, "timeout_seconds must be >= 1"
    return True, timeout_seconds, ""


def tool_ping() -> str:
    config = _load_config()
    payload = {
        "python_version": sys.version.split(" ", maxsplit=1)[0],
        "meta_path": config.meta_path,
        "server_version": _meta_version,
        "home": str(config.home),
        "configured_timeout_seconds": config.timeout_seconds,
        "max_script_chars": config.max_script_chars,
        "mcp_name": "meta-mcp-server",
    }
    return to_json(_success_response("meta-mcp-server is available", payload))


def tool_status() -> str:
    config = _load_config()
    exists, status_code, detail = _check_meta_path(config.meta_path)
    logs: dict[str, Any] = {"meta_path": config.meta_path}
    if not exists:
        return to_json(_error_response("meta_post64.bat is unavailable", "MetaExecutableError", status_code, logs))
    version_text, version_error, probe_logs = _probe_meta_version(config.meta_path, timeout_seconds=min(5, config.timeout_seconds))
    logs.update(probe_logs)
    return to_json(_success_response(
        "meta_post64.bat is available",
        {
            "meta_path": config.meta_path,
            "available": True,
            "version_hint": version_text,
            "version_probe_error": version_error,
        },
        logs=logs,
    ))


def tool_batch_run(script_text: str, timeout_seconds: int = 30) -> str:
    config = _load_config()
    if not script_text or not script_text.strip():
        return to_json(_error_response("script_text is empty", "ValidationError", "script_text must be non-empty"))
    if len(script_text) > config.max_script_chars:
        return to_json(
            _error_response(
                "script_text is too large",
                "ValidationError",
                f"script length {len(script_text)} exceeds {config.max_script_chars}",
            )
        )
    valid_timeout, timeout, timeout_error = _validate_timeout(timeout_seconds, config.timeout_seconds)
    if not valid_timeout:
        return to_json(_error_response(
            "invalid timeout_seconds",
            "ValidationError",
            timeout_error,
            {"value": timeout_seconds},
        ))
    exists, status_code, detail = _check_meta_path(config.meta_path)
    if not exists:
        return to_json(_error_response(
            "meta_post64.bat is unavailable",
            "MetaExecutableError",
            detail or status_code,
            {"meta_path": config.meta_path},
        ))
    session_path = _atomic_write_session_file(script_text, config)
    run_payload, _, stdout_text, stderr_text = _run_meta_batch_session(config.meta_path, session_path, timeout)
    if run_payload.get("ok"):
        return to_json(_success_response(
            "meta batch session executed",
            {
                "session_path": str(session_path),
                "returncode": run_payload.get("returncode"),
                "stdout_length": len(stdout_text),
                "stderr_length": len(stderr_text),
                "timed_out": run_payload.get("timed_out"),
            },
            logs={
                "returncode": run_payload.get("returncode"),
                "stdout": stdout_text,
                "stderr": stderr_text,
                "duration_seconds": run_payload.get("duration_seconds"),
                "timed_out": run_payload.get("timed_out"),
            },
        ))
    error_payload = run_payload.get("error") or {"type": "ExecutionError", "detail": "meta batch command failed"}
    return to_json({
        "ok": False,
        "success": False,
        "message": "meta batch execution failed",
        "data": {
            "session_path": str(session_path),
            "returncode": run_payload.get("returncode"),
            "timed_out": run_payload.get("timed_out"),
            "stdout_length": len(stdout_text),
            "stderr_length": len(stderr_text),
        },
        "artifacts": [],
        "logs": {
            "returncode": run_payload.get("returncode"),
            "stdout": stdout_text,
            "stderr": stderr_text,
            "duration_seconds": run_payload.get("duration_seconds"),
            "timed_out": run_payload.get("timed_out"),
        },
        "warnings": [],
        "error": error_payload,
        "timestamp": _now_timestamp(),
    })


def tool_batch_run_file(session_path: str, timeout_seconds: int = 30) -> str:
    config = _load_config()
    normalized_path = _normalize_session_path(session_path, config)
    valid_timeout, timeout, timeout_error = _validate_timeout(timeout_seconds, config.timeout_seconds)
    if not valid_timeout:
        return to_json(_error_response(
            "invalid timeout_seconds",
            "ValidationError",
            timeout_error,
            {"value": timeout_seconds},
        ))
    if not normalized_path.exists():
        return to_json(_error_response(
            "session file not found",
            "NotFound",
            f"Session file does not exist: {normalized_path}",
        ))
    if not normalized_path.suffix.lower() == ".ses":
        return to_json(_error_response(
            "invalid session file type",
            "ValidationError",
            "session_path must point to a .ses file",
            {"session_path": str(normalized_path)},
        ))
    exists, status_code, detail = _check_meta_path(config.meta_path)
    if not exists:
        return to_json(_error_response(
            "meta_post64.bat is unavailable",
            "MetaExecutableError",
            detail or status_code,
            {"meta_path": config.meta_path},
        ))
    run_payload, _, stdout_text, stderr_text = _run_meta_batch_session(config.meta_path, normalized_path, timeout)
    if run_payload.get("ok"):
        return to_json(_success_response(
            "meta batch session file executed",
            {
                "session_path": str(normalized_path),
                "returncode": run_payload.get("returncode"),
                "stdout_length": len(stdout_text),
                "stderr_length": len(stderr_text),
                "timed_out": run_payload.get("timed_out"),
            },
            logs={
                "returncode": run_payload.get("returncode"),
                "stdout": stdout_text,
                "stderr": stderr_text,
                "duration_seconds": run_payload.get("duration_seconds"),
                "timed_out": run_payload.get("timed_out"),
            },
        ))
    error_payload = run_payload.get("error") or {"type": "ExecutionError", "detail": "meta batch command failed"}
    return to_json({
        "ok": False,
        "success": False,
        "message": "meta batch session file execution failed",
        "data": {
            "session_path": str(normalized_path),
            "returncode": run_payload.get("returncode"),
            "timed_out": run_payload.get("timed_out"),
            "stdout_length": len(stdout_text),
            "stderr_length": len(stderr_text),
        },
        "artifacts": [],
        "logs": {
            "returncode": run_payload.get("returncode"),
            "stdout": stdout_text,
            "stderr": stderr_text,
            "duration_seconds": run_payload.get("duration_seconds"),
            "timed_out": run_payload.get("timed_out"),
        },
        "warnings": [],
        "error": error_payload,
        "timestamp": _now_timestamp(),
    })


if FastMCP is not None:
    mcp = FastMCP("meta-mcp-server")

    @mcp.tool()
    def meta_ping() -> str:
        return tool_ping()

    @mcp.tool()
    def meta_status() -> str:
        return tool_status()

    @mcp.tool()
    def meta_batch_run(script_text: str, timeout_seconds: int = 30) -> str:
        return tool_batch_run(script_text, timeout_seconds=timeout_seconds)

    @mcp.tool()
    def meta_batch_run_file(session_path: str, timeout_seconds: int = 30) -> str:
        return tool_batch_run_file(session_path, timeout_seconds=timeout_seconds)


if __name__ == "__main__":
    if FastMCP is None:
        raise SystemExit("FastMCP is not installed. Install with: pip install mcp")
    mcp.run()
