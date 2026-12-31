"""
What if: run past decisions under changed rules, thresholds or another model.

Read only. It calls no route that creates a case, webhook, audit event or
prediction log, and it writes nothing. What the rules were told about a payment
is taken from its record. When the change is to how facts are gathered (the
velocity window, the watch lists), Clarium gathers them again, as of the payment.
"""

import copy
from collections import Counter
from typing import Annotated, Any, Dict, List, Literal, Optional

from pydantic import BaseModel, ConfigDict, Field, StringConstraints

from .database import Decision
from .feedback import FRAUD, labels
from .outcome import LIVE, decide
from .patterns import find
from .replay import load, model_scores
from .service import Parallax


class BadChange(ValueError):
    pass


Countries = List[Annotated[str, StringConstraints(pattern=r"^[A-Z]{2}$")]]
Money = Optional[Annotated[float, Field(ge=0, allow_inf_nan=False)]]
Share = Annotated[float, Field(ge=0, le=1)]


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


# Only what the rule engine reads, so that a misspelt setting is an error and
# not a simulation in which nothing changes.
class Limits(_Strict):
    cash_reporting_threshold: Money = None
    max_single_transaction: Money = None
    daily_aggregate_limit: Money = None


class AmlRules(_Strict):
    ctr_threshold: Money = None  # wins over cash_reporting_threshold
    structuring_detection: bool = False


class Geography(_Strict):
    blocked_countries: Countries = []
    high_risk_countries: Countries = []
    enhanced_monitoring: Countries = []


class RulePatch(_Strict):
    transaction_limits: Limits = Limits()
    aml_rules: AmlRules = AmlRules()
    geographic_restrictions: Geography = Geography()


class PolicyPatch(_Strict):
    amount_threshold_usd: Annotated[float, Field(ge=0, allow_inf_nan=False)] = 0
    high_risk_score: Share = 0
    velocity_max_transactions: Annotated[int, Field(ge=0)] = 0


class ThresholdPatch(_Strict):
    review_score: Share = 0
    block_score: Share = 0


class PatternPatch(_Strict):
    minimum_usd: Annotated[float, Field(ge=0, allow_inf_nan=False)] = 0
    volatile_market: Share = 0
    pass_through_share: Annotated[float, Field(ge=0, allow_inf_nan=False)] = 0
    repeat_count: Annotated[int, Field(ge=1)] = 1


class Changes(_Strict):
    """Only the settings named are changed."""

    rules: Dict[str, RulePatch] = {}  # by jurisdiction code, or "*" for all
    policy: PolicyPatch = PolicyPatch()
    thresholds: ThresholdPatch = ThresholdPatch()
    patterns: PatternPatch = PatternPatch()
    # "shadow" shows what rules and patterns alone would have decided.
    model_mode: Optional[Literal["live", "shadow"]] = None
    # false shows what the decisions owe to market data.
    use_market: Optional[bool] = None
    # Facts gathered again: a different velocity window, today's watch lists.
    velocity_window_minutes: Optional[Annotated[int, Field(ge=1, le=43_200)]] = None
    screen_again: Optional[bool] = None
    model_version: Optional[
        Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9_.-]{1,64}$")]
    ] = None

    def patch(self) -> Dict[str, Any]:
        return self.model_dump(exclude_unset=True)


def merge(base: Any, patch: Any) -> Any:
    """Patch mappings key by key. Anything else, lists included, is replaced."""
    if not isinstance(base, dict) or not isinstance(patch, dict):
        return copy.deepcopy(patch)
    result = dict(base)
    for key, value in patch.items():
        result[key] = merge(base.get(key), value)
    return result


def altered(evaluation: Dict[str, Any], changes: Dict[str, Any]) -> Dict[str, Any]:
    result = copy.deepcopy(evaluation)
    patches = changes.get("rules") or {}
    for code in result["rulesets"]:
        for key in ("*", code):
            if key in patches:
                result["rulesets"][code] = merge(result["rulesets"][code], patches[key])
    result["policy"].update(changes.get("policy") or {})
    return result


