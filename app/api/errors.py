from __future__ import annotations

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException


class ApiError(Exception):
    """Domain/HTTP error mapped directly to {"error": code}."""

    def __init__(self, status: int, code: str) -> None:
        super().__init__(code)
        self.status = status
        self.code = code


def install_error_handlers(app: FastAPI) -> None:
    """Override all FastAPI/Starlette handlers so every error is JSON."""

    @app.exception_handler(ApiError)
    async def handle_api_error(_request: Request, exc: ApiError) -> JSONResponse:
        return JSONResponse(status_code=exc.status, content={"error": exc.code})

    @app.exception_handler(RequestValidationError)
    async def handle_validation_error(
        _request: Request, _exc: RequestValidationError
    ) -> JSONResponse:
        return JSONResponse(status_code=400, content={"error": "MALFORMED_JSON"})

    @app.exception_handler(StarletteHTTPException)
    async def handle_http_exception(
        _request: Request, exc: StarletteHTTPException
    ) -> JSONResponse:
        code = "NOT_FOUND" if exc.status_code == 404 else "INTERNAL_ERROR"
        return JSONResponse(status_code=exc.status_code, content={"error": code})

    @app.exception_handler(Exception)
    async def handle_unexpected(
        _request: Request, _exc: Exception
    ) -> JSONResponse:
        return JSONResponse(status_code=500, content={"error": "INTERNAL_ERROR"})
