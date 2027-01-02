"""Offline tests only. Device operations always use a synthetic root or a mock runner."""
from __future__ import annotations

import configparser
import contextlib
import hashlib
import importlib.machinery
import importlib.util
import io
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import tarfile
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

OPS = Path(__file__).resolve().parents[1]
REPO = OPS.parent
OVERLAY = OPS / "overlay"
DOCTOR = OVERLAY / "usr/local/bin/munch-health-doctor"
TAIL = OVERLAY / "usr/local/sbin/munch-install-tailscale.sh"
sys.path.insert(0, str(OPS / "scripts"))
import inject_ops as inject
import munch_deploy as deploy

receiver = deploy.receiver
loader = importlib.machinery.SourceFileLoader("doctor", str(DOCTOR))
doctor = importlib.util.module_from_spec(importlib.util.spec_from_loader("doctor", loader))
loader.exec_module(doctor)


def write(root, name, data=b"ok\n"):
    path = root / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data if isinstance(data, bytes) else data.encode())
    return path


def archive(files, mode="w"):
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode=mode) as tar:
        for name, data in files.items():
            entry = tarfile.TarInfo(name)
            if data is None:
                entry.type = tarfile.SYMTYPE
                entry.linkname = "/etc/test"
                tar.addfile(entry)
            else:
                entry.size = len(data)
                tar.addfile(entry, io.BytesIO(data))
    return buffer.getvalue()


def sha(data):
    return hashlib.sha256(data).hexdigest()


class Sandbox(unittest.TestCase):
    def setUp(self):
        td = tempfile.TemporaryDirectory()
        self.addCleanup(td.cleanup)
        self.root = Path(td.name)
        self.target = self.root / "target"
        self.target.mkdir()


class ProjectTests(Sandbox):
    def test_utf8_lf(self):
        for file in OPS.rglob("*"):
            if file.is_file() and "__pycache__" not in file.parts and not file.is_relative_to(self.root):
                with self.subTest(file=file):
                    data = file.read_bytes().decode("utf-8")
                    self.assertNotIn("\r", data)
                    self.assertFalse(data.startswith("\ufeff"))
                    self.assertEqual(data.rstrip() + "\n", data)
                    self.assertNotRegex(data, r"[ \t]+\n")

    def test_units_and_timer(self):
        base = OVERLAY / "etc/systemd/system"
        for unit in base.iterdir():
            config = configparser.RawConfigParser()
            config.read(unit, encoding="utf-8")
            self.assertIn("Unit", config)
            if unit.suffix == ".timer":
                self.assertTrue((base / config["Timer"]["Unit"]).is_file())
                self.assertIn("OnUnitActiveSec", config["Timer"])
                self.assertEqual(config["Install"]["WantedBy"], "timers.target")
            else:
                service = config["Service"]
                self.assertEqual(service["Type"], "oneshot")
                self.assertEqual(service["NoNewPrivileges"], "yes")
                self.assertIn("ExecStart", service)
                for key, value in service.items():
                    if key.startswith("execstart"):
                        self.assertRegex(value, r"^/usr/(local/)?s?bin/")
                        for path in re.findall(r"/usr/local/\S+", value):
                            self.assertTrue((OVERLAY / path[1:]).is_file())
        text = (base / "munch-health-doctor.service").read_text()
        self.assertIn("munch-health-doctor check", text)
        self.assertNotRegex(text, r"(?m)^ExecStart=.*\bheal\b")

    def test_compose_structure_limits_and_bindings(self):
        text = (OPS / "templates/docker-compose.dorm.yml").read_text(encoding="utf-8")
        self.assertNotRegex(text, r"(?i)password|privileged|docker\.sock|0\.0\.0\.0|network_mode")
        for line in text.splitlines():
            self.assertNotIn("\t", line)
            self.assertEqual((len(line) - len(line.lstrip())) % 2, 0)
        for key in ("driver: json-file", 'max-size: "5m"', 'max-file: "2"', "&bounded-logs"):
            self.assertIn(key, text)
        services = text.split("\nservices:\n")[1].split("\nvolumes:\n")[0]
        entries = re.findall(r"^  ([\w-]+):\n((?:    .+\n)+)", services, re.M)
        self.assertEqual({e[0] for e in entries}, {"it-tools", "uptime-kuma", "alist"})
        for name, block in entries:
            with self.subTest(service=name):
                for field in ("image:", "mem_limit:", "cpus:", "platform: linux/arm64", "logging: *bounded-logs"):
                    self.assertIn(field, block)
                ports = re.findall(r'^      - "([^"]+)"$', block, re.M)
                self.assertEqual(len(ports), 1)
                self.assertRegex(ports[0], r"^\$\{MUNCH_BIND:-127\.0\.0\.1\}:\d+:\d+$")

    def test_injection_idempotence_and_normalization(self):
        self.assertGreaterEqual(inject.inject_overlay(self.target), 4)
        self.assertEqual(inject.inject_overlay(self.target), 0)
        source = self.root / "other"
        write(source, "etc/example.conf", b"a\r\nb\rc")
        write(source, "usr/local/bin/test", b"#!/bin/sh\r\n")
        inject.inject_overlay(self.target, source)
        cfg = self.target / "etc/example.conf"
        self.assertEqual(cfg.read_bytes(), b"a\nb\nc\n")
        self.assertEqual(inject.inject_overlay(self.target, source), 0)
        if os.name == "posix":
            self.assertEqual(cfg.stat().st_mode & 0o777, 0o644)
            self.assertTrue(os.access(self.target / "usr/local/bin/test", os.X_OK))

    def test_self_tests(self):
        for script in (DOCTOR, OPS / "scripts/inject_ops.py", OPS / "scripts/munch_deploy.py"):
            with self.subTest(script=script):
                result = subprocess.run([sys.executable, "-B", str(script), "--self-test"],
                                        check=True, capture_output=True, timeout=30)
                self.assertIn(b"self-test: PASS", result.stdout)


