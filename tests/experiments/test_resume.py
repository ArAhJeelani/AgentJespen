import json

import pytest

from experiments.pilot import benchmark_scenarios
from experiments.runner import validate_resume


def test_resume_rejects_index_without_history_without_changing_it(tmp_path):
    scenario = benchmark_scenarios(10)[0]
    row = {"trial": "baseline-001", "configuration": "baseline", "repetition": 1}
    index = tmp_path / "trials.jsonl"
    original = json.dumps(row) + "\n"
    index.write_text(original)
    with pytest.raises(ValueError, match="no checkpoint or history"):
        validate_resume(tmp_path, scenario)
    assert index.read_text() == original


def test_resume_accepts_interruption_before_checkpoint_and_rejects_duplicates(tmp_path):
    scenario = benchmark_scenarios(10)[0]
    row = {"trial": "baseline-001", "configuration": "baseline", "repetition": 1}
    folder = tmp_path / row["trial"]
    folder.mkdir()
    (folder / "history.jsonl").write_text("{}\n")
    index = tmp_path / "trials.jsonl"
    line = json.dumps(row) + "\n"
    index.write_text(line)
    validate_resume(tmp_path, scenario)
    index.write_text(line * 2)
    with pytest.raises(ValueError, match="Inconsistent trial index"):
        validate_resume(tmp_path, scenario)


def test_resume_rejects_checkpoint_missing_evaluation(tmp_path):
    scenario = benchmark_scenarios(10)[0]
    folder = tmp_path / "baseline-001"
    folder.mkdir()
    (folder / "history.jsonl").write_text("{}\n")
    (folder / "trial.json").write_text(json.dumps({
        "trial": folder.name, "configuration": "baseline", "repetition": 1,
    }))
    with pytest.raises(ValueError, match="trial checkpoint"):
        validate_resume(tmp_path, scenario)
