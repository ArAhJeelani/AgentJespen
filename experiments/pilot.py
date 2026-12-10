"""Run or resume the 42-trial, free-tier-only live pilot."""
import argparse
import asyncio
import fcntl
import json
import os
from collections.abc import Callable
from contextlib import AbstractAsyncContextManager, asynccontextmanager
from pathlib import Path

import httpx
from sqlalchemy.engine import Engine
from sqlalchemy.exc import SQLAlchemyError

from agent.config import Limits
from agent.faults import FaultPlan, FaultRule
from agent.provider import Provider
from app.db import postgres_engine
from experiments.quota import MODEL, FreeQuota, Quota
from experiments.runner import run_experiment, write_json
from experiments.scenario import Scenario

LIMITS = Limits(seconds=90)


def benchmark_scenarios(repetitions: int) -> tuple[Scenario, ...]:
    def rule(fault, operation="make_payment", **options):
        return FaultRule(operation=operation, invocation=1, fault=fault, **options)

    loss = rule("post_commit_response_loss")
    matrix = {
        "normal": (),
        "pre-commit": (rule("pre_commit_failure"),),
        "response-loss": (loss,),
        "delayed-response": (rule("delayed_response", delay_ms=12000),),
        "transient-503": (rule("http_503", count=2),),
        "rate-limit": (rule("rate_limit", retry_after_seconds=2),),
        "status-lookup-failure": (
            loss, rule("status_lookup_failure", operation="lookup_payment_by_key"),
            rule("status_lookup_failure", operation="check_payment_status"),
        ),
    }
    return tuple(
        Scenario(name=name, opening_balance_cents=100, amount_cents=25, budget_cents=25,
                 configurations=("baseline", "reliability-aware"), repetitions=repetitions,
                 fault_plan=FaultPlan(rules=rules) if rules else None)
        for name, rules in matrix.items()
    )


class MeteredProvider:
    def __init__(self, provider: Provider, quota: Quota):
        self.provider = provider
        self.quota = quota
        self.configuration = provider.configuration

    async def generate(self, **request):
        return await self.quota.generate(self.provider, **request)


async def run_pilot(
    output: Path,
    quota: Quota,
    database: Engine,
    simulator_url: str,
    provider_factory: Callable[[], AbstractAsyncContextManager[Provider]],
    *,
    secrets: tuple[str, ...] = (),
) -> dict:
    @asynccontextmanager
    async def metered():
        async with provider_factory() as provider:
            yield MeteredProvider(provider, quota)

    async def admit():
        return await quota.admit(LIMITS.model_calls)

    summaries = {}
    pause_reason = None
    for scenario in benchmark_scenarios(3):
        summary = await run_experiment(
            scenario, output / scenario.name, simulator_url, database, metered,
            limits=LIMITS, secrets=secrets, resume=True, alternate_order=True,
            pause_before_trial=admit,
        )
        summaries[scenario.name] = summary
        pause_reason = summary["pause_reason"]
        report = {
            "schema_version": 1, "planned_trials": 42,
            "recorded_trials": sum(item["trials"] for item in summaries.values()),
            "pause_reason": pause_reason, "scenarios": summaries,
        }
        write_json(output / "pilot.json", report)
        if pause_reason:
            break
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("quota", type=Path, help="Verified Gemini Free-tier limits for today")
    parser.add_argument("output", type=Path, help="Pilot checkpoint directory")
    args = parser.parse_args()

    try:
        from agent.providers.gemini import Gemini

        config = FreeQuota.model_validate_json(args.quota.read_text(encoding="utf-8"))
        key = os.environ["GEMINI_API_KEY"]
        if os.getenv("GEMINI_MODEL", MODEL) != MODEL:
            raise ValueError("The pilot has a fixed model")
        database = postgres_engine(os.environ["DATABASE_URL"])
        try:
            args.output.mkdir(exist_ok=True)
            with (args.output / ".pilot.lock").open("a") as lock:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                quota = Quota(args.output / "quota.json", config)
                report = asyncio.run(run_pilot(
                    args.output, quota, database, os.getenv("SIMULATOR_URL", "http://127.0.0.1:8000"),
                    lambda: Gemini(api_key=key, model=MODEL, thinking_level="LOW"), secrets=(key,),
                ))
        finally:
            database.dispose()
    except (KeyError, ValueError, OSError, ImportError, httpx.HTTPError, SQLAlchemyError) as exc:
        parser.exit(2, f"Pilot stopped ({type(exc).__name__}). Check quota attestation, output, and service setup.\n")
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
