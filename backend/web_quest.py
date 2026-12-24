from typing import Annotated, Literal

from fastapi import APIRouter, Query, Request

from . import quest_query
from .quest_query import Kind

router = APIRouter(prefix='/quest')


@router.get('/search')
def search(request: Request, q: Annotated[str, Query(max_length=128)] = '', kind: Kind = 'all',
           page: Annotated[int, Query(ge=1)] = 1) -> dict:
    return quest_query.search(request.app.state.engine, q, kind, page)


@router.get('/{quest_id}/path/{end_id}')
def path(request: Request, quest_id: int, end_id: int, kind: Kind = 'all') -> dict:
    return quest_query.path(request.app.state.engine, quest_id, end_id, kind)


@router.get('/{quest_id}')
def graph(request: Request, quest_id: int, depth: Annotated[int, Query(ge=1, le=10)] = 2,
          direction: Literal['both', 'pre', 'next'] = 'both', kind: Kind = 'all') -> dict:
    return quest_query.graph(request.app.state.engine, quest_id, depth, direction, kind)
