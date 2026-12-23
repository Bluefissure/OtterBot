"""Reconcile a read-only MySQL 5.7 snapshot with legacy-owned PostgreSQL tables."""

import argparse
import json
from dataclasses import asdict, dataclass
from time import time

import psycopg
import pymysql
from psycopg import sql
from pydantic import SecretStr
from pydantic_settings import BaseSettings
from pymysql.cursors import SSCursor
from sqlalchemy import Table

from backend import catalog
from backend.config import Settings


class LegacySettings(BaseSettings):
    mysql_host: str = "127.0.0.1"
    mysql_port: int = 3306
    mysql_database: str
    mysql_user: str
    mysql_password: SecretStr

    def connect(self) -> pymysql.Connection:
        return pymysql.connect(
            host=self.mysql_host, port=self.mysql_port, database=self.mysql_database,
            user=self.mysql_user, password=self.mysql_password.get_secret_value(),
            charset="utf8mb4", connect_timeout=5,
        )


@dataclass(frozen=True)
class Difference:
    source: int
    target: int
    missing: int
    changed: int
    extra: int
    expired: int

    @property
    def matches(self) -> bool:
        return not (self.missing or self.changed or self.extra or self.expired)


class Projection:
    def __init__(self, table: Table, query: str):
        self.name = table.name
        self.query = query
        self.target = sql.Identifier(table.name)
        # MySQL auto-increments are positive; native relay rows use a descending sequence.
        self.history = table.name == "hunt_history"
        self.stage = sql.Identifier("snapshot_" + table.name)
        self.columns = tuple(table.columns.keys())
        self.keys = tuple(table.primary_key.columns.keys())
        self.join = sql.SQL(" AND ").join(
            sql.SQL("t.{0} = s.{0}").format(sql.Identifier(key)) for key in self.keys
        )

    def load(self, source: pymysql.Connection, pg: psycopg.Cursor, window: tuple[int, int]) -> None:
        # LIKE without indexes or defaults keeps COPY isolated from target sequences.
        pg.execute(sql.SQL("CREATE TEMP TABLE {} (LIKE {}) ON COMMIT DROP").format(self.stage, self.target))
        with source.cursor(SSCursor) as rows:
            rows.execute(self.query, window if self.history else None)
            names = tuple(col[0] for col in rows.description)
            if sorted(names) != sorted(self.columns):
                raise ValueError(f"Unexpected source projection for {self.name}: {names}")
            columns = sql.SQL(", ").join(map(sql.Identifier, names))
            with pg.copy(sql.SQL("COPY {} ({}) FROM STDIN").format(self.stage, columns)) as stream:
                for row in rows:
                    stream.write_row(row)
        pg.execute(sql.SQL("ALTER TABLE {} ADD PRIMARY KEY ({})").format(
            self.stage, sql.SQL(", ").join(map(sql.Identifier, self.keys))
        ))
        if self.history:
            pg.execute(sql.SQL("ALTER TABLE {} ADD CHECK (id > 0)").format(self.stage))
        pg.execute(sql.SQL("ANALYZE {}").format(self.stage))

    def compare(self, pg: psycopg.Cursor, cutoff: int) -> Difference:
        target = sql.SQL("(SELECT * FROM {} WHERE id > 0)").format(self.target) if self.history else self.target
        # A corrected timestamp for an existing key is a change, not an expiry.
        expired = sql.SQL("t.time <= {}").format(cutoff) if self.history else sql.SQL("FALSE")
        pg.execute(sql.SQL("""
            SELECT count(s.{key}), count(t.{key}),
                   count(*) FILTER (WHERE t.{key} IS NULL),
                   count(*) FILTER (WHERE s.{key} IS NOT NULL AND t.{key} IS NOT NULL
                                    AND t.* IS DISTINCT FROM s.*),
                   count(*) FILTER (WHERE s.{key} IS NULL AND NOT ({expired})),
                   count(*) FILTER (WHERE s.{key} IS NULL AND {expired})
              FROM {target} t FULL JOIN {stage} s ON {join}
        """).format(key=sql.Identifier(self.keys[0]), target=target, stage=self.stage,
                    join=self.join, expired=expired))
        row = pg.fetchone()
        assert row is not None
        return Difference(*row)

    def prune(self, pg: psycopg.Cursor) -> None:
        scope = sql.SQL("t.id > 0 AND ") if self.history else sql.SQL("")
        pg.execute(sql.SQL("DELETE FROM {} t WHERE {}NOT EXISTS (SELECT FROM {} s WHERE {})")
                   .format(self.target, scope, self.stage, self.join))

    def merge(self, pg: psycopg.Cursor) -> None:
        updates = sql.SQL(", ").join(
            sql.SQL("{0} = s.{0}").format(sql.Identifier(name))
            for name in self.columns if name not in self.keys
        )
        fields = sql.SQL(", ").join(map(sql.Identifier, self.columns))
        values = sql.SQL(", ").join(sql.Identifier("s", column) for column in self.columns)
        pg.execute(sql.SQL("""
            MERGE INTO {} t USING {} s ON {}
            WHEN MATCHED AND t.* IS DISTINCT FROM s.* THEN UPDATE SET {}
            WHEN NOT MATCHED THEN INSERT ({}) VALUES ({})
        """).format(self.target, self.stage, self.join, updates, fields, values))


