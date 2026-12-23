"""Publication marker for the independent game catalog. No row means unavailable."""

from sqlalchemy import BigInteger, CheckConstraint, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from backend.database import Base


class GameVersion(Base):
    __tablename__ = "game_version"
    __table_args__ = (CheckConstraint("id = 1"), CheckConstraint("revision > 0"))

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=False)
    version: Mapped[str] = mapped_column(Text)
    digest: Mapped[str] = mapped_column(String(64))
    revision: Mapped[int] = mapped_column(BigInteger)
