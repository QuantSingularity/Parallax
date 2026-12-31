"""Hashing, signing and per customer encryption of decision records."""

import base64
import hashlib
import hmac
import json
from typing import Any

from cryptography.exceptions import InvalidSignature
from cryptography.fernet import Fernet
from cryptography.hazmat.primitives.asymmetric.ed25519 import (
    Ed25519PrivateKey,
    Ed25519PublicKey,
)
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat


def canonical(value: Any) -> bytes:
    """One byte form for one value, so that a hash means something."""
    return json.dumps(
        value,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
        allow_nan=False,
    ).encode()


def digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def key_id(public_key: str) -> str:
    """A short name for a public key."""
    return hashlib.sha256(base64.b64decode(public_key)).hexdigest()[:16]


def public_of(signing_key: str) -> str:
    signer = Ed25519PrivateKey.from_private_bytes(base64.b64decode(signing_key))
    raw = signer.public_key().public_bytes(Encoding.Raw, PublicFormat.Raw)
    return base64.b64encode(raw).decode()


class Keys:
    def __init__(self, master_key: str, signing_key: str, retired: tuple = ()):
        self._master = Fernet(master_key)
        self._reference_key = hashlib.sha256(b"reference:" + master_key.encode())
        self._signer = Ed25519PrivateKey.from_private_bytes(
            base64.b64decode(signing_key)
        )
        # Only the current key signs. Retired keys still check what they signed.
        self.current = public_of(signing_key)
        self.retired = tuple(k for k in retired if k != self.current)
        self.trusted = {key_id(k): k for k in (self.current, *self.retired)}

    def reference(self, value: str) -> str:
        """A stable alias, so that tables hold no raw customer ids or names."""
        return hmac.new(
            self._reference_key.digest(), value.encode(), hashlib.sha256
        ).hexdigest()

    def seal_secret(self, secret: str) -> str:
        return self._master.encrypt(secret.encode()).decode()

    def open_secret(self, token: str) -> str:
        return self._master.decrypt(token.encode()).decode()

    def new_customer_key(self) -> str:
        return self._master.encrypt(Fernet.generate_key()).decode()

    def _customer(self, wrapped: str) -> Fernet:
        return Fernet(self._master.decrypt(wrapped.encode()))

    def encrypt(self, wrapped: str, data: bytes) -> str:
        return self._customer(wrapped).encrypt(data).decode()

    def decrypt(self, wrapped: str, token: str) -> bytes:
        return self._customer(wrapped).decrypt(token.encode())

    def sign(self, record_hash: str) -> str:
        return base64.b64encode(self._signer.sign(record_hash.encode())).decode()

    def public_key(self) -> str:
        return self.current

    def signing_key_id(self) -> str:
        return key_id(self.current)

    def verify(self, record_hash: str, signature: str, signed_by: str = None) -> bool:
        """Whether one of our keys signed this. A named key must be that one."""
        if signed_by:
            candidates = [k for k in (self.trusted.get(signed_by),) if k]
        else:
            candidates = self.trusted.values()
        return any(verify(k, record_hash, signature) for k in candidates)


def verify(public_key: str, record_hash: str, signature: str) -> bool:
    try:
        key = Ed25519PublicKey.from_public_bytes(base64.b64decode(public_key))
        key.verify(base64.b64decode(signature), record_hash.encode())
    except (InvalidSignature, ValueError):
        return False
    return True
