"""Public hunt and subscription catalog semantics."""

from sqlalchemy import func, select

from .catalog import World

# The catalog stores expansion level caps as rank prefixes, e.g. 90S.
VERSIONS = {"50": "2.0", "60": "3.0", "70": "4.0", "80": "5.0", "90": "6.0", "100": "7.0"}


def delivery_worlds():
    # Match relay_store: the lowest catalog key wins for each positive game ID.
    return select(func.min(World.id)).where(World.world_id > 0).group_by(World.world_id)
