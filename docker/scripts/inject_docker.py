#!/usr/bin/env python3
"""Host-side Docker CE optimization & overlay injector for Redmi K40S (munch) Debian 13."""

from __future__ import annotations

import argparse
import json
import shutil
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SRC_OVERLAY = ROOT / "overlay"
VALID_MIRRORS = {"official", "tuna", "aliyun", "ustc"}


def validate_mirror(spec: str) -> str:
    spec = spec.strip()
    if not spec or spec in VALID_MIRRORS or spec.startswith("https://"):
        return spec or "official"
    raise ValueError(f"Unsupported mirror '{spec}' (expected official|tuna|aliyun|ustc or https://...)")


def write_lf_bytes(dest: Path, text: str) -> None:
    dest.parent.mkdir(parents=True, exist_ok=True)
    normalized = text.replace("\r\n", "\n").replace("\r", "\n")
    dest.write_bytes(normalized.encode("utf-8"))


def inject_overlay(
    target_overlay: Path,
    apt_mirror: str = "official",
    registry_mirrors: list[str] | None = None,
    data_root: str = "",
) -> list[Path]:
    apt_mirror = validate_mirror(apt_mirror)
    reg_list = list(dict.fromkeys(u.strip() for u in (registry_mirrors or []) if u.strip()))
    for u in reg_list:
        if not u.startswith("https://"):
            raise ValueError(f"Registry mirror must use https:// (got '{u}')")

    written: list[Path] = []
    for src in sorted(SRC_OVERLAY.rglob("*")):
        if src.is_dir() or "__pycache__" in src.parts or src.suffix in {".pyc", ".pyo"}:
            continue
        rel = src.relative_to(SRC_OVERLAY)
        dst = target_overlay / rel
        dst.parent.mkdir(parents=True, exist_ok=True)
        raw = src.read_bytes().replace(b"\r\n", b"\n")
        dst.write_bytes(raw)
        written.append(dst)

    daemon_path = target_overlay / "etc" / "docker" / "daemon.json"
    cfg = json.loads(daemon_path.read_text(encoding="utf-8"))
    if reg_list:
        cfg["registry-mirrors"] = reg_list
    if data_root.strip():
        cfg["data-root"] = data_root.strip()
    write_lf_bytes(daemon_path, json.dumps(cfg, indent=2, ensure_ascii=False) + "\n")

    default_env = target_overlay / "etc" / "default" / "munch-docker"
    if apt_mirror and apt_mirror != "official":
        write_lf_bytes(default_env, f'DOCKER_APT_MIRROR="{apt_mirror}"\n')
        if default_env not in written:
            written.append(default_env)
    elif default_env.exists():
        default_env.unlink()

    return written


def _self_test() -> int:
    with tempfile.TemporaryDirectory() as td:
        out_dir = Path(td) / "overlay"
        files = inject_overlay(
            out_dir,
            apt_mirror="tuna",
            registry_mirrors=["https://mirror.example.com"],
        )
        assert len(files) >= 6, files
        for f in files:
            assert b"\r" not in f.read_bytes(), f"CRLF in {f}"
        cfg = json.loads((out_dir / "etc" / "docker" / "daemon.json").read_text(encoding="utf-8"))
        assert cfg["log-driver"] == "local"
        assert cfg["userland-proxy"] is False
        assert cfg["registry-mirrors"] == ["https://mirror.example.com"]
        env_txt = (out_dir / "etc" / "default" / "munch-docker").read_text(encoding="utf-8")
        assert 'DOCKER_APT_MIRROR="tuna"' in env_txt
    print("inject_docker self-test: PASS")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="Inject K40S Docker CE optimization overlay into kernel/overlay")
    parser.add_argument(
        "--inject-overlay",
        type=Path,
        help="Target Debian 13 overlay directory (e.g. kernel/overlay)",
    )
    parser.add_argument(
        "--apt-mirror",
        default="official",
        help="APT repo mirror for Docker CE: official (default) | tuna | aliyun | ustc | https://...",
    )
    parser.add_argument(
        "--registry-mirror",
        action="append",
        default=[],
        help="Optional HTTPS Docker Hub registry mirror to inject into daemon.json (repeatable)",
    )
    parser.add_argument(
        "--data-root",
        default="",
        help="Optional custom Docker data-root path (defaults to /var/lib/docker on UFS 3.1)",
    )
    parser.add_argument("--self-test", action="store_true", help="Run built-in unit assertions")
    args = parser.parse_args()

    if args.self_test:
        return _self_test()
    if not args.inject_overlay:
        parser.error("--inject-overlay is required unless --self-test is passed")

    written = inject_overlay(
        target_overlay=args.inject_overlay,
        apt_mirror=args.apt_mirror,
        registry_mirrors=args.registry_mirror,
        data_root=args.data_root,
    )
    print(f"Injected {len(written)} Docker CE overlay files -> {args.inject_overlay}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
