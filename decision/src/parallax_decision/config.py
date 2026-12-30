"""Settings, read once from the environment."""

import base64
import os
from dataclasses import dataclass
from typing import Mapping, Optional

from cryptography.fernet import Fernet

MIN_KEY_LENGTH = 32


@dataclass(frozen=True)
class Settings:
    api_key: str  # may ask for decisions
    admin_key: str  # may read records, replay, simulate and erase
    master_key: str  # Fernet key that wraps every customer key
    signing_key: str  # base64 of a 32 byte Ed25519 private key
    database_url: str
    clarium_url: str
    clarium_api_key: str
    cortex_url: str
    cortex_api_key: str
    datasync_url: str
    datasync_api_key: str
    model_name: str = "parallax-risk"
    market_symbol: str = "BTC/USD"
    review_score: float = 0.60
    block_score: float = 0.95

    def __post_init__(self) -> None:
        for name in ("api_key", "admin_key"):
            if len(getattr(self, name)) < MIN_KEY_LENGTH:
                raise ValueError(
                    f"PARALLAX_{name.upper()} must have at least "
                    f"{MIN_KEY_LENGTH} characters. Run scripts/init_env.sh."
                )
        if self.api_key == self.admin_key:
            raise ValueError("PARALLAX_API_KEY and PARALLAX_ADMIN_KEY must differ")
        Fernet(self.master_key)  # raises on a malformed key
        if len(base64.b64decode(self.signing_key, validate=True)) != 32:
            raise ValueError("PARALLAX_SIGNING_KEY must be 32 bytes in base64")
        if not 0 <= self.review_score <= self.block_score <= 1:
            raise ValueError("Scores must satisfy 0 <= review <= block <= 1")


def load_settings(env: Optional[Mapping[str, str]] = None) -> Settings:
    env = os.environ if env is None else env

    def need(name: str) -> str:
        value = env.get(name, "")
        if not value:
            raise ValueError(f"{name} is not set. Run scripts/init_env.sh.")
        return value

    return Settings(
        api_key=need("PARALLAX_API_KEY"),
        admin_key=need("PARALLAX_ADMIN_KEY"),
        master_key=need("PARALLAX_MASTER_KEY"),
        signing_key=need("PARALLAX_SIGNING_KEY"),
        database_url=env.get("PARALLAX_DATABASE_URL")
        or "sqlite+aiosqlite:///./parallax.db",
        clarium_url=need("CLARIUM_URL"),
        clarium_api_key=need("CLARIUM_API_KEY"),
        cortex_url=need("CORTEX_URL"),
        cortex_api_key=need("CORTEX_API_KEY"),
        datasync_url=need("DATASYNC_URL"),
        datasync_api_key=need("DATASYNC_API_KEY"),
        model_name=env.get("PARALLAX_MODEL_NAME") or "parallax-risk",
        market_symbol=env.get("PARALLAX_MARKET_SYMBOL") or "BTC/USD",
        review_score=float(env.get("PARALLAX_REVIEW_SCORE") or 0.60),
        block_score=float(env.get("PARALLAX_BLOCK_SCORE") or 0.95),
    )
