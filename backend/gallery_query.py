from dataclasses import dataclass
from math import gcd
from random import Random
from secrets import randbelow
from uuid import UUID

from sqlalchemy import BigInteger, Engine, func, select
from sqlalchemy.orm import Session

from backend.gallery import GalleryImage


def gallery_page(category: str, keyword: str, before: int | None, limit: int, *,
                 owner: UUID | None = None, with_owner: bool = False):
    query = select(GalleryImage.id, GalleryImage.category, GalleryImage.url)
    if with_owner:
        query = query.add_columns(GalleryImage.owner_id)
    if owner is not None:
        query = query.where(GalleryImage.owner_id == owner)
    if category:
        query = query.where(GalleryImage.category == category)
    if term := keyword.strip():
        query = query.where(GalleryImage.category.icontains(term, autoescape=True))
    if before:
        query = query.where(GalleryImage.id < before)
    return query.order_by(GalleryImage.id.desc()).limit(limit)


@dataclass(frozen=True)
class Shuffle:
    # Zero-based start and position; gallery IDs start at one.
    high: int
    start: int
    step: int
    position: int = 0

    @classmethod
    def new(cls, high: int):
        step = 1 + randbelow(high)
        while gcd(step, high) != 1:
            step = 1 + randbelow(high)
        return cls(high, randbelow(high), step)

    @classmethod
    def parse(cls, cursor: str):
        high, start, step, position = map(int, cursor.split('.'))
        if not (1 <= high <= 2147483647 and 0 <= start < high and 1 <= step <= high
                and gcd(step, high) == 1 and 0 < position < high):
            raise ValueError('Invalid gallery cursor')
        return cls(high, start, step, position)


def shuffled_page(session: Session, category: str, keyword: str, owner: UUID | None,
                  order: Shuffle | None, size: int):
    if order is None:
        high = session.scalar(select(func.max(GalleryImage.id)))
        if not high:
            return [], None
        order = Shuffle.new(high)

    high, start, step, pos = order.high, order.start, order.step, order.position
    query = gallery_page(category, keyword, None, size + 1, owner=owner, with_owner=True).order_by(None)
    rows = []
    if not (category or keyword.strip() or owner):
        # Dense galleries: a bounded primary-key lookup, including one lookahead.
        end = min(high, pos + 2 * size)
        ids = [1 + (start + step * i) % high for i in range(pos, end)]
        found = {row.id: row for row in session.execute(query.limit(None).where(GalleryImage.id.in_(ids)))}
        rows = [(i, found[key]) for i, key in enumerate(ids, pos) if key in found]
        pos = end

    if len(rows) <= size and pos < high:
        # Sparse IDs or filtered results: invert the walk, not the page order.
        # Cast before multiplication so a full int32 ID range fits in PostgreSQL.
        inverse = pow(step, -1, high)
        rank = ((GalleryImage.id.cast(BigInteger) - 1 - start + high) * inverse) % high
        remaining = query.where(GalleryImage.id.between(1, high), rank >= pos)
        for row in session.execute(remaining.order_by(rank).limit(size + 1 - len(rows))):
            rows.append((((row.id - 1 - start) * inverse) % high, row))

    next_cursor = None
    if len(rows) > size:
        next_cursor = f'{high}.{start}.{step}.{rows[size][0]}'
    page = [row for _, row in rows[:size]]
    Random(f'{high}.{start}.{step}.{order.position}').shuffle(page)
    return page, next_cursor


def search(engine: Engine, category: str, keyword: str, before: int | None, limit: int) -> list[dict]:
    with engine.connect() as db:
        return [dict(row) for row in db.execute(gallery_page(category, keyword, before, limit)).mappings()]


def one(engine: Engine, category: str, image_id: int | None = None) -> dict | None:
    query = gallery_page(category, '', None, 1).order_by(None)
    if image_id is None:
        query = query.order_by(func.random())
    else:
        query = query.where(GalleryImage.id == image_id)
    with engine.connect() as db:
        row = db.execute(query).mappings().first()
        return dict(row) if row else None
