"""Offline integration tests. No host network settings, sockets or real UDCs."""
import contextlib
import importlib.machinery
import importlib.util
import io
import json
import os
from pathlib import Path
import re
import shutil
import socket
import struct
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[1]
OVERLAY = ROOT / "overlay"
INJECT = ROOT / "scripts/inject_usb_network.py"
CTL = OVERLAY / "usr/local/bin/munch-usb-ctl"
DAEMON = OVERLAY / "usr/local/sbin/munch-usb-daemon.py"
GADGET = OVERLAY / "usr/local/sbin/munch-usb-gadget.sh"
POWERSHELL = ROOT / "scripts/windows_host_setup.ps1"


def load(path):
    loader = importlib.machinery.SourceFileLoader(path.stem, str(path))
    module = importlib.util.module_from_spec(importlib.util.spec_from_loader(loader.name, loader))
    loader.exec_module(module)
    return module


inject = load(INJECT)
daemon = load(DAEMON)
ctl = daemon.ctl
UDC = "a600000.usb"
LINK_UP = ("ip", "link", "set", "usb0", "up")
REPLACE = ("ip", "addr", "replace", "172.16.42.1/24", "dev", "usb0")
QDISC = ("tc", "qdisc", "replace", "dev", "usb0", "root", "fq")
DELETE = ("nft", "delete", "table", "inet", "munch_usb_nat")


class Workspace(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name).resolve()
        self.usb = ctl.USBNetwork(self.root)
        self.net = self.usb.net
        self.gadget = self.usb.gadget

    def put(self, name, text):
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(text.encode("utf-8"))
        return path


