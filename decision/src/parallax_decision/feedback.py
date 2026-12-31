"""
What investigators found out, and how often each signal was right about it.

Labels mostly come from cases that were stopped, so they say more about false
alarms than about fraud that was never looked at.
"""

from typing import Any, Dict, List, Optional

from sqlalchemy import select

from .database import Decision, Feedback

FRAUD = "fraud"
LEGITIMATE = "legitimate"


async def label(sessions, decision_id: str, verdict: str) -> None:
    async with sessions() as db:
        db.add(Feedback(decision_id=decision_id, label=verdict))
        await db.commit()


async def labels(sessions, decision_ids: Optional[List[str]] = None) -> Dict[str, str]:
    """The newest label of each decision that has one."""
    query = select(Feedback).order_by(Feedback.id)
    if decision_ids is not None:
        query = query.where(Feedback.decision_id.in_(decision_ids))
    async with sessions() as db:
        return {row.decision_id: row.label for row in await db.scalars(query)}


async def report(parallax) -> Dict[str, Any]:
    """For the rules, the model and each pattern: how often an alarm was right."""
    from .service import Damaged, Erased

    known = await labels(parallax.sessions)
    query = select(Decision).where(Decision.decision_id.in_(list(known)))
    async with parallax.sessions() as db:
        rows = list(await db.scalars(query))
    signals: Dict[str, Dict[str, int]] = {}
    missed, counted = 0, 0
    for row in rows:
        try:
            record = await parallax.read_record(row)
        except (Erased, Damaged):
            continue
        verdict = known[row.decision_id]
        counted += 1
        missed += verdict == FRAUD and row.outcome == "approve"
        raised = [hit["code"] for hit in record["patterns"]["hits"]]
        if record["rules"]["verdict"]["flagged"]:
            raised.append("rules")
        score = record["model"]["score"]
        if score is not None and score >= record["thresholds"]["review_score"]:
            raised.append("model")
        for name in raised:
            found = signals.setdefault(name, {FRAUD: 0, LEGITIMATE: 0})
            found[verdict] += 1
    for found in signals.values():
        found["precision"] = round(found[FRAUD] / (found[FRAUD] + found[LEGITIMATE]), 3)
    return {"labelled": counted, "fraud_approved": missed, "signals": signals}
