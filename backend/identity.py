"""Native v2 accounts and explicit QQ opt-ins. Never populated by legacy sync."""

from datetime import datetime
from uuid import UUID

from sqlalchemy import (
    BigInteger, CheckConstraint, DateTime, ForeignKey, Index, String, UniqueConstraint, and_, false,
    func, or_, select, text,
)
from sqlalchemy.orm import Mapped, aliased, mapped_column

from backend.database import Base


class User(Base):
    __tablename__ = "users"

    id: Mapped[UUID] = mapped_column(primary_key=True, server_default=func.gen_random_uuid())
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class QQNumberRecord(Base):
    """Optional third-party metadata, never an authentication identity."""

    __tablename__ = "qq_number_records"

    user_id: Mapped[UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), primary_key=True)
    qq_number: Mapped[str] = mapped_column(String(20))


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


def website_user_for_bot_author(
    *, linked_connect_app_id: str | None, author: dict[str, str]
):
    """Use a server-configured QQ Connect app and a verified bot event, never a client claim."""
    union_openid = author.get("union_openid")
    query = select(QQIdentity.user_id)
    if not linked_connect_app_id or not union_openid:
        return query.where(false())

    # A conflicting verified union binding must not silently transfer the account.
    existing = QQIdentity.by_union_openid(linked_connect_app_id, union_openid).with_only_columns(
        QQIdentity.user_id
    ).correlate(None).scalar_subquery()
    return query.where(
        QQIdentity.kind == "connect",
        QQIdentity.issuer == linked_connect_app_id,
        QQIdentity.subject == union_openid,
        func.coalesce(existing, QQIdentity.user_id) == QQIdentity.user_id,
    )


def group_owner_binding(linked_connect_app_id: str | None):
    """Prefer explicit union bindings; neither side of a contradictory link is trusted."""
    other = aliased(QQIdentity)
    related = select(other.user_id).where(
        other.issuer == QQIdentity.issuer,
        or_(other.subject == QQIdentity.subject, other.user_id == QQIdentity.user_id),
    ).correlate(QQIdentity)
    conflict = related.where(
        other.kind == "connect",
        or_(other.user_id != QQIdentity.user_id, other.subject != QQIdentity.subject),
    ).exists()
    explicit = and_(QQIdentity.kind == "union", ~conflict)
    if not linked_connect_app_id:
        return explicit

    # As for website_user_for_bot_author, union_openid is the linked app's OpenID,
    # not UnionID. A matching explicit binding must not generate a second candidate.
    return or_(explicit, and_(
        QQIdentity.kind == "connect",
        QQIdentity.issuer == linked_connect_app_id,
        ~related.where(other.kind == "union").exists(),
    ))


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
