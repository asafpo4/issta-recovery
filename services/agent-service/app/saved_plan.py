"""The allocation plan of one job, as it is saved in trips-service before the first hold (FR3).

A retry of the same job must not plan again: a new search would see the seats of our own holds as taken,
and the model could choose other flights, which would leave the first holds unused. So the plan keeps the
allocation AND the ranked candidates it was made from (the holds need them, also for a fallback).
"""

from typing import Literal

from pydantic import BaseModel, ConfigDict

from app.allocation import Allocation
from app.allocation_choice import AllocationChoice
from app.ranking import RankedCandidate


class SavedPlan(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    allocation: Allocation
    source: Literal["model", "fallback"]  # kept so a retry's trace says where the plan came from
    reason: str | None
    ranked: dict[int, list[RankedCandidate]]  # case id -> candidates, best first

    def for_cases(self, case_ids: set[int]) -> tuple[AllocationChoice, dict[int, list[RankedCandidate]]]:
        """The choice and the candidates of these cases only: the others already have their offers."""
        allocation = Allocation(cases=[c for c in self.allocation.cases if c.case_id in case_ids])
        ranked = {case_id: found for case_id, found in self.ranked.items() if case_id in case_ids}
        return AllocationChoice(allocation=allocation, source=self.source, reason=self.reason), ranked
