from datetime import datetime
from uuid import UUID

from sqlalchemy import JSON, DateTime, ForeignKey, Index, String, text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from backend.database import Base


class WebSession(Base):
    __tablename__ = "web_sessions"

    token_hash: Mapped[str] = mapped_column(String(64), primary_key=True)
    user_id: Mapped[UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    issued_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=text("CURRENT_TIMESTAMP"))
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)


class PushSubscription(Base):
    __tablename__ = 'push_subscriptions'
    __table_args__ = (
        Index('ix_push_tracking_worlds', 'filters', postgresql_using='gin',
              postgresql_ops={'filters': 'jsonb_path_ops'},
              postgresql_where=text('tracking_since IS NOT NULL')).ddl_if(dialect='postgresql'),
        Index('ix_push_fate_worlds', 'fate_filters', postgresql_using='gin',
              postgresql_ops={'fate_filters': 'jsonb_path_ops'},
              postgresql_where=text('fate_tracking_since IS NOT NULL')).ddl_if(dialect='postgresql'),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True)
    session_hash: Mapped[str] = mapped_column(ForeignKey('web_sessions.token_hash', ondelete='CASCADE'), unique=True)
    endpoint: Mapped[str] = mapped_column(String(2048), unique=True)
    p256dh: Mapped[str] = mapped_column(String(87))
    auth: Mapped[str] = mapped_column(String(22))
    filters: Mapped[dict | None] = mapped_column(
        JSONB(none_as_null=True).with_variant(JSON(none_as_null=True), 'sqlite'))
    tracking_since: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    recent: Mapped[dict] = mapped_column(JSONB().with_variant(JSON(), 'sqlite'), server_default=text("'{}'"))
    fate_filters: Mapped[dict | None] = mapped_column(
        JSONB(none_as_null=True).with_variant(JSON(none_as_null=True), 'sqlite'))
    fate_tracking_since: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class FatePushClaim(Base):
    __tablename__ = 'fate_push_claims'

    subscription_id: Mapped[UUID] = mapped_column(
        ForeignKey('push_subscriptions.id', ondelete='CASCADE'), primary_key=True)
    occurrence_id: Mapped[UUID] = mapped_column(primary_key=True)
    claimed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=text('CURRENT_TIMESTAMP'))


class EmailCredential(Base):
    __tablename__ = 'email_credentials'
    user_id: Mapped[UUID] = mapped_column(ForeignKey('users.id', ondelete='CASCADE'), primary_key=True)
    email: Mapped[str] = mapped_column(String(254), unique=True)
    password_hash: Mapped[str] = mapped_column(String(255))


class Challenge(Base):
    __tablename__ = 'email_challenges'
    key: Mapped[str] = mapped_column(String(64), primary_key=True)
    code_hash: Mapped[str] = mapped_column(String(64))
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)


class PasswordResetReview(Base):
    __tablename__ = 'password_reset_reviews'
    __table_args__ = (
        Index('uq_open_password_review', 'user_id', unique=True,
              postgresql_where=text('outcome IS NULL'), sqlite_where=text('outcome IS NULL')),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True)
    user_id: Mapped[UUID | None] = mapped_column(ForeignKey('users.id', ondelete='SET NULL'))
    reviewer: Mapped[str] = mapped_column(String(64))
    issued_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    failed_attempts: Mapped[int]
    outcome: Mapped[str | None] = mapped_column(String(16))
    closed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class RateLimit(Base):
    __tablename__ = 'account_rate_limits'
    key: Mapped[str] = mapped_column(String(64), primary_key=True)
    hits: Mapped[int]
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)
