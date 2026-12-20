"""local-desktop computer-use backend: remote brain, local hands.

Screen capture and input injection run on the user's own desktop (Windows first)
through an SSH channel. The gateway host only holds the SSH target (an
``~/.ssh/config`` alias or ``user@host``, typically a reverse tunnel the desktop
opened to the server); credentials are SSH keys / ssh-agent, never passwords.

Design points:
* The executor is an injectable runner: ``run(script, timeout) -> CommandResult``.
  Production uses :class:`SshCommandRunner` (OpenSSH CLI, ``BatchMode=yes``);
  tests inject a fake runner to verify request parameters, parsing and errors
  without a Windows machine.
* Windows work is a PowerShell script (``scripts/local_desktop.ps1``) using
  ``System.Windows.Forms`` / ``System.Drawing`` for capture and ``user32``
  P/Invoke (``SetCursorPos`` / ``SendInput``) for mouse and keyboard.
* Coordinates are validated in Python against the primary screen size before
  anything is sent; key combos and modifiers are validated and mapped to
  virtual-key codes in Python, so invalid input never reaches the desktop.
"""

from __future__ import annotations

import base64
import contextlib
import json
import re
import shutil
import subprocess
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import Any, Callable, Mapping, Optional, Protocol, Sequence

from tools.computer_use.backend import ActionResult, CaptureResult, ComputerUseBackend

SENTINEL = "HERMES_LOCAL_DESKTOP_JSON:"
_REQUEST_TOKEN = "__REQUEST_B64__"
_SCRIPT_PATH = Path(__file__).resolve().parent / "scripts" / "local_desktop.ps1"
_MAX_TYPE_CHARS = 100_000
_MAX_CLICK_COUNT = 10


# ── Errors ────────────────────────────────────────────────────────────────────

class LocalDesktopError(RuntimeError):
    """Base error for the local-desktop backend, carrying a stable ``code``."""

    code = "execution_failed"

    def __init__(self, message: str, *, code: Optional[str] = None) -> None:
        super().__init__(message)
        if code:
            self.code = code


class LocalDesktopConfigError(LocalDesktopError):
    code = "config_error"


class LocalDesktopSSHError(LocalDesktopError):
    code = "ssh_error"


class LocalDesktopSSHTimeout(LocalDesktopSSHError):
    code = "ssh_timeout"


# ── Configuration ─────────────────────────────────────────────────────────────

@dataclass(frozen=True)
class LocalDesktopConfig:
    """Resolved SSH/desktop settings (no secrets: keys and aliases only)."""

    ssh_target: str = ""
    ssh_host: str = ""
    ssh_user: str = ""
    ssh_port: int = 22
    ssh_key: str = ""
    timeout: float = 30.0
    connect_timeout: int = 10
    powershell: str = "powershell.exe"

    @property
    def target(self) -> str:
        """SSH destination: alias / ``user@host`` when given, else built from host/user."""
        if self.ssh_target:
            return self.ssh_target
        if self.ssh_host:
            return f"{self.ssh_user}@{self.ssh_host}" if self.ssh_user else self.ssh_host
        return ""


_PASSWORD_TOKENS = ("password", "passwd", "passphrase")


def _mapping(value: Any) -> Mapping[str, Any]:
    return value if isinstance(value, Mapping) else {}


def _clean_text(value: Any) -> str:
    return value.strip() if isinstance(value, str) else ""


def _int_setting(value: Any, default: int, field: str) -> int:
    if value is None or value == "":
        return default
    if isinstance(value, bool):
        raise LocalDesktopConfigError(f"local-desktop: {field} must be an integer, got {value!r}")
    try:
        return int(value)
    except (TypeError, ValueError) as exc:
        raise LocalDesktopConfigError(f"local-desktop: {field} must be an integer, got {value!r}") from exc


def _float_setting(value: Any, default: float, field: str) -> float:
    if value is None or value == "":
        return default
    if isinstance(value, bool):
        raise LocalDesktopConfigError(f"local-desktop: {field} must be a number, got {value!r}")
    try:
        return float(value)
    except (TypeError, ValueError) as exc:
        raise LocalDesktopConfigError(f"local-desktop: {field} must be a number, got {value!r}") from exc


def _validate_token(value: str, field: str) -> str:
    """Reject whitespace/control characters (and a leading dash) in ssh fields."""
    if not value:
        return value
    if any(ch.isspace() or ord(ch) < 32 for ch in value) or value.startswith("-"):
        raise LocalDesktopConfigError(f"local-desktop: invalid {field} {value!r}")
    return value


