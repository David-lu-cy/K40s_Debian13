#!/usr/bin/env python3
"""Unit tests for the K40S Debian 13 Docker CE optimization subproject."""

from __future__ import annotations

import importlib.machinery
import importlib.util
import ipaddress
import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock
from unittest.mock import Mock, patch

DOCKER_ROOT = Path(__file__).resolve().parents[1]
REPO_ROOT = DOCKER_ROOT.parent


def _load_mod(name: str, path: Path):
    loader = importlib.machinery.SourceFileLoader(name, str(path))
    spec = importlib.util.spec_from_loader(name, loader)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


STATS = _load_mod(
    "munch_docker_stats",
    DOCKER_ROOT / "overlay" / "usr" / "local" / "sbin" / "munch-docker-stats.py",
)
INJECT = _load_mod("inject_docker", DOCKER_ROOT / "scripts" / "inject_docker.py")


class DockerSubprojectTests(unittest.TestCase):
    def test_unix_lf_line_endings(self) -> None:
        checked = 0
        for path in DOCKER_ROOT.rglob("*"):
            if path.is_dir() or "__pycache__" in path.parts or ".git" in path.parts:
                continue
            self.assertNotIn(b"\r", path.read_bytes(), f"CRLF detected in {path.relative_to(DOCKER_ROOT)}")
            checked += 1
        self.assertGreaterEqual(checked, 10)

    def test_daemon_json_k40s_ufs_memory_and_subnet_avoidance(self) -> None:
        cfg = json.loads(
            (DOCKER_ROOT / "overlay" / "etc" / "docker" / "daemon.json").read_text(encoding="utf-8")
        )
        self.assertIn("native.cgroupdriver=systemd", cfg["exec-opts"])
        self.assertEqual(cfg["storage-driver"], "overlay2")
        self.assertEqual(cfg["log-driver"], "local")
        self.assertEqual(cfg["log-opts"]["max-size"], "10m")
        self.assertEqual(cfg["log-opts"]["max-file"], "3")
        self.assertIs(cfg["live-restore"], True)
        self.assertIs(cfg["userland-proxy"], False)
        self.assertEqual(cfg["default-ulimits"]["nofile"]["Hard"], 65536)

        usb_ncm = ipaddress.ip_network("172.16.42.0/24")
        tailscale_cgnat = ipaddress.ip_network("100.64.0.0/10")
        bip_net = ipaddress.ip_interface(cfg["bip"]).network
        self.assertFalse(bip_net.overlaps(usb_ncm))
        self.assertFalse(bip_net.overlaps(tailscale_cgnat))

        for pool in cfg["default-address-pools"]:
            pool_net = ipaddress.ip_network(pool["base"])
            self.assertFalse(pool_net.overlaps(usb_ncm))
            self.assertFalse(pool_net.overlaps(tailscale_cgnat))
            self.assertEqual(pool["size"], 24)

    def test_installer_gpg_pin_and_chroot_cleanup(self) -> None:
        sh = (
            DOCKER_ROOT / "overlay" / "usr" / "local" / "sbin" / "munch-install-docker-ce.sh"
        ).read_text(encoding="utf-8")
        self.assertIn('EXPECTED_DOCKER_GPG_FPR="9DC858229FC7DD38854AE2D88D81803C0EBFCD88"', sh)
        for pkg in ("apparmor", "docker-ce", "docker-compose-plugin", "docker-buildx-plugin", "pigz"):
            self.assertIn(pkg, sh)
        self.assertIn("rm -rf /var/lib/docker/* /var/lib/containerd/*", sh)

        mods = (
            DOCKER_ROOT / "overlay" / "etc" / "modules-load.d" / "95-munch-docker.conf"
        ).read_text(encoding="utf-8")
        for m in ("overlay", "br_netfilter", "nf_conntrack"):
            self.assertIn(m, mods)

        sysctls = (
            DOCKER_ROOT / "overlay" / "etc" / "sysctl.d" / "95-munch-docker.conf"
        ).read_text(encoding="utf-8")
        for key in (
            "net.ipv6.conf.default.forwarding = 1",
            "net.bridge.bridge-nf-call-iptables = 1",
            "net.netfilter.nf_conntrack_max = 131072",
            "kernel.keys.root_maxkeys = 1000000",
        ):
            self.assertIn(key, sysctls)

    def test_stats_exporter_and_overlay_injector(self) -> None:
        self.assertEqual(STATS._self_test(), 0)
        self.assertEqual(INJECT._self_test(), 0)
        with self.assertRaises(ValueError):
            INJECT.validate_mirror("http://insecure.example.com")
        with tempfile.TemporaryDirectory() as td:
            with self.assertRaises(ValueError):
                INJECT.inject_overlay(Path(td), registry_mirrors=["http://plain-http.invalid"])

    def test_injected_files_match_kernel_overlay(self) -> None:
        kernel_overlay = REPO_ROOT / "kernel" / "overlay"
        if not kernel_overlay.is_dir():
            self.skipTest("kernel submodule overlay not present")
        for src in (DOCKER_ROOT / "overlay").rglob("*"):
            if src.is_dir() or "__pycache__" in src.parts or src.suffix in {".pyc", ".pyo"}:
                continue
            rel = src.relative_to(DOCKER_ROOT / "overlay")
            dst = kernel_overlay / rel
            self.assertTrue(dst.is_file(), f"Missing injected file in kernel/overlay: {rel}")
            self.assertNotIn(b"\r", dst.read_bytes(), rel)
            if rel.as_posix() == "etc/docker/daemon.json":
                self.assertEqual(json.loads(dst.read_bytes()), json.loads(src.read_bytes()))
            else:
                self.assertEqual(dst.read_bytes(), src.read_bytes(), rel)

    def test_injection_mirror_dedup_idempotency_and_source_matrix(self) -> None:
        mirrors = ["https://a.example", "https://b.example", "https://a.example"]
        for apt_mirror in ("official", "tuna", "aliyun", "ustc", "https://apt.example"):
            with self.subTest(apt_mirror=apt_mirror), tempfile.TemporaryDirectory() as td:
                out = Path(td)
                INJECT.inject_overlay(out, apt_mirror=apt_mirror, registry_mirrors=mirrors)
                cfg_path = out / "etc" / "docker" / "daemon.json"
                first = cfg_path.read_bytes()
                INJECT.inject_overlay(out, apt_mirror=apt_mirror, registry_mirrors=mirrors)
                self.assertEqual(cfg_path.read_bytes(), first)
                self.assertEqual(json.loads(first)["registry-mirrors"], mirrors[:2])
                self.assertEqual(first.decode("utf-8"), json.dumps(json.loads(first), indent=2) + "\n")
        for invalid in ("http://bad.example", "ftp://bad.example", "bogus"):
            with self.subTest(invalid=invalid):
                with self.assertRaises(ValueError):
                    INJECT.validate_mirror(invalid)

    def test_stats_port_and_memory_cpu_boundaries(self) -> None:
        self.assertEqual(STATS._format_ports(None), "-")
        self.assertEqual(STATS._format_ports([None, {}, {"PrivatePort": 0}]), "-")
        ports = [
            {"PrivatePort": 80, "PublicPort": 8080, "Type": "tcp"},
            {"PrivatePort": 80, "PublicPort": 8080, "Type": "tcp"},
            {"PrivatePort": 53, "Type": "udp"},
            {"PrivatePort": 443, "PublicPort": 8443, "Type": "tcp"},
        ]
        self.assertEqual(STATS._format_ports(ports), "8080->80/tcp, 53/udp")
        with tempfile.TemporaryDirectory() as td:
            cid = "a" * 64
            scope = Path(td) / f"docker-{cid}.scope"
            scope.mkdir()
            (scope / "memory.current").write_text(str(128 * 1048576), encoding="utf-8")
            (scope / "memory.max").write_text(str(512 * 1048576), encoding="utf-8")
            (scope / "cpu.stat").write_text("usage_usec 100000\n", encoding="utf-8")
            STATS._CPU_PREV.clear()
            try:
                with mock.patch.object(STATS.time, "monotonic", side_effect=[10.0, 11.0]):
                    self.assertEqual(STATS._sample_cgroup_v2(cid, scope), (0.0, 128, 512))
                    (scope / "cpu.stat").write_text("usage_usec 250000\n", encoding="utf-8")
                    self.assertEqual(STATS._sample_cgroup_v2(cid, scope), (15.0, 128, 512))
                (scope / "memory.max").write_text("max\n", encoding="utf-8")
                self.assertEqual(STATS._sample_cgroup_v2(cid, scope)[2], 0)
            finally:
                STATS._CPU_PREV.clear()
        for bad_id in ("../escape", "short"):
            row = STATS.normalize_containers([{"Id": bad_id, "State": "running"}], pid_resolver=lambda _: None)[0]
            self.assertEqual((row["cpu"], row["mem_mb"], row["mem_limit_mb"]), (0.0, 0, 0))

    def test_event_malformed_frame_and_disconnect_recover(self) -> None:
        class StopLoop(BaseException):
            pass

        class FakeEventSocket:
            def __init__(self) -> None:
                self.responses = iter([b"HTTP/1.1 200 OK\r\n\r\n", b"{malformed", b""])

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return None

            def settimeout(self, _timeout) -> None:
                pass

            def connect(self, _path) -> None:
                pass

            def sendall(self, _payload) -> None:
                pass

            def recv(self, _size) -> bytes:
                return next(self.responses, b"")

        sockets = []
        snapshots = []

        def make_socket(*_args):
            sock = FakeEventSocket()
            sockets.append(sock)
            return sock

        def save_snapshot(_path, items):
            snapshots.append(items)
            if len(snapshots) == 4:
                raise StopLoop

        with mock.patch.object(STATS.socket, "AF_UNIX", 1, create=True), mock.patch.object(
            STATS.socket, "socket", side_effect=make_socket
        ), mock.patch.object(STATS.os.path, "exists", return_value=True
        ), mock.patch.object(STATS, "fetch_containers", return_value=[]), mock.patch.object(
            STATS, "write_snapshot", side_effect=save_snapshot
        ), mock.patch.object(STATS.time, "sleep", return_value=None):
            with self.assertRaises(StopLoop):
                STATS.watch_loop("/tmp/fake-docker.sock", Path("/tmp/unused.json"))
        self.assertEqual(len(sockets), 2)
        self.assertEqual(len(snapshots), 4)

    def test_http_body_and_snapshot_boundaries(self) -> None:
        self.assertEqual(STATS.parse_http_json_body(b"no-header-separator"), [])
        with self.assertRaises(json.JSONDecodeError):
            STATS.parse_http_json_body(b"HTTP/1.0 200 OK\r\n\r\n{")
        with tempfile.TemporaryDirectory() as td:
            snap = Path(td) / "containers.json"
            STATS.write_snapshot(snap, [])
            first = snap.read_bytes()
            STATS.write_snapshot(snap, [])
            self.assertEqual(snap.read_bytes(), first)
            self.assertFalse((Path(td) / "containers.json.tmp").exists())


