"""Native v2 accounts and explicit QQ opt-ins. Never populated by legacy sync."""

from datetime import datetime
from uuid import UUID

from sqlalchemy import (
    BigInteger, CheckConstraint, DateTime, ForeignKey, String, UniqueConstraint, false, func,
)
from sqlalchemy.orm import Mapped, mapped_column

from backend.database import Base


class User(Base):
    __tablename__ = "users"

    id: Mapped[UUID] = mapped_column(primary_key=True, server_default=func.gen_random_uuid())
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class QQIdentity(Base):
    """A verified binding, scoped to its issuer, not an inferred cross-app match."""

    __tablename__ = "qq_identities"
    __table_args__ = (
        CheckConstraint("kind IN ('connect', 'private_bot', 'group_member', 'union')"),
        CheckConstraint("btrim(issuer) <> '' AND btrim(subject) <> ''"),
        UniqueConstraint("user_id", "kind", "issuer"),
    )

    kind: Mapped[str] = mapped_column(String(16), primary_key=True)
    # App ID for website/private contacts, app + group for members, platform scope for UnionID.
    issuer: Mapped[str] = mapped_column(String(160), primary_key=True)
    subject: Mapped[str] = mapped_column(String(128), primary_key=True)
    user_id: Mapped[UUID] = mapped_column(ForeignKey("users.id", ondelete="RESTRICT"))
    bound_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class OfficialGroup(Base):
    __tablename__ = "official_groups"
    __table_args__ = (
        CheckConstraint("btrim(app_id) <> ''"),
        CheckConstraint("group_openid ~ '^[0-9a-fA-F]{32}$'"),
        UniqueConstraint("app_id", "group_openid"),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    app_id: Mapped[str] = mapped_column(String(64))
    group_openid: Mapped[str] = mapped_column(String(32))


class HuntSubscription(Base):
    __tablename__ = "hunt_subscriptions"

    official_group_id: Mapped[int] = mapped_column(
        ForeignKey("official_groups.id", ondelete="RESTRICT"), primary_key=True
    )
    world_id: Mapped[int] = mapped_column(ForeignKey("worlds.id", ondelete="RESTRICT"), primary_key=True)
    rank: Mapped[str] = mapped_column(String(16), primary_key=True)
    enabled: Mapped[bool] = mapped_column(server_default=false())