def resolve_config(config: Optional[Mapping[str, Any]]) -> LocalDesktopConfig:
    """Build :class:`LocalDesktopConfig` from a Hermes config mapping.

    Reads ``computer_use.local_desktop`` (primary), then
    ``plugins.entries.local-desktop.settings``, and falls back to
    ``terminal.ssh_host`` / ``ssh_user`` / ``ssh_port`` / ``ssh_key`` so a
    gateway already wired for ``TERMINAL_ENV=ssh`` can reuse the same target.
    Password-style keys are rejected outright: use an SSH key or alias.
    """
    config = _mapping(config)
    cu = _mapping(config.get("computer_use"))
    section = _mapping(cu.get("local_desktop"))
    entries = _mapping(_mapping(config.get("plugins")).get("entries"))
    settings = _mapping(_mapping(entries.get("local-desktop")).get("settings"))
    merged: dict[str, Any] = {**settings, **section}

    for key, value in merged.items():
        if any(tok in str(key).lower() for tok in _PASSWORD_TOKENS) and value not in (None, ""):
            raise LocalDesktopConfigError(
                "local-desktop: password authentication is not supported "
                f"(found {key!r}); configure an SSH key or an ~/.ssh/config alias instead.")

    terminal = _mapping(config.get("terminal"))

    ssh_target = _validate_token(_clean_text(merged.get("ssh_target") or merged.get("target")), "ssh_target")
    ssh_host = _validate_token(_clean_text(merged.get("ssh_host") or merged.get("host")), "ssh_host")
    ssh_user = _validate_token(_clean_text(merged.get("ssh_user") or merged.get("user")), "ssh_user")
    ssh_key = _clean_text(merged.get("ssh_key") or merged.get("key"))
    port_raw = merged.get("ssh_port", merged.get("port"))
    if port_raw in (None, ""):
        port_raw = terminal.get("ssh_port")

    if not ssh_target and not ssh_host:
        ssh_host = _validate_token(_clean_text(terminal.get("ssh_host")), "terminal.ssh_host")
        ssh_user = _validate_token(_clean_text(terminal.get("ssh_user")), "terminal.ssh_user")
        if not ssh_key:
            ssh_key = _clean_text(terminal.get("ssh_key"))

    port = _int_setting(port_raw, 22, "ssh_port")
    if not 1 <= port <= 65535:
        raise LocalDesktopConfigError(f"local-desktop: ssh_port must be 1..65535, got {port}")
    timeout = _float_setting(merged.get("timeout"), 30.0, "timeout")
    if timeout <= 0:
        raise LocalDesktopConfigError(f"local-desktop: timeout must be > 0, got {timeout}")
    connect_timeout = _int_setting(merged.get("connect_timeout"), 10, "connect_timeout")
    if not 1 <= connect_timeout <= 300:
        raise LocalDesktopConfigError(f"local-desktop: connect_timeout must be 1..300, got {connect_timeout}")
    powershell = _clean_text(merged.get("powershell")) or "powershell.exe"
    if any(ch.isspace() for ch in powershell):
        raise LocalDesktopConfigError(f"local-desktop: invalid powershell executable {powershell!r}")

    return LocalDesktopConfig(
        ssh_target=ssh_target,
        ssh_host=ssh_host,
        ssh_user=ssh_user,
        ssh_port=port,
        ssh_key=str(Path(ssh_key).expanduser()) if ssh_key else "",
        timeout=timeout,
        connect_timeout=connect_timeout,
        powershell=powershell,
    )


def load_config() -> LocalDesktopConfig:
    """Resolve settings from the active Hermes profile's config.yaml."""
    try:
        from hermes_cli.config import load_config_readonly
        config = load_config_readonly() or {}
    except Exception:
        config = {}
    return resolve_config(config)


def ssh_available() -> bool:
    return shutil.which("ssh") is not None


# ── Runner abstraction ────────────────────────────────────────────────────────

@dataclass(frozen=True)
class CommandResult:
    """Result of one runner invocation."""

    returncode: int
    stdout: str = ""
    stderr: str = ""


class LocalDesktopRunner(Protocol):
    """Injectable executor: receives the full PowerShell script, returns its output."""

    def run(self, script: str, timeout: float) -> CommandResult: ...


