"""
Clarium AML Rule Engine

Every applicable jurisdiction is evaluated and the strictest outcome wins. A
transaction is flagged when a mandatory rule fires, or when the combined risk
score reaches AML_HIGH_RISK_SCORE. A blocked country gives status "blocked".
"""

import json
import logging
from dataclasses import asdict, dataclass
from datetime import datetime, timedelta, timezone
from typing import Dict, List, Optional, Tuple

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from ..config import settings
from ..models import AMLCheck, KYCSubmission
from .currency import convert_with, rate_table
from .sanctions import screen_counterparties
from .screening import screen_names

logger = logging.getLogger("clarium.aml")

# Baseline risk by ISO 3166-1 alpha-2 code, 0.0 (low) to 1.0 (very high).
COUNTRY_RISK_SCORES: Dict[str, float] = {
    "AF": 0.95, "KP": 0.98, "IR": 0.92, "SY": 0.93, "YE": 0.88, "LY": 0.85,
    "SO": 0.87, "SD": 0.82, "MM": 0.80, "VE": 0.78, "CU": 0.75, "BY": 0.72,
    "RU": 0.70, "NG": 0.62, "PK": 0.60, "MX": 0.55, "UA": 0.50, "EG": 0.48,
    "CN": 0.45, "TR": 0.42, "US": 0.05, "GB": 0.05, "DE": 0.05, "FR": 0.06,
    "JP": 0.04, "CA": 0.05, "AU": 0.05, "CH": 0.06, "SG": 0.06, "NL": 0.05,
}  # fmt: skip
DEFAULT_COUNTRY_RISK = 0.35

# Bump when the scoring logic changes: stored evaluations name the logic they used.
ENGINE_VERSION = "1"

# Structuring: repeated amounts just under the reporting threshold.
STRUCTURING_BAND = 0.90
STRUCTURING_COUNT = 3
AGGREGATION_WINDOW = timedelta(hours=24)


@dataclass
class AMLResult:
    risk_score: float
    flagged: bool
    blocked: bool
    flag_reasons: List[str]
    pep_match: bool
    pep_details: Optional[List[Dict]]
    pep_screened: bool
    amount_usd: Optional[float]
    evaluation: Dict
    screening_details: Optional[Dict]

    @property
    def status(self) -> str:
        if self.blocked:
            return "blocked"
        return "flagged" if self.flagged else "clear"


@dataclass(frozen=True)
class Facts:
    """Everything about a transaction that does not depend on the jurisdiction."""

    amount: float
    currency: str
    countries: Tuple[str, ...]
    recent_count: Optional[int]  # None without a user_id
    history_usd: Tuple[float, ...]
    pep_match: bool
    kyc_status: Optional[str]  # None when KYC is not required
    manual_hold: bool = False  # counterparty screening wants a person to look


@dataclass(frozen=True)
class Policy:
    """
    Every setting and rate that scoring reads. With the rule sets and the facts
    it fixes the verdict, so a stored evaluation can be repeated exactly.
    """

    usd_per_unit: Dict[str, float]
    velocity_window_minutes: int
    velocity_max_transactions: int
    amount_threshold_usd: float
    high_risk_score: float
    country_risk: Dict[str, float]
    default_country_risk: float


@dataclass(frozen=True)
class Verdict:
    score: float
    flagged: bool
    blocked: bool
    reasons: List[str]

    @property
    def status(self) -> str:
        if self.blocked:
            return "blocked"
        return "flagged" if self.flagged else "clear"


def current_policy(rulesets: Dict[str, Dict], currency: str) -> Policy:
    table = rate_table()
    needed = {"USD", currency.upper()}
    needed |= {str(rules.get("currency", "USD")).upper() for rules in rulesets.values()}
    return Policy(
        usd_per_unit={code: table[code] for code in sorted(needed) if code in table},
        velocity_window_minutes=settings.aml_velocity_window_minutes,
        velocity_max_transactions=settings.aml_velocity_max_transactions,
        amount_threshold_usd=settings.aml_amount_threshold,
        high_risk_score=settings.aml_high_risk_score,
        country_risk=dict(COUNTRY_RISK_SCORES),
        default_country_risk=DEFAULT_COUNTRY_RISK,
    )