class TailscaleTests(unittest.TestCase):
    def bash(self, *args, data=None):
        path = shutil.which("bash")
        if os.name == "nt":
            git = Path(shutil.which("git")).resolve().parents[1] / "bin/bash.exe"
            if git.exists():
                path = str(git)
        self.assertTrue(path, "use Bash or Git for Windows for shell tests")
        return subprocess.run([path, *args], input=data, capture_output=True, cwd=OPS, timeout=15)

    def test_self_test_and_dry_run(self):
        script = TAIL.relative_to(OPS).as_posix()
        self.assertEqual(self.bash("-n", script).returncode, 0)
        result = self.bash(script, "--self-test")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn(b"self-test: PASS", result.stdout)
        dry = self.bash(script, "--dry-run", "--enable-subnet-router")
        self.assertEqual(dry.returncode, 0, dry.stderr)
        self.assertIn(b"tailscale set --advertise-routes=172.16.42.0/24", dry.stdout)
        self.assertIn(b"signed-by=/usr/share/keyrings/tailscale-archive-keyring.gpg", dry.stdout)
        self.assertNotIn(b"advertise-routes", self.bash(script, "--dry-run").stdout)

    def test_lock_and_firewall_contract(self):
        code = TAIL.read_text(encoding="utf-8")
        self.assertIn("https://pkgs.tailscale.com/stable/debian/trixie.noarmor.gpg", code)
        self.assertIn("--show-keys", code)
        self.assertIn("timeout 120s apt-get", code)
        self.assertIn("--connect-timeout 10 --max-time 30", code)
        self.assertIn("tailscale up --timeout=20s", code)
        self.assertNotRegex(code, r"curl.*\|\s*(?:ba)?sh|flush ruleset")
        self.assertIn('oifname "usb0" ip daddr 172.16.42.0/24 accept', code)
        self.assertIn("rx-udp-gro-forwarding on", code)
        rules = (REPO / "kernel/overlay/etc/nftables.conf").read_bytes()
        checker = code.split("dry=0")[0] + "\ncheck_input\n"
        self.assertEqual(self.bash("-c", checker, data=rules).returncode, 0)
        for damaged in (rules.replace(b"policy drop;", b"policy accept;"),
                        rules.replace(b'  iifname "tailscale0"', b'  # iifname "tailscale0"'),
                        rules.replace(b"8090", b"8080")):
            self.assertNotEqual(self.bash("-c", checker, data=damaged).returncode, 0)


