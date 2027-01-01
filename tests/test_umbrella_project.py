#!/usr/bin/env python3
"""Cross-project integrity, documentation and safety-boundary tests."""

from __future__ import annotations

import ast
import configparser
import hashlib
import http.client
import importlib.machinery
import importlib.util
import io
import json
import re
import struct
import subprocess
import tarfile
import tempfile
import threading
import unittest
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest import mock
from urllib.parse import unquote
import xml.etree.ElementTree as ET

ROOT = Path(__file__).resolve().parents[1]
KERNEL = ROOT / "kernel"
DOCKER = ROOT / "docker"
REMOTE_DESKTOP = ROOT / "remote-desktop"
USB_NETWORK = ROOT / "usb-network"
OPS = ROOT / "ops"
TEXT_SUFFIXES = {
    ".py", ".sh", ".service", ".conf", ".rules", ".json", ".xml",
    ".yml", ".yaml", ".md", ".patch", ".gitattributes", ".gitignore",
}
STANDARD_EXECUTABLE_ROOTS = ("/bin/", "/sbin/", "/usr/bin/", "/usr/sbin/")
GENERATED_MODEM_EXECUTABLES = {
    "/usr/local/sbin/sdx55-boot",
    "/usr/local/sbin/sdx55-qmi",
    "/usr/local/sbin/rmnetctl",
}


def load_module(name: str, path: Path):
    loader = importlib.machinery.SourceFileLoader(name, str(path))
    spec = importlib.util.spec_from_loader(name, loader)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


DASH = load_module("umbrella_dashboard", KERNEL / "overlay/usr/local/bin/munch-dashboard.py")
MODEM = load_module("umbrella_modem", KERNEL / "overlay/usr/local/sbin/munch-modem-daemon.py")
TFTP = load_module("umbrella_tftp", KERNEL / "overlay/usr/local/sbin/tqftpserv-v3")
FIRMWARE = load_module("umbrella_firmware", KERNEL / "scripts/pack_local_firmware.py")
INJECT = load_module("umbrella_inject", DOCKER / "scripts/inject_docker.py")
INJECT_RD = load_module("umbrella_inject_rd", REMOTE_DESKTOP / "scripts/inject_remote_desktop.py")
INJECT_USB = load_module("umbrella_inject_usb", USB_NETWORK / "scripts/inject_usb_network.py")
INJECT_OPS = load_module("umbrella_inject_ops", OPS / "scripts/inject_ops.py")


def project_text_files() -> list[Path]:
    files = []
    for path in ROOT.rglob("*"):
        if not path.is_file() or any(part in {".git", "__pycache__"} for part in path.parts):
            continue
        if path.relative_to(ROOT).parts[0] == "dashboard":
            continue
        if path.name in {".gitattributes", ".gitignore"} or path.suffix in TEXT_SUFFIXES or path.name == "tqftpserv-v3":
            files.append(path)
    return files


def project_documents() -> list[Path]:
    return [
        ROOT / "README.md",
        *sorted((ROOT / "docs").glob("*.md")),
        DOCKER / "README.md",
        REMOTE_DESKTOP / "README.md",
        USB_NETWORK / "README.md",
        OPS / "README.md",
        KERNEL / "README.md",
    ]


def add_tar_bytes(archive: tarfile.TarFile, name: str, data: bytes) -> None:
    info = tarfile.TarInfo(name)
    info.size = len(data)
    archive.addfile(info, io.BytesIO(data))


