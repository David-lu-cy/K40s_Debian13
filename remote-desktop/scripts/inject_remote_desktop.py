#!/usr/bin/env python3
"""Copy only managed desktop defaults. Never distribute generated credentials."""
import argparse
import os
from pathlib import Path
import tempfile

OVERLAY = Path(__file__).resolve().parents[1] / "overlay"
FILES = {
    "etc/systemd/system/munch-desktop.service": 0o644,
    "etc/munch-desktop/labwc/rc.xml": 0o644,
    "etc/munch-desktop/labwc/menu.xml": 0o644,
    "etc/munch-desktop/labwc/autostart": 0o755,
    "etc/munch-desktop/skel/fontconfig/fonts.conf": 0o644,
    "etc/munch-desktop/skel/gtk-3.0/settings.ini": 0o644,
    "etc/munch-desktop/skel/gtk-4.0/settings.ini": 0o644,
    "etc/munch-desktop/skel/foot/foot.ini": 0o644,
    "etc/munch-desktop/skel/fuzzel/fuzzel.ini": 0o644,
    "etc/munch-desktop/waybar/config.jsonc": 0o644,
    "etc/munch-desktop/waybar/style.css": 0o644,
    "usr/local/sbin/munch-desktop-launch.sh": 0o755,
    "usr/local/sbin/munch-desktop-bar.py": 0o755,
    "usr/local/bin/munch-desktop-ctl": 0o755,
    "usr/local/bin/munch-browser": 0o755,
    "usr/share/themes/Munch-Dark/openbox-3/themerc": 0o644,
}


def inject_overlay(target_overlay: Path) -> list[Path]:
    target = target_overlay.resolve()
    written = []
    for rel, mode in FILES.items():
        dest = target / rel
        if dest.is_symlink() or target not in dest.resolve().parents:
            raise ValueError(f"Unsafe overlay path: {dest}")
        data = (OVERLAY / rel).read_bytes().replace(b"\r\n", b"\n").replace(b"\r", b"\n")
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(data)
        dest.chmod(mode)
        written.append(dest)
    return written


def _self_test():
    with tempfile.TemporaryDirectory() as directory:
        target = Path(directory).resolve()
        written = inject_overlay(target)
        assert len(written) == len(FILES)
        for path in written:
            rel = path.relative_to(target).as_posix()
            assert path.read_bytes() == (OVERLAY / rel).read_bytes(), rel
            assert b"\r" not in path.read_bytes(), rel
            if os.name == "posix":
                assert path.stat().st_mode & 0o777 == FILES[rel], rel
    print("inject_remote_desktop self-test: PASS")
    return 0


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    args = parser.add_mutually_exclusive_group(required=True)
    args.add_argument("--inject-overlay", type=Path, metavar="TARGET")
    args.add_argument("--self-test", action="store_true")
    options = parser.parse_args()
    if options.self_test:
        return _self_test()
    written = inject_overlay(options.inject_overlay)
    print(f"Injected {len(written)} desktop files into {options.inject_overlay}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
