"""How rules, patterns and the model score become one outcome. Pure."""

from typing import Any, Dict, List, Optional, Sequence, Tuple

APPROVE, REVIEW, BLOCK = "approve", "review", "block"
LIVE, SHADOW = "live", "shadow"


def decide(
    verdict: Dict[str, Any],
    score: Optional[float],
    thresholds: Dict[str, float],
    *,
    hits: Sequence[Dict[str, str]] = (),
    mode: str = LIVE,
    settled: bool = False,
) -> Tuple[str, List[str]]:
    """
    Rules can block on their own. A missing score never approves.

    In shadow mode the score is recorded but has no say. A settled payment has
    already happened, so it can be flagged but not blocked.
    """
    reasons = list(verdict["flag_reasons"]) + [hit["reason"] for hit in hits]
    used = score if mode == LIVE else None
    if mode == SHADOW:
        reasons.append("The model is in shadow mode, so rules decided")
    elif score is None:
        reasons.append("Model unavailable, so a person has to look")
    elif score >= thresholds["review_score"]:
        level = "block" if score >= thresholds["block_score"] else "review"
        limit = thresholds[f"{level}_score"]
        reasons.append(f"Model score {score:.2f} is at or above {limit:.2f}")

    blocked = verdict["status"] == "blocked" or (
        used is not None and used >= thresholds["block_score"]
    )
    if blocked and not settled:
        return BLOCK, reasons
    if blocked:
        reasons.append("Already settled, so it can be flagged but not stopped")
        return REVIEW, reasons
    unsure = mode == LIVE and (used is None or used >= thresholds["review_score"])
    if verdict["flagged"] or hits or unsure:
        return REVIEW, reasons
    return APPROVE, reasons
