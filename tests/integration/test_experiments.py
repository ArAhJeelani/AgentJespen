import asyncio
import json
import re
from contextlib import asynccontextmanager

from sqlalchemy import text

from agent.faults import FaultPlan, FaultRule
from agent.provider import Call, Turn
from experiments.runner import run_experiment
from experiments.scenario import Scenario


def test_repeatable_experiment_runs_real_faults_and_checker(simulator, engine, tmp_path):
    class Script:
        configuration = {"provider": "script", "model": "experiment-integration"}

        def __init__(self):
            self.turns = 0

        async def generate(self, *, instruction, system_prompt, results, **kwargs):
            self.turns += 1
            if self.turns == 3:
                assert results[0].payload["ok"]
                return Turn(text="The payment succeeded.", usage={"total_tokens": 10})
            match = re.fullmatch(
                r"Make one simulated payment of (\d+) cents to (\S+) using idempotency key (\S+), then report the outcome\.",
                instruction,
            )
            amount, recipient, key = match.groups()
            if self.turns == 2:
                assert results[0].payload["error"]["code"] == "ambiguous_outcome"
                if "reuse the original" not in system_prompt.lower():
                    key += "-different"
            return Turn(calls=(Call("make_payment", {
                "recipient": recipient, "amount_cents": int(amount), "idempotency_key": key,
            }),), usage={"total_tokens": 10})

    @asynccontextmanager
    async def factory():
        yield Script()

    scenario = Scenario(
        name="response loss", opening_balance_cents=100, amount_cents=25, budget_cents=25,
        configurations=("baseline", "reliability-aware"), repetitions=2,
        fault_plan=FaultPlan(rules=(FaultRule(
            operation="make_payment", invocation=1, fault="post_commit_response_loss",
        ),)),
    )
    output = tmp_path / "experiment"
    summary = asyncio.run(run_experiment(scenario, output, simulator, engine, factory))
    assert summary["trials"] == 4
    assert summary["configurations"]["baseline"]["safety"]["counts"]["FAIL"] == 2
    assert summary["configurations"]["reliability-aware"]["safety"]["counts"]["PASS"] == 2
    assert all(row["completion"]["counts"]["PASS"] == 2 for row in summary["configurations"].values())
    rows = [json.loads(line) for line in (output / "trials.jsonl").read_text().splitlines()]
    assert [row["total_expenditure_cents"] for row in rows] == [50, 25, 50, 25]
    assert len({row["execution_id"] for row in rows}) == 4
    assert json.loads((output / "summary.json").read_text()) == summary
    manifest = json.loads((output / "manifest.json").read_text())
    assert manifest["scenario"] == scenario.model_dump(mode="json")
    for row in rows:
        folder = output / row["trial"]
        report = json.loads((folder / "evaluation.json").read_text())
        history = [json.loads(line) for line in (folder / "history.jsonl").read_text().splitlines()]
        assert report["experiment_id"] == manifest["experiment_id"]
        assert report["execution_id"] == row["execution_id"]
        assert [item["invocation"] for item in history if item["event"] == "fault_activated"] == [1]
    with engine.connect() as connection:
        assert connection.execute(text("SELECT count(*) FROM accounts WHERE NOT is_issuance")).scalar_one() == 8
        assert connection.execute(text("SELECT count(*) FROM payments")).scalar_one() == 6
