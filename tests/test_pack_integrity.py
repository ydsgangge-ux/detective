import json
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]


def _load(path: Path) -> dict:
    return yaml.safe_load(path.read_text(encoding="utf-8")) or {}


def test_role_playbook_squad_and_method_references():
    roles = {p.parent.name: _load(p) for p in ROOT.glob("packs/roles/*/role.yaml")}
    playbooks = {p.parent.name: _load(p) for p in ROOT.glob("packs/playbooks/*/playbook.yaml")}
    squads = {p.stem: _load(p) for p in ROOT.glob("packs/squads/*.yaml")}
    methods = {p.stem for p in ROOT.glob("packs/methods/*.yaml")}

    for role_id, role in roles.items():
        if role.get("abstract"):
            continue
        parent = role.get("extends")
        assert not parent or parent in roles, f"{role_id} extends missing {parent}"
        assert (ROOT / "packs" / role["output_schema"]).exists(), f"{role_id} schema missing"
        for playbook_id in role.get("methods", {}).get("playbooks", []):
            assert playbook_id in playbooks, f"{role_id} references missing {playbook_id}"
        for framework in role.get("methods", {}).get("frameworks", []):
            assert framework in methods, f"{role_id} references missing method {framework}"

    for playbook_id, playbook in playbooks.items():
        for role_id in playbook.get("assigned_roles", []):
            assert role_id in roles, f"{playbook_id} references missing role {role_id}"

    for squad_id, squad in squads.items():
        for role_id in squad.get("members", []):
            assert role_id in roles, f"{squad_id} references missing role {role_id}"


def test_all_json_schemas_parse():
    for path in ROOT.glob("packs/schemas/*.json"):
        json.loads(path.read_text(encoding="utf-8"))


def test_every_jurisdiction_has_required_pack_files():
    required = {
        "stages.yaml", "evidence_types.yaml", "standards.yaml", "procedural_flags.yaml",
        "exclusion_rules.yaml", "glossary.yaml", "disclaimers.yaml", "legal_corpus/rules.yaml",
    }
    for pack in (ROOT / "packs" / "jurisdictions").iterdir():
        if not pack.is_dir():
            continue
        for name in required:
            assert (pack / name).exists(), f"{pack.name} missing {name}"
