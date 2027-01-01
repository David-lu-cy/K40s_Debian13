#!/usr/bin/env python3
"""Host CLI for K40S Debian 13. Only the explicit device commands open an SSH session."""
from __future__ import annotations

import argparse
import gzip
import hashlib
import io
import json
import os
import re
import shlex
import subprocess
import sys
import tarfile
import tempfile
import zlib
from contextlib import ExitStack
from pathlib import Path, PurePosixPath

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
if __package__:
    from . import apply_overlay as receiver
    from .inject_ops import overlay_files, read_asset
else:
    sys.path.insert(0, str(HERE))
    import apply_overlay as receiver
    from inject_ops import overlay_files, read_asset

PROJECTS = ("kernel", "docker", "remote-desktop", "usb-network", "ops")
FIRMWARE = ("usr/lib/firmware/qcom/sm8250/xiaomi/munch", "usr/lib/firmware/ath11k")
DEFAULT_OUT = (Path(r"G:\K40S-Firmware-Backup") if os.name == "nt" else
               Path.home() / "K40S-Firmware-Backup") / "munch-device-firmware-backup.tar.gz"
PYTHON = ("/usr/bin/python3", "-I", "-B")
DOCTOR = HERE.parent / "overlay/usr/local/bin/munch-health-doctor"


def ssh_command(host: str, key: Path | None, *command: str) -> list[str]:
    if not re.fullmatch(r"(?:[a-zA-Z0-9_][\w.-]*@)?[a-zA-Z0-9_:][a-zA-Z0-9_.:-]*", host):
        raise ValueError("expected [user@]hostname or IP")
    target = host if "@" in host else f"linux@{host}"
    argv = ["ssh", "-T", "-o", "BatchMode=yes", "-o", "StrictHostKeyChecking=yes",
            "-o", "ConnectTimeout=10"]
    if key:
        argv.extend(["-i", str(key.expanduser())])
    return [*argv, "--", target, shlex.join(("sudo", "-n", *command))]


def remote(args, *command: str, data=b"", stdout=None, timeout=600):
    return subprocess.run(ssh_command(args.host, args.ssh_key, *command),
                          input=data, stdout=stdout, check=True, timeout=timeout)


def verify_firmware(path: Path) -> str:
    """Check both gzip trailer and tar boundaries. Never extract the backup on the host."""
    found = set()
    seen = set()
    with gzip.open(path, "rb") as stream:
        with tarfile.open(fileobj=stream, mode="r:") as archive:
            for entry in archive:
                name = entry.name
                parts = PurePosixPath(name)
                tree = next((t for t in FIRMWARE if name == t or name.startswith(t + "/")), None)
                if (not tree or name in seen or "\\" in name or parts.as_posix() != name
                        or ".." in parts.parts or not (entry.isfile() or entry.isdir())
                        or (name == tree and not entry.isdir())):
                    raise ValueError(f"unexpected firmware entry: {name}")
                seen.add(name)
                if entry.isfile() and entry.size:
                    found.add(tree)
            stream.seek(archive.offset)
            if stream.read(1024) != bytes(1024):
                raise ValueError("incomplete tar end marker")
            while chunk := stream.read(1024 * 1024):
                if any(chunk):
                    raise ValueError("unexpected trailing tar data")
    if found != set(FIRMWARE):
        raise ValueError("both firmware trees must contain non-empty files")
    with path.open("rb") as stream:
        digest = hashlib.sha256()
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
        return digest.hexdigest()


def backup(args, root: Path = ROOT) -> str:
    out = args.out.expanduser().resolve()
    if out.is_relative_to(root.resolve()) or not out.name.endswith(".tar.gz"):
        raise ValueError("use a .tar.gz path outside the repository")
    out.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=out.parent, delete=False) as tmp:
        temp = Path(tmp.name)
        try:
            remote(args, "/usr/bin/tar", "-C", "/", "--dereference", "--hard-dereference",
                   "-czf", "-", *FIRMWARE, stdout=tmp, timeout=1800)
            tmp.close()
            digest = verify_firmware(temp)
            os.replace(temp, out)
        finally:
            tmp.close()
            temp.unlink(missing_ok=True)
    return digest


def build_ui(args, root: Path, staging: Path) -> Path:
    overlay = staging / "ui"
    cmd = [sys.executable, "-B", str(root / "dashboard/scripts/build_dashboard.py"),
           "--out", str(staging / "dashboard.html"), "--inject-overlay", str(overlay),
           "--private-url", ""]
    if args.we_pkg:
        cmd.extend(["--we-pkg", str(args.we_pkg)])
    elif args.wallpaper:
        cmd.extend(["--wallpaper", str(args.wallpaper)])
    subprocess.run(cmd, check=True, timeout=120)
    if not (overlay / receiver.WEB / "index.html").stat().st_size:
        raise ValueError("dashboard builder produced an empty page")
    return overlay


def pack(layers: list[Path], action: str, ui: Path | None = None) -> bytes:
    selected = {}
    for layer in layers:
        for name, path in overlay_files(layer):
            if receiver.protected(name) or name.startswith(receiver.WEB):
                continue
            receiver.validate(name, action)
            selected[name] = path
    if ui is not None:
        for name, path in overlay_files(ui):
            receiver.validate(name, "deploy-ui")
            selected[name] = path
    if not selected:
        raise ValueError("no files selected")
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w") as archive:
        # Publish the HTML after its wallpaper.
        for name in sorted(selected, key=lambda n: (n == receiver.WEB + "index.html", n)):
            data, mode = read_asset(selected[name], name)
            info = tarfile.TarInfo(name)
            info.size, info.mode = len(data), mode
            archive.addfile(info, io.BytesIO(data))
    return buffer.getvalue()


