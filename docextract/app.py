"""HTTP API and static interface."""

from __future__ import annotations

import datetime as dt
import hashlib
import hmac
import json
import logging
import threading
import time
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Annotated, Literal

from fastapi import FastAPI, File, HTTPException, Query, Request, Response, UploadFile
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field
from starlette.middleware.trustedhost import TrustedHostMiddleware

from . import __version__, exports
from .config import Settings
from .models import Invoice, Issue
from .pdf import DocumentError
from .service import STATUSES, Service, WorkflowError, changed_fields
from .storage import REVIEWABLE, Record

log = logging.getLogger(__name__)
STATIC = Path(__file__).with_name("static")
COOKIE = "docextract_session"
SESSION_SECONDS = 12 * 3600

FRIENDLY = {"decimal": "Enter a number, such as 1250.00.", "date": "Enter a valid date.", "finite": "Enter a number."}

SECURITY_HEADERS = {
    "Content-Security-Policy": "default-src 'none'; script-src 'self'; style-src 'self'; font-src 'self'; "
    "img-src 'self' blob:; connect-src 'self'; form-action 'self'; base-uri 'none'; frame-ancestors 'none'",
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
    "Referrer-Policy": "no-referrer",
    "Permissions-Policy": "camera=(), microphone=(), geolocation=()",
    "Cross-Origin-Opener-Policy": "same-origin",
}


class _TooLarge(Exception):
    pass


class BodyLimit:
    """Stops a request body at its size limit, even without a Content-Length."""

    def __init__(self, app, upload_limit: int, default_limit: int = 2 * 1024 * 1024):
        self.app, self.upload_limit, self.default_limit = app, upload_limit, default_limit

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        limit = self.upload_limit if scope["path"] == "/api/documents" else self.default_limit
        headers = dict(scope["headers"])
        length = headers.get(b"content-length", b"0")
        seen, started = 0, False

        async def refuse():
            response = _error(413, "too_large", "This upload is too large. Send fewer or smaller files.")
            await response(scope, receive, send)

        if not length.isdigit() or int(length) > limit:
            return await refuse()

        async def limited_receive():
            nonlocal seen
            message = await receive()
            seen += len(message.get("body", b""))
            if seen > limit:
                raise _TooLarge
            return message

        async def tracked_send(message):
            nonlocal started
            started = True
            await send(message)

        try:
            await self.app(scope, limited_receive, tracked_send)
        except _TooLarge:
            if not started:
                await refuse()


class LoginThrottle:
    """Slows down guessing of the access token."""

    def __init__(self, attempts: int = 10, window: int = 300):
        self.attempts, self.window = attempts, window
        self._failures: list[float] = []
        self._lock = threading.Lock()

    def blocked(self) -> bool:
        with self._lock:
            cutoff = time.monotonic() - self.window
            self._failures = [t for t in self._failures if t > cutoff]
            return len(self._failures) >= self.attempts

    def fail(self) -> None:
        with self._lock:
            self._failures.append(time.monotonic())


def _error(status: int, code: str, message: str, **extra) -> JSONResponse:
    return JSONResponse({"error": {"code": code, "message": message, **extra}}, status_code=status)


def _sign(token: str, expires: int) -> str:
    return f"{expires}.{hmac.new(token.encode(), f'session:{expires}'.encode(), hashlib.sha256).hexdigest()}"


def _valid_session(token: str, cookie: str | None) -> bool:
    expires, _, _ = (cookie or "").partition(".")
    if not expires.isascii() or not expires.isdigit() or int(expires) < time.time():
        return False
    return hmac.compare_digest(_sign(token, int(expires)).encode(), cookie.encode())


class Login(BaseModel):
    token: str = Field(max_length=200)


class Approval(BaseModel):
    accept_errors: bool = False


class Rejection(BaseModel):
    reason: str | None = Field(default=None, max_length=300)


def _summary(record: Record, issues: list[Issue]) -> dict:
    invoice = record.invoice
    names = {"invoice_number", "supplier_name", "invoice_date", "currency", "total_amount"}
    shown = invoice.model_dump(mode="json", include=names) if invoice else {}
    return {
        "id": record.id, "filename": record.filename, "size": record.size, "page_count": record.page_count,
        "is_sample": record.is_sample, "status": record.status, "stage": record.stage,
        "error_message": record.error_message, "engine": record.engine, "simulated": record.simulated,
        "processing_ms": record.processing_ms, "file_present": record.file_present, "note": record.note,
        "created_at": record.created_at, "decided_at": record.decided_at,
        "errors": sum(i.severity == "error" for i in issues),
        "warnings": sum(i.severity == "warning" for i in issues),
        **shown,
    }  # fmt: skip


