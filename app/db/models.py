from datetime import datetime
from enum import Enum

from pgvector.sqlalchemy import HALFVEC
from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    Numeric,
    String,
    Text,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship


class Base(DeclarativeBase):
    """SQLAlchemy declarative base for all FinAgent ORM models."""
    pass


class Manager(Base):
    """A portfolio manager (user) who owns morning notes and receives recommendations."""

    __tablename__ = "managers"

    id: Mapped[int] = mapped_column(primary_key=True)
    feedbacks: Mapped[list["Feedback"]] = relationship(back_populates="manager")
    morning_notes: Mapped[list["MorningNote"]] = relationship(back_populates="manager")
    name: Mapped[str] = mapped_column(String(120), nullable=False)
    email: Mapped[str] = mapped_column(String(255), unique=True, nullable=False)
    password_hash: Mapped[str] = mapped_column(String(255), nullable=True)
    telegram_chat_id: Mapped[int | None] = mapped_column(BigInteger, unique=True, nullable=True)
    is_admin: Mapped[bool] = mapped_column(Boolean, default=False, server_default=text('false'), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), nullable=False)


class Company(Base):
    """A B3-listed company (ticker) referenced in morning notes and recommendations."""

    __tablename__ = "companies"

    id: Mapped[int] = mapped_column(primary_key=True)
    morning_notes: Mapped[list["MorningNote"]] = relationship(back_populates="company")
    ticker: Mapped[str] = mapped_column(String(12), unique=True, nullable=False)
    name: Mapped[str] = mapped_column(String(255), nullable=False)
    sector: Mapped[str | None] = mapped_column(String(120))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), nullable=False)


class Portfolio(Base):
    """A manager's portfolio of tickers used to trigger a morning-note pipeline run."""

    __tablename__ = "portfolios"

    id: Mapped[int] = mapped_column(primary_key=True)
    manager_id: Mapped[int] = mapped_column(ForeignKey("managers.id"), nullable=False, index=True)
    name: Mapped[str] = mapped_column(String(120), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), nullable=False)


class PortfolioHolding(Base):
    """A single ticker holding within a portfolio, with its weight."""

    __tablename__ = "portfolio_holdings"

    id: Mapped[int] = mapped_column(primary_key=True)
    portfolio_id: Mapped[int] = mapped_column(ForeignKey("portfolios.id"), nullable=False, index=True)
    company_id: Mapped[int] = mapped_column(ForeignKey("companies.id"), nullable=False, index=True)
    weight: Mapped[float] = mapped_column(nullable=False)
    added_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), nullable=False)


class MorningNoteStatus(str, Enum):
    """Lifecycle status of a MorningNote."""

    PENDING = "pending"
    GENERATING = "generating"
    COMPLETED = "completed"
    FAILED = "failed"


class MorningNote(Base):
    """A generated morning note for a portfolio, with per-ticker recommendations and metadata."""

    __tablename__ = "morning_notes"

    id: Mapped[int] = mapped_column(primary_key=True)
    feedbacks: Mapped[list["Feedback"]] = relationship(back_populates="morning_note")
    recommendation: Mapped["Recommendation"] = relationship(back_populates="morning_note", uselist=False)
    manager: Mapped["Manager"] = relationship(back_populates="morning_notes")
    company: Mapped["Company"] = relationship(back_populates="morning_notes")
    portfolio_id: Mapped[int] = mapped_column(ForeignKey("portfolios.id"), nullable=False, index=True)
    generated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    note_text: Mapped[str] = mapped_column(Text, nullable=False)
    pipeline_run_id: Mapped[str | None] = mapped_column(String(64), nullable=True, index=True)
    status: Mapped[MorningNoteStatus] = mapped_column(
        String(16),
        CheckConstraint("status IN ('pending', 'generating', 'completed', 'failed')", name="ck_morning_notes_status"),
        nullable=False, server_default=MorningNoteStatus.PENDING.value
    )
    confidence_scores: Mapped[dict[str, float]] = mapped_column(JSONB, nullable=False, server_default=text("'{}'::jsonb"))
    data_freshness: Mapped[dict[str, datetime]] = mapped_column(JSONB, nullable=False, server_default=text("'{}'::jsonb"))
    flags: Mapped[list[dict[str, str]]] = mapped_column(JSONB, nullable=False, server_default=text("'{}'::jsonb"))
    recommendations: Mapped[dict[str, dict]] = mapped_column(JSONB, nullable=False, server_default=text("'{}'::jsonb"))
    manager_id: Mapped[int] = mapped_column(ForeignKey("managers.id"), nullable=False, index=True)
    company_id: Mapped[int | None] = mapped_column(ForeignKey("companies.id"), nullable=True, index=True)
    embedding: Mapped[list[float] | None] = mapped_column(HALFVEC(2048), nullable=True)


