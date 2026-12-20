"""Unit tests for the local-desktop computer-use backend.

Runs under ``pytest`` and under the stdlib runner (``python3 -m unittest``) so
the core logic can be verified on a Linux host with no Windows machine and no
SSH target: the executor is replaced by an in-memory fake runner.
"""

from __future__ import annotations

import base64
import contextlib
import importlib
import importlib.util
import io
import json
import os
import subprocess
import sys
import unittest
from pathlib import Path
from unittest import mock

HARNESS_ROOT = Path(__file__).resolve().parents[4]
PLUGIN_DIR = Path(__file__).resolve().parents[1]
if str(HARNESS_ROOT) not in sys.path:
    sys.path.insert(0, str(HARNESS_ROOT))


def _load_backend_module():
    name = "local_desktop_backend_under_test"
    if name in sys.modules:
        return sys.modules[name]
    spec = importlib.util.spec_from_file_location(name, PLUGIN_DIR / "backend.py")
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


backend = _load_backend_module()

# 1x1 transparent PNG.
PNG_B64 = ("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg==")


class FakeRunner:
    """In-memory LocalDesktopRunner: records decoded requests, returns canned JSON."""

    def __init__(self, handler=None):
        self.handler = handler or self._default
        self.requests: list[dict] = []
        self.scripts: list[str] = []
        self.timeouts: list[float] = []

    @staticmethod
    def _default(request):
        action = request.get("action")
        if action == "screen_size":
            return {"ok": True, "width": 1920, "height": 1080}
        if action == "screenshot":
            return {"ok": True, "width": 1920, "height": 1080, "png_b64": PNG_B64}
        if action == "list_windows":
            return {"ok": True, "windows": [
                {"window_id": 200, "pid": 42, "app_name": "notepad", "title": "Untitled - Notepad",
                 "bounds": [0, 0, 800, 600], "z_index": 10, "is_on_screen": True},
                {"window_id": 100, "pid": 42, "app_name": "notepad", "title": "other",
                 "bounds": [10, 10, 400, 300], "z_index": 5, "is_on_screen": True},
                {"window_id": 300, "pid": 43, "app_name": "chrome", "title": "Docs - Chrome",
                 "bounds": [0, 0, 1200, 800], "z_index": 8, "is_on_screen": True},
            ]}
        return {"ok": True}

    def run(self, script, timeout):
        request = backend.extract_request(script)
        self.requests.append(request)
        self.scripts.append(script)
        self.timeouts.append(timeout)
        outcome = self.handler(request)
        if isinstance(outcome, Exception):
            raise outcome
        if isinstance(outcome, backend.CommandResult):
            return outcome
        return backend.CommandResult(
            returncode=0,
            stdout=backend.SENTINEL + json.dumps(outcome, ensure_ascii=False),
            stderr="",
        )


def make_backend(handler=None, **settings):
    config = backend.resolve_config({"computer_use": {"local_desktop": {"ssh_target": "pandora-desktop", **settings}}})
    runner = FakeRunner(handler)
    instance = backend.LocalDesktopBackend(config=config, runner=runner)
    instance.start()
    return instance, runner


