"""HTTP API of the decision service."""

import asyncio
import logging
import secrets
from contextlib import asynccontextmanager
from datetime import datetime
from pathlib import Path
from typing import Annotated, Literal, Optional

from fastapi import Depends, FastAPI, Header, HTTPException, Query, Request
from fastapi.responses import FileResponse, JSONResponse
from pydantic import (
    AwareDatetime,
    BaseModel,
    ConfigDict,
    Field,
    StringConstraints,
    field_validator,
)
from sqlalchemy import text

from . import background
from .bank import (
    PREFIX,
    BadEvent,
    BadSignature,
    NotConnected,
    connect,
    enqueue,
    inbox,
    retry_failed,
    verify_signature,
)
from .clients import (
    BridgeX,
    Clarium,
    Cortex,
    DataSync,
    Drift,
    Registry,
    UpstreamError,
    WrongVersion,
)
from .config import Settings, load_settings
from .database import open_database
from .drift import NotReady, check, current_mode, resume, set_baseline
from .feedback import label, labels, report
from .migrations import migrate
from .outcome import LIVE
from .receipts import issue
from .replay import replay
from .service import Conflict, Damaged, Erased, Parallax
from .telemetry import instrument
from .whatif import BadChange, Changes, what_if

logger = logging.getLogger("parallax")

Identifier = Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9_.:@-]{1,128}$")]
Country = Annotated[str, StringConstraints(pattern=r"^[A-Z]{2}$")]
Name = Annotated[str, StringConstraints(max_length=512, pattern=r"^[^\x00]*$")]
MAX_SELECTED = 5000
MAX_WEBHOOK_BYTES = 64 * 1024
UI = Path(__file__).parent / "ui"
UI_FILES = {"": "index.html", "app.js": "app.js", "app.css": "app.css"}
UI_HEADERS = {
    "Content-Security-Policy": "default-src 'none'; script-src 'self'; "
    "style-src 'self'; connect-src 'self'; base-uri 'none'; "
    "form-action 'none'; frame-ancestors 'none'",
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "no-referrer",
}


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Payment(_Strict):
    transaction_id: Identifier
    customer_id: Identifier
    amount: float = Field(..., gt=0, le=1e12, allow_inf_nan=False)
    currency: str = Field("USD", pattern="^[A-Za-z]{3}$")
    source_country: Optional[Country] = None
    destination_country: Optional[Country] = None
    sender_name: Optional[Name] = None
    counterparty_name: Optional[Name] = None
    occurred_at: Optional[AwareDatetime] = None

    @field_validator("transaction_id", "customer_id")
    @classmethod
    def _not_reserved(cls, value: str) -> str:
        if value.startswith(PREFIX):
            raise ValueError(f"'{PREFIX}' is reserved for the bank feed")
        return value

    @field_validator("currency")
    @classmethod
    def _upper(cls, value: str) -> str:
        return value.upper()


class Selection(_Strict):
    since: Optional[AwareDatetime] = None
    until: Optional[AwareDatetime] = None
    limit: int = Field(MAX_SELECTED, ge=1, le=MAX_SELECTED)
    after: Optional[int] = Field(None, ge=0)  # continues where a page ended


class Verdict(_Strict):
    label: Literal["fraud", "legitimate"]


class WhatIf(Selection):
    changes: Changes


class Connect(_Strict):
    institution_id: Identifier = "chase"


