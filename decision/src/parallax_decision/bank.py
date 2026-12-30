"""
The bank feed. BridgeX announces new transactions with a signed webhook, and
each outgoing one is assessed. The money has already left, so these can be
flagged but never blocked.
"""

import hashlib
import hmac
import logging
from datetime import date, datetime, timedelta, timezone
from typing import Any, Dict, List

from sqlalchemy import select

from .database import BankLink
from .features import EXCHANGE_WORDS

logger = logging.getLogger("parallax")

LOOKBACK_DAYS = 14
PREFIX = "bank:"


class NotConnected(Exception):
    pass


class BadSignature(Exception):
    pass


async def connect(parallax, bridgex, institution_id: str) -> Dict[str, Any]:
    """Register the webhook, keep its secret and link the institution."""
    secret = await bridgex.register_webhook(parallax.settings.bridgex_callback_url)
    async with parallax.sessions() as db:
        link = await db.scalar(select(BankLink).limit(1))
        if link is None:
            link = BankLink()
            db.add(link)
        link.secret = parallax.keys.seal_secret(secret)
        await db.commit()
    await bridgex.link(institution_id)
    return {"institution_id": institution_id, "connected": True}


async def verify_signature(parallax, body: bytes, signature: str) -> None:
    async with parallax.sessions() as db:
        link = await db.scalar(select(BankLink).limit(1))
    if link is None:
        raise NotConnected
    secret = parallax.keys.open_secret(link.secret)
    expected = "sha256=" + hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()
    if not hmac.compare_digest(expected.encode(), signature.encode()):
        raise BadSignature


async def intake(parallax, bridgex, event: Dict[str, Any]) -> Dict[str, int]:
    """
    Assess the new outgoing transactions of one event.

    Safe to call again with the same event: what is already recorded is skipped,
    so BridgeX can retry after any failure.
    """
    counts = {"assessed": 0, "known": 0, "incoming": 0, "missing": 0}
    if event.get("eventType") != "transactions.new":
        return counts
    wanted = set(event["data"]["transaction_ids"])
    announced = _moment(event["timestamp"])
    since = (announced.date() - timedelta(days=LOOKBACK_DAYS + 1)).isoformat()
    history = await bridgex.transactions(event["institutionId"], since)
    found = [t for t in history if t["id"] in wanted]
    counts["missing"] = len(wanted) - len(found)
    for item in sorted(found, key=lambda t: (t["date"], t["id"])):
        if item["amount"] <= 0:
            counts["incoming"] += 1
            continue
        transaction_id = PREFIX + item["id"]
        if await parallax.find(transaction_id=transaction_id):
            counts["known"] += 1
            continue
        payment = {
            "transaction_id": transaction_id,
            "customer_id": PREFIX + item["accountId"],
            "amount": float(item["amount"]),
            "currency": item["currency"].upper(),
            "counterparty_name": (item.get("merchantName") or item["description"])[
                :512
            ],
            "occurred_at": _occurred(item["date"], announced),
        }
        await parallax.decide(payment, source="bank", context=_context(item, history))
        counts["assessed"] += 1
    if counts["missing"]:
        logger.error("BridgeX no longer lists %d transactions", counts["missing"])
    return counts


def _context(item: Dict[str, Any], history: List[Dict[str, Any]]) -> Dict[str, Any]:
    """What the same account did in the two days up to this transaction."""
    last = date.fromisoformat(item["date"])
    first = (last - timedelta(days=2)).isoformat()
    recent = [
        t
        for t in history
        if t["accountId"] == item["accountId"] and first <= t["date"] <= item["date"]
    ]
    return {
        "incoming": round(sum(-t["amount"] for t in recent if t["amount"] < 0), 2),
        "exchange_payments": sum(t["amount"] > 0 and _is_exchange(t) for t in recent),
    }


def _is_exchange(item: Dict[str, Any]) -> bool:
    name = (item.get("merchantName") or item["description"]).lower()
    return any(word in name for word in EXCHANGE_WORDS)


def _moment(value: str) -> datetime:
    return datetime.fromisoformat(value.replace("Z", "+00:00")).astimezone(timezone.utc)


def _occurred(day: str, announced: datetime) -> str:
    """Banks give a date and no time. Today's is taken as when it was announced."""
    if day == announced.date().isoformat():
        return announced.isoformat()
    return f"{day}T00:00:00+00:00"
