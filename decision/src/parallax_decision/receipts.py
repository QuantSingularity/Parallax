"""
Signed receipts that anyone with the public key can check, without this service.

A receipt shows that Parallax issued these words and that they have not changed
since. It does not show that the decision was right.
"""

from typing import Any, Dict, Iterable, List, Optional, Union

from .crypto import Keys, canonical, digest, verify

RECEIPT_TYPE = "parallax.receipt"


def issue(
    keys: Keys, record: Dict[str, Any], record_hash: str, include_record: bool
) -> Dict[str, Any]:
    model = record["model"]
    receipt = {
        "type": RECEIPT_TYPE,
        "version": 1,
        "decision_id": record["decision_id"],
        "transaction_id": record["payment"]["transaction_id"],
        "created_at": record["created_at"],
        "decided_at": record["decided_at"],
        "source": record["source"],
        "outcome": record["outcome"]["outcome"],
        "reasons": record["outcome"]["reasons"],
        "rules_engine": record["rules"]["evaluation"]["engine"],
        "model": {
            k: model.get(k) for k in ("name", "version", "artifact_sha256", "mode")
        },
        "record_hash": record_hash,
        "key_id": keys.signing_key_id(),
    }
    document = {
        "receipt": receipt,
        "signature": keys.sign(digest(canonical(receipt))),
        "public_key": keys.public_key(),
    }
    if include_record:
        document["record"] = record
    return document


def check(document: Any, public_keys: Union[str, Iterable[str]]) -> List[str]:
    """
    Everything wrong with a receipt. An empty list means it verifies.

    The keys have to come from the issuer by another road: the one written inside
    a receipt proves nothing, because a forger would write their own. After a key
    rotation give the old keys as well as the new one.
    """
    receipt: Optional[Any] = (
        document.get("receipt") if isinstance(document, dict) else None
    )
    if not isinstance(receipt, dict) or receipt.get("type") != RECEIPT_TYPE:
        return ["this is not a Parallax receipt"]
    try:
        signed = digest(canonical(receipt))
    except ValueError:
        return ["the receipt cannot be read"]
    if isinstance(public_keys, str):
        public_keys = [public_keys]
    signature = str(document.get("signature", ""))
    if not any(verify(key, signed, signature) for key in public_keys):
        return ["the signature does not match: the receipt was changed or forged"]
    record = document.get("record")
    if record is None:
        return []
    try:
        matches = digest(canonical(record)) == receipt["record_hash"]
    except (ValueError, KeyError):
        matches = False
    return [] if matches else ["the record attached is not the one signed for"]