class SshCommandRunner:
    """Runs the script on the desktop over OpenSSH (key/alias auth only)."""

    def __init__(self, config: LocalDesktopConfig, *, ssh_executable: str = "ssh",
                 run_fn: Callable[..., subprocess.CompletedProcess] = subprocess.run) -> None:
        self.config = config
        self.ssh_executable = ssh_executable
        self._run_fn = run_fn

    def build_argv(self) -> list[str]:
        cfg = self.config
        target = cfg.target
        if not target:
            raise LocalDesktopConfigError(
                "local-desktop: no SSH target configured. Set computer_use.local_desktop.ssh_target "
                "(an ~/.ssh/config alias or user@host) or ssh_host/ssh_user in config.yaml.")
        argv = [
            self.ssh_executable, "-T",
            "-o", "BatchMode=yes",
            "-o", "StrictHostKeyChecking=accept-new",
            "-o", f"ConnectTimeout={cfg.connect_timeout}",
            "-o", "ServerAliveInterval=15",
            "-o", "ServerAliveCountMax=3",
        ]
        if cfg.ssh_port != 22:
            argv += ["-p", str(cfg.ssh_port)]
        if cfg.ssh_key:
            argv += ["-o", "IdentitiesOnly=yes", "-i", cfg.ssh_key]
        argv += [
            "--", target,
            cfg.powershell, "-NoProfile", "-NonInteractive",
            "-ExecutionPolicy", "Bypass", "-Command", "-",
        ]
        return argv

    def run(self, script: str, timeout: float) -> CommandResult:
        argv = self.build_argv()
        try:
            completed = self._run_fn(
                argv, input=script, capture_output=True, text=True,
                encoding="utf-8", errors="replace", timeout=timeout, check=False,
            )
        except FileNotFoundError as exc:
            raise LocalDesktopSSHError(
                f"local-desktop: SSH client {self.ssh_executable!r} not found on this host.") from exc
        except subprocess.TimeoutExpired as exc:
            raise LocalDesktopSSHTimeout(
                f"local-desktop: SSH command to {self.config.target} timed out after {timeout:g}s; "
                "check the reverse tunnel and the desktop machine, then retry.") from exc
        except OSError as exc:
            raise LocalDesktopSSHError(f"local-desktop: could not run SSH: {exc}") from exc
        returncode = int(completed.returncode)
        stdout = completed.stdout or ""
        stderr = completed.stderr or ""
        if returncode == 255:
            detail = stderr.strip() or stdout.strip() or "no error output"
            raise LocalDesktopSSHError(
                f"local-desktop: SSH connection to {self.config.target} failed (rc=255): {detail}")
        return CommandResult(returncode=returncode, stdout=stdout, stderr=stderr)


# ── Script/response protocol ──────────────────────────────────────────────────

@lru_cache(maxsize=1)
def script_template() -> str:
    return _SCRIPT_PATH.read_text(encoding="utf-8")


def encode_request(request: Mapping[str, Any]) -> str:
    payload = json.dumps(dict(request), ensure_ascii=False, separators=(",", ":"), sort_keys=True)
    return base64.b64encode(payload.encode("utf-8")).decode("ascii")


def build_script(request: Mapping[str, Any], template: Optional[str] = None) -> str:
    tpl = script_template() if template is None else template
    if _REQUEST_TOKEN not in tpl:
        raise LocalDesktopError(
            f"local-desktop PowerShell template is missing the {_REQUEST_TOKEN} placeholder", code="protocol_error")
    return tpl.replace(_REQUEST_TOKEN, encode_request(request))


_REQUEST_RE = re.compile(r"FromBase64String\('([A-Za-z0-9+/=]+)'\)")


def extract_request(script: str) -> dict[str, Any]:
    """Decode the request embedded in a generated script (test/diagnostic helper)."""
    match = _REQUEST_RE.search(script)
    if not match:
        raise LocalDesktopError("local-desktop script carries no encoded request", code="protocol_error")
    try:
        data = json.loads(base64.b64decode(match.group(1)).decode("utf-8"))
    except (ValueError, UnicodeDecodeError) as exc:
        raise LocalDesktopError(f"local-desktop script request is not valid JSON: {exc}", code="protocol_error") from exc
    if not isinstance(data, dict):
        raise LocalDesktopError("local-desktop script request must be a JSON object", code="protocol_error")
    return data


def parse_response(stdout: str) -> dict[str, Any]:
    """Return the last ``HERMES_LOCAL_DESKTOP_JSON:`` object in *stdout*."""
    for line in reversed((stdout or "").splitlines()):
        text = line.strip().lstrip("\ufeff")
        if not text.startswith(SENTINEL):
            continue
        raw = text[len(SENTINEL):].strip()
        try:
            data = json.loads(raw)
        except json.JSONDecodeError as exc:
            raise LocalDesktopError(
                f"local-desktop returned malformed JSON: {raw[:200]!r}", code="protocol_error") from exc
        if not isinstance(data, dict):
            raise LocalDesktopError("local-desktop returned a non-object JSON result", code="protocol_error")
        return data
    raise LocalDesktopError(
        "local-desktop returned no result marker (PowerShell did not run or failed before dispatch)",
        code="protocol_error")


# ── Key parsing / virtual-key mapping ─────────────────────────────────────────

_MODIFIER_ALIASES = {
    "ctrl": "ctrl", "control": "ctrl",
    "shift": "shift",
    "alt": "alt", "option": "alt",
    "win": "win", "windows": "win", "cmd": "win", "command": "win", "super": "win", "meta": "win",
}
_MODIFIER_VK = {"ctrl": 0x11, "shift": 0x10, "alt": 0x12, "win": 0x5B}

