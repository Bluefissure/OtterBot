"""Read-only Chinese FFXIV item search and public Universalis listings."""

import asyncio
from itertools import islice
import json
from typing import Annotated, NotRequired, TypeGuard, TypedDict

import httpx
from pydantic import Field

MarketLimit = Annotated[int, Field(ge=1, le=10)]
MarketId = Annotated[int, Field(ge=1, le=2_147_483_647)]


_ITEM_SEARCH = "https://xivapi-v2.xivcdn.com/api/search"
_MARKET = "https://universalis.app/api/v2"
_MAX_BYTES = 64 * 1024
_TIMEOUT = 5.0


class MarketError(RuntimeError):
    """A public data service failed or returned unusable data."""


class MarketNotFound(MarketError):
    """The requested resource is not listed by the upstream service."""


class Listing(TypedDict):
    price_per_unit: int
    quantity: int
    hq: bool
    world_id: NotRequired[int]
    world_name: NotRequired[str]
    last_upload_time: NotRequired[int]


class MarketPrice(TypedDict):
    world_id: NotRequired[int]
    world_ids: NotRequired[list[int]]
    item_id: int
    last_upload_time: NotRequired[int]
    listings: list[Listing]


def _check_limit(limit: int) -> None:
    if type(limit) is not int or not 1 <= limit <= 10:
        raise ValueError("limit must be an integer from 1 to 10")


def _valid_id(value: object) -> TypeGuard[int]:
    return type(value) is int and 1 <= value <= 2_147_483_647


async def _fetch(url: str, params: dict[str, str | int], *, max_bytes: int = _MAX_BYTES) -> dict:
    # Cap wall time as well as individual reads, even for a trickling response.
    try:
        async with asyncio.timeout(_TIMEOUT), httpx.AsyncClient(
            timeout=_TIMEOUT, follow_redirects=False, headers={"Accept-Encoding": "identity"},
        ) as client, client.stream("GET", url, params=params) as response:
            if response.status_code == 404:
                raise MarketNotFound("No data found for this request")
            response.raise_for_status()
            # Reject compression before decoding so a small payload cannot expand past the cap.
            if response.headers.get("Content-Encoding", "identity").lower() != "identity":
                raise MarketError("Unexpected response encoding")
            body = bytearray()
            async for chunk in response.aiter_bytes():
                if len(body) + len(chunk) > max_bytes:
                    raise MarketError("Public data response too large")
                body.extend(chunk)
    except (httpx.HTTPError, TimeoutError):
        raise MarketError("Public data service unavailable") from None

    try:
        data = json.loads(body)
    except (ValueError, RecursionError):
        raise MarketError("Invalid public data response") from None
    if not isinstance(data, dict):
        raise MarketError("Invalid public data response")
    return data


async def item_search(query: Annotated[str, Field(min_length=1, max_length=100)], limit: MarketLimit = 5) -> list[dict]:
    """Find CN game item IDs by literal substring of the Chinese item name."""
    _check_limit(limit)
    if not isinstance(query, str) or not 1 <= len(query) <= 100 or not query.isprintable() or not query.strip():
        raise ValueError("query must contain 1 to 100 printable characters and not be blank")

    # Quote for the XIVAPI search language separately from HTTP parameter encoding.
    literal = json.dumps(query.strip(), ensure_ascii=False)
    data = await _fetch(_ITEM_SEARCH, {
        "sheets": "Item", "language": "chs", "fields": "Name", "query": f"Name~{literal}", "limit": limit,
    })
    rows = data.get("results")
    if not isinstance(rows, list):
        raise MarketError("Invalid item search response")
    items = []
    for row in islice(rows, limit):
        if not isinstance(row, dict) or row.get("sheet") != "Item" or not _valid_id(row.get("row_id")):
            raise MarketError("Invalid item search result")
        fields = row.get("fields")
        name = fields.get("Name") if isinstance(fields, dict) else None
        if not isinstance(name, str) or not name.strip() or not name.isprintable():
            raise MarketError("Invalid item name")
        items.append({"item_id": row["row_id"], "name": name})
    return items