PROJECTIONS = tuple(Projection(table, query) for table, query in catalog.SOURCES)


def reconcile(source: pymysql.Connection, target: psycopg.Connection, *, apply: bool = False,
              prune: bool = False) -> dict[str, Difference]:
    """Own both transactions. Compare by PK and every projected value, including NULLs."""
    with target.transaction(), target.cursor() as pg:
        pg.execute("SET LOCAL lock_timeout = '5s'")
        pg.execute("SELECT pg_advisory_xact_lock(583195720)")
        now = int(time())
        cutoff = now - catalog.HISTORY_WINDOW_SECONDS
        with source.cursor() as cursor:
            cursor.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ")
            cursor.execute("START TRANSACTION WITH CONSISTENT SNAPSHOT, READ ONLY")
        try:
            for projection in PROJECTIONS:
                projection.load(source, pg, (cutoff, now))
        finally:
            source.rollback()
        if apply:
            pg.execute(sql.SQL("LOCK TABLE {} IN SHARE ROW EXCLUSIVE MODE").format(
                sql.SQL(", ").join(p.target for p in PROJECTIONS)
            ))
        report = {p.name: p.compare(pg, cutoff) for p in PROJECTIONS}
        if not apply:
            return report
        if not prune and any(diff.extra for diff in report.values()):
            raise ValueError("Target-only rows found. Review the report before using --apply --prune.")
        # A monster may move territories or exchange names with another monster.
        # Native RESTRICT constraints stay immediate even during a mirror refresh.
        pg.execute("SET CONSTRAINTS ALL DEFERRED")
        for projection in reversed(PROJECTIONS):
            diff = report[projection.name]
            if diff.extra or diff.expired:
                projection.prune(pg)
        for projection in PROJECTIONS:
            diff = report[projection.name]
            if diff.missing or diff.changed:
                projection.merge(pg)
        pg.execute("SET CONSTRAINTS ALL IMMEDIATE")
        for projection in PROJECTIONS:
            if not projection.compare(pg, cutoff).matches:
                raise RuntimeError(f"Reconciliation failed: {projection.name}")
        return report


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--apply", action="store_true", help="apply differences atomically")
    parser.add_argument("--prune", action="store_true", help="also delete legacy rows absent from source")
    args = parser.parse_args()
    if args.prune and not args.apply:
        parser.error("--prune requires --apply")
    settings = Settings()
    with LegacySettings().connect() as source, psycopg.connect(
        host=settings.postgres_host, port=settings.postgres_port, dbname=settings.postgres_db,
        user=settings.postgres_user, password=settings.postgres_password.get_secret_value(), connect_timeout=5,
    ) as target:
        report = reconcile(source, target, apply=args.apply, prune=args.prune)
    print(json.dumps({name: asdict(diff) for name, diff in report.items()}, indent=2))
    return 0 if args.apply or all(diff.matches for diff in report.values()) else 1


if __name__ == "__main__":
    raise SystemExit(main())
