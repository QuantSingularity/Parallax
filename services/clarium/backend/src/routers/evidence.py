"""
Evidence for decisions made outside Clarium.

evaluate repeats or varies a stored AML evaluation without touching the
database: no case, webhook or audit event. facts gathers again what past checks
were told. seals put the hash of another service's decision record into the
audit chain, and list them so that the service can notice a lost record. erase
removes personal data from past checks.
"""

import secrets
from datetime import datetime
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from ..database import advisory_lock, get_db
from ..models import AMLCheck, AuditEvent, WebhookDelivery
from ..schemas import Identifier
from ..security.auth import Principal, require_eraser, require_service
from ..services.aml_service import (
    ENGINE_VERSION,
    ENGINES,
    Facts,
    Policy,
    gather_again,
)
from ..services.audit_service import log_event
from .dependencies import client_ip

router = APIRouter()

MAX_CASES = 500
ERASED = "erased:"


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class FactsBody(_Strict):
    amount: float = Field(..., gt=0, le=1e12, allow_inf_nan=False)
    currency: str = Field(..., pattern="^[A-Z]{3}$")
    countries: List[str] = Field(..., max_length=2)
    recent_count: Optional[int] = Field(..., ge=0)
    history_usd: List[float] = Field(..., max_length=10_000)
    pep_match: bool
    kyc_status: Optional[str]
    manual_hold: bool


class PolicyBody(_Strict):
    usd_per_unit: Dict[str, float]
    velocity_window_minutes: int = Field(..., gt=0)
    velocity_max_transactions: int = Field(..., ge=0)
    amount_threshold_usd: float = Field(..., ge=0, allow_inf_nan=False)
    high_risk_score: float = Field(..., ge=0, le=1)
    country_risk: Dict[str, float]
    default_country_risk: float = Field(..., ge=0, le=1)


class Case(_Strict):
    engine: str
    rulesets: Dict[str, Dict[str, Any]] = Field(..., min_length=1, max_length=20)
    facts: FactsBody
    policy: PolicyBody


class EvaluateBody(_Strict):
    cases: List[Case] = Field(..., min_length=1, max_length=MAX_CASES)


class TransactionsBody(_Strict):
    transaction_ids: List[Identifier] = Field(..., min_length=1, max_length=MAX_CASES)


class RegatherBody(TransactionsBody):
    velocity_window_minutes: Optional[int] = Field(None, ge=1, le=43_200)
    screen_again: bool = False


class VerdictBody(BaseModel):
    risk_score: float
    flagged: bool
    blocked: bool
    status: str
    flag_reasons: List[str]


class EvaluateResponse(BaseModel):
    engine: str
    verdicts: List[VerdictBody]


class SealBody(_Strict):
    decision_id: Identifier
    record_hash: str = Field(..., pattern="^[0-9a-f]{64}$")


class SealResponse(BaseModel):
    decision_id: str
    record_hash: str
    sealed_at: datetime
    event_hash: str


class SealEntry(BaseModel):
    id: int
    decision_id: str
    record_hash: str


class SealPage(BaseModel):
    seals: List[SealEntry]
    next: Optional[int]


class LookupBody(_Strict):
    decision_ids: List[Identifier] = Field(..., min_length=1, max_length=MAX_CASES)


class LookupResponse(BaseModel):
    seals: Dict[str, str]  # decision id to record hash, sealed ones only


def _verdict(case: Case) -> VerdictBody:
    facts = case.facts.model_dump()
    facts["countries"] = tuple(facts["countries"])
    facts["history_usd"] = tuple(facts["history_usd"])
    try:
        verdict = ENGINES[case.engine](
            case.rulesets, Facts(**facts), Policy(**case.policy.model_dump())
        )
    except (AttributeError, KeyError, TypeError, ValueError) as error:
        raise HTTPException(422, f"These rules cannot be evaluated: {error}") from error
    return VerdictBody(
        risk_score=verdict.score,
        flagged=verdict.flagged,
        blocked=verdict.blocked,
        status=verdict.status,
        flag_reasons=verdict.reasons,
    )


@router.post("/evaluate", response_model=EvaluateResponse)
def evaluate_cases(body: EvaluateBody, _: Principal = Depends(require_service)):
    """Score stored or altered evaluations. Changes nothing."""
    missing = sorted({c.engine for c in body.cases} - set(ENGINES))
    if missing:
        raise HTTPException(409, f"This server has no engine {', '.join(missing)}")
    return EvaluateResponse(
        engine=ENGINE_VERSION, verdicts=[_verdict(case) for case in body.cases]
    )


async def _find_seal(db: AsyncSession, decision_id: str) -> Optional[AuditEvent]:
    return await db.scalar(
        select(AuditEvent)
        .where(
            AuditEvent.entity_type == "decision",
            AuditEvent.entity_id == decision_id,
            AuditEvent.event_type == "decision.sealed",
        )
        .order_by(AuditEvent.id.asc())
        .limit(1)
    )


def _seal(event: AuditEvent) -> SealResponse:
    return SealResponse(
        decision_id=event.entity_id,
        record_hash=event.payload["record_hash"],
        sealed_at=event.created_at,
        event_hash=event.this_hash,
    )


