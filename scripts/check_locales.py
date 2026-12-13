"""CI guard: every stable id must have both zh-CN and en copy."""
from __future__ import annotations

import json
import sys
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
ERRORS: list[str] = []


def keys_of(path: Path) -> set[str]:
    if path.suffix == ".json":
        data = json.loads(path.read_text(encoding="utf-8"))
    else:
        data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    return set(data.keys())


def check_pair(base: Path, label: str) -> None:
    zh = base / "zh-CN.yaml"
    en = base / "en.yaml"
    if not zh.exists() or not en.exists():
        ERRORS.append(f"{label}: missing zh-CN.yaml or en.yaml")
        return
    missing_en = keys_of(zh) - keys_of(en)
    missing_zh = keys_of(en) - keys_of(zh)
    if missing_en:
        ERRORS.append(f"{label}: missing en keys {sorted(missing_en)}")
    if missing_zh:
        ERRORS.append(f"{label}: missing zh-CN keys {sorted(missing_zh)}")


def main() -> int:
    for kind in ("roles", "playbooks"):
        for pack in sorted((ROOT / "packs" / kind).iterdir()):
            if pack.is_dir():
                check_pair(pack / "locales", f"{kind}/{pack.name}")

    ui = ROOT / "apps" / "web" / "src" / "locales"
    zh_keys = keys_of(ui / "zh-CN.json")
    en_keys = keys_of(ui / "en.json")
    if zh_keys - en_keys:
        ERRORS.append(f"ui: missing en keys {sorted(zh_keys - en_keys)}")
    if en_keys - zh_keys:
        ERRORS.append(f"ui: missing zh-CN keys {sorted(en_keys - zh_keys)}")

    if ERRORS:
        print("Locale check FAILED:")
        for error in ERRORS:
            print(f"  - {error}")
        return 1
    print("Locale check OK: zh-CN/en key parity verified.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