def create_app(settings: Settings | None = None, service: Service | None = None) -> FastAPI:
    settings = settings or (service.settings if service else Settings.from_env())
    service = service or Service(settings)
    throttle = LoginThrottle()

    @asynccontextmanager
    async def lifespan(_: FastAPI):
        service.start()
        yield
        service.stop()

    app = FastAPI(title="DocExtract", version=__version__, docs_url=None, redoc_url=None, openapi_url=None, lifespan=lifespan)
    app.state.service = service

    # ------------------------------------------------------------ errors
    @app.exception_handler(DocumentError)
    async def _document_error(_, error: DocumentError):
        return _error(422, error.code, error.message)

    @app.exception_handler(WorkflowError)
    async def _workflow_error(_, error: WorkflowError):
        return _error(error.status, error.code, error.message)

    @app.exception_handler(HTTPException)
    async def _http_error(_, error: HTTPException):
        return _error(error.status_code, "http", str(error.detail))

    @app.exception_handler(RequestValidationError)
    async def _validation_error(_, error: RequestValidationError):
        fields = {}
        for item in error.errors():
            path = ".".join(str(p) for p in item["loc"] if p not in ("body", "query"))
            kind = item["type"].split("_")[0]
            fields.setdefault(path, FRIENDLY.get(kind) or item["msg"].removeprefix("Value error, "))
        return _error(422, "invalid", "Some values are not valid.", fields=fields)

    @app.exception_handler(Exception)
    async def _unexpected(_, error: Exception):
        log.error("unhandled error", exc_info=error)
        return _error(500, "internal", "Something went wrong on the server. Try again.")

    # ------------------------------------------------------------ guards
    def signed_in(request: Request) -> bool:
        return not settings.access_token or _valid_session(settings.access_token, request.cookies.get(COOKIE))

    @app.middleware("http")
    async def _guard(request: Request, call_next):
        path = request.url.path
        response = None
        if path.startswith("/api/"):
            # Browsers cannot send this header across sites without a CORS preflight,
            # which this app never allows. It blocks cross-site request forgery.
            if request.method not in ("GET", "HEAD") and request.headers.get("x-docextract") != "1":
                response = _error(403, "forbidden", "This request did not come from the DocExtract interface.")
            elif path != "/api/session" and not signed_in(request):
                response = _error(401, "login_required", "Sign in to continue.")
        if response is None:
            response = await call_next(request)
        for name, value in SECURITY_HEADERS.items():
            response.headers.setdefault(name, value)
        if path.startswith("/api/"):
            response.headers.setdefault("Cache-Control", "no-store")
        else:
            response.headers.setdefault("Cache-Control", "no-cache")
        return response

    upload_limit = settings.max_files_per_upload * settings.max_file_bytes + 1024 * 1024
    app.add_middleware(BodyLimit, upload_limit=upload_limit)
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=list(settings.allowed_hosts))

    # ------------------------------------------------------------ session and meta
    @app.get("/healthz")
    def health():
        service.store.count()
        return {"status": "ok", "version": __version__}

    @app.get("/api/session")
    def session(request: Request):
        return {"login_required": bool(settings.access_token), "signed_in": signed_in(request)}

    @app.post("/api/session")
    def sign_in(body: Login, response: Response):
        if not settings.access_token:
            return {"signed_in": True}
        if throttle.blocked():
            raise WorkflowError("throttled", "Too many attempts. Wait five minutes and try again.", 429)
        if not hmac.compare_digest(body.token.encode(), settings.access_token.encode()):
            throttle.fail()
            raise WorkflowError("bad_token", "That access token is not correct.", 401)
        response.set_cookie(
            COOKIE, _sign(settings.access_token, int(time.time()) + SESSION_SECONDS),
            max_age=SESSION_SECONDS, httponly=True, samesite="strict", secure=settings.secure_cookies,
        )  # fmt: skip
        return {"signed_in": True}

    @app.delete("/api/session")
    def sign_out(response: Response):
        response.delete_cookie(COOKIE)
        return {"signed_in": False}

    @app.get("/api/meta")
    def meta():
        return {
            "version": __version__, "mode": settings.mode, "engine": service.engine.name,
            "simulated": service.engine.simulated,
            "provider": None if service.engine.simulated else settings.provider,
            "login_required": bool(settings.access_token),
            "limits": {
                "max_file_mb": settings.max_file_mb, "max_pages": settings.max_pages,
                "max_files_per_upload": settings.max_files_per_upload,
                "retention_hours": settings.retention_hours,
            },
            "samples": len(list((settings.samples_dir / "invoices").glob("*.pdf"))),
        }  # fmt: skip

    # ------------------------------------------------------------ documents
    @app.get("/api/documents")
    def list_documents():
        reviewed = service.with_issues()
        counts = {s: sum(r.status == s for r, _ in reviewed) for s in STATUSES}
        approved: dict[str, dict] = {}
        for record, _ in reviewed:
            invoice = record.invoice
            if record.status == "approved" and invoice.currency and invoice.total_amount is not None:
                entry = approved.setdefault(invoice.currency, {"currency": invoice.currency, "count": 0, "total": 0})
                entry["count"] += 1
                entry["total"] += invoice.total_amount
        totals = sorted(approved.values(), key=lambda e: (-e["count"], e["currency"]))
        return {
            "documents": [_summary(r, i) for r, i in reversed(reviewed)],
            "counts": counts,
            "approved_totals": [{**e, "total": str(e["total"])} for e in totals],
        }

    @app.post("/api/documents", status_code=201)
    def upload(files: Annotated[list[UploadFile], File()]):
        if len(files) > settings.max_files_per_upload:
            raise WorkflowError("too_many", f"Upload at most {settings.max_files_per_upload} files at a time.", 422)
        results = []
        for file in files:
            try:
                results.append({"filename": file.filename, "id": service.add_upload(file.filename, file.file)})
            except DocumentError as error:
                results.append({"filename": file.filename, "error": {"code": error.code, "message": error.message}})
        return {"results": results}

    @app.delete("/api/documents")
    def delete_all():
        records = service.store.all()
        for record in records:
            service.delete(record.id)
        return {"deleted": len(records)}

    @app.post("/api/samples", status_code=201)
    def load_samples():
        return {"ids": service.load_samples()}

    @app.get("/api/documents/{doc_id}")
    def get_document(doc_id: str):
        record = service.require(doc_id)
        issues = service.issues_for(doc_id)
        return {
            **_summary(record, issues),
            "invoice": record.invoice.model_dump(mode="json") if record.invoice else None,
            "issues": [i.model_dump() for i in issues],
            "evidence": record.evidence,
            "edited": changed_fields(record.extracted, record.invoice) if record.invoice and record.extracted else [],
            "events": service.store.events(20, doc_id),
        }

    @app.delete("/api/documents/{doc_id}")
    def delete_document(doc_id: str):
        service.delete(doc_id)
        return {"deleted": 1}

    @app.get("/api/documents/{doc_id}/pages/{page}.png")
    def page_image(doc_id: str, page: int):
        image = service.preview(doc_id, page)
        return Response(image, media_type="image/png")

    @app.put("/api/documents/{doc_id}/invoice")
    def save_invoice(doc_id: str, invoice: Invoice):
        service.save(doc_id, invoice)
        return get_document(doc_id)

    @app.post("/api/documents/{doc_id}/approve")
    def approve(doc_id: str, body: Approval):
        service.approve(doc_id, body.accept_errors)
        return get_document(doc_id)

    @app.post("/api/documents/{doc_id}/reject")
    def reject(doc_id: str, body: Rejection):
        service.reject(doc_id, body.reason)
        return get_document(doc_id)

    @app.post("/api/documents/{doc_id}/reopen")
    def reopen(doc_id: str):
        service.reopen(doc_id)
        return get_document(doc_id)

    @app.post("/api/documents/{doc_id}/reprocess", status_code=202)
    def reprocess(doc_id: str):
        service.reprocess(doc_id)
        return get_document(doc_id)

    # ------------------------------------------------------------ history and export
    @app.get("/api/events")
    def events(limit: Annotated[int, Query(ge=1, le=500)] = 200):
        return {"events": service.store.events(limit)}

    @app.get("/api/export")
    def export(
        format: Literal["xlsx", "csv"] = "xlsx",
        sheet: Literal["summary", "line_items", "validation"] = "summary",
        document: Annotated[list[str] | None, Query(max_length=500)] = None,
        include_unapproved: bool = False,
    ):
        states = REVIEWABLE if include_unapproved else ("approved",)
        chosen = [
            (r, i) for r, i in service.with_issues()
            if r.status in states and r.invoice is not None and (document is None or r.id in document)
        ]  # fmt: skip
        if not chosen:
            raise WorkflowError("nothing_to_export", "There are no approved records to export.", 409)
        stamp = dt.datetime.now().strftime("%Y%m%d-%H%M%S")
        if format == "xlsx":
            body, name = exports.to_xlsx(chosen), f"docextract-{stamp}.xlsx"
            media = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
        else:
            body, name = exports.to_csv(chosen, sheet), f"docextract-{sheet.replace('_', '-')}-{stamp}.csv"
            media = "text/csv; charset=utf-8"
        plural = "s" if len(chosen) != 1 else ""
        scope = " (including unapproved)" if include_unapproved else ""
        service.store.log("exported", detail=f"{len(chosen)} record{plural} as {format.upper()}{scope}")
        return Response(body, media_type=media, headers={"Content-Disposition": f'attachment; filename="{name}"'})

    # ------------------------------------------------------------ interface
    app.mount("/static", StaticFiles(directory=STATIC), name="static")

    @app.get("/")
    def index():
        return FileResponse(STATIC / "index.html")

    if not settings.access_token and set(settings.allowed_hosts) - {"localhost", "127.0.0.1", "testserver"}:
        log.warning("No DOCEXTRACT_ACCESS_TOKEN is set: anyone who can reach this server can read the documents.")
    log.info("DocExtract %s: %s", __version__, json.dumps({"mode": settings.mode, "engine": service.engine.name}))
    return app
