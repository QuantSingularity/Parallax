"""
Evidence for decisions made outside Clarium.

evaluate repeats or varies a stored AML evaluation without touching the
database: no case, webhook or audit event. seals put the hash of another
service's decision record into the audit chain.
"""

from datetime import datetime
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from ..database import advisory_lock, get_db
from ..models import AuditEvent
from ..schemas import Identifier
from ..security.auth import Principal, require_service
from ..services.aml_service import ENGINE_VERSION, Facts, Policy, evaluate
from ..services.audit_service import log_event
from .dependencies import client_ip

router = APIRouter()

MAX_CASES = 500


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


class LookupBody(_Strict):
    decision_ids: List[Identifier] = Field(..., min_length=1, max_length=MAX_CASES)


class LookupResponse(BaseModel):
    seals: Dict[str, str]  # decision id to record hash, sealed ones only


def _verdict(case: Case) -> VerdictBody:
    facts = case.facts.model_dump()
    facts["countries"] = tuple(facts["countries"])
    facts["history_usd"] = tuple(facts["history_usd"])
    try:
        verdict = evaluate(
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
    if any(case.engine != ENGINE_VERSION for case in body.cases):
        raise HTTPException(
            409, f"This server scores with engine {ENGINE_VERSION} only"
        )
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