class ConfigTests(unittest.TestCase):
    def test_ssh_target_alias(self):
        cfg = backend.resolve_config({"computer_use": {"local_desktop": {"ssh_target": "pandora-desktop"}}})
        self.assertEqual(cfg.target, "pandora-desktop")
        self.assertEqual(cfg.ssh_port, 22)
        self.assertEqual(cfg.timeout, 30.0)
        self.assertEqual(cfg.powershell, "powershell.exe")

    def test_terminal_ssh_fallback(self):
        cfg = backend.resolve_config({"terminal": {
            "ssh_host": "desk.internal", "ssh_user": "alice", "ssh_port": 2200, "ssh_key": "~/.ssh/desk"}})
        self.assertEqual(cfg.target, "alice@desk.internal")
        self.assertEqual(cfg.ssh_port, 2200)
        self.assertEqual(cfg.ssh_key, str(Path("~/.ssh/desk").expanduser()))

    def test_local_desktop_overrides_terminal(self):
        cfg = backend.resolve_config({
            "terminal": {"ssh_host": "old", "ssh_user": "olduser", "ssh_port": 2222},
            "computer_use": {"local_desktop": {
                "ssh_host": "new", "ssh_user": "bob", "ssh_port": 2022,
                "timeout": 12.5, "connect_timeout": 4, "powershell": "pwsh.exe"}},
        })
        self.assertEqual(cfg.target, "bob@new")
        self.assertEqual(cfg.ssh_port, 2022)
        self.assertEqual(cfg.timeout, 12.5)
        self.assertEqual(cfg.connect_timeout, 4)
        self.assertEqual(cfg.powershell, "pwsh.exe")

    def test_plugin_settings_fallback(self):
        cfg = backend.resolve_config({"plugins": {"entries": {"local-desktop": {"settings": {
            "ssh_target": "via-settings", "ssh_port": 2201}}}}})
        self.assertEqual(cfg.target, "via-settings")
        self.assertEqual(cfg.ssh_port, 2201)

    def test_password_fields_rejected(self):
        for key in ("password", "ssh_password", "passwd", "passphrase"):
            with self.subTest(key=key):
                with self.assertRaises(backend.LocalDesktopConfigError):
                    backend.resolve_config({"computer_use": {"local_desktop": {
                        "ssh_target": "desk", key: "hunter2"}}})

    def test_password_in_plugin_settings_rejected(self):
        with self.assertRaises(backend.LocalDesktopConfigError):
            backend.resolve_config({"plugins": {"entries": {"local-desktop": {"settings": {
                "ssh_target": "desk", "password": "hunter2"}}}}})

    def test_invalid_targets_rejected(self):
        for target in ("desk -oProxyCommand=x", "-oProxyCommand=x", "desk\nother", "bad host"):
            with self.subTest(target=target):
                with self.assertRaises(backend.LocalDesktopConfigError):
                    backend.resolve_config({"computer_use": {"local_desktop": {"ssh_target": target}}})

    def test_invalid_numbers_rejected(self):
        for settings in ({"ssh_port": 0}, {"ssh_port": 70000}, {"timeout": 0}, {"timeout": -1},
                         {"connect_timeout": 0}, {"ssh_port": "abc"}):
            with self.subTest(settings=settings):
                with self.assertRaises(backend.LocalDesktopConfigError):
                    backend.resolve_config({"computer_use": {"local_desktop": {
                        "ssh_target": "desk", **settings}}})