class DeploymentTests(Sandbox):
    def test_real_layers_and_optional_usb(self):
        layers = [REPO / name / "overlay" for name in deploy.PROJECTS if (REPO / name / "overlay").exists()]
        data = deploy.pack(layers, "deploy-services")
        self.assertEqual(sha(data), sha(deploy.pack(layers, "deploy-services")))
        with tarfile.open(fileobj=io.BytesIO(data)) as tar:
            names = tar.getnames()
            self.assertEqual(len(set(names)), len(names))
            self.assertIn("usr/local/bin/munch-health-doctor", names)
            self.assertNotIn(receiver.WEB + "index.html", names)
            self.assertIn("etc/docker/daemon.json", names)
            for member in tar:
                self.assertTrue(member.isfile())
                self.assertFalse(member.name.startswith("/"))
                self.assertNotIn("__pycache__", member.name)
                self.assertNotIn(b"\r", tar.extractfile(member).read())
                if member.name.startswith(("usr/local/bin/", "usr/local/sbin/")):
                    self.assertEqual(member.mode, 0o755)
                if member.name.endswith((".conf", ".service", ".timer")):
                    self.assertEqual(member.mode, 0o644)
        count = receiver.install(self.target, data, sha(data), "deploy-services")
        self.assertEqual(count, len(names))

    def test_priority_exclusions_and_binary(self):
        layers = [self.root / name for name in deploy.PROJECTS]
        for layer in layers:
            write(layer, "etc/test", layer.name + "\r\n")
        self.assertEqual(len(receiver.PROTECTED), 8)
        for name in receiver.PROTECTED:
            write(layers[0], name[1:], b"excluded")
        write(layers[0], "usr/local/__pycache__/test.pyc")
        ui = self.root / "web"
        img = b"\x89PNG\r\n\x1a\n"
        write(ui, receiver.WEB + "wallpaper.png", img)
        write(ui, receiver.WEB + "index.html", "new\r\n")
        data = deploy.pack(layers, "deploy-all", ui)
        with tarfile.open(fileobj=io.BytesIO(data)) as tar:
            self.assertEqual(tar.getnames(), ["etc/test", receiver.WEB + "wallpaper.png", receiver.WEB + "index.html"])
            self.assertEqual(tar.extractfile("etc/test").read(), b"ops\n")
            self.assertEqual(tar.extractfile(receiver.WEB + "wallpaper.png").read(), img)

    def test_dashboard_real_build_in_staging_only(self):
        args = deploy.parse_args(["deploy-ui"])
        with mock.patch.dict(os.environ, WALLPAPER_PRIVATE_URL="invalid"):
            ui = deploy.build_ui(args, REPO, self.target)
        data = deploy.pack([], args.action, ui)
        with tarfile.open(fileobj=io.BytesIO(data)) as tar:
            self.assertEqual(tar.getnames(), [receiver.WEB + "index.html"])
        with mock.patch.object(subprocess, "run") as run:
            receiver.apply(self.root / "dev", data, sha(data), "deploy-ui", False)
            run.assert_not_called()

    def test_builder_arguments(self):
        for flag in ("--we-pkg", "--wallpaper"):
            args = deploy.parse_args(["deploy-all", flag, "image path"])
            write(self.target, "ui/" + receiver.WEB + "index.html")
            with mock.patch.object(subprocess, "run") as run:
                deploy.build_ui(args, REPO, self.target)
                self.assertEqual(run.call_args.args[0][-2:], [flag, "image path"])
        with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
            deploy.parse_args(["deploy-ui", "--we-pkg", "x", "--wallpaper", "y"])

    def test_no_unsafe_install(self):
        for path in ("etc/../tmp/out", "/etc/out", "etc/file", "usr/link",
                     *(name[1:] for name in receiver.PROTECTED)):
            with self.subTest(path=path):
                data = archive({path: None if path == "usr/link" else b"bad"})
                action = "deploy-ui" if path == "etc/file" else "deploy-all"
                with self.assertRaises(ValueError):
                    receiver.install(self.target, data, sha(data), action)
        data = archive({"etc/file": b"ok"})
        with self.assertRaises(ValueError):
            receiver.install(self.target, data[:-2], sha(data), "deploy-services")
        self.assertEqual(list(self.target.iterdir()), [])

    def test_rollback_on_rename_error(self):
        original = write(self.target, "etc/test", b"original")
        data = archive({"etc/test": b"replacement", "etc/test2": b"new"})
        rename = os.replace

        def fail_second(src, dest):
            if dest.name == "test2":
                raise OSError("simulated failure")
            rename(src, dest)

        with mock.patch.object(os, "replace", side_effect=fail_second), self.assertRaises(OSError):
            receiver.install(self.target, data, sha(data), "deploy-services")
        self.assertEqual(original.read_bytes(), b"original")
        self.assertEqual(list(original.parent.iterdir()), [original])

    def test_never_regenerate_existing_credentials(self):
        for name in ("tls_key.pem", "tls_cert.pem", "vnc-password", "rsa_key.pem"):
            path = write(self.target, "etc/munch-desktop/" + name, b"key" if "tls" in name else b"")
            with self.assertRaises(ValueError):
                receiver.check_credentials(self.target)
            path.unlink()
        write(self.target, "etc/munch-dashboard/token", b"")
        with self.assertRaises(ValueError):
            receiver.check_credentials(self.target)

    def test_refresh_only_safe_actions(self):
        ctl = write(self.target, "usr/local/bin/munch-usb-ctl")
        for inactive in (0, 3):
            with mock.patch.object(subprocess, "run") as run:
                run.return_value.returncode = inactive
                receiver.refresh(self.target)
                calls = [c.args[0] for c in run.call_args_list]
            self.assertIn([str(ctl), "tune"], calls)
            self.assertIn(["/usr/bin/systemctl", "daemon-reload"], calls)
            units = [cmd[-1] for cmd in calls if cmd[1] == "try-reload-or-restart"]
            expected = ["munch-control-helper", "munch-dashboard", "munch-kiosk", "munch-desktop"]
            if not inactive:
                expected.append("munch-usb-dhcp")
            self.assertEqual(units, [name + ".service" for name in expected])
            self.assertTrue(all(c[1] in ("is-active", "tune", "daemon-reload", "try-reload-or-restart")
                                for c in calls))
            self.assertNotRegex(str(calls), r"UDC|usb0|unbind|ssh\.service")

    def test_missing_empty_or_disappearing_boot_files(self):
        paths = ("boot/EFI/BOOT/grub.cfg", "boot/boot/Image", "usr/lib/modules/test/modules.dep")
        data = archive({"etc/test": b"ok"})
        with mock.patch.object(os, "uname", create=True, return_value=mock.Mock(release="test")), \
                mock.patch.object(subprocess, "run") as run:
            for path in paths:
                with self.assertRaises(ValueError):
                    receiver.apply(self.target, data, sha(data), "deploy-all", True)
                file = write(self.target, path, b"")
                with self.assertRaises(ValueError):
                    receiver.check_boot(self.target, "test")
                file.write_bytes(b"ok")
            run.assert_not_called()
            with mock.patch.object(receiver, "refresh", side_effect=lambda root: file.unlink()):
                with self.assertRaises(ValueError):
                    receiver.apply(self.target, data, sha(data), "deploy-all", True)
            run.assert_not_called()
            file.write_bytes(b"ok")
            receiver.apply(self.target, data, sha(data), "deploy-all", True)
            self.assertEqual(run.call_args.args[0], ["/usr/bin/systemctl", "--no-block", "reboot"])

    def test_status_json_and_ssh_argv(self):
        with mock.patch.object(subprocess, "run") as run, contextlib.redirect_stdout(io.StringIO()) as out:
            run.return_value.stdout = b'{"score":88}'
            deploy.main(["status", "--host", "linux@my-device", "--ssh-key", "my key", "--json"])
            argv = run.call_args.args[0]
            self.assertEqual(argv[-2], "linux@my-device")
            self.assertIn("my key", argv)
            self.assertIn("StrictHostKeyChecking=yes", argv)
            self.assertEqual(shlex.split(argv[-1])[-3:], ["-", "check", "--json"])
            self.assertEqual(run.call_args.kwargs["input"], DOCTOR.read_bytes())
            self.assertEqual(json.loads(out.getvalue()), {"score": 88})
        for invalid in ("-oOption", "bad host", "name;echo", ""):
            with self.assertRaises(ValueError):
                deploy.ssh_command(invalid, None, "invalid")


