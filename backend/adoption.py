"""Historical OneBot applications retained for schema tracking only."""

from datetime import datetime
from uuid import UUID, uuid4

from sqlalchemy import DateTime, ForeignKey, Index, String, UniqueConstraint, false, func, text
from sqlalchemy.orm import Mapped, mapped_column

from backend.database import Base
from backend.identity import User


class BotAdoption(Base):
    __tablename__ = "bot_adoptions"
    __table_args__ = (
        UniqueConstraint("owner_id", "user_id"),
        Index("uq_bot_adoptions_verified", "user_id", unique=True,
              postgresql_where=text("verified"), sqlite_where=text("verified")),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    owner_id: Mapped[UUID] = mapped_column(ForeignKey(User.id, ondelete="RESTRICT"))
    user_id: Mapped[str] = mapped_column(String(20))
    name: Mapped[str] = mapped_column(String(64))
    auto_accept_friend: Mapped[bool] = mapped_column(server_default=false())
    auto_accept_invite: Mapped[bool] = mapped_column(server_default=false())
    public: Mapped[bool] = mapped_column(server_default=false())
    verified: Mapped[bool] = mapped_column(server_default=false())
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
