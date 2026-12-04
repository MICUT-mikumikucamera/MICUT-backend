import os
from typing import Annotated, Literal

from fastapi import APIRouter, Depends
from pydantic import BaseModel

from ai_dispatch import require_demo
from errors import AppError
from routers.auth import owner

router = APIRouter(prefix="/api/v1/ai", tags=["ai"])


class WarmupResponse(BaseModel):
    status: Literal["warming", "busy", "disabled", "unavailable"]
    request_id: str | None = None


@router.post("/warmup", response_model=WarmupResponse,
             response_model_exclude_none=True, status_code=202)
def warmup(owner_id: Annotated[str | None, Depends(owner)] = None):
    require_demo()
    if os.environ.get("AI_EXECUTION_MODE", "local") != "serverless":
        return {"status": "disabled"}
    if owner_id is None:
        raise AppError("UNAUTHORIZED")
    from gpu_warmup import prepare
    return prepare()