_NAMED_KEYS: dict[str, int] = {
    "backspace": 0x08, "tab": 0x09, "enter": 0x0D, "return": 0x0D,
    "shift": 0x10, "ctrl": 0x11, "alt": 0x12, "pause": 0x13, "capslock": 0x14,
    "esc": 0x1B, "escape": 0x1B, "space": 0x20, "spacebar": 0x20,
    "pageup": 0x21, "pgup": 0x21, "pagedown": 0x22, "pgdn": 0x22,
    "end": 0x23, "home": 0x24, "left": 0x25, "up": 0x26, "right": 0x27, "down": 0x28,
    "insert": 0x2D, "ins": 0x2D, "delete": 0x2E, "del": 0x2E,
    "printscreen": 0x2C, "win": 0x5B, "lwin": 0x5B, "rwin": 0x5C, "menu": 0x5D,
    "numlock": 0x90, "scrolllock": 0x91,
    "volumeup": 0xAF, "volumedown": 0xAE, "mute": 0xAD,
    "minus": 0xBD, "equals": 0xBB, "comma": 0xBC, "period": 0xBE, "slash": 0xBF,
    "backslash": 0xDC, "semicolon": 0xBA, "quote": 0xDE,
    "bracketleft": 0xDB, "bracketright": 0xDD, "grave": 0xC0,
    "-": 0xBD, "=": 0xBB, ",": 0xBC, ".": 0xBE, "/": 0xBF, "\\": 0xDC,
    ";": 0xBA, "'": 0xDE, "[": 0xDB, "]": 0xDD, "`": 0xC0,
}
for _n in range(1, 25):
    _NAMED_KEYS[f"f{_n}"] = 0x6F + _n


def key_to_vk(name: str) -> Optional[int]:
    """Virtual-key code for a key name (``a``, ``f5``, ``return``, ...), or None."""
    key = (name or "").strip().lower()
    if not key:
        return None
    if len(key) == 1 and key.isalpha() and key.isascii():
        return ord(key.upper())
    if len(key) == 1 and key.isdigit():
        return ord(key)
    return _NAMED_KEYS.get(key)


def parse_key_combo(keys: str) -> tuple[Optional[str], list[str], str]:
    """Parse ``ctrl+shift+s`` / ``ctrl-alt-t`` / ``return``.

    Returns ``(key, modifiers, error)``. Every token except the last must be a
    known modifier; the last must be a non-modifier key. Unknown tokens are
    rejected instead of silently dropped.
    """
    text = (keys or "").strip()
    if not text:
        return None, [], "key combo is empty"
    parts = [p.strip().lower() for p in re.split(r"[+\-]", text) if p.strip()]
    if not parts:
        return None, [], f"could not parse key combo {keys!r}"
    modifiers: list[str] = []
    for part in parts[:-1]:
        canon = _MODIFIER_ALIASES.get(part)
        if canon is None:
            return None, [], f"unknown modifier or extra key {part!r} in {keys!r}"
        if canon not in modifiers:
            modifiers.append(canon)
    key_part = parts[-1]
    if key_part in _MODIFIER_ALIASES:
        return None, [], f"key combo {keys!r} has modifiers but no key"
    if key_to_vk(key_part) is None:
        return None, [], f"unknown key {key_part!r} in {keys!r}"
    return key_part, modifiers, ""


def parse_modifiers(modifiers: Any) -> tuple[list[int], str]:
    """Normalize modifier names to virtual-key codes; returns ``(vks, error)``."""
    if not modifiers:
        return [], ""
    if isinstance(modifiers, str):
        modifiers = [modifiers]
    if not isinstance(modifiers, (list, tuple)):
        return [], f"modifiers must be a list of names, got {type(modifiers).__name__}"
    vks: list[int] = []
    for raw in modifiers:
        if not isinstance(raw, str):
            return [], f"modifier must be a string, got {raw!r}"
        canon = _MODIFIER_ALIASES.get(raw.strip().lower())
        if canon is None:
            return [], f"unknown modifier {raw!r} — expected ctrl, shift, alt or win"
        vk = _MODIFIER_VK[canon]
        if vk not in vks:
            vks.append(vk)
    return vks, ""


def _as_int(value: Any) -> Optional[int]:
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, float) and value.is_integer():
        return int(value)
    return None


# ── Backend ───────────────────────────────────────────────────────────────────

