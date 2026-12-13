import json
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]


def _keys(path: Path) -> set[str]:
    if path.suffix == ".json":
        return set(json.loads(path.read_text(encoding="utf-8")))
    return set(yaml.safe_load(path.read_text(encoding="utf-8")) or {})


def test_all_role_and_playbook_locales_have_key_parity():
    for kind in ("roles", "playbooks"):
        for folder in (ROOT / "packs" / kind).iterdir():
            if not folder.is_dir():
                continue
            zh = folder / "locales" / "zh-CN.yaml"
            en = folder / "locales" / "en.yaml"
            assert zh.exists() and en.exists(), f"missing locale for {folder.name}"
            assert _keys(zh) == _keys(en), f"locale key mismatch in {kind}/{folder.name}"


def test_ui_locales_have_key_parity():
    ui = ROOT / "apps" / "web" / "src" / "locales"
    assert _keys(ui / "zh-CN.json") == _keys(ui / "en.json")
