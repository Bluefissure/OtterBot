"""Preview or atomically publish an offline game CSV directory to PostgreSQL."""

import argparse
import hashlib
import json
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import cast

from pydantic import ValidationError
from sqlalchemy import BigInteger, Engine, Integer, Table, bindparam, insert, select, update
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from backend.config import Settings
from backend.database import Base, make_engine, session_scope
from backend.game_csv import load_game
from backend.game_quest import GameQuest, GameQuestEdge
from backend.game_version import GameVersion
from backend.game_weather import (
    GameWeather, GameWeatherAlias, GameWeatherRate, GameWeatherRateEntry, GameWeatherZone,
)


# Only these models participate, in FK order. In particular, never import the legacy mirror.
_TABLES: dict[type[Base], Table] = {
    model: cast(Table, model.__table__) for model in (
        GameQuest, GameQuestEdge, GameWeather, GameWeatherRate, GameWeatherRateEntry,
        GameWeatherZone, GameWeatherAlias,
    )
}
# The first PK column is the owner of each ordered set. An explicitly empty set clears it.
_OWNERS: dict[type[Base], type[Base]] = {GameQuestEdge: GameQuest, GameWeatherRateEntry: GameWeatherRate}
_INSERT_ONLY: dict[type[Base], set[str]] = {
    GameQuest: {'name_override', 'aliases', 'endpoint', 'endpoint_desc', 'wiki', 'tooltip', 'icons'},
    GameWeatherZone: {'override_rate_id'},
}
type Rows = dict[tuple, dict]


def _index(data: dict[type, list[dict]]) -> tuple[dict[type, Rows], str]:
    """Validate the normalized batch before opening a transaction. Hash without file paths/order."""
    if data.keys() - _TABLES.keys() or not any(data.values()):
        raise ValueError('Unknown or empty game data')
    digest = hashlib.sha256()
    batch: dict[type, Rows] = {}
    by_table: dict[Table, Rows] = {}
    for model, table in _TABLES.items():
        if model not in data:
            continue
        rows = batch[model] = by_table[table] = {}
        keys = table.primary_key.columns.keys()
        required = {c.name for c in table.c if not c.nullable and c.default is None}
        columns = set(table.c.keys())
        for row in data[model]:
            if not required <= row.keys() <= columns:
                raise ValueError(f'Invalid fields in {table.name}')
            key = tuple(row[k] for k in keys)
            if key in rows:
                raise ValueError(f'Duplicate key in {table.name}: {key}')
            for name, value in row.items():
                column = table.c[name]
                if value is None and column.nullable:
                    continue
                if isinstance(column.type, Integer):
                    limit = 2**63 if isinstance(column.type, BigInteger) else 2**31
                    if type(value) is not int or not -limit <= value < limit:
                        raise ValueError(f'Invalid integer in {column} at {key}')
                if value is None or (isinstance(value, str) and '\x00' in value):
                    raise ValueError(f'Invalid value in {column} at {key}')
            for fk in table.foreign_keys:
                reference = row.get(fk.parent.name)
                if reference is not None and (reference,) not in by_table.get(fk.column.table, {}):
                    raise ValueError(f'Missing reference for {fk.parent} at {key}')
            rows[key] = row
        digest.update(table.name.encode() + b'\n')
        for key in sorted(rows):
            digest.update(json.dumps(rows[key], sort_keys=True, ensure_ascii=False,
                                     separators=(',', ':'), allow_nan=False).encode() + b'\n')
    return batch, digest.hexdigest()


@dataclass
class _Changes:
    missing: list[dict] = field(default_factory=list)
    changed: list[dict] = field(default_factory=list)
    removed: list[dict] = field(default_factory=list)
    extra: int = 0

    def write(self, session: Session, model: type[Base]) -> None:
        if self.removed:
            table = _TABLES[model]
            stmt = table.delete().where(*(c == bindparam(c.name) for c in table.primary_key))
            session.connection().execute(stmt, self.removed)
        # ORM bulk DML groups heterogeneous rows by their supplied columns. Omitted
        # columns keep their existing values on update and model defaults on insert.
        if self.missing:
            session.execute(insert(model), self.missing, execution_options={'render_nulls': True})
        if self.changed:
            session.execute(update(model), self.changed)


