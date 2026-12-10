from __future__ import annotations

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

router = APIRouter()


@router.post("/decide")
async def decide(request: Request) -> JSONResponse:
    raw_body = await request.body()
    decision_service = request.app.state.decision_service
    status, body = await decision_service.handle_raw_body(raw_body)
    return JSONResponse(status_code=status, content=body)
