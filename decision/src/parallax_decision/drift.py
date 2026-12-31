"""
Drift guard: the model loses its say, and rules decide until a person gives it
back, when either

- its inputs stop looking like the baseline, or
- investigators' labels show that too many of its calls are wrong.

The input statistics are Cortex's own drift detector. Only the population
stability index decides: across several features a p value test raises too many
alarms. A change in how often the rules flag is reported too. Rules cannot be
switched off, so that one is only a warning.
"""

import logging
from typing import Any, Dict, List

from sqlalchemy import func, select

from .database import Decision, DriftBaseline, Feedback, ModelMode
from .feedback import FRAUD, labels
from .outcome import LIVE, SHADOW

logger = logging.getLogger("parallax")

# Inputs that describe the payments themselves. The hour and the market move on
# their own and would look like drift every day.
WATCHED = ("amount_usd", "country_risk", "to_exchange", "payments_last_hour")
MIN_SAMPLES = 50


class NotReady(Exception):
    """There is not enough to compare yet."""


async def current_mode(sessions, model: str) -> str:
    query = (
        select(ModelMode.mode)
        .where(ModelMode.model == model)
        .order_by(ModelMode.id.desc())
        .limit(1)
    )
    async with sessions() as db:
        return await db.scalar(query) or LIVE


async def set_mode(sessions, model: str, mode: str, reason: str) -> None:
    async with sessions() as db:
        newest = await db.scalar(select(func.max(Decision.seq))) or 0
        db.add(ModelMode(model=model, mode=mode, reason=reason, last_seq=newest))
        await db.commit()


async def resume(sessions, model: str) -> None:
    """A person has looked and gives the model its say back."""
    if await current_mode(sessions, model) != LIVE:
        await set_mode(sessions, model, LIVE, "Resumed by admin")


async def _recent(parallax, after: int, window: int):
    """The newest decisions past `after` that the model scored, and their records."""
    from .service import Damaged, Erased

    query = (
        select(Decision)
        .where(Decision.seq > after, Decision.model_version.is_not(None))
        .order_by(Decision.seq.desc())
        .limit(window)
    )
    async with parallax.sessions() as db:
        rows = list(await db.scalars(query))
    records: List[Dict[str, Any]] = []
    for row in rows:
        try:
            records.append(await parallax.read_record(row))
        except (Erased, Damaged):
            continue
    return rows, records


def _flagged_share(records: List[Dict[str, Any]]) -> float:
    return sum(r["rules"]["verdict"]["flagged"] for r in records) / len(records)


async def set_baseline(parallax, drift) -> Dict[str, Any]:
    """Take the latest decisions as what normal looks like."""
    name = parallax.settings.model_name
    rows, records = await _recent(parallax, 0, parallax.settings.drift_window)
    if len(records) < MIN_SAMPLES:
        raise NotReady(f"A baseline needs at least {MIN_SAMPLES} scored decisions")
    version = rows[0].model_version
    for feature in WATCHED:
        samples = [r["model"]["features"][feature] for r in records]
        await drift.reference(name, version, feature, samples)
    async with parallax.sessions() as db:
        db.add(
            DriftBaseline(
                model=name,
                version=version,
                last_seq=rows[0].seq,
                samples=len(records),
                flagged_share=_flagged_share(records),
            )
        )
        await db.commit()
    return {"version": version, "samples": len(records)}


async def _answers(parallax, after: int) -> Dict[str, Any]:
    """How often the model's call disagrees with what investigators found."""
    query = (
        select(Decision)
        .join(Feedback, Feedback.decision_id == Decision.decision_id)
        .where(Decision.seq > after, Decision.score.is_not(None))
        .distinct()
        .order_by(Decision.seq.desc())
        .limit(parallax.settings.drift_window)
    )
    async with parallax.sessions() as db:
        rows = list(await db.scalars(query))
    known = await labels(parallax.sessions, [row.decision_id for row in rows])
    wrong = sum(
        (row.score >= parallax.settings.review_score)
        != (known[row.decision_id] == FRAUD)
        for row in rows
    )
    enough = len(rows) >= parallax.settings.min_labels
    return {
        "labelled": len(rows),
        "error": round(wrong / len(rows), 4) if enough else None,
    }


async def check(parallax, drift) -> Dict[str, Any]:
    """Compare recent decisions with the baseline and the labels, and act."""
    settings = parallax.settings
    name = settings.model_name
    newest = (
        select(DriftBaseline)
        .where(DriftBaseline.model == name)
        .order_by(DriftBaseline.id.desc())
        .limit(1)
    )
    resumed = select(func.max(ModelMode.last_seq)).where(
        ModelMode.model == name, ModelMode.mode == LIVE
    )
    async with parallax.sessions() as db:
        baseline = await db.scalar(newest)
        # What came before a resume has been looked at and is not held against
        # the model again.
        seen = await db.scalar(resumed) or 0

    records: List[Dict[str, Any]] = []
    if baseline is not None:
        after = max(baseline.last_seq, seen)
        _, records = await _recent(parallax, after, settings.drift_window)
    answers = await _answers(parallax, seen)
    compare = len(records) >= MIN_SAMPLES
    if not compare and answers["error"] is None:
        if baseline is None:
            raise NotReady("No baseline has been set")
        raise NotReady(
            f"A check needs {MIN_SAMPLES} decisions since the baseline or the last "
            f"resume, there are {len(records)}"
        )

    scores: Dict[str, float] = {}
    rules = None
    if compare:
        for feature in WATCHED:
            samples = [r["model"]["features"][feature] for r in records]
            scores[feature] = await drift.psi(name, baseline.version, feature, samples)
        if baseline.flagged_share is not None:
            share = _flagged_share(records)
            moved = abs(share - baseline.flagged_share) >= settings.rule_drift
            rules = {
                "flagged_share": round(share, 4),
                "baseline": round(baseline.flagged_share, 4),
                "drifted": moved,
            }
            if moved:
                logger.warning(
                    "The rules now flag %.0f%% of payments, the baseline %.0f%%",
                    share * 100,
                    baseline.flagged_share * 100,
                )
    drifted = sorted(f for f, psi in scores.items() if psi >= settings.drift_psi)
    reasons = [f"drift in {f} (PSI {scores[f]:.2f})" for f in drifted]
    if answers["error"] is not None and answers["error"] >= settings.model_error:
        reasons.append(
            f"wrong on {answers['error']:.0%} of {answers['labelled']} labelled cases"
        )
    mode = await current_mode(parallax.sessions, name)
    if reasons and mode == LIVE:
        reason = "; ".join(reasons)
        await set_mode(parallax.sessions, name, SHADOW, reason)
        logger.warning("%s is now in shadow mode: %s", name, reason)
        mode = SHADOW
    return {
        "mode": mode,
        "samples": len(records),
        "psi": {k: round(v, 4) for k, v in scores.items()},
        "drifted": drifted,
        "rules": rules,
        "answers": answers,
    }