class Recommendation(Base):
    """A buy/sell/keep recommendation for a single ticker within a morning note."""

    __tablename__ = "recommendations"

    id: Mapped[int] = mapped_column(primary_key=True)
    morning_note_id: Mapped[int] = mapped_column(ForeignKey("morning_notes.id"), nullable=False, index=True)
    morning_note: Mapped["MorningNote"] = relationship(back_populates="recommendation")
    action: Mapped[str] = mapped_column(String(16), nullable=False)
    confidence: Mapped[float] = mapped_column(nullable=False)
    justification: Mapped[str] = mapped_column(Text, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    manager_decision: Mapped[str] = mapped_column(String(16), server_default=text("'pending'"), nullable=False)
    decided_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    decision_channel: Mapped[str | None] = mapped_column(Text, nullable=True)
    telegram_update_id: Mapped[int | None] = mapped_column(BigInteger, unique=True, nullable=True)


class FeedbackAction(str, Enum):
    """Manager feedback action on a recommendation."""

    BUY = "buy"
    SELL = "sell"
    KEEP = "keep"


class Feedback(Base):
    """Manager feedback (action + optional comment) on a morning note."""

    __tablename__ = "feedbacks"

    id: Mapped[int] = mapped_column(primary_key=True)
    morning_note: Mapped["MorningNote"] = relationship(back_populates="feedbacks")
    manager: Mapped["Manager"] = relationship(back_populates="feedbacks")
    morning_note_id: Mapped[int] = mapped_column(ForeignKey("morning_notes.id"), nullable=False, index=True)
    manager_id: Mapped[int] = mapped_column(ForeignKey("managers.id"), nullable=False, index=True)
    action: Mapped[FeedbackAction] = mapped_column(
        String(16),
        CheckConstraint("action IN ('buy', 'sell', 'keep')", name="ck_feedback_action"),
        nullable=False
    )
    justification: Mapped[str] = mapped_column(Text, nullable=False)
    comment: Mapped[str] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), nullable=False)


class ModelPricing(Base):
    """Price card for a model/service, versioned by effective date.

    Each ledger line freezes the price of its era at call time, so historical
    cost never changes when the price table is updated.
    """

    __tablename__ = "model_pricing"

    id: Mapped[int] = mapped_column(primary_key=True)
    model: Mapped[str] = mapped_column(String(128), nullable=False, index=True)
    service: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    price_per_input_token: Mapped[float | None] = mapped_column(Numeric(18, 10), nullable=True)
    price_per_output_token: Mapped[float | None] = mapped_column(Numeric(18, 10), nullable=True)
    price_per_call: Mapped[float | None] = mapped_column(Numeric(18, 10), nullable=True)
    effective_from: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    active: Mapped[bool] = mapped_column(Boolean, default=True, server_default=text("true"), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), nullable=False)

    __table_args__ = (
        Index("ix_model_pricing_model_service_active", "model", "service", "active"),
    )


class CostLedger(Base):
    """One line per LLM/service call, recording cost and attribution.

    Recortes (slices) are done with GROUP BY on pipeline_run_id, morning_note_id,
    ticker or agent. Cost is computed and frozen at call time; NULL means unknown
    (e.g. no usage returned by the upstream service).
    """

    __tablename__ = "cost_ledger"

    id: Mapped[int] = mapped_column(primary_key=True)
    pipeline_run_id: Mapped[str | None] = mapped_column(String(64), nullable=True, index=True)
    morning_note_id: Mapped[str | None] = mapped_column(String(64), nullable=True, index=True)
    ticker: Mapped[str | None] = mapped_column(String(12), nullable=True, index=True)
    agent: Mapped[str | None] = mapped_column(String(64), nullable=True, index=True)
    service: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    model: Mapped[str | None] = mapped_column(String(128), nullable=True, index=True)
    input_tokens: Mapped[int | None] = mapped_column(Integer, nullable=True)
    output_tokens: Mapped[int | None] = mapped_column(Integer, nullable=True)
    total_tokens: Mapped[int | None] = mapped_column(Integer, nullable=True)
    cost: Mapped[float | None] = mapped_column(Numeric(18, 10), nullable=True)
    status: Mapped[str] = mapped_column(
        String(16),
        CheckConstraint("status IN ('success', 'error')", name="ck_cost_ledger_status"),
        nullable=False,
    )
    latency_ms: Mapped[int | None] = mapped_column(Integer, nullable=True)
    request_id: Mapped[str | None] = mapped_column(String(128), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), nullable=False)

    __table_args__ = (
        Index("ix_cost_ledger_created_at", "created_at"),
        Index("ix_cost_ledger_ticker_created", "ticker", "created_at"),
    )
