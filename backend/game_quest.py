"""Game quest records and ordered prerequisite links, independent of the legacy mirror."""

from sqlalchemy import JSON, BigInteger, ForeignKey, Text
from sqlalchemy.orm import Mapped, mapped_column

from backend.database import Base


class GameQuest(Base):
    __tablename__ = "game_quest"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=False)
    name: Mapped[str] = mapped_column(Text)
    language_names: Mapped[dict[str, str]] = mapped_column(JSON, default=dict)
    quest_type: Mapped[int] = mapped_column(default=0)
    is_deprecated: Mapped[bool] = mapped_column(default=False)
    level: Mapped[int | None]
    # Raw Issuer{Start}, Issuer{Location} and PreviousQuestJoin references/codes.
    issuer_id: Mapped[int | None] = mapped_column(BigInteger)
    issuer_location_id: Mapped[int | None] = mapped_column(BigInteger)
    previous_quest_join: Mapped[int | None]

    # Maintained independently of Quest.csv. The archive contributes text only.
    name_override: Mapped[str] = mapped_column(Text, default="")
    aliases: Mapped[list[str]] = mapped_column(JSON, default=list)
    endpoint: Mapped[bool] = mapped_column(default=False)
    endpoint_desc: Mapped[str] = mapped_column(Text, default="")
    wiki: Mapped[str] = mapped_column(Text, default="")
    tooltip: Mapped[list[str]] = mapped_column(JSON, default=list)
    icons: Mapped[list[str]] = mapped_column(JSON, default=list)


class GameQuestEdge(Base):
    __tablename__ = "game_quest_edge"

    quest_id: Mapped[int] = mapped_column(ForeignKey("game_quest.id"), primary_key=True)
    prerequisite_id: Mapped[int] = mapped_column(ForeignKey("game_quest.id"), primary_key=True, index=True)
    position: Mapped[int] = mapped_column(default=0)
