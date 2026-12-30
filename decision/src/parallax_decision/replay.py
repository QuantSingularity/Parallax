"""
Replay: compute each stored decision again from its own record and compare.

Nothing is re-read from the world. The rules, facts, rates, market data and
model version all come from the record, so any difference means the record was
altered or the code that decides has changed.
"""

from datetime import datetime
from typing import Any, Dict, List, Optional, Tuple

from .clients import UpstreamError
from .database import Decision
from .features import FEATURE_VERSION, build_features
from .outcome import LIVE, decide
from .patterns import PATTERNS_VERSION, find
from .service import Damaged, Erased, Parallax

SCORE_TOLERANCE = 1e-9
VERDICT_FIELDS = ("risk_score", "flagged", "status", "flag_reasons")


async def load(
    parallax: Parallax, rows: List[Decision]
) -> Tuple[List[Tuple[Decision, Dict[str, Any]]], Dict[str, str], int]:
    """Return readable records, the damaged ones and the number erased."""
    records, damaged, erased = [], {}, 0
    for row in rows:
        try:
            records.append((row, await parallax.read_record(row)))
        except Erased:
            erased += 1
        except Damaged as error:
            damaged[row.decision_id] = str(error)
    return records, damaged, erased


async def model_scores(
    parallax: Parallax, wanted: List[Tuple[str, str, str, Dict[str, float]]]
) -> Dict[str, Dict[str, Any]]:
    """Score (decision_id, model, version, features), one call per version."""
    groups: Dict[Tuple[str, str], List[Tuple[str, Dict[str, float]]]] = {}
    for decision_id, name, version, features in wanted:
        groups.setdefault((name, version), []).append((decision_id, features))
    results: Dict[str, Dict[str, Any]] = {}
    for (name, version), items in groups.items():
        try:
            reply = await parallax.cortex.score(name, version, [f for _, f in items])
        except UpstreamError as error:
            for decision_id, _ in items:
                results[decision_id] = {"error": str(error)}
            continue
        for (decision_id, _), prediction in zip(items, reply["predictions"]):
            results[decision_id] = {
                "score": float(prediction[1]),
                "artifact_sha256": reply.get("artifact_sha256"),
            }
    return results


async def replay(parallax: Parallax, rows: List[Decision]) -> Dict[str, Any]:
    records, damaged, erased = await load(parallax, rows)
    problems: Dict[str, List[str]] = {key: [why] for key, why in damaged.items()}

    verdicts = await parallax.clarium.evaluate(
        [record["rules"]["evaluation"] for _, record in records]
    )
    scores = await model_scores(
        parallax,
        [
            (row.decision_id, m["name"], m["version"], m["features"])
            for row, record in records
            if (m := record["model"])["version"] is not None
        ],
    )

    seals = await parallax.clarium.seals([row.decision_id for row, _ in records])
    for (row, record), verdict in zip(records, verdicts):
        found = _compare(row, record, verdict, scores, seals.get(row.decision_id))
        if found:
            problems[row.decision_id] = found

    return {
        "checked": len(rows) - erased,
        "matched": len(rows) - erased - len(problems),
        "erased": erased,
        "unsealed": sum(row.sealed_at is None for row in rows),
        "mismatches": [
            {"decision_id": key, "problems": value} for key, value in problems.items()
        ],
    }


def _compare(
    row: Decision,
    record: Dict[str, Any],
    verdict: Dict[str, Any],
    scores: Dict[str, Dict[str, Any]],
    sealed_hash: Optional[str],
) -> List[str]:
    problems = []
    if record["decision_id"] != row.decision_id:
        problems.append("the record belongs to another decision")

    if sealed_hash and sealed_hash != row.record_hash:
        problems.append("the record differs from the one sealed in the audit chain")
    if not sealed_hash and row.sealed_at:
        problems.append("the seal is missing from the audit chain")

    stored = record["rules"]["verdict"]
    problems += [
        f"rules: {field} was {stored[field]!r}, now {verdict[field]!r}"
        for field in VERDICT_FIELDS
        if stored[field] != verdict[field]
    ]

    model = record["model"]
    if model["feature_version"] != FEATURE_VERSION:
        problems.append(
            f"features were built by version {model['feature_version']}, "
            f"this code is version {FEATURE_VERSION}"
        )
    else:
        rebuilt = build_features(
            record["payment"],
            record["rules"]["evaluation"],
            record["market"],
            datetime.fromisoformat(record["decided_at"]),
        )
        if rebuilt != model["features"]:
            problems.append("features: the recorded inputs give different values")

    if model["version"] is not None:
        again = scores[row.decision_id]
        if "error" in again:
            problems.append(f"model: cannot score version {model['version']}")
        elif again["artifact_sha256"] != model["artifact_sha256"]:
            problems.append("model: the artifact is not the one that was used")
        elif abs(again["score"] - model["score"]) > SCORE_TOLERANCE:
            problems.append(f"model: score was {model['score']}, now {again['score']}")

    patterns = record["patterns"]
    if patterns["version"] != PATTERNS_VERSION:
        problems.append(
            f"patterns were found by version {patterns['version']}, "
            f"this code is version {PATTERNS_VERSION}"
        )
    else:
        again_hits = find(
            model["features"],
            record["rules"]["evaluation"]["facts"],
            patterns["context"],
            record["market"],
            patterns["settings"],
        )
        if again_hits != patterns["hits"]:
            problems.append("patterns: the recorded inputs give different hits")

    outcome, reasons = decide(
        stored,
        model["score"],
        record["thresholds"],
        hits=patterns["hits"],
        mode=model.get("mode", LIVE),
        settled=record["source"] == "bank",
    )
    if outcome != record["outcome"]["outcome"] or outcome != row.outcome:
        problems.append(f"outcome: recorded {row.outcome}, computed {outcome}")
    elif reasons != record["outcome"]["reasons"]:
        problems.append("outcome: the reasons differ")
    return problems