class BackupTests(Sandbox):
    def setUp(self):
        super().setUp()
        self.files = {tree + "/fw.bin": b"data" for tree in deploy.FIRMWARE}
        self.path = self.root / "backup.tar.gz"
        self.args = deploy.parse_args(["backup-firmware", "--out", str(self.path)])

    def test_tar_and_gzip_integrity(self):
        data = archive(self.files, "w:gz")
        self.path.write_bytes(data)
        self.assertEqual(deploy.verify_firmware(self.path), sha(data))
        damaged = data[:-8] + bytes(8)
        for bad in (data[:-5], damaged, b"invalid gzip", archive({}, "w:gz")):
            self.path.write_bytes(bad)
            with self.assertRaises((OSError, EOFError, ValueError, tarfile.TarError)):
                deploy.verify_firmware(self.path)

    def test_malformed_or_missing_firmware(self):
        tree = deploy.FIRMWARE[0]
        for extra in ({"unrelated": b"data"}, {tree + "/../bad": b"x"},
                      {tree + "/link": None}, {tree + "/fw.bin": b""}):
            self.path.write_bytes(archive({**self.files, **extra}, "w:gz"))
            with self.assertRaises(ValueError):
                deploy.verify_firmware(self.path)

    def test_reject_repository_and_preserve_old_backup(self):
        self.path.write_bytes(b"old")
        with mock.patch.object(subprocess, "run") as run:
            with self.assertRaises(ValueError):
                deploy.backup(self.args, self.root)
            run.assert_not_called()
            with self.assertRaises((OSError, EOFError, ValueError, tarfile.TarError)):
                deploy.backup(self.args, self.target)
            command = shlex.split(run.call_args.args[0][-1])
            self.assertEqual(command[-2:], list(deploy.FIRMWARE))
        self.assertEqual(self.path.read_bytes(), b"old")
        self.assertEqual(set(self.root.iterdir()), {self.target, self.path})


