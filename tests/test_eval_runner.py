import json
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def test_eval_runner_outputs_metrics(tmp_path):
    result = subprocess.run(
        [sys.executable, "-m", "eval.runners.run_eval", "--reports", str(tmp_path)],
        cwd=ROOT, capture_output=True, text=True, timeout=120,
    )
    assert result.returncode == 0, result.stderr
    summary = json.loads((tmp_path / "summary.json").read_text(encoding="utf-8"))
    assert summary
    metrics = summary[0]["metrics"]
    assert metrics["citation_real_rate"] == 1.0
    assert metrics["hypothesis_recall"] >= 0.0
    assert metrics["must_not_claim_violations"] == []
