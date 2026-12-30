"""
Drift guard: when live inputs stop looking like the baseline, the model loses its
say and rules decide, until a person gives it back.

The statistics are Cortex's own drift detector. Only the population stability
index decides: across several features a p value test raises too many alarms.
"""

import logging
from typing import Any, Dict, List

from sqlalchemy import func, select

from .database import Decision, DriftBaseline, ModelMode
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


async def _features(parallax, after: int, window: int):
    """Features of the newest decisions past `after` that the model scored."""
    from .service import Damaged, Erased

    query = (
        select(Decision)
        .where(Decision.seq > after, Decision.model_version.is_not(None))
        .order_by(Decision.seq.desc())
        .limit(window)
    )
    async with parallax.sessions() as db:
        rows = list(await db.scalars(query))
    found: List[Dict[str, float]] = []
    for row in rows:
        try:
            found.append((await parallax.read_record(row))["model"]["features"])
        except (Erased, Damaged):
            continue
    return rows, found


async def set_baseline(parallax, drift) -> Dict[str, Any]:
    """Take the latest decisions as what normal looks like."""
    name = parallax.settings.model_name
    rows, features = await _features(parallax, 0, parallax.settings.drift_window)
    if len(features) < MIN_SAMPLES:
        raise NotReady(f"A baseline needs at least {MIN_SAMPLES} scored decisions")
    version = rows[0].model_version
    for feature in WATCHED:
        await drift.reference(name, version, feature, [f[feature] for f in features])
    async with parallax.sessions() as db:
        db.add(
            DriftBaseline(
                model=name,
                version=version,
                last_seq=rows[0].seq,
                samples=len(features),
            )
        )
        await db.commit()
    return {"version": version, "samples": len(features)}


async def check(parallax, drift) -> Dict[str, Any]:
    """Compare decisions since the baseline with it, and act on the result."""
    name = parallax.settings.model_name
    query = (
        select(DriftBaseline)
        .where(DriftBaseline.model == name)
        .order_by(DriftBaseline.id.desc())
        .limit(1)
    )
    resumed = select(func.max(ModelMode.last_seq)).where(
        ModelMode.model == name, ModelMode.mode == LIVE
    )
    async with parallax.sessions() as db:
        baseline = await db.scalar(query)
        # What came before a resume has been looked at and is not held against
        # the model again.
        seen = await db.scalar(resumed) or 0
    if baseline is None:
        raise NotReady("No baseline has been set")
    _, features = await _features(
        parallax, max(baseline.last_seq, seen), parallax.settings.drift_window
    )
    if len(features) < MIN_SAMPLES:
        raise NotReady(
            f"A check needs {MIN_SAMPLES} decisions since the baseline or the last "
            f"resume, there are {len(features)}"
        )
    scores = {
        feature: await drift.psi(
            name, baseline.version, feature, [f[feature] for f in features]
        )
        for feature in WATCHED
    }
    drifted = sorted(
        feature for feature, psi in scores.items() if psi >= parallax.settings.drift_psi
    )
    mode = await current_mode(parallax.sessions, name)
    if drifted and mode == LIVE:
        reason = "Drift in " + ", ".join(f"{f} (PSI {scores[f]:.2f})" for f in drifted)
        await set_mode(parallax.sessions, name, SHADOW, reason)
        logger.warning("%s is now in shadow mode. %s", name, reason)
        mode = SHADOW
    return {
        "mode": mode,
        "samples": len(features),
        "psi": {k: round(v, 4) for k, v in scores.items()},
        "drifted": drifted,
    }