async def market_price(world_id: MarketId, item_id: MarketId, limit: MarketLimit = 5) -> MarketPrice:
    """Return current listings in Universalis order and the upload time in Unix milliseconds."""
    _check_limit(limit)
    if not _valid_id(world_id) or not _valid_id(item_id):
        raise ValueError("world_id and item_id must be positive 32-bit integers")

    return await _prices(world_id, item_id, limit)


async def market_prices(worlds: dict[int, str], world_ids: list[int] | None, item_id: int, limit: int) -> MarketPrice:
    """Query one world or the China market once, returning the cheapest matching offers."""
    _check_limit(limit)
    if not _valid_id(item_id) or world_ids == [] or not worlds:
        raise ValueError("Invalid item or world selection")
    ids = list(dict.fromkeys(world_ids)) if world_ids is not None else list(worlds)
    if any(not _valid_id(i) or i not in worlds for i in ids):
        raise MarketNotFound("Unknown world")
    selected = {i: worlds[i] for i in ids}
    return await _prices(ids[0] if len(ids) == 1 else None, item_id, limit, selected,
                         subset=1 < len(ids) < len(worlds))


async def _prices(world_id: int | None, item_id: int, limit: int,
                  selected: dict[int, str] | None = None, subset: bool = False) -> MarketPrice:
    fields = "worldID,lastUploadTime" if world_id else "regionName,worldUploadTimes,listings.worldID"
    params: dict[str, str | int] = {
        "entries": 0, "fields": f"{fields},itemID,listings.pricePerUnit,listings.quantity,listings.hq",
    }
    # Universalis limits before filtering. A subset needs all prices, not China's cheapest K.
    if not subset:
        params["listings"] = limit
    data = await _fetch(f"{_MARKET}/{world_id or 'China'}/{item_id}", params,
                        max_bytes=2 * 1024 * 1024 if subset else _MAX_BYTES)
    rows = data.get("listings")
    if not _valid_id(data.get("itemID")) or data["itemID"] != item_id or not isinstance(rows, list):
        raise MarketError("Invalid market response")
    result: MarketPrice = {"item_id": item_id, "listings": []}
    if world_id is not None:
        uploaded = data.get("lastUploadTime")
        if data.get("worldID") != world_id or not _valid_id(data["worldID"]) or type(uploaded) is not int or uploaded < 0:
            raise MarketError("Invalid world data")
        if selected is None:
            result["world_id"] = world_id
            result["last_upload_time"] = uploaded
        times = {str(world_id): uploaded}
    else:
        times = data.get("worldUploadTimes")
        if data.get("regionName") != "中国" or not isinstance(times, dict):
            raise MarketError("Invalid region data")
    if selected is not None:
        result["world_ids"] = list(selected)

    # Universalis sorts by pricePerUnit before truncating. Filtering preserves that order.
    for row in rows:
        if not isinstance(row, dict):
            raise MarketError("Invalid listing")
        source = world_id if world_id is not None else row.get("worldID")
        if not _valid_id(source):
            raise MarketError("Invalid listing source")
        if selected is not None and source not in selected:
            continue
        price, quantity, hq = row.get("pricePerUnit"), row.get("quantity"), row.get("hq")
        if type(price) is not int or price < 1 or type(quantity) is not int or quantity < 1 or type(hq) is not bool:
            raise MarketError("Invalid listing")
        listing: Listing = {"price_per_unit": price, "quantity": quantity, "hq": hq}
        if selected is not None:
            timestamp = times.get(str(source))
            if type(timestamp) is not int or timestamp < 0:
                raise MarketError("Invalid listing timestamp")
            listing.update(world_id=source, world_name=selected[source], last_upload_time=timestamp)
        result["listings"].append(listing)
        if len(result["listings"]) == limit:
            break
    return result
