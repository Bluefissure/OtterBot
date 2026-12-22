"""Native v2 accounts and explicit QQ opt-ins. Never populated by legacy sync."""

from datetime import datetime
from uuid import UUID

from sqlalchemy import (
    BigInteger, CheckConstraint, DateTime, ForeignKey, Index, String, UniqueConstraint, false, func,
    select, text,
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


    @classmethod
    def by_union_openid(cls, issuer: str, union_openid: str):
        """Resolve only a verified union binding, using the full primary key."""
        return select(cls).where(
            cls.kind == "union", cls.issuer == issuer, cls.subject == union_openid,
        )


class OfficialGroup(Base):
    __tablename__ = "official_groups"
    __table_args__ = (
        CheckConstraint("btrim(app_id) <> ''"),
        CheckConstraint("group_openid ~ '^[0-9a-fA-F]{32}$'"),
        UniqueConstraint("app_id", "group_openid"),
        CheckConstraint(
            "(union_group_openid IS NULL AND owner_union_openid IS NULL) OR "
            "(union_issuer IS NOT NULL AND btrim(union_issuer) <> '')",
            name="group_union_scope",
        ),
        CheckConstraint("btrim(union_group_openid) <> '' AND btrim(owner_union_openid) <> ''",
                        name="group_union_nonempty"),
        Index("ix_groups_union", "union_group_openid", "union_issuer",
              postgresql_where=text("union_group_openid IS NOT NULL")),
        Index("ix_groups_owner_union", "owner_union_openid", "union_issuer",
              postgresql_where=text("owner_union_openid IS NOT NULL")),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    app_id: Mapped[str] = mapped_column(String(64))
    group_openid: Mapped[str] = mapped_column(String(32))
    union_issuer: Mapped[str | None] = mapped_column(String(160))
    union_group_openid: Mapped[str | None] = mapped_column(String(128))
    owner_union_openid: Mapped[str | None] = mapped_column(String(128))

    @classmethod
    def by_union_group_openid(cls, issuer: str, union_group_openid: str):
        return select(cls).where(
            cls.union_issuer == issuer, cls.union_group_openid == union_group_openid,
        )


class HuntSubscription(Base):
    __tablename__ = "hunt_subscriptions"

    official_group_id: Mapped[int] = mapped_column(
        ForeignKey("official_groups.id", ondelete="RESTRICT"), primary_key=True
    )
    world_id: Mapped[int] = mapped_column(ForeignKey("worlds.id", ondelete="RESTRICT"), primary_key=True)
    rank: Mapped[str] = mapped_column(String(16), primary_key=True)
    enabled: Mapped[bool] = mapped_column(server_default=false())
