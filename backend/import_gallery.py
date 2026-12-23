"""Restore authorized, de-identified gallery links only. No media requests or account imports."""

import argparse
import hashlib
import json
import os
import re
import sys
from pathlib import Path

import psycopg

from backend.config import Settings


LINK = re.compile(
    r"https://(i\.loli\.io|i\.loli\.net|s2\.loli\.net|cdn\.sa\.net|"
    r"vip[12]\.loli\.(?:io|net)|gallery\.invalid)/[A-Za-z0-9_./-]+"
)


def _unique(pairs):
    row = dict(pairs)
    if len(row) != len(pairs):
        raise ValueError
    return row


def _parse(line: bytes):
    row = json.loads(line.decode(), object_pairs_hook=_unique)
    if not isinstance(row, dict) or row.keys() != {'url', 'key'}:
        raise ValueError
    url, key = row['url'], row['key']
    if not isinstance(url, str) or len(url) > 1024 or not LINK.fullmatch(url):
        raise ValueError
    if any(p in ('', '.', '..') for p in url.split('/')[3:]):
        raise ValueError
    if not isinstance(key, str) or not key.isprintable() or not 1 <= len(key.strip()) <= 32:
        raise ValueError
    return url.replace('https://i.loli.io/', 'https://i.loli.net/'), key.strip()


def restore(db: psycopg.Connection, source: Path, database: str, *, apply: Path | None = None,
            rollback: Path | None = None) -> dict[str, int]:
    with db.transaction(), db.cursor() as cur:
        cur.execute("SET LOCAL lock_timeout = '3s'")
        cur.execute("SELECT current_database(), 'gallery_images'::regclass::oid, current_schema()")
        target, table, schema = next(cur)
        if target != database or (apply and rollback):
            raise ValueError
        cur.execute('CREATE TEMP TABLE incoming (url text, category text) ON COMMIT DROP')
        digest = hashlib.sha256()
        with source.open('rb') as stream, cur.copy('COPY incoming FROM STDIN') as copy:
            while line := stream.readline(8193):
                if len(line) > 8192:
                    raise ValueError
                digest.update(line)
                copy.write_row(_parse(line))
        cur.execute('SELECT count(*), count(DISTINCT url) FROM incoming')
        total, unique = next(cur)
        if not total:
            raise ValueError
        cur.execute('SELECT 1 FROM incoming GROUP BY url HAVING count(DISTINCT category) > 1 LIMIT 1')
        if cur.fetchone():
            raise ValueError
        if apply or rollback:
            cur.execute('LOCK TABLE gallery_images IN SHARE ROW EXCLUSIVE MODE')
        batch = dict(database=database, table=table, schema=schema, source=digest.hexdigest())
        if rollback:
            receipt = json.loads(rollback.read_text(encoding='utf-8'), object_pairs_hook=_unique)
            if not isinstance(receipt, dict):
                raise ValueError
            ids = receipt.pop('ids', None)
            xid = receipt.pop('xmin', None)
            if receipt != batch or not isinstance(ids, list) or not isinstance(xid, str):
                raise ValueError
            cur.execute('''DELETE FROM gallery_images g USING incoming i
                           WHERE g.id = ANY(%s) AND g.xmin::text = %s AND g.owner_id IS NULL
                           AND g.url=i.url AND g.category=i.category''',
                        (ids, xid))
            if cur.rowcount != len(ids):
                raise ValueError
            return {'rolled_back': len(ids)}
        cur.execute('SELECT count(DISTINCT i.url) FROM incoming i JOIN gallery_images g USING (url)')
        existing, = next(cur)
        report = dict(rows=total, duplicates=total - unique, existing=existing, missing=unique - existing)
        if apply:
            cur.execute('''INSERT INTO gallery_images (url, category, owner_id)
                           SELECT DISTINCT url, category, NULL::uuid FROM incoming
                           ON CONFLICT (url) DO NOTHING RETURNING id, xmin::text''')
            inserted = cur.fetchall()
            report['inserted'] = len(inserted)
            # Write exclusively before commit: an unwritable receipt must abort the transaction.
            with os.fdopen(os.open(apply, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), 'w') as out:
                json.dump(dict(batch, ids=[row[0] for row in inserted], xmin=inserted[0][1] if inserted else ''), out)
                out.flush()
                os.fsync(out.fileno())
        return report


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('source', type=Path)
    parser.add_argument('--database', required=True, help='expected target database name')
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument('--apply', type=Path, metavar='NEW_RECEIPT')
    mode.add_argument('--rollback', type=Path, metavar='RECEIPT')
    args = parser.parse_args(argv)
    try:
        settings = Settings()
        if settings.postgres_db != args.database:
            raise ValueError
        with psycopg.connect(host=settings.postgres_host, port=settings.postgres_port,
                             user=settings.postgres_user, dbname=args.database, connect_timeout=5,
                             password=settings.postgres_password.get_secret_value()) as db:
            result = restore(db, args.source, args.database, apply=args.apply, rollback=args.rollback)
    except (ValueError, OSError, psycopg.Error, RecursionError):
        print('Import aborted. Check target, sanitized input, permissions and batch receipt.', file=sys.stderr)
        return 1
    print(json.dumps(result))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
