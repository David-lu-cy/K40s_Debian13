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


if __name__ == "__main__":
    unittest.main()
