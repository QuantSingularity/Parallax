"""HTTP API of the decision service."""

import logging
import secrets
from contextlib import asynccontextmanager
from datetime import datetime
from typing import Annotated, Literal, Optional

from fastapi import Depends, FastAPI, Header, HTTPException, Query, Request
from fastapi.responses import JSONResponse
from pydantic import (
    AwareDatetime,
    BaseModel,
    ConfigDict,
    Field,
    StringConstraints,
    field_validator,
)
from sqlalchemy import text

from .clients import Clarium, Cortex, DataSync, UpstreamError
from .config import Settings, load_settings
from .database import create_tables, open_database
from .replay import replay
from .service import Conflict, Damaged, Erased, Parallax
from .telemetry import instrument
from .whatif import BadChange, Changes, what_if

logger = logging.getLogger("parallax")

Identifier = Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9_.:@-]{1,128}$")]
Country = Annotated[str, StringConstraints(pattern=r"^[A-Z]{2}$")]
Name = Annotated[str, StringConstraints(max_length=512, pattern=r"^[^\x00]*$")]
MAX_SELECTED = 5000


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

    @field_validator("currency")
    @classmethod
    def _upper(cls, value: str) -> str:
        return value.upper()


class Selection(_Strict):
    since: Optional[AwareDatetime] = None
    until: Optional[AwareDatetime] = None
    limit: int = Field(MAX_SELECTED, ge=1, le=MAX_SELECTED)


class WhatIf(Selection):
    changes: Changes


def build(settings: Settings, **transports) -> FastAPI:
    """transports lets tests stand in for the three services."""

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        engine, sessions = open_database(settings.database_url)
        await create_tables(engine)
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
        yield
        await app.state.parallax.close()
        await engine.dispose()

    app = FastAPI(title="Parallax", version="0.1.0", lifespan=lifespan)
    instrument(app)

    def parallax(request: Request) -> Parallax:
        return request.app.state.parallax

    async def selected(service: Parallax, body: Selection):
        """The rows asked for, and whether the limit left some of them out."""
        rows = await service.decisions(body.since, body.until, limit=body.limit + 1)
        return rows[: body.limit], len(rows) > body.limit

    def require(*accepted: str):
        def check(x_api_key: str = Header("")):
            given = x_api_key.encode()
            if not any(secrets.compare_digest(given, k.encode()) for k in accepted):
                raise HTTPException(401, "A valid X-API-Key is required")

        return check

    caller = Depends(require(settings.api_key, settings.admin_key))
    admin = Depends(require(settings.admin_key))

    @app.exception_handler(UpstreamError)
    async def upstream(_: Request, error: UpstreamError):
        # The payment itself was refused: tell the caller why.
        if error.service == "clarium" and error.status in (403, 409, 422):
            return JSONResponse({"detail": error.detail}, status_code=error.status)
        logger.error("%s", error)
        return JSONResponse(
            {"detail": f"{error.service} is unavailable, so nothing was decided"},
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
        service: Parallax = Depends(parallax),
    ):
        rows = await service.decisions(since=since, outcome=outcome, limit=limit)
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
        row = await service.find(decision_id=decision_id)
        if not row:
            raise HTTPException(404, "No such decision")
        try:
            record = await service.read_record(row)
        except Erased as error:
            raise HTTPException(410, "This customer has been erased") from error
        except Damaged as error:
            raise HTTPException(500, f"Record failed its integrity check: {error}")
        return {
            "record": record,
            "record_hash": row.record_hash,
            "signature": row.signature,
            "public_key": service.keys.public_key(),
            "sealed": row.sealed_at is not None,
        }

    @app.delete("/v1/customers/{customer_id}/key", dependencies=[admin])
    async def erase(customer_id: str, service: Parallax = Depends(parallax)):
        return {"keys_destroyed": await service.erase_customer(customer_id)}

    @app.post("/v1/replay", dependencies=[admin])
    async def run_replay(body: Selection, service: Parallax = Depends(parallax)):
        rows, truncated = await selected(service, body)
        return {**await replay(service, rows), "truncated": truncated}

    @app.post("/v1/whatif", dependencies=[admin])
    async def run_what_if(body: WhatIf, service: Parallax = Depends(parallax)):
        rows, truncated = await selected(service, body)
        try:
            result = await what_if(service, rows, body.changes)
            return {**result, "truncated": truncated}
        except BadChange as error:
            raise HTTPException(422, str(error)) from error

    @app.post("/v1/seals/retry", dependencies=[admin])
    async def retry_seals(service: Parallax = Depends(parallax)):
        return {"sealed": await service.seal_pending()}

    return app


def create_app() -> FastAPI:
    return build(load_settings())
