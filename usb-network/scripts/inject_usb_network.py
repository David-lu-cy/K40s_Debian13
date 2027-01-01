#!/usr/bin/env python3
"""Install the K40S USB overlay without overwriting local MACs or runtime state."""
import argparse
import os
from pathlib import Path
import tempfile

OVERLAY = Path(__file__).resolve().parents[1] / "overlay"
FILES = {
    "usr/local/bin/munch-usb-ctl": 0o755,
    "usr/local/sbin/munch-usb-gadget.sh": 0o755,
    "usr/local/sbin/munch-usb-daemon.py": 0o755,
    "etc/systemd/system/munch-usb-gadget.service": 0o644,
    "etc/systemd/system/munch-usb-dhcp.service": 0o644,
    "etc/udev/rules.d/90-munch-usb-gadget.rules": 0o644,
}


def inject_overlay(target_overlay: Path) -> list[Path]:
    target = target_overlay.resolve()
    pending = {}
    for rel, mode in FILES.items():
        dest = target / rel
        if dest.is_symlink() or target not in dest.resolve().parents:
            raise ValueError(f"Unsafe overlay path: {dest}")
        data = (OVERLAY / rel).read_bytes().replace(b"\r\n", b"\n").replace(b"\r", b"\n")
        pending[dest] = data, mode
    for dest, (data, mode) in pending.items():
        dest.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(dir=dest.parent, delete=False) as stream:
            tmp = Path(stream.name)
            stream.write(data)
        try:
            tmp.chmod(mode)
            tmp.replace(dest)
        finally:
            tmp.unlink(missing_ok=True)
    return list(pending)


def self_test():
    with tempfile.TemporaryDirectory() as directory:
        target = Path(directory).resolve()
        first = inject_overlay(target)
        assert len(first) == len(FILES)
        assert first == inject_overlay(target)
        for path in first:
            rel = path.relative_to(target).as_posix()
            assert b"\r" not in path.read_bytes(), rel
            if os.name == "posix":
                assert path.stat().st_mode & 0o777 == FILES[rel], rel
    print("inject_usb_network self-test: PASS")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    action = parser.add_mutually_exclusive_group(required=True)
    action.add_argument("--inject-overlay", type=Path, metavar="TARGET")
    action.add_argument("--self-test", action="store_true")
    args = parser.parse_args()
    if args.self_test:
        self_test()
    else:
        paths = inject_overlay(args.inject_overlay)
        print(f"Injected {len(paths)} USB network files into {args.inject_overlay}")


if __name__ == "__main__":
    main()