class UserBackupTests(Sandbox):
    def args(self, *extra):
        return deploy.parse_args(["backup-user", "--out", str(self.target), *extra])

    @staticmethod
    def clock():
        return mock.patch.object(deploy, "datetime")

    def test_command_exclusions_volumes_and_checksums(self):
        commands = []

        def remote(args, *command, stdout=None, **kwargs):
            commands.append(command)
            if command == ("/usr/bin/docker", "volume", "ls", "-q"):
                return subprocess.CompletedProcess(command, 0, stdout=b"alpha\nbeta-2\n")
            if any("var/lib/docker/volumes/" in path for path in command):
                files = {f"var/lib/docker/volumes/{name}/_data/data": b"volume"
                         for name in ("alpha", "beta-2")}
            else:
                files = {"var/lib/munch-dashboard/queue.json": b"queue",
                         "var/lib/munch-modem/inbox.json": b"inbox",
                         "home/linux/notes": b"notes", "etc/nftables.conf": b"rules"}
            stdout.write(archive(files, "w:gz"))
            return subprocess.CompletedProcess(command, 0)

        args = self.args("--ssh-key", "private key")
        with mock.patch.object(deploy, "remote", side_effect=remote), self.clock() as now:
            now.now.return_value.strftime.return_value = "20270102-030405"
            out = deploy.backup_user(args)
        self.assertEqual(out, self.target / "20270102-030405")
        self.assertEqual(json.loads((out / "docker-volumes.json").read_text()),
                         {"volumes": ["alpha", "beta-2"]})
        for line in (out / "SHA256SUMS").read_text().splitlines():
            digest, name = line.split("  ", 1)
            self.assertEqual(digest, deploy.file_sha256(out / name))
        self.assertIn("崩溃一致性", (out / "RESTORE.md").read_text(encoding="utf-8"))
        tars = [command for command in commands if command[0] == "/usr/bin/tar"]
        self.assertEqual(tuple(tars[0][-len(deploy.USER_PATHS):]), deploy.USER_PATHS)
        self.assertEqual({arg.removeprefix("--exclude=") for arg in tars[0]
                          if arg.startswith("--exclude=")}, set(deploy.USER_EXCLUDES))
        self.assertIn("var/lib/docker/volumes/alpha/_data", tars[1])
        self.assertIn("var/lib/docker/volumes/beta-2/_data", tars[1])
        self.assertFalse(any("systemctl" in command for command in commands))

    def test_exclude_volumes_and_reject_repository(self):
        def remote(args, *command, stdout=None, **kwargs):
            stdout.write(archive({"etc/config": b"ok"}, "w:gz"))
            return subprocess.CompletedProcess(command, 0)

        with mock.patch.object(deploy, "remote", side_effect=remote) as run, self.clock():
            out = deploy.backup_user(self.args("--exclude-docker-volumes"))
        self.assertEqual(run.call_count, 1)
        self.assertFalse((out / "docker-volumes.json").exists())
        with mock.patch.object(deploy, "remote") as run:
            with self.assertRaises(ValueError):
                deploy.backup_user(self.args(), self.root)
            run.assert_not_called()

    def test_bad_volume_name_and_remote_failure_leave_no_valid_manifest(self):
        with mock.patch.object(deploy, "remote",
                               return_value=subprocess.CompletedProcess([], 0, stdout=b"bad/name\n")), self.clock():
            with self.assertRaises(ValueError):
                deploy.backup_user(self.args())
        with mock.patch.object(deploy, "remote",
                               side_effect=subprocess.CalledProcessError(1, "ssh")), self.clock():
            with self.assertRaises(subprocess.CalledProcessError):
                deploy.backup_user(self.args("--exclude-docker-volumes"))
        for out in self.target.iterdir():
            self.assertFalse((out / "SHA256SUMS").exists())
            self.assertFalse((out / "user-data.tar.gz").exists())

    def test_user_archive_validation(self):
        path = self.root / "user.tar.gz"
        path.write_bytes(archive({"etc/config": b"ok", "home/linux/link": None}, "w:gz"))
        self.assertEqual(deploy.verify_user_archive(path), ["etc/config", "home/linux/link"])
        for data in (archive({"../bad": b"x"}, "w:gz"), archive({"/etc/bad": b"x"}, "w:gz"),
                     archive({}, "w:gz"), b"not gzip"):
            path.write_bytes(data)
            with self.assertRaises((OSError, EOFError, ValueError, tarfile.TarError)):
                deploy.verify_user_archive(path)


