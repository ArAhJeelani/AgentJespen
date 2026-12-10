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
