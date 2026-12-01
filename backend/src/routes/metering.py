from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Header, Query

from src.cache import write_allowed
from src.enums import Role
from src.errors import Problem
from src.principal import current_user, require
from src.schemas.scales import TransferDetail, TransferInput, TransferItem
from src.services import metering


router = APIRouter(prefix="/meter-transfers", tags=["Meter transfers"])


@router.post("", response_model=TransferDetail, status_code=202)
def submit(
    data: TransferInput,
    key: Annotated[str | None, Header(alias="Idempotency-Key", min_length=1, max_length=96)] = None,
    user=Depends(require(Role.ANALYST)),
):
    if not write_allowed(f"transfer:{user['id']}", 20):
        raise Problem(429, "transfer_limited", "Transfer quota reached.")
    return metering.submit(data, user["id"], key)


@router.get("", response_model=list[TransferItem])
def list_transfers(
    limit: Annotated[int, Query(ge=1, le=100)] = 30,
    offset: Annotated[int, Query(ge=0)] = 0,
    _user=Depends(current_user),
):
    return metering.list_transfers(limit, offset)


@router.get("/{transfer_id}", response_model=TransferDetail)
def detail(transfer_id: UUID, _user=Depends(current_user)):
    return metering.detail(transfer_id)