class SshRunnerTests(unittest.TestCase):
    def _config(self, **settings):
        return backend.resolve_config({"computer_use": {"local_desktop": {"ssh_target": "pandora-desktop", **settings}}})

    def test_build_argv_defaults(self):
        argv = backend.SshCommandRunner(self._config()).build_argv()
        self.assertEqual(argv[0], "ssh")
        self.assertIn("BatchMode=yes", argv)
        self.assertIn("StrictHostKeyChecking=accept-new", argv)
        self.assertIn("ConnectTimeout=10", argv)
        self.assertIn("ServerAliveInterval=15", argv)
        self.assertNotIn("-p", argv)
        self.assertEqual(argv[argv.index("--") + 1], "pandora-desktop")
        self.assertIn("powershell.exe", argv)
        self.assertEqual(argv[-2:], ["-Command", "-"])
        # Never any password flag or env secret in the command line.
        self.assertNotIn("sshpass", argv)
        self.assertFalse(any("password" in part.lower() for part in argv))

    def test_build_argv_port_and_key(self):
        cfg = self._config(ssh_port=2222, ssh_key="~/.ssh/desk", connect_timeout=7)
        argv = backend.SshCommandRunner(cfg).build_argv()
        self.assertEqual(argv[argv.index("-p") + 1], "2222")
        self.assertEqual(argv[argv.index("-i") + 1], str(Path("~/.ssh/desk").expanduser()))
        self.assertIn("IdentitiesOnly=yes", argv)
        self.assertIn("ConnectTimeout=7", argv)

    def test_build_argv_requires_target(self):
        cfg = backend.resolve_config({})
        with self.assertRaises(backend.LocalDesktopConfigError):
            backend.SshCommandRunner(cfg).build_argv()

    def test_run_passes_script_on_stdin_and_parses_output(self):
        captured = {}

        def fake_run(argv, **kwargs):
            captured["argv"] = argv
            captured.update(kwargs)
            return subprocess.CompletedProcess(argv, 0, backend.SENTINEL + '{"ok":true}', "")

        runner = backend.SshCommandRunner(self._config(), run_fn=fake_run)
        result = runner.run("Write-Output hi", 15)
        self.assertEqual(result.returncode, 0)
        self.assertEqual(captured["input"], "Write-Output hi")
        self.assertTrue(captured["capture_output"])
        self.assertTrue(captured["text"])
        self.assertEqual(captured["timeout"], 15)
        self.assertEqual(captured["argv"][0], "ssh")

    def test_timeout_raises_clear_error(self):
        def fake_run(argv, **kwargs):
            raise subprocess.TimeoutExpired(argv, kwargs.get("timeout", 1))

        runner = backend.SshCommandRunner(self._config(), run_fn=fake_run)
        with self.assertRaises(backend.LocalDesktopSSHTimeout) as ctx:
            runner.run("script", 5)
        self.assertIn("timed out after 5s", str(ctx.exception))
        self.assertEqual(ctx.exception.code, "ssh_timeout")

    def test_rc255_raises_connection_error(self):
        def fake_run(argv, **kwargs):
            return subprocess.CompletedProcess(argv, 255, "", "ssh: connect to host pandora-desktop port 22: Connection refused")

        runner = backend.SshCommandRunner(self._config(), run_fn=fake_run)
        with self.assertRaises(backend.LocalDesktopSSHError) as ctx:
            runner.run("script", 5)
        self.assertIn("SSH connection to pandora-desktop failed", str(ctx.exception))
        self.assertIn("Connection refused", str(ctx.exception))

    def test_missing_ssh_binary_is_clear_error(self):
        def fake_run(argv, **kwargs):
            raise FileNotFoundError("ssh")

        runner = backend.SshCommandRunner(self._config(), run_fn=fake_run)
        with self.assertRaises(backend.LocalDesktopSSHError) as ctx:
            runner.run("script", 5)
        self.assertIn("not found", str(ctx.exception))


class ScriptProtocolTests(unittest.TestCase):
    def test_template_contains_required_windows_apis(self):
        template = backend.script_template()
        for token in ("__REQUEST_B64__", "System.Windows.Forms", "System.Drawing", "CopyFromScreen",
                      "SetCursorPos", "SendInput", "GetSystemMetrics", "EnumWindows",
                      "SetForegroundWindow", "HERMES_LOCAL_DESKTOP_JSON:"):
            self.assertIn(token, template)

    def test_build_script_embeds_unicode_request_roundtrip(self):
        request = {"action": "type_text", "text": "你好 \"quoted\" 'single' $env:x \\ path\n"}
        script = backend.build_script(request)
        self.assertNotIn("__REQUEST_B64__", script)
        self.assertEqual(backend.extract_request(script), request)
        self.assertEqual(script.count("FromBase64String("), 1)

    def test_parse_response_takes_last_marker(self):
        stdout = "noise\nHERMES_LOCAL_DESKTOP_JSON:{\"ok\":false}\nHERMES_LOCAL_DESKTOP_JSON:{\"ok\":true,\"width\":800}\n"
        self.assertEqual(backend.parse_response(stdout), {"ok": True, "width": 800})

    def test_parse_response_errors(self):
        with self.assertRaises(backend.LocalDesktopError) as ctx:
            backend.parse_response("no marker here")
        self.assertEqual(ctx.exception.code, "protocol_error")
        with self.assertRaises(backend.LocalDesktopError) as ctx:
            backend.parse_response("HERMES_LOCAL_DESKTOP_JSON:{not json")
        self.assertEqual(ctx.exception.code, "protocol_error")
        with self.assertRaises(backend.LocalDesktopError):
            backend.parse_response("HERMES_LOCAL_DESKTOP_JSON:[1,2,3]")

    def test_extract_request_errors(self):
        with self.assertRaises(backend.LocalDesktopError):
            backend.extract_request("no request here")
        with self.assertRaises(backend.LocalDesktopError):
            backend.build_script({"action": "x"}, template="no placeholder")


