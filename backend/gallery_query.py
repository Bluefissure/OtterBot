from uuid import UUID

from sqlalchemy import Engine, func, select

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
