"""Bounded worker fan-out shared by hunt and FATE jobs."""

from collections.abc import Callable
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait

from sqlalchemy import Engine


def dispatch_page[T](engine: Engine, pool: ThreadPoolExecutor, batch: list[T],
                      deliver: Callable[[Engine, T], None]) -> None:
    # Several worlds share the same pool. Keep at most four submissions per job
    # and refill as each finishes, without waiting on the slowest endpoint.
    pending = set()
    try:
        for item in batch:
            if len(pending) == 4:
                done, pending = wait(pending, return_when=FIRST_COMPLETED)
                for future in done:
                    future.result()
            pending.add(pool.submit(deliver, engine, item))
    finally:
        # No work may outlive dispatch, even on a DB failure and redelivery.
        wait(pending)
    for future in pending:
        future.result()
