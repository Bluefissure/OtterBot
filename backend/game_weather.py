"""Game sheet IDs, independent of the imported MySQL territories and their keys."""

from sqlalchemy import CheckConstraint, ForeignKey, Text
from sqlalchemy.orm import Mapped, mapped_column

from backend.database import Base


class GameWeather(Base):
    __tablename__ = "game_weather"

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=False)
    name: Mapped[str] = mapped_column(Text, index=True)


class GameWeatherRate(Base):
    """A rate may exist without usable entries in the source sheet."""

    __tablename__ = "game_weather_rate"

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=False)


class GameWeatherRateEntry(Base):
    __tablename__ = "game_weather_rate_entry"
    __table_args__ = (CheckConstraint("position >= 0"), CheckConstraint("weight BETWEEN 1 AND 100"))

    # The same weather can occupy disjoint intervals within one rate.
    rate_id: Mapped[int] = mapped_column(ForeignKey("game_weather_rate.id"), primary_key=True)
    position: Mapped[int] = mapped_column(primary_key=True, autoincrement=False)
    weather_id: Mapped[int] = mapped_column(ForeignKey("game_weather.id"))
    weight: Mapped[int]


class GameWeatherZone(Base):
    __tablename__ = "game_weather_zone"

    # TerritoryType row ID; negative IDs are reserved for bootstrap-only zones.
    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=False)
    name: Mapped[str] = mapped_column(Text, index=True)
    map_id: Mapped[int]
    rate_id: Mapped[int] = mapped_column(ForeignKey("game_weather_rate.id"))
    override_rate_id: Mapped[int | None] = mapped_column(ForeignKey("game_weather_rate.id"))


class GameWeatherAlias(Base):
    __tablename__ = "game_weather_alias"

    name: Mapped[str] = mapped_column(Text, primary_key=True)
    zone_id: Mapped[int] = mapped_column(ForeignKey("game_weather_zone.id"))