class DoctorTests(Sandbox):
    def setUp(self):
        super().setUp()
        self.states = dict.fromkeys(doctor.SERVICES, "active")
        self.gauge = "sys/class/power_supply/bq27z561-0/"
        self.guard = {"charge_mode": "desk60", "stop_pct": 60, "enabled": True,
                      "bypass_active": True, "updated_ts": int(time.time())}
        self.pid = 80
        for name, value in {
            "run/munch-power/charge_guard.json": json.dumps(self.guard),
            self.gauge + "capacity": "60", self.gauge + "temp": "420",
            "sys/class/power_supply/pm8150b-charger/online": "1",
            "sys/class/power_supply/pm8150b-charger/status": "Not charging",
            "sys/class/net/usb0/tx_queue_len": "1500", "sys/class/net/usb0/carrier": "1",
            "sys/class/udc/dwc3/current_speed": "super-speed",
            "sys/kernel/config/usb_gadget/g1/configs/c.1/ncm.usb0": "",
            "sys/class/net/rmnet_data0/operstate": "unknown", "sys/class/net/rmnet_data0/mtu": "1400",
            "run/munch-modem/status.json": '{"registered":true,"rat":"5G NR SA"}',
            "sys/block/zram0/mm_stat": "400 100 4096", "proc/swaps": "/dev/zram0 partition",
            "proc/net/tcp": "0: 00000000:1F9A 00000000:0000 0A",
            "proc/net/tcp6": "0: 00000000:170C 00000000:0000 0A",
            "proc/80/cmdline": "dnsmasq\0--dhcp-option=3\0--dhcp-option=6\0",
            "proc/cmdline": "loglevel=4 androidboot.slot_suffix=_a",
            "proc/meminfo": "MemTotal: 12000000 kB\nMemAvailable: 8000000 kB",
            "dev/disk/by-partlabel/boot_a": "1", "dev/disk/by-partlabel/boot_b": "1",
            "sys/class/thermal/thermal_zone0/temp": "44000",
        }.items():
            write(self.root, name, value)

    @staticmethod
    def probe(*cmd):
        return {"findmnt": "/dev/sda1", "tc": "qdisc fq 1: root",
                "nft": "tcp flags syn tcp option maxseg size set rt mtu",
                "ip": "rmnet_data0 inet 10.0.0.2", "tune2fs": "Filesystem features: fast_commit",
                "tailscale": '{"BackendState":"Running","Self":{"Online":true}}'}.get(cmd[0], "")

    def check(self, free=20):
        with mock.patch.object(doctor, "services", return_value=(self.states, self.pid)), \
                mock.patch.object(doctor, "probe", side_effect=self.probe), \
                mock.patch.object(shutil, "disk_usage", return_value=mock.Mock(free=free, total=100)):
            return doctor.check(self.root)

    def test_full_score_and_status(self):
        report = self.check()
        self.assertEqual(report["score"], 100, report)
        self.assertEqual(len(report["checks"]), 6)
        system = report["system"]
        self.assertEqual(system["slot"], "a")
        self.assertTrue(system["partitions"]["boot_b"])
        self.assertEqual(system["memory_kib"]["MemAvailable"], 8000000)
        self.assertEqual(system["hottest_c"], 44)
        self.assertTrue(report["checks"]["mobile"]["metrics"]["sa"])
        self.assertEqual(report["checks"]["storage"]["metrics"]["zram_ratio"], 4)
        self.assertEqual(report["checks"]["services"]["metrics"]["tailscale"]["backend"], "Running")
        self.assertNotIn("cmdline", json.dumps(report))

    def test_tailscale_login_and_optional_install(self):
        self.assertEqual(doctor.tailscale_status("not-found")["backend"], "not-installed")
        with mock.patch.object(doctor, "probe", return_value='{"BackendState":"NeedsLogin"}'):
            self.assertEqual(doctor.tailscale_status("active")["backend"], "NeedsLogin")
        with mock.patch.object(doctor, "tailscale_status",
                               return_value={"service": "active", "backend": "NeedsLogin", "online": None}):
            self.states["tailscaled"] = "active"
            services = self.check()["checks"]["services"]
            self.assertFalse(services["ok"])
            self.assertEqual(services["metrics"]["tailscale"]["backend"], "NeedsLogin")
            self.assertIn("tailscale up", services["advice"][-1])

    def test_nr_alone_does_not_prove_sa(self):
        for rat, expected in (("5G NR", None), ("5G NSA", False)):
            write(self.root, "run/munch-modem/status.json", json.dumps({"registered": True, "rat": rat}))
            mobile = self.check()["checks"]["mobile"]
            self.assertIs(mobile["metrics"]["sa"], expected)
            self.assertFalse(mobile["ok"])
            self.assertIn("5G SA", mobile["advice"][0])

    def test_degraded_all_six_groups(self):
        write(self.root, self.gauge + "temp", "421")
        write(self.root, "sys/class/net/usb0/tx_queue_len", "10")
        write(self.root, "sys/class/net/rmnet_data0/mtu", "1500")
        write(self.root, "proc/net/tcp6", "")
        self.states["ssh"] = "failed"
        report = self.check(free=9)
        self.assertLess(report["score"], 100)
        self.assertGreaterEqual(report["score"], 0)
        for name, group in report["checks"].items():
            self.assertFalse(group["ok"], name)
            self.assertTrue(group["advice"], name)

    def test_bypass_thresholds_and_travel(self):
        self.guard["bypass_active"] = False
        file = write(self.root, "run/munch-power/charge_guard.json", json.dumps(self.guard))
        write(self.root, self.gauge + "temp", "350")
        self.assertFalse(doctor.power(self.root)["ok"])
        write(self.root, self.gauge + "capacity", "59")
        self.assertTrue(doctor.power(self.root)["ok"])
        write(self.root, self.gauge + "capacity", "75")
        self.guard.update(charge_mode="travel100", stop_pct=100)
        file.write_bytes(json.dumps(self.guard).encode())
        self.assertTrue(doctor.power(self.root)["ok"])
        file.write_bytes(b"truncated")
        self.assertFalse(doctor.power(self.root)["ok"])

    def test_failed_services_allowlist(self):
        with mock.patch.object(doctor, "services", return_value=(dict.fromkeys(self.states, "failed"), 0)), \
                mock.patch.object(subprocess, "run") as run:
            actions = doctor.heal(True)
            run.assert_not_called()
            self.assertEqual(doctor.heal(False), actions)
            self.assertTrue(actions)
            self.assertEqual([call.args[0] for call in run.call_args_list],
                             [[doctor.SYSTEMCTL, "start", s + ".service"] for s in actions])
            self.assertNotRegex(" ".join(actions), "usb|ssh|docker|nftables|tailscale|modem")

    def test_scene_fallback_and_preserve_other_fields(self):
        write(self.root, "run/munch-control/state.json", '{"brightness_pct":27}')
        with mock.patch.object(doctor, "services", return_value=(self.states, self.pid)):
            self.assertEqual(doctor.scene("dorm", self.root)["usb"], "direct")
            self.assertEqual(doctor.obj(self.root / "var/lib/munch-power/charge_mode.json")["stop_pct"], 60)
            doctor.scene("travel", self.root)
        self.assertEqual(doctor.obj(self.root / "run/munch-control/state.json"),
                         {"brightness_pct": 27, "charge_mode": "travel100", "perf_mode": "powersave"})
        self.assertEqual(doctor.obj(self.root / "var/lib/munch-power/charge_mode.json")["resume_pct"], 95)

    def test_socket_protocol_and_rejection(self):
        write(self.root, "run/munch-control/control.sock", b"")
        with mock.patch.object(doctor.socket, "socket") as factory, \
                mock.patch.object(doctor.socket, "AF_UNIX", 1, create=True), \
                mock.patch.object(doctor, "services", return_value=(self.states, self.pid)):
            sock = factory.return_value.__enter__.return_value
            stream = sock.makefile.return_value.__enter__.return_value
            for scene, fields in doctor.SCENES.items():
                stream.readline.return_value = json.dumps({"ok": True, "control": fields}).encode() + b"\n"
                self.assertEqual(doctor.scene(scene, self.root)["transport"], "socket")
                message = sock.sendall.call_args.args[0]
                self.assertTrue(message.endswith(b"\n"))
                self.assertEqual(json.loads(message), fields)
            stream.readline.return_value = b'{"ok":false}\n'
            with self.assertRaises(ValueError):
                doctor.scene("travel", self.root)
        self.assertFalse((self.root / "var/lib/munch-power/charge_mode.json").exists())

    def test_shared_to_direct_changes_only_dhcp(self):
        write(self.root, "proc/80/cmdline", "dnsmasq\0--dhcp-option=3,172.16.42.1\0")
        self.assertEqual(doctor.gateway_mode(self.root, 80), "shared")
        with mock.patch.object(doctor, "services", return_value=(self.states, self.pid)), \
                mock.patch.object(subprocess, "run") as run:
            doctor.scene("dorm", self.root)
            self.assertEqual([call.args[0][1:] for call in run.call_args_list],
                             [["daemon-reload"], ["try-restart", "munch-usb-dhcp.service"]])
        conf = self.root / "run/systemd/system/munch-usb-dhcp.service.d/99-munch-dorm.conf"
        self.assertIn("--dhcp-option=3 --dhcp-option=6", conf.read_text())
        self.assertNotIn("UDC", conf.read_text())

    def test_usb_daemon_snapshot_and_ctl_direct_switch(self):
        write(self.root, "proc/80/cmdline", "/usr/bin/python3\0/usr/local/sbin/munch-usb-daemon.py\0")
        write(self.root, "run/munch-usb/status.json", '{"tethering": false, "mode": "routerless"}')
        self.assertEqual(doctor.gateway_mode(self.root, 80), "direct")
        write(self.root, "run/munch-usb/status.json", '{"tethering": true, "mode": "tethering"}')
        self.assertEqual(doctor.gateway_mode(self.root, 80), "shared")
        ctl = write(self.root, "usr/local/bin/munch-usb-ctl", "#!/usr/bin/python3\n")
        self.states["munch-usb-gadget"] = "inactive"
        with mock.patch.object(doctor, "services", return_value=(self.states, self.pid)), \
                mock.patch.object(subprocess, "run") as run:
            self.assertIn("direct DHCP", doctor.scene("dorm", self.root)["usb"])
            run.assert_called_once_with(
                ["/usr/bin/python3", str(ctl), "tethering", "off"], timeout=30, check=True
            )


if __name__ == "__main__":
    unittest.main()
