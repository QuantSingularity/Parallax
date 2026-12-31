"""
Financial crime patterns that join a payment with what else is known. Pure.

A hit sends a payment to review. It never blocks. Replay runs these again from
the record, so bump PATTERNS_VERSION when anything here changes.
"""

from typing import Any, Dict, List, Optional

from .features import volatility

PATTERNS_VERSION = "1"
DEFAULTS = {
    "minimum_usd": 1000.0,  # smaller payments to exchanges are left alone
    "volatile_market": 0.01,  # hour to hour spread over the day before
    "pass_through_share": 0.8,  # money in, as a share of what then leaves
    "repeat_count": 3,  # payments to exchanges within two days
}


def find(
    features: Dict[str, float],
    facts: Dict[str, Any],
    context: Dict[str, Any],
    market: Optional[Dict[str, Any]],
    settings: Dict[str, float],
) -> List[Dict[str, str]]:
    """
    context holds what only a bank feed can tell: money that came in shortly
    before (in the payment currency) and how many payments went to exchanges.
    """
    if not features["to_exchange"] or features["amount_usd"] < settings["minimum_usd"]:
        return []
    hits = []
    spread = volatility(market["closes"] if market else None)
    if spread >= settings["volatile_market"]:
        move = (market["closes"][-1] / market["closes"][0] - 1) * 100
        hits.append(
            {
                "code": "exchange_in_volatile_market",
                "reason": f"Payment to an exchange while {market['symbol']} was "
                f"volatile (hourly spread {spread:.1%}, {move:+.1f}% on the day)",
            }
        )
    incoming = context.get("incoming")
    if incoming and incoming >= settings["pass_through_share"] * facts["amount"]:
        hits.append(
            {
                "code": "pass_through_to_exchange",
                "reason": f"{incoming:,.2f} {facts['currency']} came in within two "
                "days and is now leaving for an exchange",
            }
        )
    count = context.get("exchange_payments")
    if count and count >= settings["repeat_count"]:
        hits.append(
            {
                "code": "repeated_exchange_payments",
                "reason": f"{count} payments to exchanges within two days",
            }
        )
    return hits


# Replay uses the version a record was made with. When the logic changes, keep the
# old function here under its old number and add the new one.
FINDERS = {PATTERNS_VERSION: find}