@router.post("/seals", response_model=SealResponse, status_code=201)
async def seal_decision(
    body: SealBody,
    request: Request,
    response: Response,
    principal: Principal = Depends(require_service),
    db: AsyncSession = Depends(get_db),
):
    """Record a decision hash once. A different hash for the same id conflicts."""
    await advisory_lock(db, f"seal:{body.decision_id}")
    existing = await _find_seal(db, body.decision_id)
    if existing:
        if existing.payload["record_hash"] != body.record_hash:
            raise HTTPException(409, "This decision was sealed with a different hash")
        response.status_code = 200
        return _seal(existing)
    event = await log_event(
        db,
        entity_type="decision",
        entity_id=body.decision_id,
        event_type="decision.sealed",
        payload={"record_hash": body.record_hash},
        actor_id=principal.name,
        ip_address=client_ip(request),
    )
    sealed = _seal(event)
    await db.commit()
    return sealed


@router.post("/seals/lookup", response_model=LookupResponse)
async def find_seals(
    body: LookupBody,
    _: Principal = Depends(require_service),
    db: AsyncSession = Depends(get_db),
):
    """The sealed hash of each decision asked for. The first seal counts."""
    events = await db.scalars(
        select(AuditEvent)
        .where(
            AuditEvent.entity_type == "decision",
            AuditEvent.entity_id.in_(body.decision_ids),
            AuditEvent.event_type == "decision.sealed",
        )
        .order_by(AuditEvent.id.desc())
    )
    return LookupResponse(
        seals={event.entity_id: event.payload["record_hash"] for event in events}
    )


@router.get("/seals/{decision_id}", response_model=SealResponse)
async def get_seal(
    decision_id: Identifier,
    _: Principal = Depends(require_service),
    db: AsyncSession = Depends(get_db),
):
    event = await _find_seal(db, decision_id)
    if not event:
        raise HTTPException(404, "This decision has not been sealed")
    return _seal(event)


@router.get("/seals", response_model=SealPage)
async def list_seals(
    after: int = Query(0, ge=0),
    limit: int = Query(MAX_CASES, ge=1, le=MAX_CASES),
    _: Principal = Depends(require_service),
    db: AsyncSession = Depends(get_db),
):
    """Every sealed decision, oldest first. next is where the following page starts."""
    events = list(
        await db.scalars(
            select(AuditEvent)
            .where(
                AuditEvent.entity_type == "decision",
                AuditEvent.event_type == "decision.sealed",
                AuditEvent.id > after,
            )
            .order_by(AuditEvent.id.asc())
            .limit(limit)
        )
    )
    return SealPage(
        seals=[
            SealEntry(
                id=event.id,
                decision_id=event.entity_id,
                record_hash=event.payload["record_hash"],
            )
            for event in events
        ],
        next=events[-1].id if len(events) == limit else None,
    )


async def _checks(db: AsyncSession, transaction_ids: List[str]) -> List[AMLCheck]:
    query = select(AMLCheck).where(AMLCheck.transaction_id.in_(transaction_ids))
    return list(await db.scalars(query))


@router.post("/facts")
async def facts_again(
    body: RegatherBody,
    _: Principal = Depends(require_service),
    db: AsyncSession = Depends(get_db),
):
    """Gather what past checks were told again, under other settings. Read only."""
    found = {}
    for check in await _checks(db, body.transaction_ids):
        # Without the names and the customer there is nothing to look up.
        if (check.user_id or "").startswith(ERASED):
            continue
        found[check.transaction_id] = await gather_again(
            db,
            check,
            velocity_window_minutes=body.velocity_window_minutes,
            screen_again=body.screen_again,
        )
    return {"facts": found}


@router.post("/erase")
async def erase_personal_data(
    body: TransactionsBody,
    request: Request,
    principal: Principal = Depends(require_eraser),
    db: AsyncSession = Depends(get_db),
):
    """
    Remove names and the customer's identity from past checks. Amounts, verdicts
    and the audit chain stay, none of which hold them. Retention duties are the
    caller's to check first.
    """
    checks = await _checks(db, body.transaction_ids)
    aliases: Dict[str, str] = {}
    for check in checks:
        if check.user_id and not check.user_id.startswith(ERASED):
            check.user_id = aliases.setdefault(
                check.user_id, ERASED + secrets.token_hex(16)
            )
        check.sender_name = None
        check.counterparty_name = None
        check.pep_match_details = None
        check.screening_details = None
        await log_event(
            db,
            entity_type="aml",
            entity_id=check.transaction_id,
            event_type="aml.erased",
            payload={},
            actor_id=principal.name,
            ip_address=client_ip(request),
        )
    # Notifications about these payments carry the customer id too.
    subject = WebhookDelivery.payload["transaction_id"].as_string()
    for delivery in await db.scalars(
        select(WebhookDelivery).where(subject.in_(body.transaction_ids))
    ):
        delivery.payload = {k: v for k, v in delivery.payload.items() if k != "user_id"}
    await db.commit()
    return {"erased": len(checks)}
