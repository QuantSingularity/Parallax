"""How rule verdict and model score become one outcome. Pure."""

from typing import Any, Dict, List, Optional, Tuple

APPROVE, REVIEW, BLOCK = "approve", "review", "block"


def decide(
    verdict: Dict[str, Any], score: Optional[float], thresholds: Dict[str, float]
) -> Tuple[str, List[str]]:
    """Rules can block on their own. A missing score never approves."""
    reasons = list(verdict["flag_reasons"])
    if score is None:
        reasons.append("Model unavailable, so a person has to look")
    elif score >= thresholds["review_score"]:
        level = "block" if score >= thresholds["block_score"] else "review"
        limit = thresholds[f"{level}_score"]
        reasons.append(f"Model score {score:.2f} is at or above {limit:.2f}")

    if verdict["status"] == "blocked" or (
        score is not None and score >= thresholds["block_score"]
    ):
        return BLOCK, reasons
    if verdict["flagged"] or score is None or score >= thresholds["review_score"]:
        return REVIEW, reasons
    return APPROVE, reasons
