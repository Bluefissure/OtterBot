"""One fixed TLS passthrough per process. Never take a destination from the client."""

import argparse
import asyncio
from functools import partial
from ipaddress import IPv4Address

# Listener, permitted client(s) on the internal /28, upstream. TLS stays end to end.
_ROUTES = {
    "group-graph": (4, (2, 6), "graph.qq.com"),
    "group-bot": (5, (2, 3, 6), "api.bot.qq.com"),
    "push-route3": (3, (2,), "bots.qq.com"),
    "push-route4": (4, (2,), "api.sgroup.qq.com"),
    "push-route5": (5, (2,), "api.ffxivsonar.com"),
    "push-route6": (6, (2,), "bluefissure.cn"),
    "push-route7": (7, (2,), "nest.garlandtools.cn"),
}


async def _copy(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
    while block := await reader.read(65536):
        writer.write(block)
        await writer.drain()
    writer.write_eof()


async def _forward(sources: set[str], upstream: tuple[str, int], reader: asyncio.StreamReader,
                   writer: asyncio.StreamWriter) -> None:
    try:
        if writer.get_extra_info("peername")[0] not in sources:
            return
        # These are short HTTPS requests, not the long-lived MQTT/WSS feeds.
        async with asyncio.timeout(90):
            remote, outgoing = await asyncio.wait_for(asyncio.open_connection(*upstream), timeout=8)
            try:
                async with asyncio.TaskGroup() as tasks:
                    tasks.create_task(_copy(reader, outgoing))
                    tasks.create_task(_copy(remote, writer))
            finally:
                outgoing.close()
    except* OSError:
        # Let the application decide whether the request is safe to retry.
        pass
    finally:
        writer.close()


async def _serve(route: str, prefix: str) -> None:
    listener, clients, hostname = _ROUTES[route]
    address = str(IPv4Address(f"{prefix}.{listener}"))
    sources = {f"{prefix}.{client}" for client in clients}
    handler = partial(_forward, sources, (hostname, 443))
    async with await asyncio.start_server(handler, address, 443) as server:
        await server.serve_forever()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("route", choices=_ROUTES)
    parser.add_argument("prefix")
    args = parser.parse_args()
    asyncio.run(_serve(args.route, args.prefix))
