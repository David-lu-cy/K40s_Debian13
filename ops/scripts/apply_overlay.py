"""Device side of munch_deploy. Sent as source over the same SSH channel as the tar."""
from __future__ import annotations

import hashlib
import io
import os
import subprocess
import sys
import tarfile
import tempfile
from contextlib import ExitStack
from pathlib import Path, PurePosixPath

PROTECTED = frozenset({
    "/etc/munch-desktop/vnc-password",
    "/etc/munch-desktop/rsa_key.pem",
    "/etc/munch-desktop/tls_key.pem",
    "/etc/munch-desktop/tls_cert.pem",
    "/etc/munch-dashboard/token",
    "/var/lib/munch-dashboard/gtasks_auth.json",
    "/var/lib/munch-dashboard/gtasks_cache.json",
    "/etc/munch-usb/mac.env",
})
WEB = "usr/share/munch-dashboard/"
RELOAD = ("munch-control-helper", "munch-dashboard", "munch-kiosk", "munch-desktop", "munch-usb-dhcp")


def protected(name: str) -> bool:
    path = "/" + name.lstrip("/")
    return any(path == item or path.startswith(item + "/") or item.startswith(path + "/")
               for item in PROTECTED)


def validate(name: str, action: str) -> None:
    path = PurePosixPath(name)
    if (not name.startswith(("etc/", "usr/", "var/")) or path.as_posix() != name
            or ".." in path.parts or "\\" in name or protected(name)):
        raise ValueError(f"unsafe path: {name}")
    if action == "deploy-ui" and not name.startswith(WEB):
        raise ValueError("non-UI asset in UI deployment")
    if action == "deploy-services" and name.startswith(WEB):
        raise ValueError("UI asset in service deployment")


def check_credentials(root: Path) -> None:
    # Existing ExecStartPre hooks regenerate an empty credential or a half-pair.
    for key in PROTECTED:
        if not key.startswith(("/etc/munch-desktop/", "/etc/munch-dashboard/")):
            continue
        path = root / key[1:]
        if path.is_symlink() or (path.exists() and (not path.is_file() or not path.stat().st_size)):
            raise ValueError(f"repair credential before reload: {key}")
    desktop = root / "etc/munch-desktop"
    if (desktop / "tls_key.pem").exists() != (desktop / "tls_cert.pem").exists():
        raise ValueError("incomplete desktop TLS pair")


def check_boot(root: Path, release: str) -> None:
    for name in ("boot/EFI/BOOT/grub.cfg", "boot/boot/Image", f"usr/lib/modules/{release}/modules.dep"):
        file = root / name
        if not file.is_file() or file.stat().st_size == 0:
            raise ValueError(f"reboot blocked: missing or empty /{name}")


def install(root: Path, data: bytes, digest: str, action: str) -> int:
    """Stage on each destination filesystem, then rename. Roll back a failed rename."""
    if hashlib.sha256(data).hexdigest() != digest:
        raise ValueError("incomplete or corrupt transfer")
    pending = {}
    with ExitStack() as cleanup, tarfile.open(fileobj=io.BytesIO(data), mode="r:") as archive:
        for entry in archive:
            validate(entry.name, action)
            dest = root / entry.name
            if (dest in pending or not entry.isfile() or entry.mode not in (0o644, 0o755)
                    or dest.is_symlink() or (dest.exists() and not dest.is_file())):
                raise ValueError(f"unexpected tar entry: {entry.name}")
            for parent in dest.parents:
                if parent == root:
                    break
                if parent.is_symlink():
                    raise ValueError(f"linked parent: {parent}")
            dest.parent.mkdir(parents=True, exist_ok=True)
            stage = Path(cleanup.enter_context(tempfile.TemporaryDirectory(dir=dest.parent)))
            new = stage / "new"
            with archive.extractfile(entry) as source:
                new.write_bytes(source.read())
            new.chmod(entry.mode)
            old = None
            if dest.exists():
                old = stage / "old"
                os.link(dest, old)
            pending[dest] = new, old
        if not pending:
            raise ValueError("empty deployment")
        changes = []
        try:
            for dest, (new, old) in pending.items():
                os.replace(new, dest)
                changes.append((dest, old))
        except BaseException:
            for dest, old in reversed(changes):
                if old is None:
                    dest.unlink()
                else:
                    os.replace(old, dest)
            raise
    return len(pending)


def refresh(root: Path) -> None:
    def systemctl(*args, check=True):
        return subprocess.run(["/usr/bin/systemctl", *args], check=check, timeout=90)

    systemctl("daemon-reload")
    ctl = root / "usr/local/bin/munch-usb-ctl"
    if ctl.is_file():
        subprocess.run([str(ctl), "tune"], check=True, timeout=30)
    for unit in RELOAD:
        # Never pull an inactive USB DHCP service (and its Wanted gadget) into a job.
        if unit == "munch-usb-dhcp" and systemctl(
                "is-active", "--quiet", "munch-usb-dhcp.service", check=False).returncode:
            continue
        systemctl("try-reload-or-restart", unit + ".service")


def apply(root: Path, data: bytes, digest: str, action: str, reboot: bool) -> None:
    if action not in ("deploy-services", "deploy-ui", "deploy-all") or (action == "deploy-ui" and reboot):
        raise ValueError("invalid deployment")
    if reboot:
        check_boot(root, os.uname().release)
    if action != "deploy-ui":
        check_credentials(root)
    count = install(root, data, digest, action)
    print(f"Installed {count} files", flush=True)
    if action != "deploy-ui":
        refresh(root)
    if reboot:
        check_boot(root, os.uname().release)
        subprocess.run(["/usr/bin/systemctl", "--no-block", "reboot"], check=True)


if __name__ == "__main__":
    import fcntl

    digest, action, reboot = sys.argv[1:]
    with open("/run/munch-deploy.lock", "a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        apply(Path("/"), sys.stdin.buffer.read(), digest, action, reboot == "yes")