class TextAndDocumentIntegrityTests(unittest.TestCase):
    def test_text_encoding_lf_whitespace_and_final_newline(self) -> None:
        files = project_text_files()
        self.assertGreater(len(files), 200)
        for path in files:
            raw = path.read_bytes()
            rel = path.relative_to(ROOT)
            with self.subTest(path=rel):
                self.assertFalse(raw.startswith(b"\xef\xbb\xbf"), "UTF-8 BOM")
                self.assertNotIn(b"\r", raw, "CRLF/CR line ending")
                self.assertFalse(any(byte < 32 and byte not in (9, 10) for byte in raw), "illegal control byte")
                text = raw.decode("utf-8")
                self.assertTrue(raw.endswith(b"\n"), "missing final newline")
                if path.suffix != ".patch":
                    self.assertFalse(raw.endswith(b"\n\n"), "exactly one final newline")
                    trailing = [n for n, line in enumerate(text.splitlines(), 1) if line.endswith((" ", "\t"))]
                    self.assertEqual(trailing, [], "trailing whitespace")

    def test_python_json_xml_and_yaml_structure(self) -> None:
        for path in project_text_files():
            rel = path.relative_to(ROOT)
            text = path.read_text(encoding="utf-8")
            with self.subTest(path=rel):
                if path.suffix == ".py" or path.name == "tqftpserv-v3":
                    ast.parse(text, filename=str(path))
                elif path.suffix == ".json":
                    json.loads(text)
                elif path.suffix == ".xml":
                    ET.fromstring(text)
                elif path.suffix in {".yml", ".yaml"}:
                    self._check_yaml_structure(text)

    def _check_yaml_structure(self, text: str) -> None:
        block_indent = None
        for lineno, raw in enumerate(text.splitlines(), 1):
            self.assertNotIn("\t", raw, f"YAML tab at line {lineno}")
            if not raw.strip():
                continue
            indent = len(raw) - len(raw.lstrip(" "))
            if block_indent is not None:
                if indent > block_indent:
                    continue
                block_indent = None
            if raw.lstrip().startswith(("#", "---", "...")):
                continue
            self.assertEqual(indent % 2, 0, f"odd YAML indentation at line {lineno}")
            stripped = raw.strip()
            self.assertFalse(stripped.startswith(("!", "%")), f"YAML tags/directives require full parser: {lineno}")
            if stripped.startswith("-"):
                self.assertTrue(stripped == "-" or stripped.startswith("- "), f"invalid YAML list marker: {lineno}")
            if re.search(r"(?::|-)\s*[>|][+-]?\s*(?:#.*)?$", stripped):
                block_indent = indent

    def test_markdown_relative_links_and_code_fences(self) -> None:
        link_re = re.compile(r"(?<!!)\[[^]]+\]\(([^)]+)\)")
        for doc in project_documents():
            text = doc.read_text(encoding="utf-8")
            with self.subTest(document=doc.relative_to(ROOT)):
                self.assertEqual(text.count("```") % 2, 0, "unclosed code fence")
                in_fence = False
                previous_heading = 1
                table_width = None
                for line in text.splitlines():
                    if line.startswith("```"):
                        if in_fence:
                            self.assertEqual(line.strip(), "```")
                        else:
                            self.assertIn(
                                line.strip()[3:],
                                {"bash", "sh", "python", "json", "nft", "ini", "mermaid", "text"},
                            )
                        in_fence = not in_fence
                        continue
                    if in_fence:
                        continue
                    heading = re.match(r"^(#{1,6})\s+", line)
                    if heading:
                        level = len(heading.group(1))
                        self.assertLessEqual(level, previous_heading + 1, "heading level skipped")
                        previous_heading = level
                    if line.startswith("|"):
                        width = len(re.findall(r"(?<!\\)\|", line))
                        if table_width is None:
                            table_width = width
                        self.assertEqual(width, table_width, "misaligned Markdown table")
                    else:
                        table_width = None
                for match in link_re.finditer(text):
                    target = match.group(1).strip().strip("<>")
                    if not target or target.startswith(("http://", "https://", "mailto:", "#", "data:")):
                        continue
                    local = unquote(target.split("#", 1)[0].split("?", 1)[0])
                    if not local:
                        continue
                    self.assertTrue((doc.parent / local).resolve().exists(), f"broken link: {target}")

    def test_root_gitignore_protects_private_archive(self) -> None:
        ignored = (ROOT / ".gitignore").read_text(encoding="utf-8").splitlines()
        self.assertIn("AI_CONTEXT.md", ignored)
        check_ignore = subprocess.run(
            ["git", "check-ignore", "-q", "--", "AI_CONTEXT.md"], cwd=ROOT, check=False
        )
        tracked = subprocess.run(
            ["git", "ls-files", "--error-unmatch", "--", "AI_CONTEXT.md"],
            cwd=ROOT, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=False,
        )
        self.assertEqual(check_ignore.returncode, 0, "AI_CONTEXT.md is not ignored by Git")
        self.assertNotEqual(tracked.returncode, 0, "AI_CONTEXT.md must never be tracked")

    def test_four_track_architecture_and_live_report(self) -> None:
        readme = (ROOT / "README.md").read_text(encoding="utf-8")
        architecture = (ROOT / "docs/ARCHITECTURE.md").read_text(encoding="utf-8")
        operations = (ROOT / "docs/OPERATIONS_AND_TROUBLESHOOTING.md").read_text(encoding="utf-8")
        report = (ROOT / "docs/LIVE_ACCEPTANCE_REPORT.md").read_text(encoding="utf-8")
        for text, required in (
            (readme, (
                "usb-network/", "ops/", "munch_deploy.py", "sync_google_tasks.py",
                "munch-usb-ctl", "munch-health-doctor",
            )),
            (architecture, (
                "munch-charge-guard", "VSYS", "munch-desktop-ctl", "waybar", "net_io",
                "/proc/<pid>/net/dev", "MUNCH_WEBHOOK_FORMAT", "b393de8",
                "munch-browser", "munch_gtasks.py", "WINNCM", "munch-usb-daemon.py",
                "munch_deploy.py", "munch-health-doctor",
            )),
            (operations, (
                "路径 A：文件级更新 `/boot`", "路径 B：Fastboot 整刷 `super`",
                "会清空旧 `/boot/autoinst/`", "munch-desktop-ctl status --json",
                "CHARGE_RESUME_PCT", "munch-usb-ctl tethering", "sync_google_tasks.py",
                "munch-health-doctor",
            )),
            (report, (
                "7.4.0+", "cgroup_no_v1=all", "29.10.2", "munch-charge-guard.service",
                "munch-desktop-ctl status --json", "sms == []", "172.16.42.1:5900",
            )),
        ):
            for marker in required:
                self.assertIn(marker, text)

    def test_public_docs_have_no_live_secrets_or_sms_payload(self) -> None:
        documents = [ROOT / "README.md", *sorted((ROOT / "docs").glob("*.md"))]
        for doc in documents:
            text = doc.read_text(encoding="utf-8")
            with self.subTest(document=doc.relative_to(ROOT)):
                self.assertNotRegex(text, r"-----BEGIN (?:[A-Z]+ )?PRIVATE KEY-----")
                self.assertNotIn("cdf3980360eaa312", text, "live VNC password leaked")
                self.assertNotRegex(text, r"Bearer\s+(?!token\b)[A-Za-z0-9._~+/=-]{8,}")
                self.assertNotRegex(text, r"(?<!\d)1[3-9]\d{9}(?!\d)", "possible SIM/phone number")
        report = (ROOT / "docs/LIVE_ACCEPTANCE_REPORT.md").read_text(encoding="utf-8")
        self.assertNotRegex(report, r'"(?:from|text)"\s*:', "raw SMS entry leaked")