class ProjectTests(Workspace):
    def test_lf_and_encoding(self):
        for path in ROOT.rglob("*"):
            if path.is_file() and not {".git", "__pycache__", ".venv"}.intersection(path.parts):
                data = path.read_bytes()
                self.assertNotIn(b"\r", data, path)
                self.assertFalse(data.startswith(b"\xef\xbb\xbf"), path)
                self.assertTrue(data.decode("utf-8").endswith("\n"), path)

    def test_inject_kernel_consistency_and_modes(self):
        mac = self.put("etc/munch-usb/mac.env", "local\n")
        source = {p.relative_to(OVERLAY) for p in OVERLAY.rglob("*")
                  if p.is_file() and "__pycache__" not in p.parts}
        self.assertEqual(len(source), 6)
        for _ in range(2):
            files = inject.inject_overlay(self.root)
            self.assertEqual({p.relative_to(self.root) for p in files}, source)
        for rel in source:
            expected = (OVERLAY / rel).read_bytes()
            self.assertEqual((self.root / rel).read_bytes(), expected)
            kernel = ROOT.parent / "kernel/overlay"
            if kernel.is_dir():
                self.assertEqual((kernel / rel).read_bytes(), expected, rel)
            mode = 0o755 if rel.parts[0] == "usr" else 0o644
            self.assertEqual(inject.FILES[rel.as_posix()], mode)
            if os.name == "posix":
                self.assertEqual((self.root / rel).stat().st_mode & 0o777, mode)
        self.assertEqual(mac.read_bytes(), b"local\n")

    def test_injection_normalizes_crlf(self):
        self.put("source/run", "#!/bin/sh\r\nexit 0\r")
        with patch.object(inject, "FILES", {"run": 0o755}), patch.object(inject, "OVERLAY", self.root / "source"):
            path, = inject.inject_overlay(self.root / "target")
        self.assertEqual(path.read_bytes(), b"#!/bin/sh\nexit 0\n")

    def test_injector_preflights_all_paths(self):
        self.put("source/one", "abc\n")
        with patch.object(inject, "FILES", {"one": 0o644, "../escape": 0o644}), \
                patch.object(inject, "OVERLAY", self.root / "source"):
            with self.assertRaises(ValueError):
                inject.inject_overlay(self.root / "target")
        self.assertFalse((self.root / "target/one").exists())

    def test_unit_paths_and_udev(self):
        units = list((OVERLAY / "etc/systemd/system").glob("*.service"))
        self.assertEqual(len(units), 2)
        for unit in units:
            text = unit.read_text()
            self.assertIn("ExecStart=", text)
            for command in re.findall(r"(?m)^Exec\w+=(.*)", text):
                self.assertRegex(command, r"^/(?:usr/(?:local/)?)?s?bin/")
                for exe in re.findall(r"/usr/local/\S+", command):
                    self.assertTrue((OVERLAY / exe.lstrip("/")).is_file(), exe)
        rules = (OVERLAY / "etc/udev/rules.d/90-munch-usb-gadget.rules").read_text()
        for token in ('"udc"', '"usb_role"', 'ENV{NM_UNMANAGED}="1"', "start munch-usb-gadget.service"):
            self.assertIn(token, rules)

    def test_subprocess_self_tests(self):
        for tool in (INJECT, CTL, DAEMON):
            with self.subTest(tool=tool):
                result = subprocess.run([sys.executable, "-B", str(tool), "--self-test"], text=True,
                                        timeout=15, capture_output=True)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertIn(f"{tool.stem} self-test: PASS" if tool != DAEMON else
                              "munch-usb-daemon.py self-test: PASS", result.stdout)

    def test_windows_setup_filters_adapters_and_merges_bypass(self):
        shell = shutil.which("powershell") or shutil.which("pwsh")
        if not shell:
            self.skipTest("PowerShell unavailable")
        # Extract just the function definitions. No user settings or live NICs are queried.
        script = r"""
$ErrorActionPreference = 'Stop'
$tokens = $null
$errors = $null
$ast = [System.Management.Automation.Language.Parser]::ParseFile($env:SCRIPT_FILE, [ref]$tokens, [ref]$errors)
if ($errors) { throw $errors[0] }
foreach ($node in $ast.FindAll({ param($n) $n -is [System.Management.Automation.Language.FunctionDefinitionAst] }, $true)) {
    . ([scriptblock]::Create($node.Extent.Text))
}
$device = '172.16.42.1'
$aliasName = 'k40s.local'
if ((Merge-BypassList 'localhost,172.16.42.1' ',') -ne 'localhost,172.16.42.1,k40s.local') { throw 'NO_PROXY' }
if ((Merge-BypassList $null ';') -ne '172.16.42.1;k40s.local') { throw 'ProxyOverride' }
function Get-NetIPAddress {
    [pscustomobject]@{IPAddress='172.16.42.11';InterfaceIndex=1}
    [pscustomobject]@{IPAddress='172.16.42.13';InterfaceIndex=2}
    [pscustomobject]@{IPAddress='172.16.52.15';InterfaceIndex=3}
    [pscustomobject]@{IPAddress='172.16.42.14';InterfaceIndex=4}
}
function Get-NetAdapter([int]$InterfaceIndex, [switch]$IncludeHidden) {
    [pscustomobject]@{
        PnPDeviceID=if ($InterfaceIndex -eq 2) {'PCI\DEV'} else {'USB\DEV'}
        InterfaceDescription=if ($InterfaceIndex -eq 4) {'Ethernet'} else {'USB NCM Device'}
    }
}
function Get-NetIPInterface([int]$InterfaceIndex) { $InterfaceIndex }
if ((@(Get-K40SInterfaces) -join ',') -ne '1') { throw 'Wrong adapter' }
"""
        result = subprocess.run([shell, "-NoProfile", "-NonInteractive", "-Command", script],
                                capture_output=True, timeout=15, env=dict(os.environ, SCRIPT_FILE=str(POWERSHELL)))
        self.assertEqual(result.returncode, 0, result.stderr)