class KeyParsingTests(unittest.TestCase):
    def test_key_to_vk(self):
        self.assertEqual(backend.key_to_vk("a"), 0x41)
        self.assertEqual(backend.key_to_vk("Z"), 0x5A)
        self.assertEqual(backend.key_to_vk("5"), 0x35)
        self.assertEqual(backend.key_to_vk("f1"), 0x70)
        self.assertEqual(backend.key_to_vk("f24"), 0x87)
        self.assertEqual(backend.key_to_vk("return"), 0x0D)
        self.assertEqual(backend.key_to_vk("escape"), 0x1B)
        self.assertEqual(backend.key_to_vk("pgdn"), 0x22)
        self.assertIsNone(backend.key_to_vk("not-a-key"))

    def test_parse_combo(self):
        self.assertEqual(backend.parse_key_combo("ctrl+s"), ("s", ["ctrl"], ""))
        self.assertEqual(backend.parse_key_combo("Ctrl-Alt-T"), ("t", ["ctrl", "alt"], ""))
        self.assertEqual(backend.parse_key_combo("return"), ("return", [], ""))
        self.assertEqual(backend.parse_key_combo("cmd+shift+option+4"), ("4", ["win", "shift", "alt"], ""))
        self.assertEqual(backend.parse_key_combo("ctrl+ctrl+a"), ("a", ["ctrl"], ""))

    def test_parse_combo_rejects_bad_input(self):
        for combo in ("", "ctrl+shift", "hyper+s", "ctrl+hyper+s", "ctrl+notakey", "ctrl+"):
            with self.subTest(combo=combo):
                _key, _mods, err = backend.parse_key_combo(combo)
                self.assertTrue(err, combo)

    def test_parse_modifiers(self):
        self.assertEqual(backend.parse_modifiers(["ctrl", "shift", "command"]), ([0x11, 0x10, 0x5B], ""))
        vks, err = backend.parse_modifiers(["bogus"])
        self.assertTrue(err)
        self.assertEqual(vks, [])


