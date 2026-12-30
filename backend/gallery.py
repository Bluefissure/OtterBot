from datetime import datetime
from typing import Literal
from uuid import UUID

from sqlalchemy import CheckConstraint, DateTime, ForeignKey, Index, String, func
from sqlalchemy.orm import Mapped, mapped_column

from backend.database import Base


ReviewStatus = Literal["legacy", "pending", "publishing", "failed", "approved", "rejected", "expired"]
MAX_PENDING = 100
MAX_PENDING_BYTES = 100 * 1024 * 1024
MAX_OWNER_PENDING = 10


class GalleryImage(Base):
    __tablename__ = "gallery_images"
    __table_args__ = (
        Index("ix_gallery_category_id", "category", "id"),
        Index("ix_gallery_review_queue", "review_status", "created_at", "id"),
        CheckConstraint("review_status IN ('legacy', 'pending', 'publishing', 'failed', 'approved', 'rejected', 'expired')",
                        name="ck_gallery_review_status"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    # Imported images have no attributable web account.
    owner_id: Mapped[UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"), index=True)
    category: Mapped[str] = mapped_column(String(32))
    url: Mapped[str | None] = mapped_column(String(1024), unique=True)
    width: Mapped[int | None]
    height: Mapped[int | None]
    frame_count: Mapped[int] = mapped_column(server_default="1")
    duration_ms: Mapped[int] = mapped_column(server_default="0")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    review_status: Mapped[str] = mapped_column(String(12), server_default="pending")
    review_version: Mapped[int] = mapped_column(server_default="0")
    reviewed_by: Mapped[UUID | None]
    reviewed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    rejection_reason: Mapped[str | None] = mapped_column(String(500))


class GalleryPendingFile(Base):
    __tablename__ = "gallery_pending_files"
    __table_args__ = (
        CheckConstraint("size_bytes = length(content) AND size_bytes BETWEEN 1 AND 8388608",
                        name="ck_gallery_pending_size"),
    )

    image_id: Mapped[int] = mapped_column(ForeignKey("gallery_images.id", ondelete="CASCADE"), primary_key=True)
    content: Mapped[bytes] = mapped_column(deferred=True)
    size_bytes: Mapped[int]
    sha256: Mapped[str] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    claim_token: Mapped[UUID | None]
    claimed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    error: Mapped[str | None] = mapped_column(String(500))


class GalleryUploadAttempt(Base):
    __tablename__ = "gallery_upload_attempts"
    __table_args__ = (Index("ix_gallery_attempt_owner_time", "owner_id", "created_at"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    owner_id: Mapped[UUID]
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), index=True)


class GalleryUploadBan(Base):
    __tablename__ = "gallery_upload_bans"

    owner_id: Mapped[UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), primary_key=True)
    actor_id: Mapped[UUID]
    reason: Mapped[str] = mapped_column(String(500))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class GalleryBanLog(Base):
    __tablename__ = "gallery_ban_logs"

    id: Mapped[int] = mapped_column(primary_key=True)
    owner_id: Mapped[UUID]
    actor_id: Mapped[UUID]
    banned: Mapped[bool]
    reason: Mapped[str] = mapped_column(String(500))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class GalleryReviewLog(Base):
    """Immutable ID snapshots survive image and account removal without retaining URLs."""

    __tablename__ = "gallery_review_logs"
    __table_args__ = (Index("ix_gallery_review_history", "image_id", "id"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    image_id: Mapped[int]
    owner_id: Mapped[UUID | None]
    reviewer_id: Mapped[UUID]
    previous_status: Mapped[str] = mapped_column(String(12))
    new_status: Mapped[str] = mapped_column(String(12))
    reason: Mapped[str | None] = mapped_column(String(500))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