class PatchAndSystemdTests(unittest.TestCase):
    def test_patch_sets_headers_bodies_and_document_index(self) -> None:
        expected = {"device": 124, "cachy": 19, "mglru": 33}
        architecture = (ROOT / "docs/ARCHITECTURE.md").read_text(encoding="utf-8")
        numbers = []
        for group, count in expected.items():
            patches = sorted((KERNEL / "patches" / group).glob("*.patch"))
            self.assertEqual(len(patches), count)
            for patch in patches:
                text = patch.read_text(encoding="utf-8")
                with self.subTest(patch=patch.name):
                    match = re.match(r"^(\d{4})-", patch.name)
                    self.assertIsNotNone(match)
                    numbers.append(int(match.group(1)))
                    self.assertRegex(text, r"(?m)^From [0-9a-f]{40} ")
                    self.assertRegex(text, r"(?m)^From: .+")
                    self.assertRegex(text, r"(?m)^Subject: \[PATCH[^]]*\] .+")
                    self.assertIn("\n---\n", text)
                    self.assertIn("\ndiff --git ", text)
                    self.assertEqual(architecture.count(patch.name), 1)
        self.assertEqual(len(numbers), len(set(numbers)))
        self.assertEqual(sorted(numbers), sorted(set(range(1, 178)) - {27}))

    def test_systemd_units_sections_executables_and_hardening(self) -> None:
        overlay = KERNEL / "overlay"
        units = sorted((overlay / "etc/systemd/system").rglob("*"))
        units = [p for p in units if p.is_file() and p.suffix in {".service", ".conf"}]
        self.assertGreaterEqual(len(units), 15)
        for path in units:
            parser = configparser.RawConfigParser(strict=False)
            parser.optionxform = str
            parser.read_string(path.read_text(encoding="utf-8"))
            with self.subTest(unit=path.relative_to(overlay)):
                self.assertIn("Service", parser)
                if path.suffix == ".service":
                    self.assertIn("Unit", parser)
                    self.assertIn("ExecStart", parser["Service"])
                text = path.read_text(encoding="utf-8")
                for executable in re.findall(r"/usr/local/(?:bin|sbin)/[A-Za-z0-9_.+-]+", text):
                    self.assertTrue(
                        (overlay / executable.lstrip("/")).is_file() or executable in GENERATED_MODEM_EXECUTABLES,
                        executable,
                    )
                for key in ("ExecStart", "ExecStartPre", "ExecStop", "ExecStopPost"):
                    for value in parser["Service"].get(key, "").splitlines():
                        command = value.strip().lstrip("+-!:@")
                        if command:
                            self.assertTrue(command.startswith(STANDARD_EXECUTABLE_ROOTS + ("/usr/local/",)), command)

        for name in ("munch-dashboard.service", "munch-docker-stats.service"):
            text = (overlay / "etc/systemd/system" / name).read_text(encoding="utf-8")
            for directive in ("NoNewPrivileges=yes", "ProtectSystem=strict", "ProtectHome=yes", "PrivateTmp=yes"):
                self.assertIn(directive, text)

    def test_network_and_storage_safety_invariants(self) -> None:
        nft = (KERNEL / "overlay/etc/nftables.conf").read_text(encoding="utf-8")
        self.assertNotIn("flush ruleset", nft)
        self.assertEqual(nft.count("policy drop;"), 2)
        self.assertIn("tcp option maxseg size set rt mtu", nft)
        self.assertNotRegex(nft, r'(?m)^\s*iifname "rmnet_data0".*accept')
        fstab = (KERNEL / "overlay/etc/fstab").read_text(encoding="utf-8")
        self.assertNotIn("discard", fstab)
        self.assertIn("fast_commit", (KERNEL / "scripts/build_rootfs.sh").read_text(encoding="utf-8"))
        self.assertIn("fstrim.timer", (KERNEL / "scripts/build_rootfs.sh").read_text(encoding="utf-8"))


