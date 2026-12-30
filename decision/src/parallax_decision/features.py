"""
The model's inputs, computed from what a decision record holds.

Pure on purpose: replay computes them again and must get the same numbers. Bump
FEATURE_VERSION when anything here changes.
"""

import math
import statistics
from datetime import datetime
from typing import Any, Dict, List, Optional

FEATURE_VERSION = "1"
FEATURE_NAMES = [
    "amount_usd",
    "payments_last_hour",
    "total_usd_24h",
    "country_risk",
    "to_exchange",
    "market_volatility",
    "hour_of_day",
]
EXCHANGE_WORDS = ("binance", "bitstamp", "coinbase", "crypto", "exchange", "kraken")


def volatility(closes: Optional[List[float]]) -> float:
    """Spread of hour to hour returns. Zero when there is too little data."""
    if not closes or len(closes) < 3 or min(closes) <= 0:
        return 0.0
    returns = [math.log(b / a) for a, b in zip(closes, closes[1:])]
    return round(statistics.pstdev(returns), 8)


def build_features(
    payment: Dict[str, Any],
    evaluation: Dict[str, Any],
    market: Optional[Dict[str, Any]],
    at: datetime,
) -> Dict[str, float]:
    facts, policy = evaluation["facts"], evaluation["policy"]
    rate = policy["usd_per_unit"].get(facts["currency"])
    # An unknown currency is already held by the rules; 0 keeps the model defined.
    amount_usd = facts["amount"] * rate if rate is not None else 0.0
    risks = [
        policy["country_risk"].get(code, policy["default_country_risk"])
        for code in facts["countries"]
    ]
    name = (payment.get("counterparty_name") or "").lower()
    return {
        "amount_usd": round(amount_usd, 2),
        "payments_last_hour": float(facts["recent_count"] or 0),
        "total_usd_24h": round(sum(facts["history_usd"]), 2),
        "country_risk": max(risks, default=policy["default_country_risk"]),
        "to_exchange": float(any(word in name for word in EXCHANGE_WORDS)),
        "market_volatility": volatility(market["closes"] if market else None),
        "hour_of_day": float(at.hour),
    }
