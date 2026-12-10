import asyncio
from datetime import datetime, timedelta, timezone

import pytest

from agent.provider import ProviderError, Turn
from experiments.quota import FreeQuota, Quota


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
        with pytest.raises(ValueError, match="current Pacific"):
            Quota(path, config("2026-12-10"), clock=lambda: now)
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