def _evaluate(rules: Dict, facts: Facts, policy: Policy) -> Verdict:
    def convert(value: float, source: str, target: str) -> Optional[float]:
        return convert_with(policy.usd_per_unit, value, source, target)

    reasons: List[str] = []
    score = 0.0
    mandatory = False
    blocked = False

    def hit(weight: float, reason: str, *, always_flag: bool = True) -> None:
        nonlocal score, mandatory
        score += weight
        mandatory = mandatory or always_flag
        reasons.append(reason)

    limits = rules.get("transaction_limits", {})
    aml_rules = rules.get("aml_rules", {})
    geo = rules.get("geographic_restrictions", {})
    local = rules.get("currency", "USD")
    amount, currency = facts.amount, facts.currency

    # Amount rules, evaluated in the jurisdiction's own currency
    reporting = aml_rules.get("ctr_threshold") or limits.get("cash_reporting_threshold")
    if not reporting:
        reporting = convert(policy.amount_threshold_usd, "USD", local)

    local_amount = convert(amount, currency, local)
    if local_amount is None or reporting is None:
        hit(0.40, f"No current rate for {currency}: thresholds need manual review")
    else:
        if local_amount >= reporting:
            hit(0.40, f"Amount {amount:.2f} {currency} meets reporting threshold "
                      f"{reporting:.0f} {local}")  # fmt: skip
        maximum = limits.get("max_single_transaction")
        if maximum and local_amount > maximum:
            hit(0.30, f"Amount exceeds single transaction limit {maximum} {local}")

    if (
        facts.recent_count is not None
        and facts.recent_count >= policy.velocity_max_transactions
    ):
        hit(0.35, f"Velocity: {facts.recent_count + 1} transactions in "
                  f"{policy.velocity_window_minutes} minutes")  # fmt: skip

    if (
        facts.recent_count is not None
        and local_amount is not None
        and reporting is not None
    ):
        converted = (convert(a, "USD", local) for a in facts.history_usd)
        history = [a for a in converted if a is not None]

        daily = limits.get("daily_aggregate_limit")
        if daily and sum(history) + local_amount > daily:
            hit(0.35, f"24 hour total exceeds {daily} {local}")

        floor = reporting * STRUCTURING_BAND
        near = [a for a in [*history, local_amount] if floor <= a < reporting]
        if (
            aml_rules.get("structuring_detection")
            and floor <= local_amount < reporting
            and len(near) >= STRUCTURING_COUNT
        ):
            hit(0.40, f"Structuring: {len(near)} transactions just under "
                      f"{reporting:.0f} {local} in 24 hours")  # fmt: skip

    # Geography
    countries = facts.countries
    listed = {
        key: sorted(set(countries) & set(geo.get(key, [])))
        for key in ("blocked_countries", "high_risk_countries", "enhanced_monitoring")
    }
    geo_risk = max(
        (policy.country_risk.get(c, policy.default_country_risk) for c in countries),
        default=policy.default_country_risk,
    )
    if listed["blocked_countries"]:
        blocked = True
        hit(1.0, f"Geographic: blocked country {listed['blocked_countries']}")
    elif listed["high_risk_countries"]:
        hit(geo_risk * 0.50,
            f"Geographic: high risk country {listed['high_risk_countries']}")  # fmt: skip
    elif listed["enhanced_monitoring"]:
        hit(0.25, f"Geographic: monitored country {listed['enhanced_monitoring']}",
            always_flag=False)  # fmt: skip
    elif geo_risk >= 0.70:
        hit(geo_risk * 0.20, f"Geographic: elevated baseline risk {geo_risk:.2f}",
            always_flag=False)  # fmt: skip
    else:
        score += geo_risk * 0.05

    if facts.pep_match:
        hit(0.50, "PEP match")

    # Deliberately vague: the calling service must not learn what matched.
    if facts.manual_hold:
        hit(0.50, "Held for manual compliance review")

    if facts.kyc_status == "rejected":
        blocked = True
        hit(1.0, "Customer failed KYC")
    elif facts.kyc_status not in (None, "verified"):
        hit(0.40, f"Customer is not KYC verified ({facts.kyc_status})")

    score = min(round(score, 4), 1.0)
    flagged = mandatory or score >= policy.high_risk_score
    return Verdict(score, flagged, blocked, reasons if flagged else [])


def evaluate(rulesets: Dict[str, Dict], facts: Facts, policy: Policy) -> Verdict:
    """Every jurisdiction is evaluated and the strictest outcome wins. Pure."""
    verdicts = {
        code: _evaluate(rules, facts, policy) for code, rules in rulesets.items()
    }
    label = len(verdicts) > 1
    return Verdict(
        score=max(v.score for v in verdicts.values()),
        flagged=any(v.flagged for v in verdicts.values()),
        blocked=any(v.blocked for v in verdicts.values()),
        reasons=[
            f"[{code}] {reason}" if label else reason
            for code, verdict in verdicts.items()
            for reason in verdict.reasons
        ],
    )


# Stored evaluations name their engine. When the scoring logic changes, keep the
# old function here under its old number so that old decisions still replay.
ENGINES = {ENGINE_VERSION: evaluate}


