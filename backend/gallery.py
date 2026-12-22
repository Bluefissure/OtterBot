from datetime import datetime
from uuid import UUID

from sqlalchemy import DateTime, ForeignKey, Index, String, func
from sqlalchemy.orm import Mapped, mapped_column

from backend.database import Base


class GalleryImage(Base):
    __tablename__ = "gallery_images"
    __table_args__ = (Index("ix_gallery_category_id", "category", "id"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    # Imported images have no attributable web account.
    owner_id: Mapped[UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"), index=True)
    category: Mapped[str] = mapped_column(String(32))
    url: Mapped[str] = mapped_column(String(1024), unique=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