class BackendActionTests(unittest.TestCase):
    def test_screen_size_cached_and_wrapped(self):
        b, runner = make_backend()
        self.assertEqual(b.screen_size(), (1920, 1080))
        self.assertEqual(b.screen_size(), (1920, 1080))
        self.assertEqual([r["action"] for r in runner.requests], ["screen_size"])
        result = b.get_screen_size()
        self.assertTrue(result.ok)
        self.assertEqual(result.meta, {"width": 1920, "height": 1080})
        self.assertEqual(len(runner.requests), 1)

    def test_capture_som_and_vision(self):
        b, runner = make_backend()
        cap = b.capture(mode="som")
        self.assertEqual(cap.width, 1920)
        self.assertEqual(cap.height, 1080)
        self.assertEqual(cap.png_b64, PNG_B64)
        self.assertEqual(cap.png_bytes_len, len(base64.b64decode(PNG_B64)))
        self.assertEqual(cap.image_mime_type, "image/png")
        self.assertIn("no interactable elements", cap.note)
        self.assertEqual(runner.requests[-1], {"action": "screenshot"})
        cap2 = b.capture(mode="vision", app="notepad")
        self.assertIn("primary display only", cap2.note)
        self.assertEqual(cap2.app, "notepad")

    def test_capture_ax_returns_no_elements(self):
        b, runner = make_backend()
        cap = b.capture(mode="ax")
        self.assertEqual(cap.elements, [])
        self.assertIsNone(cap.png_b64)
        self.assertIn("no accessibility tree", cap.note)
        self.assertEqual([r["action"] for r in runner.requests], ["screen_size"])

    def test_capture_rejects_bad_mode_and_remote_error(self):
        b, _ = make_backend()
        with self.assertRaises(ValueError):
            b.capture(mode="bogus")

        def failing(request):
            if request["action"] == "screenshot":
                return {"ok": False, "error": "screen has no dimensions", "code": "execution_failed"}
            return {"ok": True, "width": 100, "height": 100}

        b2, _ = make_backend(handler=failing)
        with self.assertRaises(backend.LocalDesktopError) as ctx:
            b2.capture(mode="vision")
        self.assertIn("screen has no dimensions", str(ctx.exception))

    def test_empty_screen_size_is_reported(self):
        b, _ = make_backend(handler=lambda req: {"ok": True, "width": 0, "height": 0})
        with self.assertRaises(backend.LocalDesktopError) as ctx:
            b.screen_size()
        self.assertEqual(ctx.exception.code, "no_display")
        res = b.click(x=1, y=1)
        self.assertFalse(res.ok)
        self.assertEqual(res.code, "no_display")

    def test_move_mouse(self):
        b, runner = make_backend()
        res = b.move_mouse(100, 200)
        self.assertTrue(res.ok)
        self.assertEqual(runner.requests[-1], {"action": "mouse_move", "x": 100, "y": 200})
        count_before = len(runner.requests)
        res = b.move_mouse(1920, 10)
        self.assertFalse(res.ok)
        self.assertEqual(res.code, "out_of_bounds")
        self.assertEqual(len(runner.requests), count_before)

    def test_click_sends_expected_params(self):
        b, runner = make_backend()
        res = b.click(x=300, y=400, button="right", click_count=2, modifiers=["ctrl", "shift"])
        self.assertTrue(res.ok, res.message)
        self.assertEqual(runner.requests[-1], {
            "action": "mouse_click", "x": 300, "y": 400, "button": "right",
            "click_count": 2, "modifier_vks": [0x11, 0x10]})
        self.assertIn("clicked right", res.message)

    def test_click_bounds_and_validation(self):
        b, runner = make_backend()
        for x, y in ((-1, 10), (10, -1), (1920, 10), (10, 1080)):
            with self.subTest(x=x, y=y):
                res = b.click(x=x, y=y)
                self.assertFalse(res.ok)
                self.assertEqual(res.code, "out_of_bounds")
        self.assertNotIn("mouse_click", [r["action"] for r in runner.requests])

        res = b.click(x="10", y=10)
        self.assertFalse(res.ok)
        self.assertEqual(res.code, "invalid_coordinate")
        res = b.click(x=10, y=10, button="back")
        self.assertFalse(res.ok)
        self.assertEqual(res.code, "invalid_button")
        res = b.click(x=10, y=10, click_count=0)
        self.assertEqual(res.code, "invalid_argument")
        res = b.click(x=10, y=10, click_count=11)
        self.assertEqual(res.code, "invalid_argument")
        res = b.click(x=10, y=10, modifiers=["hyper"])
        self.assertEqual(res.code, "invalid_modifier")
        res = b.click(element=3)
        self.assertEqual(res.code, "unsupported_action")
        res = b.click(x=10, y=10, delivery_mode="sideways")
        self.assertEqual(res.code, "bad_delivery_mode")

    def test_drag(self):
        b, runner = make_backend()
        res = b.drag(from_xy=(10, 20), to_xy=(30, 40), button="left", modifiers=["alt"])
        self.assertTrue(res.ok)
        self.assertEqual(runner.requests[-1], {
            "action": "mouse_drag", "from_x": 10, "from_y": 20, "to_x": 30, "to_y": 40,
            "button": "left", "modifier_vks": [0x12]})
        res = b.drag(from_element=1, to_element=2)
        self.assertEqual(res.code, "unsupported_action")
        res = b.drag(from_xy=(10, 20), to_xy=(5000, 40))
        self.assertEqual(res.code, "out_of_bounds")
        res = b.drag(from_xy=(10, 20), to_xy=None)
        self.assertEqual(res.code, "invalid_argument")

    def test_scroll(self):
        b, runner = make_backend()
        res = b.scroll(direction="down", amount=3, x=50, y=60, modifiers=["ctrl"])
        self.assertTrue(res.ok)
        self.assertEqual(runner.requests[-1], {
            "action": "mouse_scroll", "direction": "down", "amount": 3,
            "modifier_vks": [0x11], "x": 50, "y": 60})
        res = b.scroll(direction="up", amount=99)
        self.assertEqual(runner.requests[-1]["amount"], 50)
        res = b.scroll(direction="left", amount=0)
        self.assertEqual(runner.requests[-1]["amount"], 1)
        self.assertNotIn("x", runner.requests[-1])
        res = b.scroll(direction="diagonal")
        self.assertEqual(res.code, "invalid_direction")
        res = b.scroll(direction="up", element=2)
        self.assertEqual(res.code, "unsupported_action")
        res = b.scroll(direction="up", x=10)
        self.assertEqual(res.code, "invalid_coordinate")
        res = b.scroll(direction="up", x=9999, y=10)
        self.assertEqual(res.code, "out_of_bounds")

    def test_type_text(self):
        b, runner = make_backend()
        res = b.type_text("hello 你好\n")
        self.assertTrue(res.ok)
        self.assertEqual(runner.requests[-1], {"action": "type_text", "text": "hello 你好\n"})
        res = b.type_text("")
        self.assertTrue(res.ok)
        self.assertEqual(len(runner.requests), 1)
        res = b.type_text(123)
        self.assertEqual(res.code, "invalid_argument")
        res = b.type_text("x" * (backend._MAX_TYPE_CHARS + 1))
        self.assertEqual(res.code, "invalid_argument")

    def test_key_combos(self):
        b, runner = make_backend()
        res = b.key("ctrl+shift+s")
        self.assertTrue(res.ok)
        self.assertEqual(runner.requests[-1], {"action": "key", "key_vk": 0x53, "modifier_vks": [0x11, 0x10]})
        res = b.key("return")
        self.assertEqual(runner.requests[-1], {"action": "key", "key_vk": 0x0D, "modifier_vks": []})
        res = b.key("f5")
        self.assertEqual(runner.requests[-1], {"action": "key", "key_vk": 0x74, "modifier_vks": []})

    def test_key_rejects_unknown(self):
        b, runner = make_backend()
        for combo in ("ctrl+notakey", "hyper+s", "ctrl+shift", ""):
            with self.subTest(combo=combo):
                res = b.key(combo)
                self.assertFalse(res.ok)
                self.assertEqual(res.code, "invalid_key")
        self.assertEqual(runner.requests, [])

    def test_set_value_unsupported(self):
        b, _ = make_backend()
        res = b.set_value("x", element=1)
        self.assertFalse(res.ok)
        self.assertEqual(res.code, "unsupported_action")


