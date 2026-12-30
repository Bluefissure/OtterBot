"""Authenticated special FATE clocks, history and live notification feed."""

from time import time

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from sqlalchemy.exc import SQLAlchemyError
from starlette.concurrency import run_in_threadpool

from .clock_feed import ClockFeed
from .web_push import _login
from .fate_catalog import CATALOG
from .fate_query import AlertQuery, FateFilters, FateQuery, eligible, matches, query
from .hunt_events import HuntStream
from .hunt_query import resolve_worlds
from .web_account import HEADERS, check_login, require_user

router = APIRouter(prefix='/fate', dependencies=[Depends(require_user)])


def _worlds(request: Request, ids: list[int]) -> tuple[list[int], list[dict]]:
    try:
        selection, worlds = resolve_worlds(request.app.state.engine, ids)
    except ValueError:
        raise HTTPException(404, '未找到该服务器', headers=HEADERS) from None
    except (SQLAlchemyError, LookupError):
        raise HTTPException(503, '服务器目录暂不可用', headers=HEADERS) from None
    return list(selection), worlds


@router.get('/catalog')
def catalog(request: Request, response: Response):
    response.headers.update(HEADERS)
    _, worlds = _worlds(request, [])
    return {'now': int(time()), 'worlds': worlds, 'catalog': list(CATALOG.values())}


@router.post('')
def clock(request: Request, response: Response, filters: FateQuery):
    response.headers.update(HEADERS)
    ids, worlds = _worlds(request, filters.world_ids)
    now = int(time())
    try:
        rows, total, expiry = query(request.app.state.engine, ids, filters, now)
    except SQLAlchemyError:
        raise HTTPException(503, '特殊 FATE 记录暂不可用', headers=HEADERS) from None
    return {'now': now, 'world_ids': ids, 'worlds': worlds, 'catalog': list(CATALOG.values()),
            'rows': rows, 'total': total, 'next_expiry': expiry}


@router.post('/alerts')
def alerts(request: Request, response: Response, filters: AlertQuery):
    response.headers.update(HEADERS)
    check_login(request)
    ids, _ = _worlds(request, filters.world_ids)
    now = int(time())
    try:
        rows = eligible(request.app.state.engine, ids, filters.since)
    except SQLAlchemyError:
        raise HTTPException(503, '特殊 FATE 通知暂不可用', headers=HEADERS) from None
    return {'now': now, 'login': _login(request), 'rows': [row for row in rows if matches(filters, row, row['zone'])]}


@router.get('/events', response_class=HuntStream)
async def events(request: Request, world_id: str = Query(max_length=703, pattern=r'^[0-9]+(,[0-9]+)*$')) -> HuntStream:
    if len(request.query_params.multi_items()) != 1:
        raise HTTPException(422, '服务器编号无效', headers=HEADERS)
    try:
        filters = FateFilters(world_ids=[int(part) for part in world_id.split(',', 64)])
    except ValueError:
        raise HTTPException(422, '服务器编号无效', headers=HEADERS) from None
    hub = getattr(request.app.state, 'fate_events', None)
    if hub is None:
        raise HTTPException(503, '特殊 FATE 通知暂不可用', headers=HEADERS)
    generation = hub.generation
    ids, _ = await run_in_threadpool(_worlds, request, filters.world_ids)
    feed = None
    if request.headers.get('x-otter-stream') == '2':
        hub.check_available(generation)
        feed = ClockFeed(request.app.state.fate, request.app.state.engine, {i: i for i in ids})
        try:
            await feed.prepare()
        except SQLAlchemyError:
            raise HTTPException(503, '特殊 FATE 记录暂不可用', headers=HEADERS) from None
    return hub.subscribe(request, frozenset(ids), generation, feed)
