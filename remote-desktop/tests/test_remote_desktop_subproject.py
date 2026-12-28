"""Offline contract tests. Linux commands are always mocked or disabled."""
import contextlib
import importlib.machinery
import importlib.util
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch
import xml.etree.ElementTree as ET

ROOT = Path(__file__).resolve().parents[1]
OVERLAY = ROOT / "overlay"
ETC = OVERLAY / "etc/munch-desktop"
CTL = OVERLAY / "usr/local/bin/munch-desktop-ctl"
INJECTOR = ROOT / "scripts/inject_remote_desktop.py"


def load(path):
    loader = importlib.machinery.SourceFileLoader(path.stem, str(path))
    module = importlib.util.module_from_spec(importlib.util.spec_from_loader(path.stem, loader))
    loader.exec_module(module)
    return module


ctl = load(CTL)
bar = load(OVERLAY / "usr/local/sbin/munch-desktop-bar.py")
injector = load(INJECTOR)
REPORT = """HDMI-A-1 Monitor
  800x600 px, 60.000000 Hz (current)
HEADLESS-2 Headless output
  Modes:
    1920x1080 px, 60.000000 Hz (preferred, current)
"""


class DesktopTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.desktop = ctl.Desktop(self.root)

    def put(self, name, value):
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(value.encode("utf-8"))

    def test_unix_lf(self):
        for path in ROOT.rglob("*"):
            if path.is_file() and not {".git", "__pycache__", ".venv"}.intersection(path.parts):
                self.assertNotIn(b"\r", path.read_bytes(), path)

    def test_xml_and_menu(self):
        self.assertEqual(ET.parse(ETC / "labwc/rc.xml").getroot().tag, "labwc_config")
        menu = ET.parse(ETC / "labwc/menu.xml")
        commands = {node.get("command") for node in menu.findall(".//action[@name='Execute']")}
        self.assertTrue({"foot", "fuzzel", "xdg-open http://127.0.0.1:8090"} <= commands)
        submenu = menu.find(".//menu[@id='res-menu']")
        modes = {"1920x1080", "1600x900", "1280x720", "2400x1080"}
        self.assertEqual({a.get("command") for a in submenu.findall("./item/action")},
                         {f"/usr/local/bin/munch-desktop-ctl mode {m}@60Hz" for m in modes})

    def test_waybar_and_session(self):
        cfg = json.loads((ETC / "waybar/config.jsonc").read_text(encoding="utf-8"))
        self.assertEqual(cfg["position"], "top")
        modules = cfg["modules-left"] + cfg["modules-center"] + cfg["modules-right"]
        self.assertCountEqual(modules, ["custom/hostname", "cpu", "custom/temperature", "memory",
                                        "custom/network", "custom/battery", "clock"])
        for name in ("temperature", "network", "battery"):
            self.assertEqual(cfg["custom/" + name]["exec"], f"/usr/local/sbin/munch-desktop-bar.py {name}")
        script = (OVERLAY / "usr/local/sbin/munch-desktop-launch.sh").read_text(encoding="utf-8")
        for item in ('if [ ! -s "$PASS_FILE" ]', 'ADDR="127.0.0.1"', "enable_auth=true",
                     "umask 077", "WLR_BACKENDS=headless", "flock -n", "menu.xml rc.xml autostart",
                     "/etc/munch-desktop/waybar/config.jsonc", "/etc/munch-desktop/waybar/style.css",
                     "$HOME/.config/waybar/config.jsonc", 'cmp -s "$dest" "$defaults/$f"'):
            self.assertIn(item, script)
        self.assertIn("MUNCH_DESKTOP_SESSION_MANAGED", (ETC / "labwc/autostart").read_text())
        setup = (ROOT / "scripts/setup_remote_desktop.sh").read_text(encoding="utf-8")
        for item in ("labwc", "wayvnc", "waybar", "wlr-randr", "foot", "fuzzel", "nft -c -f"):
            self.assertIn(item, setup)

    def test_injection_matches_kernel_and_preserves_secrets(self):
        kernel = ROOT.parent / "kernel/overlay"
        self.put("etc/munch-desktop/vnc-password", "preserve-me\n")
        files = injector.inject_overlay(self.root)
        source = {p.relative_to(OVERLAY) for p in OVERLAY.rglob("*")
                  if p.is_file() and "__pycache__" not in p.parts}
        self.assertEqual(source, {f.relative_to(self.root) for f in files})
        for rel in source:
            data = (OVERLAY / rel).read_bytes()
            self.assertEqual((self.root / rel).read_bytes(), data, rel)
            if kernel.exists():
                self.assertEqual((kernel / rel).read_bytes(), data, rel)
            if os.name == "posix":
                executable = rel.suffix in (".sh", ".py") or rel.name in ("autostart", CTL.name)
                self.assertEqual((self.root / rel).stat().st_mode & 0o777, 0o755 if executable else 0o644)
        self.assertEqual(self.desktop.password_file.read_bytes(), b"preserve-me\n")

    def test_injector_normalizes_crlf(self):
        self.put("source/test.sh", "#!/bin/sh\r\nexit 0\r\n")
        with patch.object(injector, "OVERLAY", self.root / "source"), \
                patch.object(injector, "FILES", {"test.sh": 0o755}):
            script, = injector.inject_overlay(self.root / "target")
            self.assertEqual(script.read_bytes(), b"#!/bin/sh\nexit 0\n")

    def test_self_tests(self):
        for path in (CTL, INJECTOR):
            result = subprocess.run([sys.executable, str(path), "--self-test"], capture_output=True,
                                    text=True, timeout=15)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertIn("PASS", result.stdout)

    def test_status_and_password_safety(self):
        self.put("run/munch-desktop/wayvnc.conf", "address=::\nport=5901\npassword=private-pass\n")
        self.put("proc/net/tcp6", "0: 00000000:170D 00000000:0000 0A\n")
        self.put("proc/100/comm", "wayvnc\n")
        self.put("proc/100/cgroup", "0::/system.slice/munch-desktop.service\n")
        self.put("proc/110/comm", "waybar\n")
        self.put("proc/110/cgroup", "0::/other.service\n")
        for name in ("rsa_key", "tls_key", "tls_cert"):
            self.put(f"etc/munch-desktop/{name}.pem", "private-key")
        with contextlib.redirect_stdout(io.StringIO()) as out:
            self.desktop.password("set", "private-pass")
        self.assertNotIn("private-pass", out.getvalue())
        for bad in ("1234567", "12345678\r", "abc\ndefghi", "1234567\0x"):
            with self.assertRaises(ValueError):
                self.desktop.password("set", bad)
        self.assertEqual(self.desktop.password_file.read_bytes(), b"private-pass\n")
        if os.name == "posix":
            self.assertEqual(self.desktop.password_file.stat().st_mode & 0o777, 0o640)
        with patch.object(self.desktop, "run", side_effect=[REPORT, "active"]):
            status = self.desktop.status()
        self.assertNotIn("private", json.dumps(status))
        self.assertEqual(status["port"], 5901)
        self.assertEqual(status["service"], "active")
        self.assertFalse(status["waybar"])
        for key in ("password_ready", "rsa_ready", "tls_ready", "wayvnc", "listening"):
            self.assertTrue(status[key], key)

    def test_hot_mode_and_restart(self):
        self.put("run/munch-desktop/display", "wayland-3\n")
        self.put("run/munch-desktop/default-mode", "1600x900@60Hz\n")
        self.assertEqual(self.desktop.configured_mode(), "1600x900@60Hz")
        self.assertEqual(ctl.parse_output(REPORT), ("HEADLESS-2", "1920x1080@60Hz"))
        self.assertEqual(ctl.parse_output("HDMI-A-1\n  800x600 px, 60 Hz (current)"), (None, None))
        with patch.object(self.desktop, "live", True), patch.object(subprocess, "run") as run, \
                contextlib.redirect_stdout(io.StringIO()):
            run.return_value.stdout = REPORT
            ctl.main(["mode", "2400x1080@60Hz"], self.desktop)
            args, kwargs = run.call_args
            self.assertEqual(args[0], ("wlr-randr", "--output", "HEADLESS-2", "--custom-mode", "2400x1080@60Hz"))
            self.assertEqual(kwargs["env"]["XDG_RUNTIME_DIR"], str(self.desktop.runtime))
            self.assertEqual(kwargs["env"]["WAYLAND_DISPLAY"], "wayland-3")
            ctl.main(["restart"], self.desktop)
            self.assertEqual(run.call_args.args[0], ("systemctl", "restart", "munch-desktop.service"))
            run.return_value.stdout = ""
            with self.assertRaises(RuntimeError):
                ctl.main(["mode", "1280x720"], self.desktop)
        self.assertEqual(self.desktop.configured_mode(), "1280x720")

    def test_mode_rejects_invalid_data_and_applies_persisted_preference(self):
        self.put("var/lib/munch-desktop/mode", "bad-mode\n")
        self.put("run/munch-desktop/default-mode", "1280x720@60Hz\n")
        self.assertEqual(self.desktop.configured_mode(), "1280x720@60Hz")
        with patch.object(self.desktop, "live", True), patch.object(self.desktop, "run") as run, \
                contextlib.redirect_stdout(io.StringIO()):
            run.return_value = REPORT
            for value in ("0x720", "1920x1080@", "1600x900@60Hz extra", "12x34@-1", "66x77\r"):
                with self.assertRaises(ValueError):
                    self.desktop.mode(value)
            run.assert_not_called()
            self.put("var/lib/munch-desktop/mode", "1600x900@60Hz\n")
            ctl.main(["mode", "--apply"], self.desktop)
            run.assert_called_with("wlr-randr", "--output", "HEADLESS-2", "--custom-mode",
                                   "1600x900@60Hz", check=True)

    def test_waybar_missing_and_live_data(self):
        self.assertIn("旁路未知", bar.battery(self.root))
        self.assertEqual(bar.temperature(self.root), "—°C")
        self.assertEqual(bar.network([]), "5G —   USB —")
        guard = "run/munch-power/charge_guard.json"
        self.put(guard, "broken")
        self.put("sys/class/power_supply/bq27z561-0/capacity", "60\n")
        self.put("sys/class/power_supply/battery/capacity", "10\n")
        self.assertNotIn("旁路直供", bar.battery(self.root))
        self.put(guard, '{"bypass_active":true,"capacity":55}')
        self.assertEqual(bar.battery(self.root), "电池 60% · 旁路直供")
        self.put(guard, '{"bypass":false}')
        self.assertIn("旁路关", bar.battery(self.root))
        self.put("sys/class/thermal/thermal_zone2/type", "cpu-0-0")
        self.put("sys/class/thermal/thermal_zone2/temp", "41000")
        self.assertEqual(bar.temperature(self.root), "41°C")
        self.assertEqual(bar.network([{"ifname": "rmnet_data0", "addr_info": [{"local": "10.1.2.3"}]},
                                      {"ifname": "usb0", "addr_info": [{"local": "192.0.2.1"}]}]),
                         "5G 10.1.2.3   USB 192.0.2.1")


if __name__ == "__main__":
    unittest.main()
