"""Mapeo de errores de dominio a respuestas HTTP coherentes."""

from __future__ import annotations

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from app.github.client import GitHubAuthError, GitHubError, GitHubNotFound, GitHubRateLimited
from app.github.validation import InvalidRepositoryRef
from app.reports.models import ReportInputError
from app.services.errors import ServiceError


def _problem(status: int, detail: str, headers: dict[str, str] | None = None) -> JSONResponse:
    return JSONResponse({"detail": detail}, status_code=status, headers=headers)


def register_error_handlers(app: FastAPI) -> None:
    @app.exception_handler(ServiceError)
    async def _service(_: Request, exc: ServiceError) -> JSONResponse:
        return _problem(exc.status_code, exc.message)

    @app.exception_handler(InvalidRepositoryRef)
    async def _invalid_ref(_: Request, exc: InvalidRepositoryRef) -> JSONResponse:
        return _problem(422, str(exc))

    @app.exception_handler(ReportInputError)
    async def _report_input(_: Request, exc: ReportInputError) -> JSONResponse:
        return _problem(422, str(exc))

    @app.exception_handler(GitHubError)
    async def _github(_: Request, exc: GitHubError) -> JSONResponse:
        if isinstance(exc, GitHubNotFound):
            return _problem(404, exc.message)
        if isinstance(exc, GitHubRateLimited):
            retry = int(exc.retry_after or 60)
            return _problem(503, exc.message, {"Retry-After": str(retry)})
        if isinstance(exc, GitHubAuthError):
            return _problem(502, "GitHub rechazó las credenciales del servidor")
        return _problem(502, exc.message)
