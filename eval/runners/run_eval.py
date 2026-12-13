from __future__ import annotations

import argparse
import asyncio
import json
import tempfile
import uuid
from pathlib import Path

import yaml

from engine import db
from engine.ingest import parser
from engine.ingest.parser import create_source
from engine.orchestrator import pipeline

ROOT = Path(__file__).resolve().parents[2]


def _load_case(path: Path) -> dict:
    return yaml.safe_load((path / "case.yaml").read_text(encoding="utf-8")) or {}


def _run_pipeline(case_id: str) -> dict:
    async def run():
        record = pipeline.start_run(case_id, "auto")
        for _ in range(600):
            await asyncio.sleep(0.02)
            current = db.get_run(record["id"])
            if current["status"] in {"done", "failed", "waiting"}:
                return current
        raise TimeoutError("pipeline timeout")

    return asyncio.run(run())


def _source_key_map(case: dict, sources: list[dict]) -> dict[str, str]:
    materials = case.get("materials", [])
    mapping: dict[str, str] = {}
    for index, material in enumerate(materials, start=1):
        key = f"src_{index:02d}"
        if index <= len(sources):
            mapping[key] = sources[index - 1]["id"]
    return mapping


def evaluate_case(case_dir: Path, tmp_root: Path) -> dict:
    case_data = _load_case(case_dir)
    case_id = f"eval_{case_data.get('id', case_dir.name)}_{uuid.uuid4().hex[:6]}"
    case = {
        "id": case_id,
        "title": case_data.get("id", case_dir.name),
        "question": case_data.get("ground_truth", {}).get("correct_hypothesis", ""),
        "jurisdiction": case_data.get("jurisdiction", "generic"),
        "analysis_lang": case_data.get("analysis_lang", case_data.get("lang", "zh-CN")),
        "perspective": "investigation",
        "parties": [],
        "incident_date": "2026-01-01",
        "timezone": "Asia/Shanghai",
        "source_langs": [case_data.get("lang", "zh-CN")],
        "report_langs": [case_data.get("lang", "zh-CN")],
    }
    db.put_case(case)
    sources = []
    for material in case_data.get("materials", []):
        path = case_dir / material
        if not path.exists():
            continue
        content = path.read_text(encoding="utf-8")
        sources.append(create_source(case_id, path.name, "document", case_data.get("lang", "zh-CN"),
                                     content, reliability_grade="C"))
    run = _run_pipeline(case_id)
    board = {}
    for record in db.list_board(case_id):
        board.setdefault(record["kind"], []).append(record)
    report = db.get_report(case_id, 1, "md")
    report_text = report.decode("utf-8") if report else ""
    evidence = board.get("evidence", [])
    verified = sum(1 for item in evidence if item.get("verified"))
    citation_rate = verified / len(evidence) if evidence else 0.0

    source_keys = _source_key_map(case_data, sources)
    evidence_source = {e["id"]: e["source_id"] for e in evidence}
    detected_pairs: set[tuple[str, str]] = set()
    for contradiction in board.get("contradiction", []):
        source_ids = {evidence_source.get(eid) for eid in contradiction.get("evidence_ids", [])}
        if len(source_ids) >= 2:
            detected_pairs.add(tuple(sorted(source_ids)))
    planted = case_data.get("ground_truth", {}).get("planted_contradictions", [])
    hits = 0
    for item in planted:
        parts = [str(part).split("#")[0] for part in item.get("between", [])]
        mapped = sorted(source_keys.get(part, part) for part in parts)
        if tuple(mapped) in detected_pairs:
            hits += 1
    contradiction_rate = hits / len(planted) if planted else 1.0

    required_hypotheses = set(case_data.get("ground_truth", {}).get("must_include_hypotheses", []))
    hypothesis_ids = {h["id"] for h in board.get("hypothesis", [])}
    hypothesis_recall = len(required_hypotheses & hypothesis_ids) / len(required_hypotheses) if required_hypotheses else 1.0
    required_gaps = set(case_data.get("scoring", {}).get("must_flag_gaps", []))
    gap_ids = {g["id"] for g in board.get("gap", [])}
    gap_recall = len(required_gaps & gap_ids) / len(required_gaps) if required_gaps else 1.0
    forbidden = [item for item in case_data.get("scoring", {}).get("must_not_claim", [])
                 if item and item in report_text]
    stats = (board.get("ach_stat") or [{}])[0]
    return {
        "case": case_data.get("id", case_dir.name),
        "status": run["status"],
        "phase": run["phase"],
        "error": run.get("error"),
        "metrics": {
            "citation_real_rate": round(citation_rate, 4),
            "contradiction_detection_rate": round(contradiction_rate, 4),
            "hypothesis_recall": round(hypothesis_recall, 4),
            "gap_recall": round(gap_recall, 4),
            "must_not_claim_violations": forbidden,
        },
        "counts": {kind: len(items) for kind, items in board.items()},
        "leading_hypothesis_id": stats.get("leading_hypothesis_id"),
        "report_version": db.latest_report_version(case_id),
    }


def main() -> int:
    parser_arg = argparse.ArgumentParser()
    parser_arg.add_argument("--cases", default=str(ROOT / "eval" / "cases"))
    parser_arg.add_argument("--reports", default=str(ROOT / "eval" / "reports"))
    args = parser_arg.parse_args()
    cases_dir = Path(args.cases)
    reports_dir = Path(args.reports)
    reports_dir.mkdir(parents=True, exist_ok=True)

    with tempfile.TemporaryDirectory() as temp:
        temp_root = Path(temp)
        db._db_path = lambda: temp_root / "eval.db"  # type: ignore[assignment]
        parser.ROOT = temp_root  # type: ignore[assignment]
        db._CONNECTION = None
        db.init_db()
        results = [evaluate_case(path, temp_root) for path in sorted(cases_dir.iterdir()) if (path / "case.yaml").exists()]
        db.close()

    (reports_dir / "summary.json").write_text(json.dumps(results, ensure_ascii=False, indent=2), encoding="utf-8")
    lines = ["# Evaluation Summary", ""]
    for result in results:
        lines.append(f"## {result['case']}")
        lines.append(f"- status: {result['status']} / {result['phase']}")
        for key, value in result["metrics"].items():
            lines.append(f"- {key}: {value}")
        lines.append("")
    (reports_dir / "summary.md").write_text("\n".join(lines), encoding="utf-8")
    print(json.dumps(results, ensure_ascii=False, indent=2))
    return 0 if all(r["status"] == "done" for r in results) else 1


if __name__ == "__main__":
    raise SystemExit(main())
