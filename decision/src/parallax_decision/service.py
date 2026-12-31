"""Make a decision and keep the evidence for it."""

import json
import logging
import time
import uuid
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Tuple

from cryptography.fernet import InvalidToken
from sqlalchemy import select, update
from sqlalchemy.exc import IntegrityError

from .clients import Clarium, Cortex, DataSync, UpstreamError
from .config import Settings
from .crypto import Keys, canonical, digest
from .database import CustomerKey, Decision, utcnow
from .drift import current_mode
from .features import FEATURE_VERSION, build_features
from .outcome import decide
from .patterns import DEFAULTS, PATTERNS_VERSION, find
from .telemetry import current_trace_id

logger = logging.getLogger("parallax")

RECORD_SCHEMA = 2


class Conflict(Exception):
    pass


class Erased(Exception):
    """The customer's key is gone, so the record can no longer be read."""


class Damaged(Exception):
    """The stored record is not what was signed."""


class Parallax:
    def __init__(
        self,
        settings: Settings,
        sessions,
        clarium: Clarium,
        cortex: Cortex,
        datasync: DataSync,
    ):
        self.settings = settings
        self.sessions = sessions
        self.clarium = clarium
        self.cortex = cortex
        self.datasync = datasync
        self.keys = Keys(
            settings.master_key, settings.signing_key, settings.retired_public_keys
        )

    async def close(self) -> None:
        for client in (self.clarium, self.cortex, self.datasync):
            await client.close()

    # ------------------------------------------------------------- records

    async def read_record(self, row: Decision) -> Dict[str, Any]:
        """Decrypt, then refuse anything that does not match what was signed."""
        async with self.sessions() as db:
            key = await db.get(CustomerKey, row.key_id)
        if key is None or key.wrapped_key is None:
            raise Erased(row.decision_id)
        try:
            data = self.keys.decrypt(key.wrapped_key, row.record)
        except InvalidToken as error:
            raise Damaged("the record cannot be decrypted") from error
        if digest(data) != row.record_hash:
            raise Damaged("the record does not match its hash")
        if not self.keys.verify(row.record_hash, row.signature, row.signing_key_id):
            raise Damaged("the signature does not match")
        return json.loads(data)

    async def find(self, **where: str) -> Optional[Decision]:
        async with self.sessions() as db:
            return await db.scalar(select(Decision).filter_by(**where))

    async def decisions(
        self,
        since: Optional[datetime] = None,
        until: Optional[datetime] = None,
        outcome: Optional[str] = None,
        limit: int = 1000,
        customer_id: Optional[str] = None,
        newest_first: bool = False,
        after: Optional[int] = None,
    ) -> List[Decision]:
        order = Decision.seq.desc() if newest_first else Decision.seq
        query = select(Decision).order_by(order).limit(limit)
        if after is not None:
            query = query.where(Decision.seq > after)
        if customer_id:
            ref = self.keys.reference(customer_id)
            query = query.where(Decision.customer_ref == ref)
        if since:
            query = query.where(Decision.created_at >= _utc(since))
        if until:
            query = query.where(Decision.created_at <= _utc(until))
        if outcome:
            query = query.where(Decision.outcome == outcome)
        async with self.sessions() as db:
            return list(await db.scalars(query))

    async def transaction_ids(self, customer_id: str) -> List[str]:
        query = select(Decision.transaction_id).where(
            Decision.customer_ref == self.keys.reference(customer_id)
        )
        async with self.sessions() as db:
            return list(await db.scalars(query))

    async def missing_rows(self) -> Dict[str, Any]:
        """
        Decisions that were sealed in the audit chain and are no longer here.

        Replay can only check the rows it finds, so this asks the other way round.
        """
        sealed, missing = 0, []
        async for page in self.clarium.all_seals():
            ids = [seal["decision_id"] for seal in page]
            query = select(Decision.decision_id).where(Decision.decision_id.in_(ids))
            async with self.sessions() as db:
                present = set(await db.scalars(query))
            sealed += len(ids)
            missing += [i for i in ids if i not in present]
        return {"sealed": sealed, "missing": missing}

    async def erase_customer(self, customer_id: str) -> int:
        """Destroy the customer's keys. Their records become unreadable."""
        statement = (
            update(CustomerKey)
            .where(
                CustomerKey.customer_ref == self.keys.reference(customer_id),
                CustomerKey.wrapped_key.is_not(None),
            )
            .values(wrapped_key=None, erased_at=utcnow())
        )
        async with self.sessions() as db:
            result = await db.execute(statement)
            await db.commit()
        return result.rowcount

    async def _customer_key(self, customer_ref: str) -> Tuple[int, str]:
        query = (
            select(CustomerKey)
            .where(
                CustomerKey.customer_ref == customer_ref,
                CustomerKey.wrapped_key.is_not(None),
            )
            .order_by(CustomerKey.id)
            .limit(1)
        )
        async with self.sessions() as db:
            key = await db.scalar(query)
            if key is None:
                key = CustomerKey(
                    customer_ref=customer_ref,
                    wrapped_key=self.keys.new_customer_key(),
                )
                db.add(key)
                await db.commit()
            return key.id, key.wrapped_key

    # ------------------------------------------------------------- decide

    async def decide(
        self,
        payment: Dict[str, Any],
        source: str = "api",
        context: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        """
        Retrying a payment returns the first decision. It is never re-decided.

        A payment from the bank feed has already happened, so it is not blocked.
        """
        request_ref = self.keys.reference(canonical(payment).decode())
        earlier = await self.find(transaction_id=payment["transaction_id"])
        if earlier:
            return await self._repeat(earlier, request_ref)

        now = utcnow()
        at = (
            _utc(datetime.fromisoformat(payment["occurred_at"]))
            if payment.get("occurred_at")
            else now
        )
        timings: Dict[str, float] = {}

        started = time.perf_counter()
        check = await self.clarium.check(payment)  # no rules, no decision
        timings["rules"] = _since(started)
        evaluation = check["evaluation"]
        verdict = {
            "risk_score": check["risk_score"],
            "flagged": check["flagged"],
            "status": check["status"],
            "flag_reasons": check["flag_reasons"],
        }

        started = time.perf_counter()
        market = await self.datasync.market(self.settings.market_symbol, at)
        timings["market"] = _since(started)

        features = build_features(payment, evaluation, market, at)
        started = time.perf_counter()
        model = await self._score(features)
        timings["model"] = _since(started)

        context = context or {}
        hits = find(features, evaluation["facts"], context, market, DEFAULTS)
        model["mode"] = await current_mode(self.sessions, self.settings.model_name)

        thresholds = {
            "review_score": self.settings.review_score,
            "block_score": self.settings.block_score,
        }
        outcome, reasons = decide(
            verdict,
            model.get("score"),
            thresholds,
            hits=hits,
            mode=model["mode"],
            settled=source == "bank",
        )
        decision_id = f"dec_{uuid.uuid4().hex}"
        record = {
            "schema": RECORD_SCHEMA,
            "decision_id": decision_id,
            "created_at": now.isoformat(),
            "decided_at": at.isoformat(),
            "source": source,
            "payment": payment,
            "rules": {"evaluation": evaluation, "verdict": verdict},
            "market": market,
            "patterns": {
                "version": PATTERNS_VERSION,
                "settings": DEFAULTS,
                "context": context,
                "hits": hits,
            },
            "model": model,
            "thresholds": thresholds,
            "outcome": {"outcome": outcome, "reasons": reasons},
            "trace": {"trace_id": current_trace_id(), "timings_ms": timings},
        }
        data = canonical(record)
        record_hash = digest(data)
        customer_ref = self.keys.reference(payment["customer_id"])
        key_id, wrapped = await self._customer_key(customer_ref)
        row = Decision(
            decision_id=decision_id,
            transaction_id=payment["transaction_id"],
            customer_ref=customer_ref,
            key_id=key_id,
            request_ref=request_ref,
            created_at=now,
            outcome=outcome,
            score=model.get("score"),
            model_version=model.get("version"),
            record=self.keys.encrypt(wrapped, data),
            record_hash=record_hash,
            signature=self.keys.sign(record_hash),
            signing_key_id=self.keys.signing_key_id(),
        )
        async with self.sessions() as db:
            db.add(row)
            try:
                await db.commit()
            except IntegrityError:
                # The same payment arrived twice at once; the first one stands.
                await db.rollback()
                earlier = await self.find(transaction_id=payment["transaction_id"])
                if not earlier:
                    raise
                return await self._repeat(earlier, request_ref)
        await self.seal(row)
        return _reply(row, reasons)

    async def _repeat(self, row: Decision, request_ref: str) -> Dict[str, Any]:
        if row.request_ref != request_ref:
            raise Conflict("transaction_id was already used for different data")
        record = await self.read_record(row)
        return _reply(row, record["outcome"]["reasons"])

    async def _score(self, features: Dict[str, float]) -> Dict[str, Any]:
        model = {
            "name": self.settings.model_name,
            "feature_version": FEATURE_VERSION,
            "features": features,
        }
        try:
            reply = await self.cortex.predict(self.settings.model_name, features)
            score = float(reply["predictions"][0][1])
        except (UpstreamError, KeyError, IndexError, TypeError, ValueError) as error:
            logger.error("Model unavailable: %s", error)
            return {**model, "version": None, "score": None}
        return {
            **model,
            "version": reply["version"],
            "artifact_sha256": reply.get("artifact_sha256"),
            "score": score,
        }

    # ------------------------------------------------------------- sealing

    async def seal(self, row: Decision) -> bool:
        """Put the hash in Clarium's audit chain. A failure is retried later."""
        try:
            await self._seal(row)
        except UpstreamError as error:
            logger.error("Could not seal %s: %s", row.decision_id, error)
            return False
        return True

    async def _seal(self, row: Decision) -> None:
        await self.clarium.seal(row.decision_id, row.record_hash)
        async with self.sessions() as db:
            await db.execute(
                update(Decision)
                .where(Decision.seq == row.seq)
                .values(sealed_at=utcnow())
            )
            await db.commit()

    async def seal_pending(self, limit: int = 1000) -> int:
        query = (
            select(Decision)
            .where(Decision.sealed_at.is_(None))
            .order_by(Decision.seq)
            .limit(limit)
        )
        async with self.sessions() as db:
            rows = list(await db.scalars(query))
        sealed = 0
        for row in rows:
            try:
                await self._seal(row)
                sealed += 1
            except UpstreamError as error:
                logger.error("Could not seal %s: %s", row.decision_id, error)
                # Out of reach or overloaded: the rest would fail the same way.
                if error.status is None or error.status == 429 or error.status >= 500:
                    break
        return sealed


def _reply(row: Decision, reasons: List[str]) -> Dict[str, Any]:
    return {
        "decision_id": row.decision_id,
        "transaction_id": row.transaction_id,
        "outcome": row.outcome,
        "reasons": reasons,
        "score": row.score,
        "model_version": row.model_version,
        "record_hash": row.record_hash,
    }


def _since(started: float) -> float:
    return round((time.perf_counter() - started) * 1000, 2)


def _utc(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)
