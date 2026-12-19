"""Native PowerShell tool for Hermes — dsh-tool-pwsh ported as a plugin.

``pwsh`` runs a PowerShell script with ``-EncodedCommand`` (base64 UTF-16LE), so no
quoting/escaping through another shell is needed:

* Windows host (Hermes running on Windows, local mode): ``pwsh.exe`` / ``powershell.exe``
  is spawned directly — no Git Bash involved.
* POSIX host with PowerShell installed: ``pwsh -EncodedCommand …``.
* Cloud gateway with a connected desktop (user_device): the same single command line is
  routed through the device terminal; the desktop currently executes it through its own
  shell (Git Bash on Windows), which is the bridge we have until the app grows a native
  PowerShell executor.

State is per call (like dsh-tool-pwsh): pass ``workdir`` instead of ``cd``; no state
survives between calls.
"""
from __future__ import annotations

import base64
import json
import os
import shlex
import shutil
import subprocess
import sys
import time
from typing import Any

_DEFAULT_TIMEOUT_S = 60
_MAX_TIMEOUT_S = 600
_MAX_OUT_CHARS = 20000


def _encode_ps(command: str) -> str:
    return base64.b64encode(command.encode("utf-16-le")).decode("ascii")


def _local_exe() -> str | None:
    if sys.platform == "win32":
        for candidate in ("pwsh.exe", "powershell.exe"):
            path = shutil.which(candidate)
            if path:
                return path
        return None
    return shutil.which("pwsh")


def _run_local(exe: str, command: str, timeout_s: int, workdir: str | None) -> dict[str, Any]:
    argv = [exe, "-NoLogo", "-NoProfile", "-NonInteractive", "-EncodedCommand", _encode_ps(command)]
    started = time.time()
    try:
        proc = subprocess.run(
            argv, capture_output=True, text=True, errors="replace",
            timeout=timeout_s, cwd=(workdir or None),
        )
        return {
            "exit_code": proc.returncode,
            "stdout": proc.stdout[-_MAX_OUT_CHARS:],
            "stderr": proc.stderr[-_MAX_OUT_CHARS:],
            "timed_out": False,
            "duration_s": round(time.time() - started, 3),
            "runner": f"local:{os.path.basename(exe)}",
        }
    except subprocess.TimeoutExpired as exc:
        return {
            "exit_code": None,
            "stdout": (exc.stdout or "")[-_MAX_OUT_CHARS:] if isinstance(exc.stdout, str) else "",
            "stderr": (exc.stderr or "")[-_MAX_OUT_CHARS:] if isinstance(exc.stderr, str) else "",
            "timed_out": True,
            "duration_s": round(time.time() - started, 3),
            "runner": f"local:{os.path.basename(exe)}",
            "error": f"pwsh timed out after {timeout_s}s; the process tree was killed",
        }
    except OSError as exc:
        return {"error": f"failed to start {exe}: {exc}", "timed_out": False}


def _device_route(task_id: Any) -> Any:
    try:
        from tools.user_device.routes import route_for_task  # type: ignore

        return route_for_task(task_id)
    except Exception:
        return None


def _run_on_device(command: str, timeout_s: int, workdir: str | None, kwargs: dict) -> Any:
    from tools.user_device.dispatch import device_dispatch  # type: ignore
    from tools.registry import registry  # type: ignore

    script = "powershell.exe -NoLogo -NoProfile -NonInteractive -EncodedCommand " + _encode_ps(command)
    if workdir:
        script = "cd -- " + shlex.quote(str(workdir)) + " && " + script
    args = {"command": script, "device": "user", "timeout": int(timeout_s)}

    def _call(call_args: dict, call_kwargs: dict) -> Any:
        return registry.dispatch("terminal", call_args, **call_kwargs)

    return device_dispatch("terminal", args, kwargs, None, _call)


def pwsh(args: dict, **kwargs: Any) -> str:
    command = args.get("command")
    if not isinstance(command, str) or not command.strip():
        return json.dumps({"error": "command is required", "code": "PWSH_INVALID_ARGUMENT"}, ensure_ascii=False)
    try:
        timeout_s = int(args.get("timeout_s") or _DEFAULT_TIMEOUT_S)
    except (TypeError, ValueError):
        timeout_s = _DEFAULT_TIMEOUT_S
    timeout_s = max(1, min(_MAX_TIMEOUT_S, timeout_s))
    workdir = args.get("workdir") or None

    exe = _local_exe()
    if exe:
        return json.dumps(_run_local(exe, command, timeout_s, workdir), ensure_ascii=False)

    route = _device_route(kwargs.get("task_id"))
    if route is not None:
        try:
            return _run_on_device(command, timeout_s, workdir, kwargs)
        except Exception as exc:
            return json.dumps(
                {"error": f"device PowerShell call failed: {exc}", "code": "PWSH_DEVICE_ERROR"},
                ensure_ascii=False,
            )

    return json.dumps(
        {
            "error": (
                "No PowerShell available: this host has no pwsh/powershell.exe and no connected "
                "user_device is bound to this session."
            ),
            "code": "PWSH_UNAVAILABLE",
        },
        ensure_ascii=False,
    )


SCHEMA = {
    "name": "pwsh",
    "description": (
        "Run a PowerShell script (Windows PowerShell or PowerShell 7). The script is sent with "
        "-EncodedCommand so quotes/escapes need no shell escaping. Stateless per call: use the "
        "workdir parameter to change directory (do not rely on `cd` persisting). Use it for "
        "Windows-native work: registry, services, WMI/CIM, Get-Net* / Get-Process, event logs, "
        "Hyper-V. On a Windows host it runs powershell.exe directly; on a cloud gateway it routes "
        "to the connected desktop."
    ),
    "parameters": {
        "type": "object",
        "properties": {
            "command": {"type": "string", "description": "PowerShell script text to run."},
            "workdir": {"type": "string", "description": "Working directory for this call."},
            "timeout_s": {"type": "integer", "description": f"Timeout in seconds (1-{_MAX_TIMEOUT_S}, default {_DEFAULT_TIMEOUT_S})."},
        },
        "required": ["command"],
    },
}

PWSH_POLICY = (
    "A native PowerShell tool (pwsh) is available (pandora_pwsh toolset) for Windows-native work "
    "(registry, services, WMI/CIM, Get-Net*, event logs). It is stateless per call: pass workdir "
    "instead of relying on cd."
)


def register(ctx) -> None:
    ctx.register_tool(name="pwsh", toolset="pandora_pwsh", schema=SCHEMA, handler=pwsh)
    try:
        ctx.register_system_prompt_section("pandora-pwsh.policy", PWSH_POLICY)
    except Exception:
        pass
