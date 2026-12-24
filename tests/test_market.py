import asyncio
from functools import partial
from typing import Any
import unittest
from unittest.mock import patch

import httpx

from backend import market


def mock_api(handler):
    client = partial(httpx.AsyncClient, transport=httpx.MockTransport(handler))
    return patch("backend.market.httpx.AsyncClient", client)


ITEM = {"sheet": "Item", "row_id": 5179, "fields": {"Name": "紫水晶", "Description": "unused"}}
MARKET = {"worldID": 1044, "itemID": 5179, "lastUploadTime": 1797898283693, "listings": []}


class MarketTests(unittest.IsolatedAsyncioTestCase):
    async def test_search_literal_and_projection(self):
        def search(request):
            self.assertEqual(request.method, "GET")
            self.assertEqual(str(request.url.copy_with(query=None)), "https://xivapi-v2.xivcdn.com/api/search")
            self.assertEqual(dict(request.url.params), {
                "sheets": "Item", "language": "chs", "fields": "Name", "limit": "1",
                "query": r'Name~"水晶\"\\&limit=99"',
            })
            return httpx.Response(200, json={"results": [ITEM, ITEM], "next": "unused"})

        with mock_api(search):
            result = await market.item_search(' 水晶"\\&limit=99 ', 1)
        self.assertEqual(result, [{"item_id": 5179, "name": "紫水晶"}])

    async def test_price_limits_listings_and_excludes_identifiers(self):
        def price(request):
            self.assertEqual(request.method, "GET")
            self.assertEqual(str(request.url.copy_with(query=None)), "https://universalis.app/api/v2/1044/5179")
            params = request.url.params
            self.assertEqual(params["listings"], "2")
            self.assertEqual(params["entries"], "0")
            self.assertEqual(set(params["fields"].split(",")), {
                "worldID", "itemID", "lastUploadTime", "listings.pricePerUnit", "listings.quantity", "listings.hq",
            })
            listing = {
                "pricePerUnit": 48, "quantity": 2000, "hq": False,
                "retainerName": "private", "creatorID": "private", "sellerID": "private",
            }
            return httpx.Response(200, json={
                **MARKET, "recentHistory": [{"buyerName": "private"}],
                "listings": [listing, {**listing, "pricePerUnit": 56, "hq": True}, listing],
            })

        with mock_api(price):
            result = await market.market_price(1044, 5179, 2)
        self.assertEqual(result, {
            "world_id": 1044, "item_id": 5179, "last_upload_time": 1797898283693,
            "listings": [
                {"price_per_unit": 48, "quantity": 2000, "hq": False},
                {"price_per_unit": 56, "quantity": 2000, "hq": True},
            ],
        })

    async def test_subset_global_limit_deduplicates_and_rejects_partial_prices(self):
        worlds = {1044: "拉诺西亚", 1060: "萌芽池", 1081: "神意之地"}
        calls = []
        def respond(request):
            calls.append(request.url.path)
            if request.url.path.endswith("/1044/5179"):
                return httpx.Response(200, json=MARKET | {
                    "listings": [{"pricePerUnit": 10, "quantity": 1, "hq": False}]})
            self.assertNotIn("listings", request.url.params)
            return httpx.Response(200, json={
                "itemID": 5179, "regionName": "中国",
                "worldUploadTimes": {str(i): i * 1000 for i in worlds},
                "listings": [{"worldID": i, "pricePerUnit": p, "quantity": 2, "hq": True}
                             for i, p in [(1081, 2), (1081, 3), (1060, 7), (1044, 10), (1060, 20)]],
            })

        with mock_api(respond):
            result = await market.market_prices(worlds, [1044, 1060, 1044], 5179, 2)
            self.assertEqual(calls, ["/api/v2/China/5179"])
            self.assertEqual(result["world_ids"], [1044, 1060])
            self.assertEqual([(r["world_name"], r["price_per_unit"], r["last_upload_time"])
                              for r in result["listings"]], [("萌芽池", 7, 1060000), ("拉诺西亚", 10, 1044000)])
            single = await market.market_prices(worlds, [1044], 5179, 1)
            self.assertEqual(single["listings"][0]["world_id"], 1044)
        with mock_api(lambda request: httpx.Response(429)), self.assertRaises(market.MarketError):
            await market.market_prices(worlds, [1044, 1081], 5179, 1)

    async def test_region_prices_use_one_request_and_check_source(self):
        worlds = {1044: "拉诺西亚", 1060: "萌芽池"}
        data = {"itemID": 5179, "regionName": "中国", "worldUploadTimes": {"1044": 11, "1060": 22},
                "listings": [{"worldID": 1060, "pricePerUnit": 7, "quantity": 2, "hq": False}]}
        calls = []
        def respond(request):
            calls.append(request.url.path)
            return httpx.Response(200, json=data)

        with mock_api(respond):
            for selection in (None, [1060, 1044]):
                result = await market.market_prices(worlds, selection, 5179, 1)
                self.assertEqual(result["listings"][0]["last_upload_time"], 22)
                self.assertEqual(result["listings"][0]["world_name"], "萌芽池")
            self.assertEqual(calls, ["/api/v2/China/5179"] * 2)
            data["worldUploadTimes"] = {}
            with self.assertRaises(market.MarketError):
                await market.market_prices(worlds, None, 5179, 1)

    async def test_empty_results(self):
        with mock_api(lambda request: httpx.Response(200, json={"results": []})):
            self.assertEqual(await market.item_search("不存在", 10), [])
        with mock_api(lambda request: httpx.Response(200, json=MARKET)):
            self.assertEqual((await market.market_price(1044, 5179, 10))["listings"], [])

    async def test_invalid_inputs_never_make_requests(self):
        invalid_limits: tuple[Any, ...] = (0, 11, True, 1.5)
        invalid_queries: tuple[Any, ...] = ("", " \t ", "水\n晶", "字" * 101, None)
        invalid_ids: tuple[Any, ...] = (0, -1, True, 1.0, 2**31, "https://example.org/")
        with mock_api(lambda request: self.fail("unexpected request")):
            for limit in invalid_limits:
                with self.subTest(limit=limit), self.assertRaises(ValueError):
                    await market.item_search("水晶", limit)
                with self.subTest(limit=limit), self.assertRaises(ValueError):
                    await market.market_price(1044, 5179, limit)
            for query in invalid_queries:
                with self.subTest(query=query), self.assertRaises(ValueError):
                    await market.item_search(query)
            for value in invalid_ids:
                with self.subTest(world_id=value), self.assertRaises(ValueError):
                    await market.market_price(value, 5179)
                with self.subTest(item_id=value), self.assertRaises(ValueError):
                    await market.market_price(1044, value)

    async def test_invalid_data_is_not_a_missing_result(self):
        for data in ([], {}, {"results": {}}, {"results": [{**ITEM, "row_id": True}]},
                     {"results": [{**ITEM, "fields": {"Name": {"private": 1}}}]}):
            with self.subTest(data=data), mock_api(lambda request: httpx.Response(200, json=data)):
                with self.assertRaises(market.MarketError):
                    await market.item_search("水晶")
        for changes in ({"itemID": 1}, {"worldID": 1}, {"lastUploadTime": None}, {"listings": {}},
                        {"listings": [{"pricePerUnit": 2, "quantity": 1, "hq": "private"}]}):
            with self.subTest(changes=changes), mock_api(lambda request: httpx.Response(200, json=MARKET | changes)):
                with self.assertRaises(market.MarketError):
                    await market.market_price(1044, 5179)

    async def test_service_errors_do_not_expose_response_or_follow_redirects(self):
        def respond(request):
            self.assertEqual(request.url.host, "xivapi-v2.xivcdn.com")
            return httpx.Response(status, text="private", headers={"Location": "https://example.org/private"})

        for status in (200, 302, 404, 429, 503):
            with self.subTest(status=status), mock_api(respond), self.assertRaises(market.MarketError) as error:
                await market.item_search("private")
            self.assertNotIn("private", str(error.exception))

    async def test_read_timeout_and_total_deadline(self):
        def timeout(request):
            raise httpx.ReadTimeout("private", request=request)

        with mock_api(timeout), self.assertRaises(market.MarketError) as error:
            await market.market_price(1044, 5179)
        self.assertNotIn("private", str(error.exception))

        async def delayed(request):
            await asyncio.sleep(0)
            return httpx.Response(200, json=MARKET)

        with patch.object(market, "_TIMEOUT", 0), mock_api(delayed), self.assertRaises(market.MarketError):
            await market.market_price(1044, 5179)

    async def test_oversized_stream_stops_before_reading_more(self):
        async def chunks():
            yield b" " * market._MAX_BYTES
            yield b" "
            self.fail("read past size limit")

        with mock_api(lambda request: httpx.Response(200, content=chunks())), self.assertRaises(market.MarketError):
            await market.item_search("水晶")