class DockerInjectionTests(unittest.TestCase):
    def _digest_tree(self, root: Path) -> dict[str, str]:
        return {
            str(path.relative_to(root)): hashlib.sha256(path.read_bytes()).hexdigest()
            for path in root.rglob("*") if path.is_file()
        }

    def test_all_apt_sources_registry_dedup_and_idempotency(self) -> None:
        mirrors = ["https://one.example", "https://two.example", "https://one.example"]
        for apt_mirror in ("official", "tuna", "aliyun", "ustc", "https://apt.example/debian"):
            with self.subTest(apt_mirror=apt_mirror), tempfile.TemporaryDirectory() as td:
                out = Path(td) / "overlay"
                INJECT.inject_overlay(out, apt_mirror=apt_mirror, registry_mirrors=mirrors)
                first = self._digest_tree(out)
                INJECT.inject_overlay(out, apt_mirror=apt_mirror, registry_mirrors=mirrors)
                self.assertEqual(self._digest_tree(out), first)
                raw = (out / "etc/docker/daemon.json").read_bytes()
                self.assertNotIn(b"\r", raw)
                self.assertTrue(raw.endswith(b"\n"))
                cfg = json.loads(raw)
                self.assertEqual(cfg["registry-mirrors"], mirrors[:2])
                self.assertEqual(raw.decode(), json.dumps(cfg, indent=2, ensure_ascii=False) + "\n")
                env = out / "etc/default/munch-docker"
                self.assertEqual(env.exists(), apt_mirror != "official")

    def test_invalid_mirrors_do_not_modify_existing_target(self) -> None:
        for invalid in ("http://apt.example", "ftp://apt.example", "unknown"):
            with self.subTest(invalid=invalid):
                self.assertRaises(ValueError, INJECT.validate_mirror, invalid)
        with tempfile.TemporaryDirectory() as td:
            out = Path(td)
            marker = out / "keep.txt"
            marker.write_text("keep\n", encoding="utf-8")
            with self.assertRaises(ValueError):
                INJECT.inject_overlay(out, registry_mirrors=["http://insecure.example"])
            self.assertEqual(marker.read_text(encoding="utf-8"), "keep\n")
            self.assertEqual(list(out.iterdir()), [marker])

    def test_workstation_usb_and_ops_injectors_are_idempotent_and_lf(self) -> None:
        for name, fn in (
            ("remote-desktop", INJECT_RD.inject_overlay),
            ("usb-network", INJECT_USB.inject_overlay),
            ("ops", INJECT_OPS.inject_overlay),
        ):
            with self.subTest(injector=name), tempfile.TemporaryDirectory() as td:
                out = Path(td) / "overlay"
                fn(out)
                first = self._digest_tree(out)
                self.assertTrue(first)
                fn(out)
                self.assertEqual(self._digest_tree(out), first)
                for path in out.rglob("*"):
                    if path.is_file():
                        self.assertNotIn(b"\r", path.read_bytes(), str(path.relative_to(out)))