class DockerStatsTests(unittest.TestCase):
    def setUp(self) -> None:
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.proc = Path(temp.name) / "proc"
        self.cgroup = Path(temp.name) / "system.slice"
        self.cid = "a" * 64
        self.item = {"Id": self.cid, "State": "running", "Status": "Up 1 minute", "Created": 123}
        self.resolve = Mock(return_value=42)
        self.sleep = Mock()
        self.write(self.proc / "1/ns/net", b"")
        self.write(self.proc / "42/ns/net", b"")
        for cache in (STATS._CPU_PREV, STATS._PID_CACHE):
            cache.clear()
            self.addCleanup(cache.clear)

    @staticmethod
    def write(path: Path, data: bytes) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)

    def scope(self, cid: str) -> Path:
        return self.cgroup / f"docker-{cid}.scope"

    def refresh(self, *items):
        return STATS.normalize_containers(
            list(items), proc_root=self.proc, cgroup_root=self.cgroup,
            pid_resolver=self.resolve, sleep_fn=self.sleep,
        )

    def test_network_totals_and_live_refresh_with_cached_pid(self) -> None:
        dev = self.proc / "42/net/dev"
        self.write(dev, (
            b"Inter-| Receive | Transmit\n"
            b"    lo: 99999999 0 0 0 0 0 0 0 99999999 0 0 0 0 0 0 0\n"
            b"  eth0: 12582912 1 2 3 4 5 6 7 1048576 8 9 0 0 0 0 0\n"
            b"  eth1: 419430 0 0 0 0 0 0 0 838861 0 0 0 0 0 0 0\n"
            b"broken: 100\n"
        ))
        self.assertEqual(self.refresh(self.item)[0]["net_io"], "↓ 12.4M / ↑ 1.8M")
        self.write(dev, b"eth0: 0 1 2 3 4 5 6 7 1024\n")
        self.item["Status"] = "Up 2 minutes"
        self.assertEqual(self.refresh(self.item)[0]["net_io"], "↓ 0B / ↑ 1.0K")
        self.resolve.assert_called_once_with(self.cid)

    def test_host_and_unreadable_netns_use_block_io(self) -> None:
        ns = self.proc / "42/ns/net"
        ns.unlink()
        ns.hardlink_to(self.proc / "1/ns/net")
        self.write(self.proc / "42/net/dev", b"eth0: 99999 0 0 0 0 0 0 0 99999\n")
        self.write(self.scope(self.cid) / "io.stat", (
            b"8:0 rbytes=4194304 wbytes=1048576 rios=400 wios=100\n"
            b"8:1 wbytes=104858 dbytes=12345 rbytes=209715\n"
        ))
        self.assertEqual(self.refresh(self.item)[0]["net_io"], "R 4.2M / W 1.1M")
        ns.unlink()
        self.assertEqual(self.refresh(self.item)[0]["net_io"], "R 4.2M / W 1.1M")
        self.resolve.assert_called_once_with(self.cid)

    def test_inspect_failure_retries_and_missing_files_are_safe(self) -> None:
        self.resolve.side_effect = [TimeoutError(), 0, 42]
        self.write(self.scope(self.cid) / "io.stat", b"8:0 rbytes=123 wbytes=4\n")
        for _ in range(2):
            self.assertEqual(self.refresh(self.item)[0]["net_io"], "R 123B / W 4B")
            self.assertNotIn(self.cid, STATS._PID_CACHE)
        (self.scope(self.cid) / "io.stat").unlink()
        self.assertEqual(self.refresh(self.item)[0]["net_io"], "-")
        self.assertIn(self.cid, STATS._PID_CACHE)

    def test_cold_cpu_shared_window_and_cache_gc(self) -> None:
        second = {"Id": "b" * 64, "State": "running"}
        a = self.scope(self.cid)
        b = self.scope(second["Id"])
        self.write(a / "cpu.stat", b"usage_usec 0\n")
        self.write(b / "cpu.stat", b"usage_usec 10000\n")
        self.write(a / "memory.current", b"3145728\n")
        self.write(a / "memory.max", b"16777216\n")

        def advance(delay: float) -> None:
            self.assertEqual(delay, 0.15)
            self.assertEqual(set(STATS._CPU_PREV), {self.cid, second["Id"]})
            self.write(a / "cpu.stat", b"usage_usec 75000\n")
            self.write(b / "cpu.stat", b"usage_usec 197500\n")

        self.sleep.side_effect = advance
        with patch.object(STATS.time, "monotonic", side_effect=[1, 1, 1.15, 1.15, 2.15, 2.15]):
            rows = self.refresh(self.item, second)
            self.assertEqual([r["cpu"] for r in rows], [50.0, 125.0])
            self.assertEqual((rows[0]["mem_mb"], rows[0]["mem_limit_mb"]), (3, 16))
            self.write(a / "cpu.stat", b"usage_usec 325000\n")
            self.assertEqual([r["cpu"] for r in self.refresh(self.item, second)], [25.0, 0.0])
        self.sleep.assert_called_once_with(0.15)
        self.assertEqual(self.resolve.call_count, 2)
        self.assertEqual(set(STATS._PID_CACHE), {self.cid, second["Id"]})

        self.item["State"] = "exited"
        row = self.refresh(self.item)[0]
        self.assertEqual((row["net_io"], row["cpu"]), ("-", 0.0))
        self.assertFalse(STATS._CPU_PREV)
        self.assertFalse(STATS._PID_CACHE)
        self.assertEqual(self.resolve.call_count, 2)

    def test_start_change_disappearing_pid_and_pause_invalidate_cache(self) -> None:
        self.refresh(self.item)
        self.item["StartedAt"] = "2026-01-01T00:00:00Z"
        self.refresh(self.item)
        self.assertEqual(self.resolve.call_count, 2)
        (self.proc / "42").rename(self.proc / "43")
        self.resolve.return_value = 43
        self.refresh(self.item)
        self.assertEqual(self.resolve.call_count, 3)
        self.refresh(dict(self.item, State="paused"))
        self.assertFalse(STATS._PID_CACHE)
        self.refresh(self.item)
        self.assertEqual(self.resolve.call_count, 4)
        self.refresh()
        self.assertFalse(STATS._PID_CACHE)

    def test_inspect_engine_request(self) -> None:
        sock_path = str(self.proc / "1/ns/net")
        with patch.object(STATS.socket, "AF_UNIX", 1, create=True), patch.object(STATS.socket, "socket") as factory:
            stream = factory.return_value.__enter__.return_value
            stream.recv.side_effect = [b"HTTP/1.0 200 OK\r\n\r\n", b'{"State":{"Pid":42}}', b""]
            self.assertEqual(STATS._inspect_pid(self.cid, sock_path), 42)
            stream.connect.assert_called_once_with(sock_path)
            stream.sendall.assert_called_once_with(
                f"GET /containers/{self.cid}/json HTTP/1.0\r\nHost: localhost\r\n\r\n".encode("ascii")
            )

    def test_byte_units(self) -> None:
        self.assertEqual([STATS._format_bytes(1024**i) for i in range(5)],
                         ["1B", "1.0K", "1.0M", "1.0G", "1.0T"])


if __name__ == "__main__":
    unittest.main()