class WindowTests(unittest.TestCase):
    def test_list_windows_normalizes_and_sorts(self):
        b, runner = make_backend()
        windows = b.list_windows()
        self.assertEqual([w["window_id"] for w in windows], [200, 300, 100])
        self.assertEqual(windows[0]["app_name"], "notepad")
        self.assertEqual(windows[0]["bounds"], [0, 0, 800, 600])
        self.assertFalse(windows[0]["off_screen"])
        self.assertEqual(runner.requests[-1], {"action": "list_windows"})

    def test_list_windows_drops_malformed_rows(self):
        def handler(request):
            return {"ok": True, "windows": [
                {"window_id": 0, "pid": 1, "app_name": "bad"},
                {"window_id": 5, "pid": 0, "app_name": "bad"},
                {"window_id": 7, "pid": 9, "app_name": "ok", "title": "T", "is_on_screen": False, "z_index": 1},
                "not-a-dict",
            ]}

        b, _ = make_backend(handler=handler)
        windows = b.list_windows()
        self.assertEqual(len(windows), 1)
        self.assertEqual(windows[0]["window_id"], 7)
        self.assertTrue(windows[0]["off_screen"])

    def test_list_apps_aggregates(self):
        b, _ = make_backend()
        apps = b.list_apps()
        by_name = {a["name"]: a for a in apps}
        self.assertEqual(by_name["notepad"]["pid"], 42)
        self.assertEqual(by_name["notepad"]["window_count"], 2)
        self.assertEqual(by_name["chrome"]["window_count"], 1)

    def test_focus_app_and_bring_to_front(self):
        b, runner = make_backend()
        res = b.focus_app("notepad", raise_window=True)
        self.assertTrue(res.ok, res.message)
        self.assertEqual(runner.requests[-1], {"action": "focus_window", "window_id": 200, "raise_window": True})
        self.assertEqual(b._last_app, "notepad")
        self.assertEqual(b._active_window_id, 200)

        res = b.click(x=10, y=10, delivery_mode="foreground", bring_to_front=True)
        self.assertTrue(res.ok, res.message)
        actions = [r["action"] for r in runner.requests]
        self.assertEqual(actions[-2:], ["focus_window", "mouse_click"])
        self.assertEqual(runner.requests[-2], {"action": "focus_window", "window_id": 200, "raise_window": True})

    def test_focus_app_not_found_and_bring_without_target(self):
        b, runner = make_backend()
        res = b.focus_app("does-not-exist")
        self.assertFalse(res.ok)
        self.assertEqual(res.code, "app_not_found")
        res = b.focus_app("")
        self.assertEqual(res.code, "invalid_argument")
        res = b.click(x=10, y=10, delivery_mode="foreground", bring_to_front=True)
        self.assertEqual(res.code, "bring_to_front_target_required")
        self.assertNotIn("mouse_click", [r["action"] for r in runner.requests])