class MacTests(Workspace):
    def test_machine_id_and_serial(self):
        self.put("proc/device-tree/serial-number", "abc\0")
        serial = ctl.mac_addresses(self.root)
        self.put("etc/machine-id", "\n")
        self.assertEqual(ctl.mac_addresses(self.root), serial)
        self.put("etc/machine-id", "machine-one\n")
        pair = ctl.mac_addresses(self.root)
        self.assertNotEqual(pair, serial)
        self.assertEqual(ctl.mac_addresses(self.root), pair)
        self.assertNotEqual(pair[0][-2:], pair[1][-2:])
        for address in pair:
            self.assertTrue(ctl.valid_mac(address) and address.startswith("02:"))
        self.put("etc/machine-id", "machine-two")
        self.assertNotEqual(ctl.mac_addresses(self.root), pair)

    def test_overrides_independent_validated_and_unique(self):
        dev, host = ctl.mac_addresses(self.root)
        fixed = "00:de:ad:be:ef:11"
        for bad in ("ff:ff:ff:ff:ff:ff", "03:11:22:33:44:55", "00:00:00:00:00:00", "$(exit 1)", "x"):
            self.put("etc/munch-usb/mac.env", f'DEV_ADDR="{fixed.upper()}"\nHOST_ADDR={bad}\n')
            self.assertEqual(ctl.mac_addresses(self.root), (fixed, host))
        self.put("etc/munch-usb/mac.env", f"DEV_ADDR={fixed}\nHOST_ADDR={dev} # custom\n")
        self.assertEqual(ctl.mac_addresses(self.root), (fixed, dev))
        self.put("etc/munch-usb/mac.env", f"HOST_ADDR={dev}")
        pair = ctl.mac_addresses(self.root)
        self.assertNotEqual(*pair)
        self.assertEqual(pair[1], dev)
        self.put("etc/munch-usb/mac.env", f"DEV_ADDR={fixed}\nHOST_ADDR={fixed}")
        self.assertNotEqual(*ctl.mac_addresses(self.root))


class GadgetTests(Workspace):
    def setUp(self):
        super().setUp()
        git_shell = Path(os.environ.get("ProgramFiles", "C:/Program Files")) / "Git/usr/bin/dash.exe"
        self.shell = str(git_shell) if git_shell.exists() else shutil.which("sh")
        if not self.shell:
            self.skipTest("POSIX shell missing")
        (self.root / "run").mkdir()
        self.role = self.put("sys/class/usb_role/port/role", "device")
        self.put(f"sys/class/udc/{UDC}/state", "configured")
        self.binding = self.put(self.gadget / "UDC", "")
        self.log = self.root / "calls"
        self.ncm = self.gadget / "functions/ncm.usb0"

    def invoke(self, *args):
        # Redirect only the filesystem roots and external commands. The shell
        # executes the real branching and redirections against our ConfigFS tree.
        script = GADGET.read_text().replace("/sys/", "./sys/").replace("/run/", "./run/")
        script = script.replace("/usr/local/bin/munch-usb-ctl", "controller")
        stubs = r"""
flock() { :; }
modprobe() { :; }
mountpoint() { :; }
mount() { exit 81; }
ip() { echo "ip $*" >> calls; }
ln() { echo "ln $*" >> calls; }
controller() {
    echo "ctl $*" >> calls
    if [ "$1" = mac ]; then echo "02:11:22:33:44:01 02:11:22:33:44:02"; fi
}
"""
        file = self.put("gadget.sh", stubs + script)
        env = dict(os.environ, PATH=str(Path(self.shell).parent) + os.pathsep + os.environ["PATH"])
        result = subprocess.run([self.shell, file.name, *args], capture_output=True,
                                cwd=self.root, text=True, timeout=10, env=env)
        self.assertEqual(result.returncode, 0, result.stderr)
        return ctl.read(self.log).splitlines()

    def test_bound_controller_has_no_transient_write(self):
        self.put("sys/class/udc/000.other/state", "not attached")
        self.put(self.binding, UDC)
        os.utime(self.binding, (1000000000, 1000000000))
        before = self.binding.stat().st_mtime_ns
        calls = self.invoke()
        self.assertEqual(calls, [" ".join(LINK_UP), " ".join(REPLACE), "ctl tune"])
        self.assertEqual(self.binding.stat().st_mtime_ns, before)
        self.assertEqual(self.binding.read_bytes(), UDC.encode())
        self.assertFalse(self.ncm.exists())

    def test_force_rebind_is_explicit(self):
        self.put(self.binding, UDC)
        self.assertIn("ctl mac", self.invoke("--force-rebind"))
        self.assertEqual(self.binding.read_bytes(), UDC.encode() + b"\n")

    def test_host_releases_peripheral_only(self):
        self.put(self.role, "host")
        self.put(self.binding, UDC)
        self.put(f"sys/class/udc/{UDC}/state", "not attached")
        self.assertEqual(self.invoke(), [])
        self.assertEqual(self.binding.read_bytes(), b"\n")

    def test_stale_host_notification_cannot_unbind_live_controller(self):
        self.put(self.role, "host")
        self.put(self.binding, UDC)
        for state, carrier in (("configured", "0"), ("not attached", "1")):
            self.put(f"sys/class/udc/{UDC}/state", state)
            self.put("sys/class/net/usb0/carrier", carrier)
            self.log.unlink(missing_ok=True)
            self.assertEqual(self.invoke(), [" ".join(LINK_UP), " ".join(REPLACE), "ctl tune"])
            self.assertEqual(self.binding.read_bytes(), UDC.encode())

    def test_none_selects_device_and_writes_descriptors(self):
        self.put(self.role, "none")
        nodes = {self.gadget / "os_desc/use": "1", self.gadget / "os_desc/b_vendor_code": "0xcd",
                 self.gadget / "os_desc/qw_sign": "MSFT100",
                 self.ncm / "os_desc/interface.ncm/compatible_id": "WINNCM"}
        for path in nodes:
            self.put(path, "")
        calls = self.invoke()
        self.assertEqual(ctl.read(self.role), "device")
        self.assertEqual(ctl.read(self.binding), UDC)
        self.assertEqual(ctl.read(self.ncm / "dev_addr"), "02:11:22:33:44:01")
        self.assertEqual(ctl.read(self.ncm / "host_addr"), "02:11:22:33:44:02")
        for path, value in nodes.items():
            self.assertEqual(ctl.read(path), value)
        self.assertTrue(any("configs/c.1 " in c and c.endswith("os_desc/c.1") for c in calls))
        self.assertEqual(calls[-3:], [" ".join(LINK_UP), " ".join(REPLACE), "ctl tune"])

    def test_no_udc_waits_for_add_event(self):
        shutil.rmtree(self.root / "sys/class/udc")
        self.assertEqual(self.invoke(), [])
        self.assertEqual(self.binding.read_bytes(), b"")


