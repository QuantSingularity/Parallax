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
    signing_key_id = Column(String(16))
    sealed_at = Column(DateTime(timezone=True))


class BankLink(Base):
    """The secret BridgeX signs its webhooks with, encrypted."""

    __tablename__ = "bank_link"

    id = Column(Integer, primary_key=True)
    secret = Column(Text, nullable=False)
    created_at = Column(DateTime(timezone=True), default=utcnow, nullable=False)


class ModelMode(Base):
    """A history, never updated, of when the model lost or regained its say."""

    __tablename__ = "model_modes"

    id = Column(Integer, primary_key=True)
    model = Column(String(128), nullable=False, index=True)
    mode = Column(String(16), nullable=False)
    reason = Column(Text, nullable=False)
    last_seq = Column(Integer, nullable=False)  # newest decision at that moment
    created_at = Column(DateTime(timezone=True), default=utcnow, nullable=False)


class DriftBaseline(Base):
    """Which model version has a baseline stored in Cortex."""

    __tablename__ = "drift_baselines"

    id = Column(Integer, primary_key=True)
    model = Column(String(128), nullable=False, index=True)
    version = Column(String(64), nullable=False)
    last_seq = Column(Integer, nullable=False)  # checks look only past this
    samples = Column(Integer, nullable=False)
    created_at = Column(DateTime(timezone=True), default=utcnow, nullable=False)
    flagged_share = Column(Float)  # how often the rules flagged, at the time


class BankEvent(Base):
    """A webhook from BridgeX, waiting to be worked through or done."""

    __tablename__ = "bank_events"

    id = Column(Integer, primary_key=True)
    digest = Column(String(64), nullable=False, unique=True)
    body = Column(Text, nullable=False)  # ids only, no amounts or names
    received_at = Column(DateTime(timezone=True), default=utcnow, nullable=False)
    attempts = Column(Integer, nullable=False, default=0)
    due_at = Column(DateTime(timezone=True), index=True)  # None once given up
    error = Column(Text)
    done_at = Column(DateTime(timezone=True))


class Feedback(Base):
    """What an investigator found out. Never updated: the newest one counts."""

    __tablename__ = "feedback"

    id = Column(Integer, primary_key=True)
    decision_id = Column(String(64), nullable=False, index=True)
    label = Column(String(16), nullable=False)  # fraud or legitimate
    created_at = Column(DateTime(timezone=True), default=utcnow, nullable=False)


def open_database(url: str):
    engine = create_async_engine(url)
    return engine, async_sessionmaker(engine, expire_on_commit=False)
