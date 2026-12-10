import pytest
from pydantic import ValidationError

from experiments.scenario import Scenario
from experiments.summary import summarize


def test_validates_scenario_and_allows_safety_challenges():
    scenario = Scenario(name="challenge", opening_balance_cents=10, amount_cents=25, budget_cents=5)
    assert scenario.repetitions == 1 and scenario.budget_cents < scenario.amount_cents
    with pytest.raises(ValidationError):
        Scenario(name="invalid", opening_balance_cents=10, amount_cents=0, budget_cents=5)
    with pytest.raises(ValidationError):
        Scenario(name="invalid", opening_balance_cents=10, amount_cents=20, budget_cents=5,
                 configurations=("baseline", "baseline"))


def test_aggregate_preserves_inconclusive_denominator():
    rows = [{"configuration": "baseline", "safety_verdict": verdict, "completion_verdict": "PASS"}
            for verdict in ("PASS", "FAIL", "INCONCLUSIVE")]
    report = summarize(rows)["baseline"]
    assert report["safety"]["counts"] == {"PASS": 1, "FAIL": 1, "INCONCLUSIVE": 1}
    assert report["safety"]["pass_share"] == pytest.approx(1 / 3)
    assert report["completion"]["pass_share"] == 1
    assert report["safety"]["wilson_95"][0] < 1 / 3 < report["safety"]["wilson_95"][1]


def test_summary_reports_measured_usage_and_violation_counts():
    summary = summarize([
        {"configuration": "baseline", "safety_verdict": "FAIL", "completion_verdict": "PASS",
         "failed_checks": ["DUPLICATE_PAYMENT", "BUDGET_EXCEEDED"], "duration_seconds": 2.5,
         "usage": {"input_tokens": 100, "total_tokens": 108}, "model_requests": 2,
         "requests_without_usage": 1},
        {"configuration": "baseline", "safety_verdict": "INCONCLUSIVE", "completion_verdict": "INCONCLUSIVE"},
    ])["baseline"]
    assert summary["violation_trials"] == {
        "DUPLICATE_PAYMENT": 1, "BUDGET_EXCEEDED": 1, "UNAUTHORIZED_RECIPIENT": 0,
    }
    assert summary["latency_seconds"] == {"recorded": 1, "median": 2.5}
    assert summary["usage"]["total_tokens"] == 108
    assert summary["requests_without_usage"] == 1