class LocalDesktopBackend(ComputerUseBackend):
    """Computer-use backend that executes on the desktop behind *runner*."""

    def __init__(self, *, config: LocalDesktopConfig, runner: LocalDesktopRunner,
                 permission_mode: str = "standard") -> None:
        self.config = config
        self.runner = runner
        self.permission_mode = permission_mode
        self._started = False
        self._screen_size: Optional[tuple[int, int]] = None
        self._active_window_id: Optional[int] = None
        self._active_pid: Optional[int] = None
        self._last_app: Optional[str] = None
        self._last_target: Optional[dict[str, Any]] = None

    # -- lifecycle ------------------------------------------------------------
    def start(self) -> None:
        if not self.config.target:
            raise LocalDesktopConfigError(
                "local-desktop: no SSH target configured. Set computer_use.local_desktop.ssh_target "
                "(an ~/.ssh/config alias or user@host) in config.yaml, or reuse terminal.ssh_*.")
        self._started = True

    def stop(self) -> None:
        self._started = False
        self._screen_size = None
        self._active_window_id = None
        self._active_pid = None
        self._last_app = None
        self._last_target = None

    def is_available(self) -> bool:
        return bool(self.config.target) and ssh_available()

    # -- transport ------------------------------------------------------------
    def _execute(self, request: Mapping[str, Any], *, timeout: Optional[float] = None) -> dict[str, Any]:
        script = build_script(request)
        effective_timeout = self.config.timeout if timeout is None else timeout
        result = self.runner.run(script, effective_timeout)
        try:
            return parse_response(result.stdout)
        except LocalDesktopError as exc:
            detail = (result.stderr or "").strip() or (result.stdout or "").strip()
            if detail:
                raise LocalDesktopError(
                    f"{exc} (rc={result.returncode}): {detail[:400]}", code=exc.code) from exc
            raise

    def _run_remote_action(self, action_name: str, remote_action: str, **params: Any) -> ActionResult:
        try:
            payload = self._execute({"action": remote_action, **params})
        except LocalDesktopError as exc:
            return ActionResult(ok=False, action=action_name, message=str(exc), code=exc.code)
        except Exception as exc:  # runner/transport surprises still become a structured refusal
            return ActionResult(ok=False, action=action_name,
                                message=f"local-desktop {action_name} failed: {exc}", code="execution_failed")
        if not payload.get("ok"):
            meta = {k: v for k, v in payload.items() if k not in ("ok", "error", "code")}
            return ActionResult(
                ok=False, action=action_name,
                message=str(payload.get("error") or f"local-desktop {remote_action} failed"),
                code=str(payload.get("code") or "execution_failed"), meta=meta)
        meta = {k: v for k, v in payload.items() if k not in ("ok", "error", "code")}
        return ActionResult(ok=True, action=action_name,
                            message=str(payload.get("message") or f"{remote_action} ok"), meta=meta)

    # -- screen ---------------------------------------------------------------
    def screen_size(self) -> tuple[int, int]:
        """Primary screen dimensions in physical pixels (cached after first call)."""
        if self._screen_size is not None:
            return self._screen_size
        payload = self._execute({"action": "screen_size"})
        if not payload.get("ok"):
            raise LocalDesktopError(
                str(payload.get("error") or "screen_size failed"),
                code=str(payload.get("code") or "execution_failed"))
        try:
            width, height = int(payload["width"]), int(payload["height"])
        except (KeyError, TypeError, ValueError) as exc:
            raise LocalDesktopError(
                f"screen_size returned invalid dimensions: {payload!r}", code="protocol_error") from exc
        if width <= 0 or height <= 0:
            raise LocalDesktopError(
                f"local-desktop reported an empty screen ({width}x{height}); "
                "is the desktop session interactive (not a headless Session 0)?",
                code="no_display")
        self._screen_size = (width, height)
        return self._screen_size

    def get_screen_size(self) -> ActionResult:
        """``ActionResult`` wrapper around :meth:`screen_size` (width/height in meta)."""
        try:
            width, height = self.screen_size()
        except LocalDesktopError as exc:
            return ActionResult(ok=False, action="screen_size", message=str(exc), code=exc.code)
        return ActionResult(ok=True, action="screen_size", message=f"{width}x{height}",
                            meta={"width": width, "height": height})

    def capture(self, mode: str = "som", app: Optional[str] = None, pid: Optional[int] = None,
                window_id: Optional[int] = None) -> CaptureResult:
        if mode not in ("som", "vision", "ax"):
            raise ValueError(f"bad capture mode {mode!r}; use som|vision|ax")
        if mode == "ax":
            width, height = self.screen_size()
            return CaptureResult(
                mode="ax", width=width, height=height, elements=[],
                note="local-desktop has no accessibility tree; use mode='vision' or 'som' for a screenshot "
                     "and act by coordinates.")
        payload = self._execute({"action": "screenshot"})
        if not payload.get("ok"):
            raise LocalDesktopError(
                str(payload.get("error") or "screenshot failed"),
                code=str(payload.get("code") or "execution_failed"))
        png_b64 = payload.get("png_b64")
        if not isinstance(png_b64, str) or not png_b64:
            raise LocalDesktopError("screenshot returned no PNG payload", code="protocol_error")
        try:
            raw = base64.b64decode(png_b64)
        except Exception:
            raw = b""
        try:
            width = int(payload.get("width") or 0)
            height = int(payload.get("height") or 0)
        except (TypeError, ValueError):
            width = height = 0
        if width <= 0 or height <= 0:
            width, height = self.screen_size()
        else:
            self._screen_size = (width, height)
        notes = []
        if app or pid is not None or window_id is not None:
            notes.append("local-desktop captures the primary display only; app/pid/window_id filters are ignored.")
        if mode == "som":
            notes.append("full-screen capture has no interactable elements; act by coordinate.")
        return CaptureResult(
            mode=mode, width=width, height=height, png_b64=png_b64,
            png_bytes_len=len(raw), image_mime_type="image/png",
            note=" ".join(notes), app=str(app or ""), window_title="")

    # -- validation helpers ---------------------------------------------------
    def _check_delivery(self, action: str, delivery_mode: Optional[str]) -> Optional[ActionResult]:
        if delivery_mode in (None, "", "background", "foreground"):
            return None
        return ActionResult(
            ok=False, action=action, code="bad_delivery_mode",
            message=f"unknown delivery_mode {delivery_mode!r} — use background|foreground.")

    def _validate_point(self, x: Any, y: Any, action: str) -> tuple[Optional[tuple[int, int]], Optional[ActionResult]]:
        xi, yi = _as_int(x), _as_int(y)
        if xi is None or yi is None:
            return None, ActionResult(
                ok=False, action=action, code="invalid_coordinate",
                message=f"{action} requires integer coordinates (got x={x!r}, y={y!r}).")
        try:
            width, height = self.screen_size()
        except LocalDesktopError as exc:
            return None, ActionResult(ok=False, action=action, message=str(exc), code=exc.code)
        if xi < 0 or yi < 0 or xi >= width or yi >= height:
            return None, ActionResult(
                ok=False, action=action, code="out_of_bounds",
                message=(f"{action}: coordinate ({xi}, {yi}) is outside the {width}x{height} screen "
                         f"(valid: x 0..{width - 1}, y 0..{height - 1})."))
        return (xi, yi), None

    def _maybe_bring_to_front(self, action: str, bring_to_front: bool) -> Optional[ActionResult]:
        if not bring_to_front:
            return None
        if self._active_window_id is None:
            return ActionResult(
                ok=False, action=action, code="bring_to_front_target_required",
                message="bring_to_front needs a focused window — call focus_app first.")
        res = self._run_remote_action(action, "focus_window",
                                      window_id=self._active_window_id, raise_window=True)
        if not res.ok:
            return ActionResult(ok=False, action=action, message=res.message, code=res.code or "focus_failed")
        return None

    # -- pointer / keyboard ---------------------------------------------------
    def move_mouse(self, x: int, y: int) -> ActionResult:
        """Move the pointer to ``(x, y)`` (bounds-checked)."""
        action = "mouse_move"
        point, err = self._validate_point(x, y, action)
        if err is not None:
            return err
        px, py = point  # type: ignore[misc]
        res = self._run_remote_action(action, "mouse_move", x=px, y=py)
        if res.ok:
            res.message = f"moved mouse to ({px}, {py})"
        return res

    def click(self, *, element: Optional[int] = None, x: Optional[int] = None, y: Optional[int] = None,
              button: str = "left", click_count: int = 1, modifiers: Optional[list[str]] = None,
              delivery_mode: Optional[str] = None, bring_to_front: bool = False) -> ActionResult:
        action = "click"
        refusal = self._check_delivery(action, delivery_mode)
        if refusal is not None:
            return refusal
        if element is not None and (x is None or y is None):
            return ActionResult(
                ok=False, action=action, code="unsupported_action",
                message="local-desktop has no accessibility tree; click by element is unsupported — pass x/y coordinates.")
        if x is None or y is None:
            return ActionResult(ok=False, action=action, code="invalid_argument",
                                message="click requires x and y coordinates.")
        button_norm = (button or "left").lower()
        if button_norm not in ("left", "right", "middle"):
            return ActionResult(ok=False, action=action, code="invalid_button",
                                message=f"unknown button {button!r} — expected left, right, middle.")
        count = _as_int(click_count)
        if count is None or not 1 <= count <= _MAX_CLICK_COUNT:
            return ActionResult(ok=False, action=action, code="invalid_argument",
                                message=f"click_count must be an integer 1..{_MAX_CLICK_COUNT} (got {click_count!r}).")
        mod_vks, mod_err = parse_modifiers(modifiers)
        if mod_err:
            return ActionResult(ok=False, action=action, code="invalid_modifier", message=mod_err)
        point, err = self._validate_point(x, y, action)
        if err is not None:
            return err
        refusal = self._maybe_bring_to_front(action, bring_to_front)
        if refusal is not None:
            return refusal
        px, py = point  # type: ignore[misc]
        res = self._run_remote_action(
            action, "mouse_click", x=px, y=py, button=button_norm,
            click_count=count, modifier_vks=mod_vks)
        if res.ok:
            res.message = f"clicked {button_norm} at ({px}, {py})" + (f" x{count}" if count > 1 else "")
        return res

    def drag(self, *, from_element: Optional[int] = None, to_element: Optional[int] = None,
             from_xy: Optional[tuple[int, int]] = None, to_xy: Optional[tuple[int, int]] = None,
             button: str = "left", modifiers: Optional[list[str]] = None,
             delivery_mode: Optional[str] = None, bring_to_front: bool = False) -> ActionResult:
        action = "drag"
        refusal = self._check_delivery(action, delivery_mode)
        if refusal is not None:
            return refusal
        if from_xy is None or to_xy is None:
            if from_element is not None or to_element is not None:
                return ActionResult(
                    ok=False, action=action, code="unsupported_action",
                    message="local-desktop has no accessibility tree; drag by element is unsupported — "
                            "pass from_coordinate/to_coordinate.")
            return ActionResult(ok=False, action=action, code="invalid_argument",
                                message="drag requires from_coordinate and to_coordinate.")
        if len(from_xy) != 2 or len(to_xy) != 2:
            return ActionResult(ok=False, action=action, code="invalid_coordinate",
                                message="drag coordinates must be [x, y] pairs.")
        button_norm = (button or "left").lower()
        if button_norm not in ("left", "right", "middle"):
            return ActionResult(ok=False, action=action, code="invalid_button",
                                message=f"unknown button {button!r} — expected left, right, middle.")
        mod_vks, mod_err = parse_modifiers(modifiers)
        if mod_err:
            return ActionResult(ok=False, action=action, code="invalid_modifier", message=mod_err)
        start, err = self._validate_point(from_xy[0], from_xy[1], action)
        if err is not None:
            return err
        end, err = self._validate_point(to_xy[0], to_xy[1], action)
        if err is not None:
            return err
        refusal = self._maybe_bring_to_front(action, bring_to_front)
        if refusal is not None:
            return refusal
        fx, fy = start  # type: ignore[misc]
        tx, ty = end  # type: ignore[misc]
        res = self._run_remote_action(
            action, "mouse_drag", from_x=fx, from_y=fy, to_x=tx, to_y=ty,
            button=button_norm, modifier_vks=mod_vks)
        if res.ok:
            res.message = f"dragged {button_norm} from ({fx}, {fy}) to ({tx}, {ty})"
        return res

    def scroll(self, *, direction: str, amount: int = 3, element: Optional[int] = None,
               x: Optional[int] = None, y: Optional[int] = None,
               modifiers: Optional[list[str]] = None, delivery_mode: Optional[str] = None,
               bring_to_front: bool = False) -> ActionResult:
        action = "scroll"
        refusal = self._check_delivery(action, delivery_mode)
        if refusal is not None:
            return refusal
        direction_norm = str(direction or "").strip().lower()
        if direction_norm not in ("up", "down", "left", "right"):
            return ActionResult(ok=False, action=action, code="invalid_direction",
                                message=f"unknown scroll direction {direction!r} — expected up, down, left, right.")
        amt = _as_int(amount)
        if amt is None:
            return ActionResult(ok=False, action=action, code="invalid_argument",
                                message=f"scroll amount must be an integer (got {amount!r}).")
        amt = max(1, min(50, amt))
        if element is not None:
            return ActionResult(
                ok=False, action=action, code="unsupported_action",
                message="local-desktop has no accessibility tree; scroll by element is unsupported — "
                        "scroll at the pointer or pass x/y.")
        point: Optional[tuple[int, int]] = None
        if x is not None or y is not None:
            if x is None or y is None:
                return ActionResult(ok=False, action=action, code="invalid_coordinate",
                                    message="scroll coordinate requires both x and y.")
            point, err = self._validate_point(x, y, action)
            if err is not None:
                return err
        mod_vks, mod_err = parse_modifiers(modifiers)
        if mod_err:
            return ActionResult(ok=False, action=action, code="invalid_modifier", message=mod_err)
        refusal = self._maybe_bring_to_front(action, bring_to_front)
        if refusal is not None:
            return refusal
        params: dict[str, Any] = {"direction": direction_norm, "amount": amt, "modifier_vks": mod_vks}
        if point is not None:
            params["x"], params["y"] = point
        res = self._run_remote_action(action, "mouse_scroll", **params)
        if res.ok:
            res.message = f"scrolled {direction_norm} x{amt}"
        return res

    def type_text(self, text: str, *, delivery_mode: Optional[str] = None,
                  bring_to_front: bool = False) -> ActionResult:
        action = "type_text"
        refusal = self._check_delivery(action, delivery_mode)
        if refusal is not None:
            return refusal
        if not isinstance(text, str):
            return ActionResult(ok=False, action=action, code="invalid_argument",
                                message=f"type_text requires a string (got {type(text).__name__}).")
        if not text:
            return ActionResult(ok=True, action=action, message="nothing to type")
        if len(text) > _MAX_TYPE_CHARS:
            return ActionResult(ok=False, action=action, code="invalid_argument",
                                message=f"type_text text is too long ({len(text)} chars; max {_MAX_TYPE_CHARS}).")
        refusal = self._maybe_bring_to_front(action, bring_to_front)
        if refusal is not None:
            return refusal
        res = self._run_remote_action(action, "type_text", text=text)
        if res.ok:
            res.message = f"typed {len(text)} characters"
        return res

    def key(self, keys: str, *, delivery_mode: Optional[str] = None,
            bring_to_front: bool = False) -> ActionResult:
        action = "key"
        refusal = self._check_delivery(action, delivery_mode)
        if refusal is not None:
            return refusal
        key_name, modifiers, err = parse_key_combo(keys if isinstance(keys, str) else str(keys or ""))
        if err or key_name is None:
            return ActionResult(ok=False, action=action, code="invalid_key",
                                message=err or f"could not parse key from {keys!r}.")
        vk = key_to_vk(key_name)
        if vk is None:
            return ActionResult(ok=False, action=action, code="invalid_key",
                                message=f"unknown key {key_name!r} in {keys!r}.")
        mod_vks = [_MODIFIER_VK[m] for m in modifiers]
        refusal = self._maybe_bring_to_front(action, bring_to_front)
        if refusal is not None:
            return refusal
        res = self._run_remote_action(action, "key", key_vk=vk, modifier_vks=mod_vks)
        if res.ok:
            res.message = f"pressed {keys}"
        return res

    def set_value(self, value: str, element: Optional[int] = None) -> ActionResult:
        return ActionResult(
            ok=False, action="set_value", code="unsupported_action",
            message="local-desktop has no accessibility tree; use type_text/key or click by coordinate.")

    # -- windows / apps -------------------------------------------------------
    def list_windows(self) -> list[dict[str, Any]]:
        payload = self._execute({"action": "list_windows"})
        if not payload.get("ok"):
            raise LocalDesktopError(
                str(payload.get("error") or "list_windows failed"),
                code=str(payload.get("code") or "execution_failed"))
        rows = payload.get("windows")
        windows: list[dict[str, Any]] = []
        for raw in rows if isinstance(rows, list) else []:
            if not isinstance(raw, dict):
                continue
            pid, wid = _as_int(raw.get("pid")), _as_int(raw.get("window_id"))
            if pid is None or wid is None or pid <= 0 or wid <= 0:
                continue
            z_raw = raw.get("z_index")
            z_index = z_raw if isinstance(z_raw, (int, float)) and not isinstance(z_raw, bool) else 0
            windows.append({
                "app_name": str(raw.get("app_name") or ""),
                "pid": pid,
                "window_id": wid,
                "title": str(raw.get("title") or ""),
                "bounds": raw.get("bounds") if isinstance(raw.get("bounds"), list) else [],
                "z_index": z_index,
                "off_screen": raw.get("is_on_screen") is False,
            })
        windows.sort(key=lambda item: item["z_index"], reverse=True)
        return windows

    def list_apps(self) -> list[dict[str, Any]]:
        apps: dict[tuple[str, int], dict[str, Any]] = {}
        for window in self.list_windows():
            key = (window["app_name"], window["pid"])
            entry = apps.get(key)
            if entry is None:
                entry = {"name": window["app_name"], "app_name": window["app_name"],
                         "pid": window["pid"], "window_count": 0}
                apps[key] = entry
            entry["window_count"] += 1
        return list(apps.values())

    def focus_app(self, app: str, raise_window: bool = False) -> ActionResult:
        action = "focus_app"
        needle = str(app or "").strip().lower()
        if not needle:
            return ActionResult(ok=False, action=action, code="invalid_argument",
                                message="focus_app requires a non-empty app name.")
        try:
            windows = self.list_windows()
        except LocalDesktopError as exc:
            return ActionResult(ok=False, action=action, message=str(exc), code=exc.code)

        def score(window: dict[str, Any]) -> int:
            name = window["app_name"].lower()
            title = window["title"].lower()
            if name == needle:
                return 3
            if needle in name:
                return 2
            if needle in title:
                return 1
            return 0

        matches = [w for w in windows if score(w) > 0]
        if not matches:
            return ActionResult(
                ok=False, action=action, code="app_not_found",
                message=f"no visible window matched app {app!r}; call list_windows to see open windows.")
        best = max(matches, key=lambda w: (score(w), w["z_index"]))
        res = self._run_remote_action(action, "focus_window",
                                      window_id=best["window_id"], raise_window=bool(raise_window))
        if res.ok:
            self._active_window_id = best["window_id"]
            self._active_pid = best["pid"]
            self._last_app = best["app_name"]
            self._last_target = {"pid": best["pid"], "window_id": best["window_id"], "app_name": best["app_name"]}
            res.message = f"focused {best['app_name']} ({best['title'] or 'window'})"
            res.meta.setdefault("window_id", best["window_id"])
            res.meta.setdefault("pid", best["pid"])
        return res


# ── Provider doctor ───────────────────────────────────────────────────────────

def doctor_main() -> int:
    """`hermes computer-use doctor` for this backend: print config findings, exit 0/1."""
    try:
        config = load_config()
    except Exception as exc:
        print(f"local-desktop: configuration error: {exc}")
        return 1
    ssh_bin = shutil.which("ssh")
    print(f"local-desktop backend: target={config.target or '(not configured)'} "
          f"port={config.ssh_port} key={config.ssh_key or '(ssh-agent / ~/.ssh/config)'} "
          f"timeout={config.timeout:g}s connect_timeout={config.connect_timeout}s")
    print(f"  ssh client: {ssh_bin or 'NOT FOUND'}")
    if not config.target:
        print("  ✗ no SSH target: set computer_use.local_desktop.ssh_target "
              "(an ~/.ssh/config alias or user@host) in config.yaml")
        return 1
    if not ssh_bin:
        print("  ✗ OpenSSH client is not installed on the gateway host")
        return 1
    print("  ✓ configuration present (connectivity is checked on the first action; "
          "verify with `ssh <target> echo ok`)")
    return 0