class TransportFailureTests(unittest.TestCase):
    def test_ssh_timeout_becomes_structured_error(self):
        def handler(request):
            raise backend.LocalDesktopSSHTimeout(
                "local-desktop: SSH command to pandora-desktop timed out after 5s")

        b, _ = make_backend(handler=handler)
        res = b.click(x=10, y=10)
        self.assertFalse(res.ok)
        self.assertEqual(res.code, "ssh_timeout")
        self.assertIn("timed out", res.message)
        with self.assertRaises(RuntimeError) as ctx:
            b.capture(mode="vision")
        self.assertIn("timed out", str(ctx.exception))
        with self.assertRaises(backend.LocalDesktopError):
            b.list_windows()

    def test_ssh_connection_error_becomes_structured_error(self):
        def handler(request):
            raise backend.LocalDesktopSSHError("local-desktop: SSH connection failed: Connection refused")

        b, _ = make_backend(handler=handler)
        res = b.key("return")
        self.assertFalse(res.ok)
        self.assertEqual(res.code, "ssh_error")
        self.assertIn("Connection refused", res.message)

    def test_remote_action_error_payload(self):
        def handler(request):
            if request["action"] == "screen_size":
                return {"ok": True, "width": 800, "height": 600}
            return {"ok": False, "code": "execution_failed", "error": "SendInput failed (Win32 error 5)"}

        b, _ = make_backend(handler=handler)
        res = b.click(x=10, y=10)
        self.assertFalse(res.ok)
        self.assertEqual(res.code, "execution_failed")
        self.assertIn("SendInput failed", res.message)

    def test_missing_or_malformed_response(self):
        for stdout in ("", "plain error output", backend.SENTINEL + "{bad json"):
            with self.subTest(stdout=stdout):
                b, _ = make_backend(handler=lambda req, s=stdout: backend.CommandResult(1, s, "powershell stderr"))
                res = b.click(x=10, y=10)
                self.assertFalse(res.ok)
                self.assertEqual(res.code, "protocol_error")
                self.assertIn("powershell stderr", res.message)

    def test_provider_lifecycle_and_availability(self):
        b, _ = make_backend()
        b.stop()
        self.assertIsNone(b._screen_size)
        self.assertFalse(b._started)
        runner = FakeRunner()
        empty = backend.LocalDesktopBackend(config=backend.LocalDesktopConfig(), runner=runner)
        with mock.patch.object(backend, "ssh_available", return_value=True):
            self.assertFalse(empty.is_available())
        with self.assertRaises(backend.LocalDesktopConfigError):
            empty.start()
        configured = backend.LocalDesktopBackend(
            config=backend.LocalDesktopConfig(ssh_target="desk"), runner=runner)
        with mock.patch.object(backend, "ssh_available", return_value=False):
            self.assertFalse(configured.is_available())
        with mock.patch.object(backend, "ssh_available", return_value=True):
            self.assertTrue(configured.is_available())
        configured.start()
        self.assertTrue(configured._started)


