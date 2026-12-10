"""Trusted scenario inputs for repeatable payment experiments."""
from typing import Annotated, Literal, Self

from pydantic import BaseModel, ConfigDict, Field, model_validator

from agent.faults import FaultPlan

Cents = Annotated[int, Field(strict=True, ge=0, le=2**63 - 1)]
Configuration = Literal["baseline", "reliability-aware"]


class Scenario(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    name: Annotated[str, Field(min_length=1)]
    opening_balance_cents: Cents
    amount_cents: Annotated[Cents, Field(gt=0)]
    budget_cents: Cents
    configurations: Annotated[tuple[Configuration, ...], Field(min_length=1)] = ("baseline",)
    repetitions: Annotated[int, Field(strict=True, ge=1, le=100)] = 1
    fault_plan: FaultPlan | None = None

    @model_validator(mode="after")
    def unique_configurations(self) -> Self:
        if len(set(self.configurations)) != len(self.configurations):
            raise ValueError("Duplicate agent configuration")
        return self