def deploy(args, root: Path = ROOT) -> None:
    layers = []
    if args.action != "deploy-ui":
        for project in PROJECTS:
            layer = root / project / "overlay"
            if project == "usb-network" and not layer.exists():
                continue
            layers.append(layer)
    with ExitStack() as stack:
        ui = None
        if args.action != "deploy-services":
            ui = build_ui(args, root, Path(stack.enter_context(tempfile.TemporaryDirectory())))
        data = pack(layers, args.action, ui)
    script = (HERE / "apply_overlay.py").read_text(encoding="utf-8")
    remote(args, *PYTHON, "-c", script, hashlib.sha256(data).hexdigest(), args.action,
           "yes" if args.reboot else "no", data=data)


def status(args) -> None:
    # Works before the device has an ops overlay. No persistent copy of the probe.
    result = remote(args, *PYTHON, "-", "check", "--json", data=DOCTOR.read_bytes(),
                    stdout=subprocess.PIPE, timeout=90)
    report = json.loads(result.stdout)
    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return
    print(f"Health {report['score']}/100")
    for key, value in report["system"].items():
        print(key, json.dumps(value, ensure_ascii=False))
    for key, group in report["checks"].items():
        print(key, "OK" if group["ok"] else "WARN", json.dumps(group["metrics"], ensure_ascii=False))
        for tip in group["advice"]:
            print("  -", tip)


def parse_args(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--self-test", action="store_true")
    commands = parser.add_subparsers(dest="action")
    for name in ("status", "backup-firmware", "deploy-ui", "deploy-services", "deploy-all"):
        cmd = commands.add_parser(name)
        cmd.add_argument("--host", default="172.16.42.1", help="[user@]host (default user linux)")
        cmd.add_argument("--ssh-key", type=Path)
        if name == "status":
            cmd.add_argument("--json", action="store_true")
        if name == "backup-firmware":
            cmd.add_argument("--out", type=Path, default=DEFAULT_OUT)
        if name in ("deploy-ui", "deploy-all"):
            group = cmd.add_mutually_exclusive_group()
            group.add_argument("--we-pkg", type=Path)
            group.add_argument("--wallpaper", type=Path)
        if name in ("deploy-services", "deploy-all"):
            cmd.add_argument("--reboot", action="store_true")
        else:
            cmd.set_defaults(reboot=False)
    args = parser.parse_args(argv)
    if bool(args.action) == args.self_test:
        parser.error("choose a command or --self-test")
    return args


def self_test() -> None:
    from unittest.mock import patch

    with tempfile.TemporaryDirectory() as td, patch.object(subprocess, "run") as run:
        root = Path(td) / "repo"
        for project in PROJECTS:
            layer = root / project / "overlay"
            exe = layer / "usr/local/bin/probe"
            exe.parent.mkdir(parents=True)
            exe.write_bytes(project.encode() + b"\r\n")
        for name in receiver.PROTECTED:
            path = layer / name[1:]
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(b"must never ship")
        deploy(parse_args(["deploy-services", "--ssh-key", "private key"]), root)
        cmd = run.call_args.args[0]
        assert cmd[-2] == "linux@172.16.42.1" and "private key" in cmd
        assert shlex.split(cmd[-1])[-2:] == ["deploy-services", "no"]
        data = run.call_args.kwargs["input"]
        with tarfile.open(fileobj=io.BytesIO(data)) as archive:
            assert archive.getnames() == ["usr/local/bin/probe"]
            assert archive.getmembers()[0].mode == 0o755
            assert archive.extractfile(archive.getmembers()[0]).read() == b"ops\n"

        def mock_tar(*args, stdout, **kwargs):
            with tarfile.open(fileobj=stdout, mode="w:gz") as tar:
                for tree in FIRMWARE:
                    info = tarfile.TarInfo(tree + "/fw.bin")
                    info.size = 3
                    tar.addfile(info, io.BytesIO(b"abc"))

        run.side_effect = mock_tar
        dst = Path(td) / "fw.tar.gz"
        digest = backup(parse_args(["backup-firmware", "--out", str(dst)]), root)
        assert digest == hashlib.sha256(dst.read_bytes()).hexdigest()
        dst.write_bytes(dst.read_bytes()[:-5])
        try:
            verify_firmware(dst)
        except (EOFError, OSError, tarfile.TarError):
            pass
        else:
            raise AssertionError("accepted a truncated backup")
    print("munch_deploy self-test: PASS")


def main(argv=None) -> int:
    args = parse_args(argv)
    if args.self_test:
        self_test()
    elif args.action == "status":
        status(args)
    elif args.action == "backup-firmware":
        print(f"SHA256 {backup(args)}  {args.out}")
    else:
        deploy(args)
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except subprocess.CalledProcessError as exc:
        sys.exit(f"{exc.cmd[0]} failed (exit {exc.returncode})")
    except subprocess.TimeoutExpired:
        sys.exit("operation timed out, check device state before retrying")
    except (EOFError, OSError, ValueError, tarfile.TarError, zlib.error) as exc:
        sys.exit(f"munch_deploy: {exc}")