def build(settings: Settings, **transports) -> FastAPI:
    """transports lets tests stand in for the three services."""

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        engine, sessions = open_database(settings.database_url)
        await migrate(engine)
        app.state.parallax = Parallax(
            settings,
            sessions,
            Clarium(
                settings.clarium_url,
                settings.clarium_api_key,
                transports.get("clarium"),
            ),
            Cortex(
                settings.cortex_url,
                settings.cortex_api_key,
                transports.get("cortex"),
            ),
            DataSync(
                settings.datasync_url,
                settings.datasync_api_key,
                transports.get("datasync"),
            ),
        )
        app.state.bridgex = (
            BridgeX(
                settings.bridgex_url,
                settings.bridgex_client_id,
                settings.bridgex_client_secret,
                transports.get("bridgex"),
            )
            if settings.bridgex_url
            else None
        )
        app.state.drift = (
            Drift(settings.drift_url, settings.drift_api_key, transports.get("drift"))
            if settings.drift_url
            else None
        )
        app.state.registry = (
            Registry(
                settings.registry_url,
                settings.drift_api_key,
                transports.get("registry"),
            )
            if settings.registry_url and settings.drift_api_key
            else None
        )
        app.state.wake = asyncio.Event()
        tasks = background.start(
            app.state.parallax,
            app.state.bridgex,
            app.state.drift,
            app.state.registry,
            app.state.wake,
        )
        yield
        await background.stop(tasks)
        for client in (app.state.bridgex, app.state.drift, app.state.registry):
            if client:
                await client.close()
        await app.state.parallax.close()
        await engine.dispose()

    app = FastAPI(title="Parallax", version="0.1.0", lifespan=lifespan)
    instrument(app)

    def parallax(request: Request) -> Parallax:
        return request.app.state.parallax

    async def selected(service: Parallax, body: Selection):
        """The rows asked for, and where to go on when the limit left some out."""
        rows = await service.decisions(
            body.since, body.until, limit=body.limit + 1, after=body.after
        )
        page = rows[: body.limit]
        more = len(rows) > body.limit
        return page, {
            "truncated": more,
            "next_after": page[-1].seq if more else None,
        }

    def require(*accepted: str):
        def check(x_api_key: str = Header("")):
            given = x_api_key.encode()
            if not any(secrets.compare_digest(given, k.encode()) for k in accepted):
                raise HTTPException(401, "A valid X-API-Key is required")

        return check

    def bridgex(request: Request) -> BridgeX:
        if request.app.state.bridgex is None:
            raise HTTPException(404, "The bank feed is not configured")
        return request.app.state.bridgex

    def drift(request: Request) -> Drift:
        if request.app.state.drift is None:
            raise HTTPException(404, "The drift guard is not configured")
        return request.app.state.drift

    async def record_of(service: Parallax, decision_id: str):
        row = await service.find(decision_id=decision_id)
        if not row:
            raise HTTPException(404, "No such decision")
        try:
            return row, await service.read_record(row)
        except Erased as error:
            raise HTTPException(410, "This customer has been erased") from error
        except Damaged as error:
            raise HTTPException(500, f"Record failed its integrity check: {error}")

    caller = Depends(require(settings.api_key, settings.admin_key))
    admin = Depends(require(settings.admin_key))

    @app.exception_handler(UpstreamError)
    async def upstream(_: Request, error: UpstreamError):
        # The payment itself was refused: tell the caller why.
        if error.service == "clarium" and error.status in (403, 409, 422):
            return JSONResponse({"detail": error.detail}, status_code=error.status)
        logger.error("%s", error)
        problem = (
            "is not the version Parallax needs"
            if isinstance(error, WrongVersion)
            else "is unavailable"
        )
        return JSONResponse(
            {"detail": f"{error.service} {problem}, so nothing was decided"},
            status_code=503,
            headers={"Retry-After": "5"},
        )

    @app.get("/health")
    async def health(service: Parallax = Depends(parallax)):
        async with service.sessions() as db:
            await db.execute(text("SELECT 1"))
        return {"status": "ok"}

    @app.post("/v1/decisions", status_code=201, dependencies=[caller])
    async def create_decision(body: Payment, service: Parallax = Depends(parallax)):
        payment = body.model_dump(mode="json", exclude_none=True)
        try:
            return await service.decide(payment)
        except Conflict as error:
            raise HTTPException(409, str(error)) from error
        except Erased as error:
            raise HTTPException(410, "This customer has been erased") from error

    @app.get("/v1/decisions", dependencies=[admin])
    async def list_decisions(
        outcome: Optional[Literal["approve", "review", "block"]] = None,
        since: Optional[datetime] = None,
        limit: int = Query(100, ge=1, le=MAX_SELECTED),
        customer_id: Optional[Identifier] = None,
        newest_first: bool = False,
        service: Parallax = Depends(parallax),
    ):
        rows = await service.decisions(
            since=since,
            outcome=outcome,
            limit=limit,
            customer_id=customer_id,
            newest_first=newest_first,
        )
        return [
            {
                "decision_id": row.decision_id,
                "transaction_id": row.transaction_id,
                "created_at": row.created_at.isoformat(),
                "outcome": row.outcome,
                "score": row.score,
                "sealed": row.sealed_at is not None,
            }
            for row in rows
        ]

    @app.get("/v1/decisions/{decision_id}", dependencies=[admin])
    async def get_decision(decision_id: str, service: Parallax = Depends(parallax)):
        row, record = await record_of(service, decision_id)
        return {
            "label": (await labels(service.sessions, [decision_id])).get(decision_id),
            "record": record,
            "record_hash": row.record_hash,
            "signature": row.signature,
            "public_key": service.keys.public_key(),
            "sealed": row.sealed_at is not None,
        }

    @app.get("/v1/decisions/{decision_id}/receipt", dependencies=[admin])
    async def get_receipt(
        decision_id: str,
        include_record: bool = False,
        service: Parallax = Depends(parallax),
    ):
        row, record = await record_of(service, decision_id)
        return issue(service.keys, record, row.record_hash, include_record)

    @app.get("/v1/public-key")
    async def public_key(service: Parallax = Depends(parallax)):
        return {
            "algorithm": "Ed25519",
            "public_key": service.keys.public_key(),
            "key_id": service.keys.signing_key_id(),
            "retired": list(service.keys.retired),
        }

    @app.post("/v1/bank/connect", dependencies=[admin])
    async def bank_connect(
        body: Connect,
        service: Parallax = Depends(parallax),
        feed: BridgeX = Depends(bridgex),
    ):
        return await connect(service, feed, body.institution_id)

    @app.post("/v1/bank/webhook", status_code=202)
    async def bank_webhook(
        request: Request,
        x_bridgex_signature: str = Header(""),
        service: Parallax = Depends(parallax),
        feed: BridgeX = Depends(bridgex),
    ):
        """No API key: BridgeX proves itself by signing the body."""
        raw = bytearray()
        async for chunk in request.stream():
            raw += chunk
            if len(raw) > MAX_WEBHOOK_BYTES:
                raise HTTPException(413, "Body too large")
        try:
            await verify_signature(service, bytes(raw), x_bridgex_signature)
        except NotConnected as error:
            raise HTTPException(409, "The bank feed is not connected") from error
        except BadSignature as error:
            raise HTTPException(401, "Bad signature") from error
        try:
            queued = await enqueue(service, bytes(raw))
        except BadEvent as error:
            raise HTTPException(422, str(error)) from error
        if queued:
            request.app.state.wake.set()
        return {"queued": queued}

    @app.get("/v1/bank/events", dependencies=[admin])
    async def bank_events(service: Parallax = Depends(parallax)):
        return await inbox(service)

    @app.post("/v1/bank/events/retry", dependencies=[admin])
    async def bank_retry(request: Request, service: Parallax = Depends(parallax)):
        count = await retry_failed(service)
        request.app.state.wake.set()
        return {"retried": count}

    @app.post("/v1/decisions/{decision_id}/feedback", dependencies=[admin])
    async def give_feedback(
        decision_id: str, body: Verdict, service: Parallax = Depends(parallax)
    ):
        """What an investigator found. The newest label counts."""
        if not await service.find(decision_id=decision_id):
            raise HTTPException(404, "No such decision")
        await label(service.sessions, decision_id, body.label)
        return {"decision_id": decision_id, "label": body.label}

    @app.get("/v1/feedback", dependencies=[admin])
    async def feedback_report(service: Parallax = Depends(parallax)):
        return await report(service)

    @app.post("/v1/audit", dependencies=[admin])
    async def audit(service: Parallax = Depends(parallax)):
        """Look for sealed decisions whose rows are gone."""
        return await service.missing_rows()

    @app.get("/v1/drift", dependencies=[admin])
    async def drift_status(service: Parallax = Depends(parallax)):
        name = settings.model_name
        return {"model": name, "mode": await current_mode(service.sessions, name)}

    @app.post("/v1/drift/baseline", dependencies=[admin])
    async def drift_baseline(
        service: Parallax = Depends(parallax), detector: Drift = Depends(drift)
    ):
        try:
            return await set_baseline(service, detector)
        except NotReady as error:
            raise HTTPException(409, str(error)) from error

    @app.post("/v1/drift/check", dependencies=[admin])
    async def drift_check(
        service: Parallax = Depends(parallax), detector: Drift = Depends(drift)
    ):
        try:
            return await check(service, detector)
        except NotReady as error:
            raise HTTPException(409, str(error)) from error

    @app.post("/v1/drift/resume", dependencies=[admin])
    async def drift_resume(service: Parallax = Depends(parallax)):
        """A person gives the model its say back."""
        await resume(service.sessions, settings.model_name)
        return {"model": settings.model_name, "mode": LIVE}

    @app.get("/ui", include_in_schema=False)
    @app.get("/ui/{name}", include_in_schema=False)
    async def ui(name: str = ""):
        """The dashboard holds no data: it asks the API with the key you type."""
        if name not in UI_FILES:
            raise HTTPException(404, "Not found")
        return FileResponse(UI / UI_FILES[name], headers=UI_HEADERS)

    @app.delete("/v1/customers/{customer_id}/key", dependencies=[admin])
    async def erase(
        customer_id: str,
        clarium: bool = False,
        service: Parallax = Depends(parallax),
    ):
        """
        Destroy the customer's key. With clarium=true also remove their names and
        identity from Clarium's copies, so check retention duties first.
        """
        result = {}
        if clarium:
            # First, so that a failure leaves everything to be tried again.
            ids = await service.transaction_ids(customer_id)
            result["clarium_erased"] = await service.clarium.erase(ids)
        result["keys_destroyed"] = await service.erase_customer(customer_id)
        return result

    @app.post("/v1/replay", dependencies=[admin])
    async def run_replay(body: Selection, service: Parallax = Depends(parallax)):
        rows, page = await selected(service, body)
        return {**await replay(service, rows), **page}

    @app.post("/v1/whatif", dependencies=[admin])
    async def run_what_if(body: WhatIf, service: Parallax = Depends(parallax)):
        rows, page = await selected(service, body)
        try:
            result = await what_if(service, rows, body.changes)
            return {**result, **page}
        except BadChange as error:
            raise HTTPException(422, str(error)) from error

    @app.post("/v1/seals/retry", dependencies=[admin])
    async def retry_seals(service: Parallax = Depends(parallax)):
        return {"sealed": await service.seal_pending()}

    return app


def create_app() -> FastAPI:
    return build(load_settings())