def _compare(session: Session, model: type[Base], batch: dict[type, Rows], bootstrap: bool) -> _Changes:
    table = _TABLES[model]
    keys = table.primary_key.columns.keys()
    incoming = batch.get(model, {})
    owners = batch.get(_OWNERS[model], {}) if model in _OWNERS and model in batch else {}
    protected = _INSERT_ONLY.get(model, set()) if not bootstrap else set()
    fields = set(keys)
    for row in incoming.values():
        fields.update(row)
    fields.difference_update(protected)
    changes = _Changes()
    unseen = set(incoming)
    for old in session.execute(select(*(c for c in table.c if c.name in fields))).mappings():
        key = tuple(old[k] for k in keys)
        if key not in incoming:
            changes.extra += 1
            if (key[0],) in owners:
                changes.removed.append({k: old[k] for k in keys})
            continue
        unseen.remove(key)
        if model is GameWeatherAlias and not bootstrap:
            continue
        changed = {}
        for name, value in incoming[key].items():
            if name in protected:
                continue
            if name == 'language_names':
                value = old[name] | value
            if old[name] != value:
                changed[name] = value
        if changed:
            changed.update(zip(keys, key))
            changes.changed.append(changed)
    changes.missing = [row for key, row in incoming.items() if key in unseen]
    return changes


def _snapshot(session: Session, apply: bool) -> None:
    connection = session.connection()
    if connection.dialect.name == 'postgresql':
        if apply:
            # Serialize even the very first publication, when there is no marker to lock.
            # READ COMMITTED takes the comparison snapshot after the previous writer exits.
            connection.exec_driver_sql("SET LOCAL lock_timeout = '5s'")
            names = ', '.join([GameVersion.__tablename__, *(t.name for t in _TABLES.values())])
            connection.exec_driver_sql(f'LOCK TABLE {names} IN SHARE ROW EXCLUSIVE MODE')
        else:
            connection.exec_driver_sql('SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY')
    elif connection.dialect.name == 'sqlite':
        connection.exec_driver_sql('BEGIN IMMEDIATE' if apply else 'BEGIN')


def import_game(engine: Engine, directory: Path, *, version: str, bootstrap: Path | None = None,
                apply: bool = False) -> dict:
    if not version.strip() or '\x00' in version:
        raise ValueError('Expected a non-empty version')
    batch, digest = _index(load_game(directory, bootstrap=bootstrap))
    with session_scope(engine) as session:
        _snapshot(session, apply)
        marker = session.get(GameVersion, 1)
        current = None if marker is None else dict(
            version=marker.version, digest=marker.digest, revision=marker.revision,
        )
        publish = marker is None or marker.version != version or marker.digest != digest
        tables = {}
        for model, table in _TABLES.items():
            changes = _compare(session, model, batch, bootstrap is not None)
            source = len(batch.get(model, {}))
            target = source - len(changes.missing) + changes.extra
            tables[table.name] = dict(source=source, target=target, missing=len(changes.missing),
                                      changed=len(changes.changed), extra=changes.extra, removed=len(changes.removed))
            if changes.missing or changes.changed or changes.removed:
                publish = True
            if apply:
                if marker is None and target:
                    raise ValueError('Unversioned game data found; restore a consistent backup first')
                if bootstrap is not None and marker is not None and publish:
                    raise ValueError('Bootstrap requires an empty game catalog or an identical replay')
                changes.write(session, model)
        revision = (marker.revision if marker else 0) + int(publish)
        if apply and publish:
            if marker is None:
                session.add(GameVersion(id=1, revision=revision, version=version, digest=digest))
            else:
                marker.revision, marker.version, marker.digest = revision, version, digest
    return dict(source=str(directory), bootstrap=str(bootstrap) if bootstrap else None, apply=apply,
                current=current, version=version, revision=revision, digest=digest, publish=publish, tables=tables)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('directory', type=Path, help='offline game CSV directory')
    parser.add_argument('--version', required=True, help='game release or source revision')
    parser.add_argument('--bootstrap', type=Path, help='one-time supplementary archive directory')
    parser.add_argument('--apply', action='store_true', help='commit all differences in one transaction')
    args = parser.parse_args(argv)
    try:
        engine = make_engine(Settings())
        try:
            report = import_game(engine, args.directory, version=args.version, bootstrap=args.bootstrap, apply=args.apply)
        finally:
            engine.dispose()
    except (ValidationError, SQLAlchemyError):
        print('Game import failed. Check PostgreSQL, migrations, constraints and concurrent writers.', file=sys.stderr)
        return 2
    except (OSError, ValueError) as exc:
        print(f'Game import failed: {exc}', file=sys.stderr)
        return 2
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return int(not args.apply and report['publish'])


if __name__ == '__main__':
    raise SystemExit(main())
