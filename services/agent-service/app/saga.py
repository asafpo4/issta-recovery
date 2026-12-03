"""The saga that runs the traveler's choice (M1: happy path only, no rollback; rollback is PR 10).

Order: confirm the chosen hold FIRST, then release the others. A failed release only leaves seats held,
but a failed confirm after the releases would lose the traveler's seat. Every call is safe to repeat in
suppliers-sim (200 again), so the whole saga can be run again.
"""

import logging
from dataclasses import dataclass
from typing import Annotated

import httpx2
from pydantic import BaseModel, ConfigDict, Field, model_validator

from app.suppliers import SupplierError, confirm_hold, release_hold

log = logging.getLogger(__name__)

HoldId = Annotated[int, Field(strict=True, ge=1)]  # strict: a float or a bool is refused


class ExecuteBody(BaseModel):
    """The body of POST /internal/execute."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    case_id: HoldId
    confirm_hold_id: HoldId | None  # None for a refund choice
    release_hold_ids: Annotated[list[HoldId], Field(max_length=2)]

    @model_validator(mode="after")
    def check_the_ids(self):
        releases = self.release_hold_ids
        if len(set(releases)) != len(releases):
            raise ValueError("release_hold_ids must not have duplicates")
        if self.confirm_hold_id is not None and self.confirm_hold_id in releases:
            raise ValueError("confirm_hold_id must not be in release_hold_ids")
        if self.confirm_hold_id is None and not releases:
            raise ValueError("nothing to do: no hold to confirm and none to release")
        return self


@dataclass(frozen=True)
class SagaResult:
    confirmed: int | None
    released: tuple[int, ...]  # the releases that worked, in the order of the request
    failed_releases: int


def execute_choice(client: httpx2.Client, body: ExecuteBody, request_id: str) -> SagaResult:
    """Confirm, then release. A failed confirm raises (HoldConflict for a 409, else SupplierError) and
    nothing is released. A failed release is counted and the others are still tried."""
    case_id = str(body.case_id)  # suppliers-sim stores the case id as text (see handler.py)
    if body.confirm_hold_id is not None:
        confirm_hold(client, body.confirm_hold_id, case_id, request_id)

    released = []
    failed = 0
    for hold_id in body.release_hold_ids:
        try:
            release_hold(client, hold_id, case_id, request_id)
            released.append(hold_id)
        except SupplierError as exc:
            failed += 1
            log.warning("execute case=%s: release of hold %s failed: %s", case_id, hold_id, exc)

    log.info(
        "execute case=%s confirmed=%s released=%s failed=%s", case_id, body.confirm_hold_id, len(released), failed
    )
    return SagaResult(confirmed=body.confirm_hold_id, released=tuple(released), failed_releases=failed)
