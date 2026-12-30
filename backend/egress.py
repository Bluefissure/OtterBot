"""One fixed TLS passthrough per internal interface; no client-selected destinations."""

import argparse
import asyncio
from functools import partial
from ipaddress import IPv4Address

# Listener, permitted client(s) on the internal /28, upstream. TLS stays end to end.
_GROUP = (
    (4, (2, 6), "graph.qq.com"),
    (21, (18, 19, 22), "api.bot.qq.com"),
)
_WEB_PUSH = (
    (36, (34, 38), "web.push.apple.com"),
    (52, (50, 54), "fcm.googleapis.com"),
    (68, (66, 70), "updates.push.services.mozilla.com"),
)
_PUSH = (
    (3, (2,), "bots.qq.com"),
    (20, (18,), "api.sgroup.qq.com"),
    (37, (34,), "api.ffxivsonar.com"),
    (54, (50,), "bluefissure.cn"),
    (71, (66, 67), "nest.garlandtools.cn"),
)
_FEEDS = (
    (83, (82,), "tree.garlandtools.cn"),
    (99, (98,), "api.ffxivsonar.com"),
)


async def _copy(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
    while block := await reader.read(65536):
        writer.write(block)
        await writer.drain()
    writer.write_eof()


async def _forward(sources: set[str], upstream: tuple[str, int], timeout: int | None, reader: asyncio.StreamReader,
                   writer: asyncio.StreamWriter) -> None:
    try:
        if writer.get_extra_info("peername")[0] not in sources:
            return
        # Feed clients handle liveness via MQTT/WebSocket heartbeats.
        async with asyncio.timeout(timeout):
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


async def _serve(prefix: str, listener: int, clients: tuple[int, ...], hostname: str, timeout: int | None) -> None:
    address = str(IPv4Address(f"{prefix}.{listener}"))
    sources = {f"{prefix}.{client}" for client in clients}
    handler = partial(_forward, sources, (hostname, 443), timeout)
    async with await asyncio.start_server(handler, address, 443) as server:
        await server.serve_forever()


async def _main(group: str, push: str, web_push: bool) -> None:
    async with asyncio.TaskGroup() as tasks:
        if web_push:
            for route in _WEB_PUSH:
                tasks.create_task(_serve(group, *route, 90))
        for prefix, routes, timeout in ((group, _GROUP, 90), (push, _PUSH, 90), (push, _FEEDS, None)):
            for route in routes:
                tasks.create_task(_serve(prefix, *route, timeout))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("group")
    parser.add_argument("push", nargs="?")
    gallery = parser.add_mutually_exclusive_group()
    gallery.add_argument("--gallery-only", action="store_true")
    gallery.add_argument("--gallery-cdn", action="store_true")
    parser.add_argument("--web-push", action="store_true")
    args = parser.parse_args()
    if args.gallery_only or args.gallery_cdn:
        if args.push or args.web_push:
            parser.error("the gallery relay must run separately")
        listener, host = (7, "i.see.you") if args.gallery_cdn else (5, "s.ee")
        asyncio.run(_serve(args.group, listener, (2, 6), host, 20))
    elif args.push:
        asyncio.run(_main(args.group, args.push, args.web_push))
    else:
        parser.error("push network prefix required")