class NetworkTests(Workspace):
    def setUp(self):
        super().setUp()
        self.put(self.usb.forward, "0")
        self.put(self.gadget / "UDC", UDC)
        self.udc_state = self.put(f"sys/class/udc/{UDC}/state", "configured")
        self.put(self.net / "carrier", "1")
        self.put(self.net / "operstate", "up")
        self.put(self.net / "flags", "0x1003")
        self.put(self.net / "ifindex", "7")
        self.put(self.net / "tx_queue_len", "1000")
        self.online = self.put("sys/devices/system/cpu/online", "0-7")
        self.queues = [self.put(self.net / f"queues/{direction}-{i}/{mask}_cpus", "0")
                       for i in (0, 1) for direction, mask in (("rx", "rps"), ("tx", "xps"))]
        self.put("proc/irq/37/dwc3/handler", "")
        self.affinity = self.put("proc/irq/37/smp_affinity", "ff")
        self.other = self.put("proc/irq/44/smp_affinity", "ff")
        self.put("proc/irq/44/display/handler", "")
        self.calls = []
        self.nat = False
        self.addr = ctl.CIDR
        self.qdisc = "pfifo_fast"
        self.usb.run = self.run_command

    def run_command(self, *cmd, stdin=None, check=False):
        self.calls.append(cmd)
        if cmd == ("nft", "-f", "-"):
            self.assertTrue(check)
            self.script = stdin
            self.nat = True
        if cmd == DELETE:
            self.assertTrue(check and self.nat)
            self.nat = False
        if cmd == ("nft", "list", "tables"):
            return "table ip docker\n" + ("table inet munch_usb_nat" if self.nat else "")
        if cmd == ("nft", "list", "table", "inet", "munch_usb_nat") and self.nat:
            return "table inet munch_usb_nat { }"
        if cmd == REPLACE:
            self.addr = ctl.CIDR
        if cmd[:2] == ("ip", "-o") and self.addr:
            return f"7: usb0 inet {self.addr} brd 172.16.42.255 scope global usb0"
        if cmd == QDISC:
            self.qdisc = "fq"
        if cmd[:3] == ("tc", "qdisc", "show"):
            return f"qdisc {self.qdisc} 0: root refcnt 2"
        return ""

    def test_tune_queues_and_dwc3_only(self):
        self.usb.tune()
        self.assertIn(QDISC, self.calls)
        self.assertIn(("ethtool", "-K", "usb0", "gro", "on", "gso", "on"), self.calls)
        self.assertEqual(ctl.read(self.net / "tx_queue_len"), "2000")
        self.assertEqual(ctl.read(self.other), "ff")
        for path in [*self.queues, self.affinity]:
            self.assertEqual(ctl.read(path), "70", path)
        self.usb.tune()
        self.assertEqual(self.calls.count(QDISC), 1)

    def test_cpu_hotplug_clipping_and_missing_nodes(self):
        self.put(self.online, "0-4,6-7")
        self.queues[0].unlink()
        (self.net / "tx_queue_len").unlink()
        self.usb.tune()
        self.assertIn(("ip", "link", "set", "usb0", "txqueuelen", "2000"), self.calls)
        for path in [*self.queues[1:], self.affinity]:
            self.assertEqual(ctl.read(path), "50")
        self.assertFalse(self.queues[0].exists())
        self.assertEqual(ctl.cpu_mask("4-5"), "30")
        self.assertEqual(ctl.cpu_mask("0-3,7"), "0")
        self.put(self.online, "0-3")
        self.usb.tune()
        self.assertEqual(ctl.read(self.affinity), "50")

    def test_status_snapshot_and_diag_json(self):
        ncm = self.gadget / "functions/ncm.usb0"
        self.put(ncm / "dev_addr", "02:00:00:00:00:01")
        self.put(ncm / "host_addr", "02:00:00:00:00:02")
        self.put(ncm / "os_desc/interface.ncm/compatible_id", "WINNCM\0")
        self.put(self.gadget / "os_desc/use", "1")
        self.put("sys/class/net/rmnet_data0/carrier", "1")
        self.usb.tune()
        self.put(self.queues[0], "00000000,00000070")
        expected = {
            "iface": "usb0", "up": True, "carrier": True, "ip": ctl.CIDR, "mode": "routerless",
            "tethering": False, "uplink": "rmnet_data0", "mac_dev": "02:00:00:00:00:01",
            "mac_host": "02:00:00:00:00:02", "os_desc": True, "compatible_id": "WINNCM",
            "txqueuelen": 2000, "qdisc": "fq", "rps_cpus": "70", "nat_table": False,
            "udc": UDC, "udc_state": "configured",
        }
        for command in ("status", "diag"):
            with contextlib.redirect_stdout(io.StringIO()) as output:
                ctl.main([command, "--json"], self.usb)
            report = json.loads(output.getvalue())
            self.assertEqual(ctl.read_json(self.usb.snapshot), expected)
            if command == "diag":
                self.assertTrue({"link", "sysfs", "ip_forward", "offloads", "routes", "dhcp"} <= report.keys())
            else:
                self.assertEqual(report, expected)
        if os.name == "posix":
            self.assertEqual(self.usb.snapshot.stat().st_mode & 0o777, 0o644)

    def test_atomic_write_keeps_previous_snapshot_on_failure(self):
        self.usb.status()
        old = self.usb.snapshot.read_bytes()
        with patch.object(Path, "replace", side_effect=OSError("full")):
            with self.assertRaises(OSError):
                ctl.atomic_write(self.usb.snapshot, "truncated")
        self.assertEqual(self.usb.snapshot.read_bytes(), old)
        self.assertEqual(list(self.usb.runtime.iterdir()), [self.usb.snapshot])

    def test_uplink_default_route_and_online_fallback(self):
        self.put("sys/class/net/rmnet_data0/carrier", "0")
        self.put("sys/class/net/wlan0/operstate", "up")
        self.assertEqual(self.usb.uplink(), "wlan0")
        self.put("proc/net/route", "usb0 00000000 0 0001 0 0 1 00000000\n"
                                   "wlan0 00000000 0 0003 0 0 900 00000000\n"
                                   "rmnet_data1 00000000 0 0001 0 0 10 00000000")
        self.assertEqual(self.usb.uplink(), "rmnet_data1")

    def test_bad_state_defaults_to_routerless(self):
        for data in ("", "[]", "not-json", '{"tethering":"false"}'):
            self.put(self.usb.state, data)
            self.assertFalse(self.usb.tethering())

    def test_tethering_atomic_rules_and_no_link_mutation(self):
        for action in ("on", "on", "off", "off"):
            with contextlib.redirect_stdout(io.StringIO()) as output:
                ctl.main(["tethering", action], self.usb)
            report = json.loads(output.getvalue())
            enabled = action == "on"
            expected = {"mode": "tethering" if enabled else "routerless", "tethering": enabled}
            self.assertEqual(ctl.read_json(self.usb.state), expected)
            self.assertEqual(ctl.read_json(self.usb.snapshot), report)
            self.assertEqual(report["nat_table"], enabled)
            self.assertEqual(report["ip"], ctl.CIDR)
            self.assertTrue(self.usb.reload.exists())
        self.assertEqual(ctl.read(self.usb.forward), "1")
        self.assertEqual(self.calls.count(DELETE), 1)
        self.assertEqual(self.calls.count(("nft", "-f", "-")), 2)
        for command in self.calls:
            if command[0] == "ip":
                self.assertEqual(command, ("ip", "-o", "-4", "addr", "show", "dev", "usb0"))
        self.assertRegex(self.script, r"add table inet munch_usb_nat\ndelete table inet munch_usb_nat\n"
                                      r"table inet munch_usb_nat \{")
        for token in ("chain forward", "type filter hook forward priority filter - 5; policy accept;",
                      "tcp flags syn / syn,rst tcp option maxseg size set rt mtu;",
                      "chain postrouting", "type nat hook postrouting priority srcnat; policy accept;",
                      'iifname "usb0" oifname != "usb0" masquerade;'):
            self.assertIn(token, self.script)
        self.assertNotRegex(self.script.lower(), r"flush|inet filter|docker")

    def test_nat_failure_does_not_announce_tethering(self):
        self.usb.run = Mock(side_effect=RuntimeError("nft failed"))
        with self.assertRaises(RuntimeError):
            self.usb.set_tethering(True)
        self.assertFalse(self.usb.tethering())
        self.assertFalse(self.usb.reload.exists())
        self.assertEqual(ctl.read(self.usb.forward), "0")

    def test_state_write_failure_rolls_back_nat(self):
        with patch.object(ctl, "atomic_write", side_effect=OSError("full")):
            with self.assertRaises(OSError):
                self.usb.set_tethering(True)
        self.assertFalse(self.nat)
        self.assertFalse(self.usb.tethering())

    def test_daemon_boot_reloads_nat_once(self):
        self.put(self.usb.state, '{"tethering":true}')
        monitor = daemon.Monitor(self.usb)
        self.assertTrue(monitor.tick()["nat_table"])
        self.assertEqual(ctl.read(self.usb.forward), "1")
        self.assertIn("dhcp-option=3,172.16.42.1", ctl.read(monitor.dhcp.config))
        self.assertIsNone(monitor.tick())
        self.assertEqual(self.calls.count(("nft", "-f", "-")), 1)

    def test_nat_boot_failure_preserves_direct_link_then_recovers(self):
        self.put(self.usb.state, '{"tethering":true}')
        monitor = daemon.Monitor(self.usb)
        with patch.object(self.usb, "apply_nat", side_effect=RuntimeError("not ready")), \
                contextlib.redirect_stderr(io.StringIO()):
            self.assertFalse(monitor.tick()["nat_table"])
        self.assertIn(REPLACE, self.calls)
        self.assertIn("dhcp-option=3\ndhcp-option=6", ctl.read(monitor.dhcp.config))
        self.assertIsNone(monitor.tick())
        monitor.restore_at = 0
        self.assertTrue(monitor.tick()["nat_table"])
        self.assertIn("dhcp-option=3,172.16.42.1", ctl.read(monitor.dhcp.config))

    def test_daemon_reconnect_and_address_loss(self):
        self.assertEqual(daemon.INTERVAL, 0.4)
        monitor = daemon.Monitor(self.usb)
        monitor.tick()
        self.calls.clear()
        self.put(self.net / "carrier", "0")
        self.put(self.net / "operstate", "down")
        self.put(self.udc_state, "not attached")
        self.assertFalse(monitor.tick()["carrier"])
        self.assertNotIn(REPLACE, self.calls)
        for path, value in ((self.udc_state, "configured"), (self.net / "carrier", "1"),
                            (self.net / "operstate", "up"), (None, None)):
            if path:
                self.put(path, value)
            else:
                self.addr = ""
            self.calls.clear()
            self.put(self.queues[0], "0")
            self.assertEqual(monitor.tick()["ip"], ctl.CIDR)
            self.assertIn(LINK_UP, self.calls)
            self.assertIn(REPLACE, self.calls)
            self.assertEqual(ctl.read(self.queues[0]), "70")
            self.assertIsNone(monitor.tick())

    def test_daemon_defers_to_host_and_recovers_missing_binding(self):
        self.put(self.gadget / "UDC", "")
        role = self.put("sys/class/usb_role/port/role", "host")
        monitor = daemon.Monitor(self.usb)
        monitor.tick()
        command = ("/usr/local/sbin/munch-usb-gadget.sh",)
        self.assertNotIn(command, self.calls)
        self.assertNotIn(REPLACE, self.calls)
        self.put(role, "device")
        monitor.tick()
        self.assertIn(command, self.calls)

    def test_daemon_mtime_sighup_and_signal_only_restart_child(self):
        monitor = daemon.Monitor(self.usb)
        monitor.tick()
        for trigger in ("state", "signal", "touch"):
            child = Mock()
            child.poll.return_value = None
            monitor.dhcp.child = child
            self.calls.clear()
            if trigger == "state":
                self.put(self.usb.state, '{"tethering":true}')
            elif trigger == "signal":
                with patch.object(daemon.signal, "SIGHUP", 1, create=True):
                    monitor.on_signal(1, None)
            else:
                self.usb.reload.touch()
            self.assertTrue(monitor.tick()["tethering"])
            child.terminate.assert_called_once()
            child.wait.assert_called_once()
            self.assertNotIn(LINK_UP, self.calls)
            self.assertNotIn(REPLACE, self.calls)
            self.assertNotIn(("nft", "-f", "-"), self.calls)
            self.assertIsNone(monitor.tick())

    def test_daemon_once_does_not_start_process_or_socket(self):
        with patch.object(sys, "argv", ["daemon", "--once"]), \
                patch.object(ctl, "USBNetwork", return_value=self.usb), \
                patch.object(self.usb, "live", True), \
                patch.object(daemon.Monitor, "tick", return_value={"up": True}) as tick, \
                patch.object(subprocess, "Popen") as popen, patch.object(socket, "socket") as udp, \
                contextlib.redirect_stdout(io.StringIO()) as output:
            daemon.main()
        self.assertEqual(json.loads(output.getvalue()), {"up": True})
        tick.assert_called_once()
        popen.assert_not_called()
        udp.assert_not_called()


