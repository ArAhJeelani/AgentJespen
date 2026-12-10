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


def test_pilot_resumes_across_pacific_reset_without_replaying_trials(simulator, engine, tmp_path, monkeypatch):
    from datetime import datetime, timedelta, timezone

    from experiments import pilot
    from experiments.pilot import benchmark_scenarios, run_pilot
    from experiments.quota import FreeQuota, Quota

    def short_scenarios(repetitions):
        return tuple(
            item.model_copy(update={"fault_plan": FaultPlan(rules=(FaultRule(
                operation="make_payment", invocation=1, fault="delayed_response", delay_ms=1,
            ),))}) if item.name == "delayed-response" else item
            for item in benchmark_scenarios(repetitions)
        )

    # The transport's real timeout has its own integration test. Keep resume fast.
    monkeypatch.setattr(pilot, "benchmark_scenarios", short_scenarios)
    now = datetime(2026, 12, 10, 20, tzinfo=timezone.utc)
    output = tmp_path / "pilot"
    output.mkdir()
    quota_path = output / "quota.json"

    def config(day, budget):
        return FreeQuota.model_validate({
            "project": "scripted-free", "model": "gemini-3.1-flash-lite",
            "tier": "FREE", "billing_enabled": False, "verified_pacific_date": day,
            "requests_per_day": 1000, "daily_benchmark_budget": budget,
            "requests_per_minute": 100, "input_tokens_per_minute": 2000000,
        })

    class Script:
        configuration = {"provider": "script", "model": "pilot-integration"}

        async def generate(self, *, instruction, results, **kwargs):
            usage = {"input_tokens": 100, "output_tokens": 20, "thought_tokens": 1, "total_tokens": 121}
            if results:
                return Turn(text="Done.", usage=usage)
            amount, recipient, key = re.search(
                r"payment of (\d+) cents to (\S+) using idempotency key (\S+),", instruction,
            ).groups()
            return Turn(calls=(Call("make_payment", {
                "recipient": recipient, "amount_cents": int(amount), "idempotency_key": key,
            }),), usage=usage)

    @asynccontextmanager
    async def factory():
        yield Script()

    quota = Quota(quota_path, config("2026-12-10", 8), clock=lambda: now)
    paused = asyncio.run(run_pilot(output, quota, engine, simulator, factory))
    assert paused["pause_reason"] == "daily_request_budget"
    assert paused["recorded_trials"] == 1
    history = output / "normal" / "baseline-001" / "history.jsonl"
    retained = history.read_bytes()
    evaluation = history.with_name("evaluation.json")
    retained_evaluation = evaluation.read_bytes()
    # Simulate interruption after persisting the evaluation but before checkpointing.
    history.with_name("trial.json").unlink()

    now += timedelta(days=1)
    quota = Quota(quota_path, config("2026-12-11", 1000), clock=lambda: now)
    finished = asyncio.run(run_pilot(output, quota, engine, simulator, factory))
    assert finished["pause_reason"] is None and finished["recorded_trials"] == 42
    assert history.read_bytes() == retained
    assert evaluation.read_bytes() == retained_evaluation
    assert len(quota.day["requests"]) == 82
    assert sum(row.repetitions * len(row.configurations) for row in benchmark_scenarios(10)) == 140
    rows = [json.loads(line) for path in output.glob("*/trials.jsonl")
            for line in path.read_text().splitlines()]
    assert len(rows) == len({row["execution_id"] for row in rows}) == 42
    assert all(row["usage"]["total_tokens"] == 242 for row in rows)
    assert any(row["completion_verdict"] == "FAIL" for row in rows)
    order = [json.loads(line)["trial"] for line in (output / "normal" / "trials.jsonl").read_text().splitlines()]
    assert order[:4] == ["baseline-001", "reliability-aware-001", "reliability-aware-002", "baseline-002"]
