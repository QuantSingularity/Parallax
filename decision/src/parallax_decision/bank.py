"""
The bank feed. BridgeX announces new transactions with a signed webhook. The
event is stored and answered at once, and a worker assesses each outgoing
transaction. The money has already left, so these can be flagged but never
blocked.
"""

import hashlib
import hmac
import json
import logging
from datetime import date, datetime, timedelta, timezone
from typing import Any, Dict, List

from sqlalchemy import func, select, update
from sqlalchemy.exc import IntegrityError

from .database import BankEvent, BankLink, utcnow
from .features import EXCHANGE_WORDS

logger = logging.getLogger("parallax")

LOOKBACK_DAYS = 14
PREFIX = "bank:"
MAX_ATTEMPTS = 10
LONGEST_WAIT = 3600  # seconds between attempts


class NotConnected(Exception):
    pass


class BadSignature(Exception):
    pass


class BadEvent(ValueError):
    pass


class Incomplete(Exception):
    """BridgeX does not list everything it announced, yet."""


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


async def enqueue(parallax, body: bytes) -> bool:
    """Keep an event for the worker. False when there is nothing new to do."""
    try:
        event = json.loads(body)
        if event.get("eventType") != "transactions.new":
            return False
        ids = event["data"]["transaction_ids"]
        if not all(isinstance(i, str) for i in ids):
            raise BadEvent("Transaction ids must be text")
        if not isinstance(event["institutionId"], str):
            raise BadEvent("The institution id must be text")
        _moment(event["timestamp"])
    except (KeyError, TypeError, ValueError, AttributeError) as error:
        raise BadEvent("Not a BridgeX event") from error
    async with parallax.sessions() as db:
        db.add(
            BankEvent(
                digest=hashlib.sha256(body).hexdigest(),
                body=body.decode(),
                due_at=utcnow(),
            )
        )
        try:
            await db.commit()
        except IntegrityError:  # delivered before
            return False
    return True


async def work(parallax, bridgex) -> int:
    """Assess the events that are due. A failure is tried again, more slowly."""
    query = (
        select(BankEvent)
        .where(BankEvent.done_at.is_(None), BankEvent.due_at <= utcnow())
        .order_by(BankEvent.id)
        .limit(100)
    )
    async with parallax.sessions() as db:
        events = list(await db.scalars(query))
    finished = 0
    for event in events:
        attempts = event.attempts + 1
        changes: Dict[str, Any] = {"attempts": attempts}
        try:
            await intake(parallax, bridgex, json.loads(event.body))
            changes.update(done_at=utcnow(), due_at=None, error=None)
            finished += 1
        except Exception as error:  # one bad event must not stop the others
            wait = min(5 * 2**attempts, LONGEST_WAIT)
            given_up = attempts >= MAX_ATTEMPTS
            changes["error"] = f"{type(error).__name__}: {error}"[:500]
            changes["due_at"] = None if given_up else utcnow() + timedelta(seconds=wait)
            log = logger.error if given_up else logger.warning
            log("Bank event %d failed, attempt %d: %s", event.id, attempts, error)
        async with parallax.sessions() as db:
            await db.execute(
                update(BankEvent).where(BankEvent.id == event.id).values(**changes)
            )
            await db.commit()
    return finished


async def inbox(parallax) -> Dict[str, Any]:
    count = select(func.count(BankEvent.id))
    waiting = count.where(BankEvent.done_at.is_(None), BankEvent.due_at.is_not(None))
    done = count.where(BankEvent.done_at.is_not(None))
    failed = (
        select(BankEvent)
        .where(BankEvent.done_at.is_(None), BankEvent.due_at.is_(None))
        .order_by(BankEvent.id)
        .limit(100)
    )
    async with parallax.sessions() as db:
        return {
            "waiting": await db.scalar(waiting),
            "done": await db.scalar(done),
            "failed": [
                {"id": e.id, "attempts": e.attempts, "error": e.error}
                for e in await db.scalars(failed)
            ],
        }


async def retry_failed(parallax) -> int:
    """Give the events that were given up on another round of attempts."""
    statement = (
        update(BankEvent)
        .where(BankEvent.done_at.is_(None), BankEvent.due_at.is_(None))
        .values(attempts=0, due_at=utcnow())
    )
    async with parallax.sessions() as db:
        result = await db.execute(statement)
        await db.commit()
    return result.rowcount


async def intake(parallax, bridgex, event: Dict[str, Any]) -> Dict[str, int]:
    """
    Assess the new outgoing transactions of one event.

    Safe to call again with the same event: what is already recorded is skipped,
    so BridgeX can retry after any failure.
    """
    counts = {"assessed": 0, "known": 0, "incoming": 0}
    wanted = set(event["data"]["transaction_ids"])
    announced = _moment(event["timestamp"])
    since = (announced.date() - timedelta(days=LOOKBACK_DAYS + 1)).isoformat()
    history = await bridgex.transactions(event["institutionId"], since)
    found = [t for t in history if t["id"] in wanted]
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
            "occurred_at": _occurred(item, announced),
        }
        await parallax.decide(payment, source="bank", context=_context(item, history))
        counts["assessed"] += 1
    if len(found) < len(wanted):
        raise Incomplete(
            f"BridgeX lists {len(found)} of the {len(wanted)} transactions announced"
        )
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


def _occurred(item: Dict[str, Any], announced: datetime) -> str:
    """
    The time the bank gave, when it gave one. Many banks give only a date: then
    today's is taken as when it was announced.
    """
    if item.get("datetime"):
        return _moment(item["datetime"]).isoformat()
    day = item["date"]
    if day == announced.date().isoformat():
        return announced.isoformat()
    return f"{day}T00:00:00+00:00"
