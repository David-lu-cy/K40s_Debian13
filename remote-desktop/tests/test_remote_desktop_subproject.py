"""Offline contract tests. No service or graphical application is started."""
import configparser
import contextlib
import importlib.machinery
import importlib.util
import io
import json
import os
from pathlib import Path
import shlex
import shutil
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
BROWSER = CTL.with_name("munch-browser")
LAUNCHER = OVERLAY / "usr/local/sbin/munch-desktop-launch.sh"
SETUP = ROOT / "scripts/setup_remote_desktop.sh"
INJECTOR = ROOT / "scripts/inject_remote_desktop.py"
URL = "http://127.0.0.1:8090"
DOCK = {
    "launcher": "fuzzel",
    "term": "foot",
    "browser": "/usr/local/bin/munch-browser",
    "files": "pcmanfm",
    "editor": "mousepad",
    "monitor": "foot -e btop",
    "dashboard": f"/usr/local/bin/munch-browser {URL}",
}
SECRETS = ("vnc-password", "rsa_key.pem", "tls_key.pem", "tls_cert.pem")
SH = shutil.which("sh")
if not SH and os.name == "nt" and shutil.which("git"):
    SH = shutil.which(str(Path(shutil.which("git")).parents[1] / "bin/sh.exe"))


def load(path):
    loader = importlib.machinery.SourceFileLoader(path.stem, str(path))
    module = importlib.util.module_from_spec(importlib.util.spec_from_loader(path.stem, loader))
    loader.exec_module(module)
    return module


