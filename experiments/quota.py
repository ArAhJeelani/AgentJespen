"""Persistent free-tier admission accounting for sequential live trials."""
import asyncio
import json
from collections.abc import Awaitable, Callable
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Annotated, Literal
from zoneinfo import ZoneInfo

from pydantic import BaseModel, ConfigDict, Field

from agent.provider import Provider, ProviderError, Turn
from experiments.runner import write_json

PACIFIC = ZoneInfo("America/Los_Angeles")
Positive = Annotated[int, Field(strict=True, gt=0)]
MODEL = "gemini-3.1-flash-lite"


class QuotaVerificationRequired(ValueError):
    """The attestation does not cover the current Pacific day."""


class FreeQuota(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    project: Annotated[str, Field(min_length=1)]
    model: Literal["gemini-3.1-flash-lite"]
    tier: Literal["FREE"]
    billing_enabled: Literal[False]
    verified_pacific_date: date
    requests_per_day: Positive
    requests_per_minute: Positive
    input_tokens_per_minute: Positive
    daily_benchmark_budget: Positive
    reserved_input_tokens_per_call: Positive = 24000


class Quota:
    def __init__(self, path: Path, config: FreeQuota, *,
                 clock: Callable[[], datetime] = lambda: datetime.now(timezone.utc),
                 sleep: Callable[[float], Awaitable[None]] = asyncio.sleep):
        self.path = path
        self.config = config
        self.clock = clock
        self.sleep = sleep
        self.state = json.loads(path.read_text()) if path.exists() else {
            "project": config.project, "model": config.model, "days": {},
        }
        if (self.state["project"], self.state["model"]) != (config.project, config.model):
            raise ValueError("Quota checkpoint belongs to a different project or model")
        if config.daily_benchmark_budget > config.requests_per_day:
            raise ValueError("Daily benchmark budget exceeds verified quota")
        day = config.verified_pacific_date.isoformat()
        snapshot = config.model_dump(mode="json")
        self.day = self.state["days"].setdefault(day, {"snapshot": snapshot, "requests": [], "halt": None})
        if self.day["snapshot"] != snapshot:
            raise ValueError("Same-day quota configuration changed")
        if not self.verification_current():
            raise QuotaVerificationRequired("Verify the project quota for the current Pacific date")
        self.save()

    def verification_current(self) -> bool:
        return self.clock().astimezone(PACIFIC).date() == self.config.verified_pacific_date

    def save(self) -> None:
        write_json(self.path, self.state)

    def current_window(self) -> list[dict]:
        now = self.clock().timestamp()
        return [entry for entry in self.day["requests"] if now - entry["at"] < 60]

    async def admit(self, model_calls: int) -> str | None:
        """Reserve capacity for a full trial before its execution timer starts."""
        while self.verification_current():
            if self.day["halt"]:
                return self.day["halt"]
            if model_calls > self.config.daily_benchmark_budget - len(self.day["requests"]):
                return "daily_request_budget"
            reserved_tokens = model_calls * self.config.reserved_input_tokens_per_call
            if (model_calls > self.config.requests_per_minute
                    or reserved_tokens > self.config.input_tokens_per_minute):
                return "minute_capacity_below_trial_reservation"
            window = self.current_window()
            if (len(window) + model_calls <= self.config.requests_per_minute
                    and sum(entry["tokens"] for entry in window) + reserved_tokens
                    <= self.config.input_tokens_per_minute):
                return None
            await self.sleep(max(0.01, min(entry["at"] for entry in window) + 60 - self.clock().timestamp()))
        return "pacific_day_changed"

    async def generate(self, provider: Provider, **request) -> Turn:
        if not self.verification_current():
            raise ProviderError("pacific_day_changed", "Free quota requires re-verification.", "QuotaPaused")
        if self.day["halt"] or len(self.day["requests"]) >= self.config.daily_benchmark_budget:
            raise ProviderError("quota_paused", "Free quota is paused.", "QuotaPaused")
        estimated_tokens = self.config.reserved_input_tokens_per_call
        window = self.current_window()
        if (len(window) >= self.config.requests_per_minute
                or sum(entry["tokens"] for entry in window) + estimated_tokens > self.config.input_tokens_per_minute):
            self.day["halt"] = "minute_reservation_exhausted"
            self.save()
            raise ProviderError("quota_paused", "Free minute quota is paused.", "QuotaPaused")
        # Count before sending so a crash or an unreported response cannot lose usage.
        entry = {"at": self.clock().timestamp(), "tokens": estimated_tokens}
        self.day["requests"].append(entry)
        self.save()
        try:
            turn = await provider.generate(**request)
        except ProviderError as exc:
            if exc.code == 429:
                self.day["halt"] = "provider_quota_exhausted"
                self.save()
            raise
        if isinstance(turn.usage.get("input_tokens"), int):
            entry["tokens"] = turn.usage["input_tokens"]
            if entry["tokens"] > estimated_tokens:
                self.day["halt"] = "input_reservation_exceeded"
            self.save()
        return turn