class ProviderTests(unittest.TestCase):
    def test_discovery_and_loader_register_provider(self):
        from plugins.computer_use import discover_computer_use_providers, load_computer_use_provider
        names = [name for name, _desc in discover_computer_use_providers()]
        self.assertIn("local-desktop", names)
        provider = load_computer_use_provider("local-desktop")
        if provider is None:
            self.fail("local-desktop provider failed to load")
        self.assertEqual(provider.name, "local-desktop")
        self.assertEqual(provider.display_name, "local-desktop (SSH -> local machine)")

    def test_register_function_and_create_backend(self):
        module = importlib.import_module("plugins.computer_use.local-desktop")
        captured = {}

        class Ctx:
            def register_computer_use_provider(self, provider):
                captured["provider"] = provider

        module.register(Ctx())
        provider = captured["provider"]
        self.assertEqual(provider.name, "local-desktop")

        backend_module = importlib.import_module("plugins.computer_use.local-desktop.backend")
        cfg = backend_module.LocalDesktopConfig(ssh_target="desk-alias")
        with mock.patch.object(backend_module, "load_config", return_value=cfg):
            instance = provider.create_backend(permission_mode="standard")
        self.assertIsInstance(instance, backend_module.LocalDesktopBackend)
        self.assertEqual(instance.config.target, "desk-alias")
        self.assertIsInstance(instance.runner, backend_module.SshCommandRunner)
        self.assertEqual(instance.permission_mode, "standard")

    def test_is_available_is_cheap_and_handles_missing_config(self):
        module = importlib.import_module("plugins.computer_use.local-desktop")
        backend_module = importlib.import_module("plugins.computer_use.local-desktop.backend")
        provider = module.LocalDesktopProvider()
        with mock.patch.object(backend_module, "load_config", return_value=backend_module.LocalDesktopConfig()):
            self.assertFalse(provider.is_available())
        with mock.patch.object(backend_module, "load_config",
                               return_value=backend_module.LocalDesktopConfig(ssh_target="desk")):
            with mock.patch.object(backend_module, "ssh_available", return_value=True):
                self.assertTrue(provider.is_available())
            with mock.patch.object(backend_module, "ssh_available", return_value=False):
                self.assertFalse(provider.is_available())
        with mock.patch.object(backend_module, "load_config", side_effect=RuntimeError("boom")):
            self.assertFalse(provider.is_available())

    def test_doctor_reports_config(self):
        with mock.patch.object(backend, "load_config",
                               return_value=backend.LocalDesktopConfig(ssh_target="desk")):
            with mock.patch.object(backend, "shutil") as shutil_mock:
                shutil_mock.which.return_value = "/usr/bin/ssh"
                out = io.StringIO()
                with contextlib.redirect_stdout(out):
                    rc = backend.doctor_main()
        self.assertEqual(rc, 0)
        self.assertIn("target=desk", out.getvalue())
        self.assertIn("/usr/bin/ssh", out.getvalue())

        with mock.patch.object(backend, "load_config", return_value=backend.LocalDesktopConfig()):
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                rc = backend.doctor_main()
        self.assertEqual(rc, 1)
        self.assertIn("no SSH target", out.getvalue())


if __name__ == "__main__":
    unittest.main()