class DHCPTests(Workspace):
    def test_dnsmasq_modes(self):
        for enabled, lease, router, dns in ((False, "12h", "3", "6"),
                                            (True, "1h", "3,172.16.42.1", "6,223.5.5.5,119.29.29.29,1.1.1.1")):
            config = daemon.dnsmasq_config(enabled).splitlines()
            self.assertIn("port=0", config)
            self.assertIn("interface=usb0", config)
            self.assertIn("bind-dynamic", config)
            self.assertIn(f"dhcp-range=172.16.42.10,172.16.42.50,255.255.255.0,{lease}", config)
            self.assertEqual([s for s in config if s.startswith("dhcp-option=")],
                             [f"dhcp-option={router}", f"dhcp-option={dns}"])

    def test_process_and_fallback_bound_only_to_usb0(self):
        service = daemon.DHCPService(self.usb)
        self.put(self.net / "ifindex", "3")
        service.configure(False)
        with patch.object(self.usb, "live", True), patch.object(os, "access", return_value=True) as access, \
                patch.object(subprocess, "Popen") as popen, patch.object(socket, "socket") as udp, \
                patch.object(socket, "SO_BINDTODEVICE", 25, create=True):
            popen.return_value.poll.return_value = None
            service.supervise()
            service.supervise()
            popen.assert_called_once_with(["/usr/sbin/dnsmasq", "--keep-in-foreground",
                                           f"--conf-file={service.config}"])
            service.configure(True)
            popen.return_value.terminate.assert_called_once()
            access.return_value = False
            service.supervise()
            udp.return_value.setsockopt.assert_any_call(socket.SOL_SOCKET, 25, b"usb0\0")
            udp.return_value.bind.assert_called_once_with(("", 67))
            self.put(self.net / "ifindex", "4")
            service.supervise()
            udp.return_value.close.assert_called_once()
            self.assertEqual(udp.call_count, 2)
            service.stop()

    def packet(self, kind=1, client=b"client", extra=b"", ciaddr=daemon.ZERO):
        request = bytearray(240)
        request[:3] = b"\x01\x01\x06"
        request[4:8] = b"test"
        request[12:16] = ciaddr
        request[28:34] = client
        request[236:] = daemon.COOKIE
        return bytes(request) + bytes([0, 53, 1, kind]) + extra + b"\xff"

    def test_fallback_offer_ack_renew_and_options(self):
        server = daemon.DHCPv4()
        for enabled in (False, True):
            offer = server.reply(self.packet(), enabled)
            self.assertEqual(offer[0], 2)
            self.assertEqual(offer[4:8], b"test")
            self.assertEqual(offer[28:34], b"client")
            self.assertEqual(daemon.parse_options(offer[240:])[53], b"\x02")
            ip = offer[16:20]
            self.assertEqual(socket.inet_ntoa(ip), "172.16.42.10")
            for request in (self.packet(3, extra=b"\x32\x04" + ip), self.packet(3, ciaddr=ip)):
                ack = server.reply(request, enabled)
                self.assertEqual(ack[16:20], ip)
                opts = daemon.parse_options(ack[240:])
                self.assertEqual(opts[53], b"\x05")
                self.assertEqual(opts[54], socket.inet_aton("172.16.42.1"))
                self.assertEqual(opts[1], socket.inet_aton("255.255.255.0"))
                self.assertEqual(struct.unpack("!I", opts[51])[0], 3600 if enabled else 43200)
                if enabled:
                    self.assertEqual(opts[3], opts[54])
                    self.assertEqual(opts[6], b"".join(socket.inet_aton(ip) for ip in
                                                     ("223.5.5.5", "119.29.29.29", "1.1.1.1")))
                else:
                    self.assertFalse({3, 6}.intersection(opts))

    def test_fallback_conflict_release_malformed_and_other_server(self):
        server = daemon.DHCPv4()
        first = server.reply(self.packet(), False)[16:20]
        self.assertNotEqual(server.reply(self.packet(client=b"second"), False)[16:20], first)
        collision = self.packet(3, b"second", b"\x32\x04" + first)
        self.assertEqual(daemon.parse_options(server.reply(collision, False)[240:])[53], b"\x06")
        self.assertIsNone(server.reply(self.packet(7), False))
        self.assertEqual(server.reply(collision, False)[16:20], first)
        for bad in (b"", self.packet()[:239], self.packet()[:-1], self.packet(2),
                    self.packet(extra=b"\x36\x04\x01\x02\x03\x04"), self.packet(extra=b"\x32\x10\xff")):
            self.assertIsNone(server.reply(bad, False))


if __name__ == "__main__":
    unittest.main()