def _event_time():
    return func.coalesce(AMLCheck.occurred_at, AMLCheck.checked_at)


async def _recent_count(
    db: AsyncSession,
    user_id: str,
    when: datetime,
    window_minutes: int,
    before_id: Optional[int] = None,
) -> int:
    query = select(func.count(AMLCheck.id)).where(
        AMLCheck.user_id == user_id,
        _event_time() >= when - timedelta(minutes=window_minutes),
        _event_time() <= when,
    )
    if before_id is not None:
        query = query.where(AMLCheck.id < before_id)
    return await db.scalar(query)


async def _with_kyc_names(
    db: AsyncSession, user_id: Optional[str], names: List[Optional[str]]
) -> List[Optional[str]]:
    """The names on a payment, plus those the customer verified."""
    if not user_id:
        return names
    customer = (
        await db.execute(
            select(KYCSubmission.full_name, KYCSubmission.ocr_raw).where(
                KYCSubmission.user_id == user_id
            )
        )
    ).one_or_none()
    if not customer:
        return names
    documents = (customer.ocr_raw or {}).get("document_names", [])
    return [*names, customer.full_name, *documents]


async def gather_again(
    db: AsyncSession,
    check: AMLCheck,
    *,
    velocity_window_minutes: Optional[int],
    screen_again: bool,
) -> Dict:
    """
    What a past check would be told today about its velocity window or the watch
    lists. Read only, and the history counted is only what came before it.
    """
    facts: Dict = {}
    if velocity_window_minutes and check.user_id:
        facts["recent_count"] = await _recent_count(
            db,
            check.user_id,
            check.occurred_at or check.checked_at,
            velocity_window_minutes,
            before_id=check.id,
        )
    if screen_again:
        own = [check.sender_name, check.counterparty_name]
        names = await _with_kyc_names(db, check.user_id, own)
        facts["pep_match"] = bool(await screen_names(db, names))
        screening = await screen_counterparties(own)
        facts["manual_hold"] = bool(screening and screening["status"] != "clear")
    return facts


async def run_aml_check(
    db: AsyncSession,
    *,
    rulesets: Dict[str, Dict],
    transaction_id: str,
    user_id: Optional[str],
    amount: float,
    currency: str,
    source_country: Optional[str] = None,
    destination_country: Optional[str] = None,
    sender_name: Optional[str] = None,
    counterparty_name: Optional[str] = None,
    kyc_status: Optional[str] = None,
    occurred_at: Optional[datetime] = None,
) -> AMLResult:
    when = occurred_at or datetime.now(timezone.utc)
    recent_count: Optional[int] = None
    history: Tuple[float, ...] = ()
    if user_id:
        recent_count = await _recent_count(
            db, user_id, when, settings.aml_velocity_window_minutes
        )
        rows = await db.execute(
            select(AMLCheck.amount_usd).where(
                AMLCheck.user_id == user_id,
                _event_time() >= when - AGGREGATION_WINDOW,
                _event_time() <= when,
                AMLCheck.amount_usd.is_not(None),
            )
        )
        history = tuple(float(value) for value in rows.scalars())

    # PEP screening by name: verified KYC name plus any names on the request
    names = await _with_kyc_names(db, user_id, [sender_name, counterparty_name])
    pep_screened = any(n and n.strip() for n in names)
    matches = await screen_names(db, names) if pep_screened else []

    screening = await screen_counterparties([sender_name, counterparty_name])
    facts = Facts(
        amount=amount,
        currency=currency,
        countries=tuple(c.upper() for c in (source_country, destination_country) if c),
        recent_count=recent_count,
        history_usd=history,
        pep_match=bool(matches),
        kyc_status=kyc_status,
        manual_hold=bool(screening and screening["status"] != "clear"),
    )
    policy = current_policy(rulesets, currency)
    verdict = evaluate(rulesets, facts, policy)
    if verdict.flagged:
        logger.info("AML flagged txn=%s score=%s", transaction_id, verdict.score)

    amount_usd = convert_with(policy.usd_per_unit, amount, currency, "USD")
    return AMLResult(
        risk_score=verdict.score,
        flagged=verdict.flagged,
        blocked=verdict.blocked,
        flag_reasons=verdict.reasons,
        pep_match=bool(matches),
        pep_details=matches or None,
        pep_screened=pep_screened,
        amount_usd=None if amount_usd is None else round(amount_usd, 4),
        screening_details=screening,
        evaluation={
            "engine": ENGINE_VERSION,
            "rulesets": json.loads(json.dumps(rulesets, default=str)),
            "facts": asdict(facts),
            "policy": asdict(policy),
        },
    )
