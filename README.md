# OtterBot

[![CI](https://github.com/Bluefissure/OtterBot/actions/workflows/python-3.14.yml/badge.svg?branch=v2)](https://github.com/Bluefissure/OtterBot/actions/workflows/python-3.14.yml) [![CodeFactor](https://www.codefactor.io/repository/github/bluefissure/otterbot/badge/master)](https://www.codefactor.io/repository/github/bluefissure/otterbot/overview/master) [![license](https://img.shields.io/badge/license-GPL-blue.svg)](https://github.com/Bluefissure/OtterBot/blob/master/LICENSE)

A QQ bot for Final Fantasy XIV (mostly served for CN server).

## Install

Please read [wiki](https://github.com/Bluefissure/OtterBot/wiki/%E5%BC%80%E5%8F%91%E6%96%87%E6%A1%A3) for more details.

- Python 3.14
- redis-server 4.0+
- Python dependencies declared in [`pyproject.toml`](pyproject.toml)
- [adminLTE](https://github.com/almasaeed2010/AdminLTE) for the front-end

For development checks, install [uv](https://docs.astral.sh/uv/) and run:

```sh
uv python install 3.14
uv tool install --python 3.14 hatch==1.18.2
hatch run test
hatch run typecheck
```

Hatch uses uv and the committed `pylock.toml` for the Python 3.14 test environment.
Docker installs from `pylock.runtime.toml`, which excludes development tools.
After changing `pyproject.toml`, run `hatch env lock` to update both lockfiles;
CI checks them with `hatch env lock --check`.

## Use

Please read [wiki](https://github.com/Bluefissure/OtterBot/wiki/%E4%BD%BF%E7%94%A8%E6%96%87%E6%A1%A3) for more details.

- /cat : require an image of cat (crawled from [pexels](https://www.pexels.com/search/cat))
- /search $item : search $item in [FFXIVWIKI](https://ff14.huijiwiki.com/)
- /anime $image : search the animation of $image ([whatanime](https://whatanime.ga/) API token required)
- /random $num : require $num true random numbers  ([random.org](https://www.random.org/) API token required)
- /gif : generate an shadiao gif via [sorry.xuty.tk](https://sorry.xuty.tk/) (/gif help : get help)
- /dps : get the dps rank from fflogs

## Docker

Please read [wiki](https://github.com/Bluefissure/OtterBot/wiki/OtterBot-Docker) for more details.

The development stack uses MySQL 8.4 with a new named volume. To reuse data
from a MySQL 5.7 development volume, dump and restore it; do not mount the old
data directory into MySQL 8.4.

## Hunt relay

`utils/hunt_relay/` handles Bird MQTT and Sonar WebSocket reports. Both sources
share hunt lookup, Redis deduplication and the legacy QQ group and channel
destinations. Bird special FATEs go to subscribed legacy groups only; Sonar
continues to support special FATEs in groups and configured channels. Official
QQ group delivery is a separate, opt-in Sonar destination.

From the repository root, with the project Python environment:

```sh
python -m utils.hunt_relay --source bird --target both --check
python -m utils.hunt_relay --source sonar --target group --dry-run --duration 15
hatch run test
```

Choose `--check`, `--dry-run`, or `--send` explicitly. `--check` validates the
configuration, database and Redis without connecting to the source or QQ.
`--dry-run` reads from the source and resolves reports but does not write hunt
logs or Redis keys, log in to QQ, or send. `--target both` combines the legacy
group and channel destinations; it never includes the official group.

### Configuration

The default private JSON files are `utils/secret/bird_config.json` and
`utils/secret/sonar_config.json`. Use `--config` to select another file.
Keep private settings and the bot YAML at mode `0600`.

- Bird `mqtt.username` and `mqtt.password` can be overridden with
  `BIRD_MQTT_USERNAME` and `BIRD_MQTT_PASSWORD`. The existing endpoint defaults
  are `tree.garlandtools.cn:443/mqtt` over TLS. Bird group workers subscribe to
  special FATE topics in addition to `h/+/+/+`.
  `maps.catalog_url` defaults to the SilverDasher catalog; `maps.cache_dir`
  defaults to `bird-map-cache` next to the private JSON file.
- Sonar uses `sonar_url` (or `SONAR_API`) and defaults to
  `wss://api.ffxivsonar.com/feed/relay`.
- `redis.host`, `redis.port`, `redis.db` default to the existing local/Docker
  Redis service on port `6379`, database `0`. Legacy group/channel keys are
  shared across sources; hunt logs and official group claims have their own
  namespaces. Claims expire after one hour. Sends are not retried automatically.
- `guild.config` is the botpy YAML path, relative to the JSON file when not
  absolute. `BIRD_GUILD_CONFIG` or `SONAR_GUILD_CONFIG` takes precedence.
- `guild.area_channels` and `guild.world_channels` map database area IDs or
  world IDs to lists of channel ID strings. For Sonar FATEs use separate
  `guild.fate_area_channels` and `guild.fate_world_channels`. A channel listed
  in both matching routes receives only one copy.

See [official QQ group setup](qqbot/README.md#sonar-s-rank-alerts) for group and
world selection. That destination only sends full-health S-rank reports and
uses per-hunt deduplication, not a per-group cooldown.

### Production cutover

[`utils/hunt_relay/supervisor.conf`](utils/hunt_relay/supervisor.conf) is a
disabled-by-default template. Validate both sources and their private routes
first. When cutting over, stop the previous worker for the same source and
destination before starting its replacement. Do not install or start the
template to run a dry-run.
