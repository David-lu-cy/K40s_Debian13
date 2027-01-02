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
from datetime import datetime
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
DEFAULT_USER_OUT = Path(r"G:\K40S-Backups") if os.name == "nt" else Path.home() / "K40S-Backups"
USER_PATHS = ("var/lib/munch-dashboard", "var/lib/munch-modem/inbox.json", "home/linux", "etc")
USER_EXCLUDES = ("var/lib/docker", "var/lib/docker/*", "var/log/journal", "var/log/journal/*",
                 "var/cache", "var/cache/*", "home/linux/.cache", "home/linux/.cache/*")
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


RESTORE = """# K40S 用户数据恢复

先在归档所在目录运行 `sha256sum -c SHA256SUMS`，再运行 `tar -tzf user-data.tar.gz` 和（存在时）`tar -tzf docker-volumes.tar.gz` 检查内容。归档含 OAuth 凭据、短信、SSH/VNC 密钥等敏感数据，只能私有保存。

建议先解包到新的暂存目录，核对文件、属主和符号链接，再按路径恢复。直接恢复全部用户数据会覆盖同名文件：

```bash
sudo tar -xzf user-data.tar.gz -C /
```

恢复前停止会写入这些数据的服务，恢复后核对属主、权限并启动服务，不要直接覆盖正在写入的 Google Tasks 队列或短信收件箱。

`docker-volumes.json` 列出备份时的命名卷。卷归档路径为 `var/lib/docker/volumes/<卷名>/_data`；恢复前先停止相关容器和 Docker，并另行保存现有卷：

```bash
sudo systemctl stop docker.socket docker.service containerd.service
sudo tar -xzf docker-volumes.tar.gz -C /
sudo systemctl start containerd.service docker.service
```

运行中卷的备份是崩溃一致性时间点，不是数据库事务快照。数据库恢复前先按其自身文档校验；需要事务一致性时，应使用应用导出或短暂停止相关容器后重新备份。
"""


def verify_user_archive(path: Path) -> list[str]:
    names = []
    with gzip.open(path, "rb") as stream:
        with tarfile.open(fileobj=stream, mode="r:") as archive:
            for entry in archive:
                name = entry.name
                parts = PurePosixPath(name)
                if (not name or name.startswith("/") or "\\" in name or ".." in parts.parts
                        or not (entry.isfile() or entry.isdir() or entry.issym() or entry.islnk())):
                    raise ValueError(f"unexpected user backup entry: {name}")
                names.append(name)
            stream.seek(archive.offset)
            if stream.read(1024) != bytes(1024):
                raise ValueError("incomplete tar end marker")
            while chunk := stream.read(1024 * 1024):
                if any(chunk):
                    raise ValueError("unexpected trailing tar data")
    if not names:
        raise ValueError("empty user backup")
    return names


def file_sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def receive_user_archive(args, output: Path, paths, excludes=()) -> None:
    with tempfile.NamedTemporaryFile(dir=output.parent, delete=False) as tmp:
        temp = Path(tmp.name)
        try:
            command = ["/usr/bin/tar", "-C", "/", "--numeric-owner"]
            command.extend(f"--exclude={name}" for name in excludes)
            command.extend(["-czf", "-", *paths])
            remote(args, *command, stdout=tmp, timeout=1800)
            tmp.close()
            verify_user_archive(temp)
            os.replace(temp, output)
        finally:
            tmp.close()
            temp.unlink(missing_ok=True)


def backup_user(args, root: Path = ROOT) -> Path:
    base = args.out.expanduser().resolve()
    if base.is_relative_to(root.resolve()):
        raise ValueError("use a backup directory outside the repository")
    out = base / datetime.now().strftime("%Y%m%d-%H%M%S")
    out.mkdir(parents=True, exist_ok=False)
    (out / "RESTORE.md").write_text(RESTORE, encoding="utf-8", newline="\n")
    volumes = []
    if not args.exclude_docker_volumes:
        raw = remote(args, "/usr/bin/docker", "volume", "ls", "-q",
                     stdout=subprocess.PIPE, timeout=60).stdout
        volumes = raw.decode("utf-8").splitlines()
        if any(not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_.-]*", name) for name in volumes):
            raise ValueError("unexpected Docker volume name")
        (out / "docker-volumes.json").write_text(
            json.dumps({"volumes": volumes}, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8", newline="\n")
    receive_user_archive(args, out / "user-data.tar.gz", USER_PATHS, USER_EXCLUDES)
    if volumes:
        paths = [f"var/lib/docker/volumes/{name}/_data" for name in volumes]
        receive_user_archive(args, out / "docker-volumes.tar.gz", paths)
    names = [path for path in out.iterdir() if path.name != "SHA256SUMS"]
    (out / "SHA256SUMS").write_text(
        "".join(f"{file_sha256(path)}  {path.name}\n" for path in sorted(names)),
        encoding="ascii", newline="\n")
    return out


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
    for name in ("status", "backup-firmware", "backup-user", "deploy-ui", "deploy-services", "deploy-all"):
        cmd = commands.add_parser(name)
        cmd.add_argument("--host", default="172.16.42.1", help="[user@]host (default user linux)")
        cmd.add_argument("--ssh-key", type=Path)
        if name == "status":
            cmd.add_argument("--json", action="store_true")
        if name == "backup-firmware":
            cmd.add_argument("--out", type=Path, default=DEFAULT_OUT)
        if name == "backup-user":
            cmd.add_argument("--out", type=Path, default=DEFAULT_USER_OUT,
                             help="base directory; a timestamped subdirectory is created")
            cmd.add_argument("--exclude-docker-volumes", action="store_true")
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
    elif args.action == "backup-user":
        print(f"User backup: {backup_user(args)}")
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
