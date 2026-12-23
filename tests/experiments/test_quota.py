import asyncio
from datetime import datetime, timedelta, timezone

import pytest

from agent.provider import ProviderError, Turn
from experiments.quota import FreeQuota, Quota, QuotaVerificationRequired


def config(day, **overrides):
    return FreeQuota.model_validate({
        "project": "free-project", "model": "gemini-3.1-flash-lite",
        "tier": "FREE", "billing_enabled": False, "verified_pacific_date": day,
        "requests_per_day": 20, "daily_benchmark_budget": 20, "requests_per_minute": 8,
        "input_tokens_per_minute": 192000,
    } | overrides)


def test_429_persists_across_processes_and_new_day_requires_verification(tmp_path):
    now = datetime(2026, 12, 10, 20, tzinfo=timezone.utc)

    class Limited:
        async def generate(self):
            raise ProviderError(429, "quota", "ClientError")

    async def exercise():
        nonlocal now
        path = tmp_path / "quota.json"
        quota = Quota(path, config("2026-12-10"), clock=lambda: now)
        assert await quota.admit(8) is None
        with pytest.raises(ProviderError, match="quota"):
            await quota.generate(Limited())
        resumed = Quota(path, config("2026-12-10"), clock=lambda: now)
        assert len(resumed.day["requests"]) == 1
        assert await resumed.admit(8) == "provider_quota_exhausted"
        now += timedelta(days=1)
        assert await resumed.admit(8) == "pacific_day_changed"
        checkpoint = path.read_bytes()
        with pytest.raises(QuotaVerificationRequired, match="current Pacific"):
            Quota(path, config("2026-12-10"), clock=lambda: now)
        assert path.read_bytes() == checkpoint
        next_day = Quota(path, config("2026-12-11"), clock=lambda: now)
        assert await next_day.admit(8) is None
        assert not next_day.day["requests"]

    asyncio.run(exercise())


def test_waits_before_trial_for_rolling_minute_capacity(tmp_path):
    now = datetime(2026, 12, 10, 20, tzinfo=timezone.utc)
    sleeps = []

    async def sleep(seconds):
        nonlocal now
        sleeps.append(seconds)
        now += timedelta(seconds=seconds)

    class Provider:
        async def generate(self):
            return Turn(usage={"input_tokens": 99, "total_tokens": 105})

    async def exercise():
        quota = Quota(tmp_path / "quota.json", config("2026-12-10"), clock=lambda: now, sleep=sleep)
        assert await quota.admit(8) is None
        await quota.generate(Provider())
        assert await quota.admit(8) is None
        assert sleeps == [60]
        assert quota.day["requests"][0]["tokens"] == 99

    asyncio.run(exercise())


def test_verified_free_configuration_rejects_paid_tier():
    with pytest.raises(ValueError):
        config("2026-12-10", billing_enabled=True)
    with pytest.raises(ValueError):
        config("2026-12-10", tier="PAID")


def test_full_benchmark_inherits_pilot_usage_without_mutating_pilot(tmp_path):
    from dataclasses import asdict

    from experiments.pilot import LIMITS, benchmark_scenarios, seed_full_quota
    from experiments.runner import write_json

    pilot, full = tmp_path / "pilot", tmp_path / "full"
    pilot.mkdir()
    full.mkdir()
    write_json(pilot / "pilot.json", {"recorded_trials": 42, "pause_reason": None})
    for scenario in benchmark_scenarios(3):
        folder = pilot / scenario.name
        folder.mkdir()
        write_json(folder / "manifest.json", {
            "scenario": scenario.model_dump(mode="json"), "limits": asdict(LIMITS),
            "alternate_order": True,
        })
    ledger = {"project": "free", "model": "gemini-3.1-flash-lite", "days": {"day": {"requests": [1]}}}
    write_json(pilot / "quota.json", ledger)
    original = (pilot / "quota.json").read_bytes()
    seed_full_quota(pilot, full)
    assert (full / "quota.json").read_bytes() == original
    write_json(full / "quota.json", ledger | {"marker": "resume"})
    seed_full_quota(pilot, full)
    assert "resume" in (full / "quota.json").read_text()
    assert (pilot / "quota.json").read_bytes() == original
    with pytest.raises(ValueError, match="separate"):
        seed_full_quota(pilot, pilot / "nested")


def test_full_schedule_keeps_all_seven_scenarios_and_140_slots(tmp_path, monkeypatch):
    from experiments import pilot

    visited = []

    async def fake_run(scenario, output, simulator_url, database, provider_factory, **options):
        visited.append(scenario.name)
        assert scenario.repetitions == 10
        assert options["resume"] and options["alternate_order"]
        return {"trials": scenario.repetitions * len(scenario.configurations), "pause_reason": None}

    monkeypatch.setattr(pilot, "run_experiment", fake_run)
    result = asyncio.run(pilot.run_pilot(
        tmp_path, None, None, "http://unused", None, repetitions=10, report_name="benchmark.json",
    ))
    assert result["recorded_trials"] == result["planned_trials"] == 140
    assert visited == [scenario.name for scenario in pilot.benchmark_scenarios(3)]
    assert (tmp_path / "benchmark.json").exists()
    assert not (tmp_path / "pilot.json").exists()