async def what_if(
    parallax: Parallax,
    rows: List[Decision],
    requested: Changes,
) -> Dict[str, Any]:
    changes = requested.patch()
    if all(value in (None, {}) for value in changes.values()):
        raise BadChange("Name at least one change")
    records, damaged, erased = await load(parallax, rows)
    codes = {c for _, r in records for c in r["rules"]["evaluation"]["rulesets"]}
    unused = set(changes.get("rules") or {}) - codes - {"*"}
    if records and unused:
        raise BadChange(
            f"No decision used rules for {', '.join(sorted(unused))}; "
            f"they used {', '.join(sorted(codes))}"
        )

    gather = {
        key: changes[key]
        for key in ("velocity_window_minutes", "screen_again")
        if changes.get(key)
    }
    regathered: Dict[str, Dict[str, Any]] = {}
    if gather and records:
        regathered = await parallax.clarium.facts(
            [r["payment"]["transaction_id"] for _, r in records], gather
        )
    cases = []
    for _, record in records:
        case = altered(record["rules"]["evaluation"], changes)
        # Erased or unknown checks have nothing to gather again.
        again = regathered.get(record["payment"]["transaction_id"], {})
        case["facts"] = {**case["facts"], **again}
        window = gather.get("velocity_window_minutes")
        if window and "recent_count" in again:
            case["policy"] = {**case["policy"], "velocity_window_minutes": window}
        cases.append(case)
    verdicts = await parallax.clarium.evaluate(cases)
    version: Optional[str] = changes.get("model_version")
    use_market = changes.get("use_market") is not False
    features = {
        row.decision_id: {
            **r["model"]["features"],
            **({} if use_market else {"market_volatility": 0.0}),
        }
        for row, r in records
    }
    rescored: Dict[str, Dict[str, Any]] = {}
    if version or not use_market:
        rescored = await model_scores(
            parallax,
            [
                (row.decision_id, r["model"]["name"], v, features[row.decision_id])
                for row, r in records
                if (v := version or r["model"]["version"])
            ],
        )
        failures = [v["error"] for v in rescored.values() if "error" in v]
        if failures:
            raise BadChange(f"Cannot score: {failures[0]}")

    known = await labels(parallax.sessions, [row.decision_id for row, _ in records])
    changed, moves, labelled = [], Counter(), Counter()
    for (row, record), verdict in zip(records, verdicts):
        thresholds = {**record["thresholds"], **(changes.get("thresholds") or {})}
        score = rescored.get(row.decision_id, {"score": row.score})["score"]
        patterns = record["patterns"]
        hits = find(
            features[row.decision_id],
            record["rules"]["evaluation"]["facts"],
            patterns["context"],
            record["market"] if use_market else None,
            {**patterns["settings"], **(changes.get("patterns") or {})},
        )
        outcome, reasons = decide(
            verdict,
            score,
            thresholds,
            hits=hits,
            mode=changes.get("model_mode") or record["model"].get("mode", LIVE),
            settled=record["source"] == "bank",
        )
        if outcome == row.outcome:
            continue
        # What the change would do to cases whose truth is known.
        if (row.outcome == "approve") != (outcome == "approve"):
            truth = known.get(row.decision_id)
            if truth:
                now = "stopped" if row.outcome == "approve" else "approved"
                kind = "fraud" if truth == FRAUD else "legitimate"
                labelled[f"{kind} now {now}"] += 1
        moves[f"{row.outcome} -> {outcome}"] += 1
        changed.append(
            {
                "decision_id": row.decision_id,
                "transaction_id": row.transaction_id,
                "before": row.outcome,
                "after": outcome,
                "reasons": reasons,
            }
        )

    return {
        "evaluated": len(records),
        "unchanged": len(records) - len(changed),
        "erased": erased,
        "unreadable": sorted(damaged),
        "moves": dict(sorted(moves.items())),
        "labelled": dict(sorted(labelled.items())),
        "changed": changed,
    }
