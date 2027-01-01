#!/usr/bin/env python3
"""Copy the independent ops overlay into a rootfs staging directory."""
from __future__ import annotations

import argparse
import os
import tempfile
from pathlib import Path

OVERLAY = Path(__file__).resolve().parents[1] / "overlay"
BINARY = {".jpg", ".jpeg", ".png", ".webp", ".ico", ".gif", ".woff", ".woff2", ".gz", ".bin"}


def linked(path: Path) -> bool:
    return path.is_symlink() or getattr(path, "is_junction", lambda: False)()


def overlay_files(source: Path):
    """Yield regular files with reproducible modes, independent of Git's Windows checkout."""
    if linked(source) or not source.is_dir():
        raise ValueError(f"missing or linked overlay: {source}")
    for path in sorted(source.rglob("*")):
        rel = path.relative_to(source)
        if "__pycache__" in rel.parts or path.suffix in (".pyc", ".pyo") or ".git" in rel.parts:
            continue
        if linked(path):
            raise ValueError(f"linked source: {path}")
        if path.is_dir():
            continue
        if not path.is_file() or "\\" in rel.as_posix():
            raise ValueError(f"invalid overlay file: {path}")
        yield rel.as_posix(), path


def read_asset(path: Path, name: str) -> tuple[bytes, int]:
    data = path.read_bytes()
    if path.suffix.lower() not in BINARY and b"\0" not in data:
        data = data.decode("utf-8-sig").replace("\r\n", "\n").replace("\r", "\n").encode()
        if data and not data.endswith(b"\n"):
            data += b"\n"
    executable = name.startswith(("usr/local/bin/", "usr/local/sbin/")) or data.startswith(b"#!")
    # Some nftables configs carry a shebang but are read as configuration.
    if name.startswith("etc/") and path.name != "autostart":
        executable = False
    return data, 0o755 if executable else 0o644


def inject_overlay(target: Path, source: Path = OVERLAY) -> int:
    target = Path(target).absolute()
    if linked(target):
        raise ValueError("linked overlay target")
    count = 0
    for name, path in overlay_files(source):
        data, mode = read_asset(path, name)
        dest = target / name
        parent = target
        for part in Path(name).parts[:-1]:
            parent /= part
            if linked(parent):
                raise ValueError(f"linked destination directory: {parent}")
        dest.parent.mkdir(parents=True, exist_ok=True)
        if linked(dest):
            raise ValueError(f"linked destination: {dest}")
        if (dest.is_file() and dest.read_bytes() == data
                and (os.name != "posix" or dest.stat().st_mode & 0o777 == mode)):
            continue
        with tempfile.NamedTemporaryFile(dir=dest.parent, delete=False) as tmp:
            temp = Path(tmp.name)
            try:
                tmp.write(data)
                tmp.close()
                temp.chmod(mode)
                os.replace(temp, dest)
            finally:
                temp.unlink(missing_ok=True)
        count += 1
    return count


def self_test() -> None:
    with tempfile.TemporaryDirectory() as td:
        target = Path(td) / "overlay"
        assert inject_overlay(target) >= 4
        assert inject_overlay(target) == 0
        assert all(b"\r" not in file.read_bytes() for _, file in overlay_files(target))
    print("inject_ops self-test: PASS")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    actions = parser.add_mutually_exclusive_group(required=True)
    actions.add_argument("--inject-overlay", type=Path, metavar="DIR")
    actions.add_argument("--self-test", action="store_true")
    args = parser.parse_args()
    if args.self_test:
        self_test()
    else:
        print(f"Updated {inject_overlay(args.inject_overlay)} files in {args.inject_overlay}")


if __name__ == "__main__":
    main()
