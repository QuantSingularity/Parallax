"""Decision records and the customer keys that protect them."""

from datetime import datetime, timezone

from sqlalchemy import (
    Column,
    DateTime,
    Float,
    ForeignKey,
    Integer,
    String,
    Text,
)
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.orm import DeclarativeBase


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


class Base(DeclarativeBase):
    pass


class CustomerKey(Base):
    __tablename__ = "customer_keys"

    id = Column(Integer, primary_key=True)
    customer_ref = Column(String(64), nullable=False, index=True)
    wrapped_key = Column(Text)  # None once the customer has been erased
    created_at = Column(DateTime(timezone=True), default=utcnow, nullable=False)
    erased_at = Column(DateTime(timezone=True))


class Decision(Base):
    __tablename__ = "decisions"

    # Order of arrival, which replay and what-if follow.
    seq = Column(Integer, primary_key=True)
    decision_id = Column(String(64), nullable=False, unique=True)
    transaction_id = Column(String(128), nullable=False, unique=True)
    customer_ref = Column(String(64), nullable=False, index=True)
    key_id = Column(ForeignKey("customer_keys.id"), nullable=False)
    request_ref = Column(String(64), nullable=False)
    created_at = Column(DateTime(timezone=True), nullable=False, index=True)
    outcome = Column(String(16), nullable=False, index=True)
    score = Column(Float)
    model_version = Column(String(64))
    record = Column(Text, nullable=False)  # encrypted canonical JSON
    record_hash = Column(String(64), nullable=False)
    signature = Column(Text, nullable=False)
    sealed_at = Column(DateTime(timezone=True))


def open_database(url: str):
    engine = create_async_engine(url)
    return engine, async_sessionmaker(engine, expire_on_commit=False)


async def create_tables(engine) -> None:
    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)