class RuntimeBoundaryTests(unittest.TestCase):
    def test_firmware_malformed_empty_and_traversal_inputs(self) -> None:
        for malformed in (b"", b"not an elf", b"\x7fELF\x01\x01"):
            with self.subTest(size=len(malformed)):
                with self.assertRaises((ValueError, struct.error, IndexError)):
                    FIRMWARE.squash_mdt_to_mbn(malformed, {})
        with tempfile.TemporaryDirectory() as td:
            empty = Path(td) / "empty.tar.gz"
            with tarfile.open(empty, "w:gz"):
                pass
            out = Path(td) / "out.tar.gz"
            self.assertEqual(FIRMWARE.build_firmware_overlay(empty, out), {})
            with self.assertRaises(RuntimeError):
                FIRMWARE.main([str(empty), str(out)])

            traversal = Path(td) / "traversal.tar.gz"
            with tarfile.open(traversal, "w:gz") as archive:
                add_tar_bytes(archive, "../../a650_zap.mdt", b"signed-local-data")
            summary = FIRMWARE.build_firmware_overlay(traversal, out)
            self.assertEqual(len(summary), 1)
            self.assertTrue(all(name.startswith("usr/lib/firmware/") and ".." not in Path(name).parts for name in summary))
            with tarfile.open(out) as archive:
                self.assertFalse(any(member.issym() or member.islnk() or member.name.startswith("/") for member in archive))

    def test_qmi_sms_and_tftp_malformed_inputs(self) -> None:
        self.assertIsNone(MODEM.qmi_unpack(b""))
        self.assertIsNone(MODEM.qmi_unpack(b"\x00" * 6))
        self.assertEqual(MODEM.parse_tlvs(b"\x01\xff\x00truncated"), {})
        self.assertIsNone(MODEM.parse_imsd_start_req({0x01: b"short"}))
        for pdu in (b"", b"\x00" * 10, b"\x00\xff\xff\xff"):
            self.assertIsNone(MODEM.decode_sms_pdu(pdu))
        self.assertEqual(MODEM.clamp_mtu(1279), 1400)
        self.assertEqual(MODEM.clamp_mtu(1501), 1400)
        for path in ("", "/", "../x", "/readonly/firmware/image/../../etc/passwd", "/readwrite//etc/passwd"):
            self.assertFalse(TFTP.sanitize_path(path), path)
        self.assertIsNone(TFTP.resolve_path("/etc/passwd"))
        base = b"\x00\x01/readonly/firmware/image/a\x00octet\x00"
        self.assertIsNone(TFTP.parse_rrq_wrq(base + b"blksize\x007\x00"))
        self.assertIsNone(TFTP.parse_rrq_wrq(base + f"rsize\x00{TFTP.MAX_RSIZE + 1}\x00".encode()))
        self.assertIsNone(TFTP.parse_rrq_wrq(base + b"wsize\x00not-a-number\x00"))

    def test_modem_atomic_inbox_and_status_snapshots(self) -> None:
        daemon = MODEM.ModemDaemon.__new__(MODEM.ModemDaemon)
        daemon._dash_gid = None
        daemon.inbox = [{"from": "10010", "text": "test", "time": "2026-01-01 00:00:00"}]
        daemon.seen_keys = {"a", "b"}
        daemon.configured_apn = "auto"
        daemon.v6_bearer = None
        with tempfile.TemporaryDirectory() as td:
            old = MODEM.INBOX_PATH, MODEM.STATE_PATH, MODEM.STATUS_JSON_PATH
            try:
                MODEM.INBOX_PATH = Path(td) / "inbox.json"
                MODEM.STATE_PATH = Path(td) / "state.json"
                MODEM.STATUS_JSON_PATH = Path(td) / "status.json"
                daemon._save_inbox()
                self.assertEqual(json.loads(MODEM.INBOX_PATH.read_text(encoding="utf-8")), daemon.inbox)
                self.assertEqual(sorted(json.loads(MODEM.STATE_PATH.read_text(encoding="utf-8"))), ["a", "b"])
                daemon._publish_status_json(
                    {"registered": True, "rat": "5G NR", "mcc": 460, "mnc": 0, "default_apn": "cmnet"}
                )
                self.assertEqual(json.loads(MODEM.STATUS_JSON_PATH.read_text(encoding="utf-8"))["apn"], "cmnet")
                self.assertEqual(list(Path(td).glob("*.tmp")), [])
            finally:
                MODEM.INBOX_PATH, MODEM.STATE_PATH, MODEM.STATUS_JSON_PATH = old

    def test_dashboard_rejects_bad_http_and_preserves_auth(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            old_custom, old_inbox = DASH.STATE_CUSTOM_JSON, DASH.SMS_INBOX
            server = None
            try:
                DASH.STATE_CUSTOM_JSON = Path(td) / "custom.json"
                DASH.SMS_INBOX = Path(td) / "inbox.json"
                guard = DASH.ScreenGuard(state_file=Path(td) / "state")
                collector = DASH.MetricsCollector()
                server = ThreadingHTTPServer(("127.0.0.1", 0), DASH.make_handler(guard, collector, lambda: "secret"))
                thread = threading.Thread(target=server.serve_forever, daemon=True)
                thread.start()
                port = server.server_address[1]

                def post(path: str, body: bytes, content_type: str = "application/json"):
                    connection = http.client.HTTPConnection("127.0.0.1", port, timeout=3)
                    connection.request(
                        "POST", path, body=body, headers={"Content-Type": content_type, "Connection": "close"}
                    )
                    response = connection.getresponse()
                    response.read()
                    connection.close()
                    return response.status

                self.assertEqual(post("/api/custom", b"[]"), 401)
                request = http.client.HTTPConnection("127.0.0.1", port, timeout=3)
                request.putrequest("POST", "/api/custom")
                request.putheader("Content-Type", "application/json")
                request.putheader("Content-Length", str(DASH.MAX_POST_BYTES + 1))
                request.putheader("Authorization", "Bearer secret")
                request.putheader("Connection", "close")
                request.endheaders()
                response = request.getresponse()
                self.assertEqual(response.status, 413)
                response.read()
                request.close()
                self.assertEqual(post("/api/custom", b"[]", "text/plain"), 415)
                self.assertEqual(post("/api/custom", b"{",), 400)
            finally:
                if server:
                    server.shutdown()
                    server.server_close()
                DASH.STATE_CUSTOM_JSON, DASH.SMS_INBOX = old_custom, old_inbox


if __name__ == "__main__":
    unittest.main()