ctl = load(CTL)
browser = load(BROWSER)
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
                data = path.read_bytes()
                self.assertNotIn(b"\r", data, path)
                self.assertTrue(data.endswith(b"\n"), path)

    def test_xml_and_menu(self):
        rc = ET.parse(ETC / "labwc/rc.xml")
        self.assertEqual(rc.getroot().tag, "labwc_config")
        theme = OVERLAY / "usr/share/themes" / rc.findtext("theme/name") / "openbox-3/themerc"
        colors = theme.read_text(encoding="utf-8")
        for state in ("active", "inactive"):
            for attr in ("border.color", "title.bg.color", "label.text.color"):
                self.assertIn(f"window.{state}.{attr}: #", colors)
        bindings = {node.get("key"): node.find("action") for node in rc.findall("./keyboard/keybind")}
        self.assertEqual(bindings["A-Tab"].get("name"), "NextWindow")
        for key, app in {"W-Return": "term", "W-d": "launcher", "A-F2": "launcher",
                         "W-e": "files", "W-b": "browser", "W-m": "monitor"}.items():
            self.assertEqual(bindings[key].get("name"), "Execute")
            self.assertEqual(bindings[key].get("command"), DOCK[app])
        menu = ET.parse(ETC / "labwc/menu.xml")
        self.assertEqual(menu.getroot().tag, "openbox_menu")
        items = {item.get("label"): item.find("action[@name='Execute']").get("command")
                 for item in menu.findall("./menu[@id='root-menu']/item")}
        self.assertTrue({*DOCK.values(), f"xdg-open {URL}"} <= set(items.values()))
        labels = {"网页浏览器 (Chromium)": "browser", "文件管理器 (PCManFM)": "files",
                  "文本编辑器 (Mousepad)": "editor", "系统监控 (btop)": "monitor",
                  "K40S 控制台 (:8090)": "dashboard"}
        for label, app in labels.items():
            self.assertEqual(items[label], DOCK[app])
        submenu = menu.find(".//menu[@id='res-menu']")
        modes = {"1920x1080", "1600x900", "1280x720", "2400x1080"}
        self.assertEqual({a.get("command") for a in submenu.findall("./item/action")},
                         {f"/usr/local/bin/munch-desktop-ctl mode {m}@60Hz" for m in modes})

    def test_fonts_and_dark_defaults(self):
        skel = ETC / "skel"
        fonts = ET.parse(skel / "fontconfig/fonts.conf")
        self.assertEqual(fonts.getroot().tag, "fontconfig")
        aliases = {node.findtext("family"): node.findtext("prefer/family") for node in fonts.findall("alias")}
        self.assertEqual(aliases["sans-serif"], "Noto Sans CJK SC")
        self.assertEqual(aliases["monospace"], "Noto Sans Mono CJK SC")
        edits = {e.get("name"): e[0].text for e in fonts.findall("./match[@target='font']/edit")}
        self.assertEqual(edits, {"antialias": "true", "hinting": "true", "hintstyle": "hintslight", "rgba": "rgb"})
        for version in (3, 4):
            settings = configparser.ConfigParser()
            settings.read(skel / f"gtk-{version}.0/settings.ini", encoding="utf-8")
            gtk = settings["Settings"]
            self.assertTrue(gtk.getboolean("gtk-application-prefer-dark-theme"))
            self.assertEqual(gtk["gtk-theme-name"], "Adwaita-dark")
            self.assertEqual(gtk["gtk-icon-theme-name"], "Adwaita")
            self.assertEqual(gtk["gtk-font-name"], "Noto Sans CJK SC 10")
        for app in ("foot", "fuzzel"):
            settings = configparser.ConfigParser()
            settings.read(skel / app / f"{app}.ini", encoding="utf-8")
            self.assertIn("Noto Sans", settings["main"]["font"])
            self.assertLess(int(settings["colors"]["background"][:2], 16), 64)
            if app == "foot":
                self.assertEqual(settings["main"]["font"], "Noto Sans Mono CJK SC:size=11")
                self.assertRegex(settings["main"]["pad"], r"^[1-9]\d*x[1-9]\d*$")

    def test_waybar(self):
        cfg = json.loads((ETC / "waybar/config.jsonc").read_text(encoding="utf-8"))
        css = (ETC / "waybar/style.css").read_text(encoding="utf-8")
        self.assertEqual(cfg["position"], "top")
        self.assertEqual(cfg["modules-left"], ["custom/hostname", *("custom/" + name for name in DOCK)])
        self.assertEqual(cfg["modules-right"], ["cpu", "custom/temperature", "memory",
                                                "custom/network", "custom/battery", "clock"])
        for name, command in DOCK.items():
            module = cfg["custom/" + name]
            self.assertEqual(module["on-click"], command)
            self.assertTrue(module["format"])
            self.assertIn(f"#custom-{name}:hover", css)
        for name in ("temperature", "network", "battery"):
            self.assertEqual(cfg["custom/" + name]["exec"], f"/usr/local/sbin/munch-desktop-bar.py {name}")

    def test_session_isolation_and_upgrade_hashes(self):
        script = LAUNCHER.read_text(encoding="utf-8")
        for item in ('if [ ! -s "$PASS_FILE" ]', 'ADDR="127.0.0.1"', "enable_auth=true",
                     "umask 077", "WLR_BACKENDS=headless", "flock -n", "menu.xml rc.xml autostart",
                     "WLR_LIBINPUT_NO_DEVICES=1", "XDG_RUNTIME_DIR=/run/munch-desktop",
                     "LANG=zh_CN.UTF-8", "fontconfig/fonts.conf", "gtk-3.0/settings.ini",
                     "gtk-4.0/settings.ini", "foot/foot.ini", "fuzzel/fuzzel.ini",
                     "/etc/munch-desktop/waybar/config.jsonc", "/etc/munch-desktop/waybar/style.css",
                     "$HOME/.config/waybar/config.jsonc", 'cmp -s "$dest" "$defaults/$f"'):
            self.assertIn(item, script)
        autostart = (ETC / "labwc/autostart").read_text(encoding="utf-8")
        self.assertIn("MUNCH_DESKTOP_SESSION_MANAGED", autostart)
        self.assertIn("swaybg -c", autostart)
        for item in ("/dev/tty7", "/run/munch-kiosk", "/dev/dri/card", "WLR_BACKENDS=drm"):
            self.assertNotIn(item, script + autostart)
        whitelist = script.split('case "$f:$(sha256sum', 1)[1].split("*) continue", 1)[0]
        for entry in (
            "menu.xml:158ded09207b12f5dafc3a485173bcc43ef0598ec6a8f33814471b771e5005b2",
            "rc.xml:3b1eda555fd7b3c30f7917823b3e1ba947e2b7dcd08a299abf7ed7b9fd20ed8b",
            "menu.xml:26b2f7cba2a439f2abce3365d407e7c1aa21d55ff93a6324dc1116cf15b8330c",
            "rc.xml:12aecf77174aca46403bb860f16673fab21bd959dbc3de2b6e9bf53ce9b8d03a",
            "autostart:182e8258157562edbb22062800eefd60e52bc3f13fb5c53b89cc1c2fb9fbde6e",
        ):
            self.assertIn(entry, whitelist)

    def test_setup_packages_and_locale_idempotency(self):
        setup = SETUP.read_text(encoding="utf-8")
        core = """labwc wayvnc waybar wlr-randr foot fuzzel btop htop wl-clipboard dbus-daemon
                  chromium pcmanfm mousepad adwaita-icon-theme locales fonts-noto-cjk xdg-utils
                  libgl1-mesa-dri libegl-mesa0 python3 openssl openssh-client iproute2 nftables
                  util-linux diffutils swaybg fonts-font-awesome"""
        install = setup.split("apt-get install", 1)[1].split("\n\n", 1)[0]
        self.assertLessEqual(set(core.split()), set(install.split()))
        optional = setup.split("for pkg in ", 1)[1].split(";", 1)[0].split()
        self.assertLessEqual({"chromium-l10n", "papirus-icon-theme", "gnome-themes-extra", "thunar", "geany"},
                             set(optional))
        self.assertIn('apt-cache show "$pkg" >/dev/null 2>&1', setup)
        self.assertIn('set -- "$@" "$pkg"', setup)
        self.assertIn('"$@"', install)
        for item in ("nft -c -f /etc/nftables.conf", "if [ ! -e /etc/default/munch-desktop ]",
                     "MUNCH_DESKTOP_ADDRESS=127.0.0.1", "python3 - /etc/locale.gen", "\nlocale-gen\n"):
            self.assertIn(item, setup)
        locale_script = setup.split("<<'PY'\n", 1)[1].split("\nPY\n", 1)[0]
        self.put("locale.gen", "# keep\n# zh_CN.UTF-8 UTF-8\nfr_FR.UTF-8 UTF-8\n"
                 " en_US.UTF-8  UTF-8\nen_US.UTF-8 UTF-8")
        for _ in range(2):
            subprocess.run([sys.executable, "-c", locale_script, "locale.gen"], cwd=self.root,
                           check=True, timeout=10)
            self.assertEqual((self.root / "locale.gen").read_bytes(),
                             b"# keep\nfr_FR.UTF-8 UTF-8\nzh_CN.UTF-8 UTF-8\nen_US.UTF-8 UTF-8\n")

    @unittest.skipUnless(SH, "requires POSIX sh or Git for Windows")
    def test_shell_syntax_and_config_sync(self):
        for path in (LAUNCHER, SETUP, ETC / "labwc/autostart"):
            subprocess.run([SH, "-n"], input=path.read_bytes(), check=True, timeout=10)
        script = LAUNCHER.read_text(encoding="utf-8")
        sync = script[script.index("sync_defaults()"):script.index("if command -v dbus-run-session")]
        sync = 'set -eu\nHOME="$PWD/home"\nETC_DIR="$PWD/etc/munch-desktop"\n' + sync
        injector.inject_overlay(self.root)
        self.put("home/.config/labwc/menu.xml", "personal menu\n")
        self.put("home/.config/gtk-3.0/settings.ini", "custom settings\n")
        self.put("home/.config/labwc/rc.xml", "previous defaults\n")
        self.put("home/.config/labwc/.munch-defaults/rc.xml", "previous defaults\n")
        config = self.root / "home/.config"

        def synchronize():
            subprocess.run([SH, "-s"], cwd=self.root, input=sync.encode(), check=True, timeout=20)

        synchronize()
        for path in ("labwc/rc.xml", "labwc/autostart", "foot/foot.ini", "fontconfig/fonts.conf",
                     "gtk-4.0/settings.ini", "fuzzel/fuzzel.ini"):
            source = ETC if path.startswith("labwc/") else ETC / "skel"
            dest = config / path
            self.assertEqual(dest.read_bytes(), (source / path).read_bytes())
            self.assertEqual((dest.parent / ".munch-defaults" / dest.name).read_bytes(), dest.read_bytes())
        self.put("home/.config/foot/foot.ini", "user edit\n")
        self.put("etc/munch-desktop/skel/foot/foot.ini", "new defaults\n")
        self.put("etc/munch-desktop/skel/gtk-4.0/settings.ini", "updated GTK\n")
        if os.name == "posix":
            self.put("other", "symlink target\n")
            fonts = config / "fontconfig/fonts.conf"
            fonts.unlink()
            fonts.symlink_to(self.root / "other")
        synchronize()
        self.assertEqual((config / "labwc/menu.xml").read_bytes(), b"personal menu\n")
        self.assertEqual((config / "gtk-3.0/settings.ini").read_bytes(), b"custom settings\n")
        self.assertEqual((config / "foot/foot.ini").read_bytes(), b"user edit\n")
        self.assertEqual((config / "gtk-4.0/settings.ini").read_bytes(), b"updated GTK\n")
        if os.name == "posix":
            self.assertTrue(fonts.is_symlink())
            self.assertEqual(fonts.read_bytes(), b"symlink target\n")

    @unittest.skipUnless(SH, "requires POSIX sh or Git for Windows")
    def test_credential_init_preserves_existing_keys(self):
        # Run only --init with a temporary etc directory and no privileged operations.
        script = LAUNCHER.read_text(encoding="utf-8")
        init = script[:script.index("    exit 0")].replace('ETC_DIR="/etc/munch-desktop"', 'ETC_DIR="$PWD/etc"')
        init = init.replace("ssh-keygen ", "unexpected_keygen ")
        mocks = """
getent() { return 0; }
install() { return 0; }
chown() { return 0; }
chmod() { return 0; }
unexpected_keygen() { exit 12; }
openssl() {
  [ "$1" = req ] && [ "$5" = "$TLS_KEY" ] || exit 13
  echo replacement-cert > "$TLS_CERT"
}
"""
        script = (mocks + init + "    exit 0 ;;\nesac\n").encode()

        def initialize():
            return subprocess.run([SH, "-s", "--", "--init"], cwd=self.root, input=script,
                                  capture_output=True, timeout=10)

        for name in SECRETS:
            self.put("etc/" + name, name)
        result = initialize()
        self.assertEqual(result.returncode, 0, result.stderr)
        for name in SECRETS:
            self.assertEqual((self.root / "etc" / name).read_bytes(), name.encode())
        cert = self.root / "etc/tls_cert.pem"
        cert.unlink()
        result = initialize()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(cert.read_bytes(), b"replacement-cert\n")
        key = self.root / "etc/tls_key.pem"
        self.assertEqual(key.read_bytes(), b"tls_key.pem")
        key.unlink()
        self.assertNotEqual(initialize().returncode, 0)
        self.assertEqual(cert.read_bytes(), b"replacement-cert\n")

    def test_browser_command(self):
        def preview(installed, renderer, dri, *args):
            with patch.object(shutil, "which", side_effect=lambda name: name in installed), \
                    patch.object(Path, "exists", return_value=dri), \
                    patch.dict(os.environ, {"WLR_RENDERER": renderer, "LIBGL_ALWAYS_SOFTWARE": "0"}), \
                    patch.object(os, "execvp") as execute, contextlib.redirect_stdout(io.StringIO()) as out:
                browser.main(["--print-cmd", *args])
                execute.assert_not_called()
                return shlex.split(out.getvalue())

        cmd = preview(["chromium-browser", "chromium"], "pixman", True)
        self.assertEqual((cmd[0], cmd[-1]), ("chromium", URL))
        self.assertLessEqual({"--ozone-platform=wayland", "--enable-features=UseOzonePlatform",
                              "--no-first-run", "--no-default-browser-check", "--disable-dev-shm-usage",
                              "--lang=zh-CN", "--disable-gpu"}, set(cmd))
        self.assertNotIn("--no-sandbox", cmd)
        self.assertIn("--disable-gpu", preview(["chromium"], "gles2", False))
        url = "https://example.invalid/a b?x=1&y='2'"
        gpu = preview(["chromium-browser"], "gles2", True, url)
        self.assertEqual((gpu[0], gpu[-1]), ("chromium-browser", url))
        self.assertNotIn("--disable-gpu", gpu)
        self.assertEqual(preview([], "pixman", False), ["xdg-open", URL])
        self.assertEqual(preview([], "gles2", True, url), ["xdg-open", url])

    def test_injection_matches_kernel_and_preserves_secrets(self):
        kernel = ROOT.parent / "kernel/overlay"
        for name in SECRETS:
            self.put(f"etc/munch-desktop/{name}", "preserve-me\n")
        files = injector.inject_overlay(self.root)
        source = {p.relative_to(OVERLAY) for p in OVERLAY.rglob("*")
                  if p.is_file() and "__pycache__" not in p.parts}
        self.assertEqual(source, {f.relative_to(self.root) for f in files})
        for rel in source:
            data = (OVERLAY / rel).read_bytes()
            self.assertEqual((self.root / rel).read_bytes(), data, rel)
            if kernel.exists():
                self.assertEqual((kernel / rel).read_bytes(), data, rel)
            executable = rel.suffix in (".sh", ".py") or rel.name in ("autostart", CTL.name, BROWSER.name)
            mode = 0o755 if executable else 0o644
            self.assertEqual(injector.FILES[rel.as_posix()], mode, rel)
            if os.name == "posix":
                self.assertEqual((self.root / rel).stat().st_mode & 0o777, mode)
        for name in SECRETS:
            self.assertEqual((self.desktop.etc / name).read_bytes(), b"preserve-me\n")

    def test_injector_normalizes_crlf(self):
        self.put("source/test.sh", "#!/bin/sh\r\nexit 0\r\n")
        with patch.object(injector, "OVERLAY", self.root / "source"), \
                patch.object(injector, "FILES", {"test.sh": 0o755}):
            script, = injector.inject_overlay(self.root / "target")
            self.assertEqual(script.read_bytes(), b"#!/bin/sh\nexit 0\n")

    def test_self_tests(self):
        for path in (CTL, BROWSER, INJECTOR):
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

    def test_status_apps_json_and_text(self):
        installed = {"chromium-browser", "foot", "btop", "pcmanfm"}
        with patch.object(self.desktop, "live", True), patch.object(self.desktop, "run", return_value=""), \
                patch.object(shutil, "which", side_effect=lambda name: name in installed):
            with contextlib.redirect_stdout(io.StringIO()) as out:
                ctl.main(["status", "--json"], self.desktop)
            status = json.loads(out.getvalue())
            self.assertEqual(status["apps"], {"browser": "chromium-browser", "files": "pcmanfm",
                                              "editor": None, "monitor": "btop"})
            self.assertLessEqual({"service", "address", "port", "listening", "auth", "mode",
                                  "configured_mode", "password_ready", "rsa_ready", "tls_ready",
                                  "labwc", "wayvnc", "waybar"}, set(status))
            installed.update(("chromium", "mousepad"))
            installed.remove("foot")
            with contextlib.redirect_stdout(io.StringIO()) as out:
                ctl.main(["status"], self.desktop)
            self.assertIn("apps: browser=chromium, files=pcmanfm, editor=mousepad, monitor=-", out.getvalue())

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
