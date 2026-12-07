# OtterBot

[![ActionsStatus](https://github.com/Bluefissure/OtterBot/workflows/Python%203.9/badge.svg)](https://github.com/Bluefissure/OtterBot/actions?query=workflow%3A%22Python+3.9%22) [![CodeFactor](https://www.codefactor.io/repository/github/bluefissure/otterbot/badge/master)](https://www.codefactor.io/repository/github/bluefissure/otterbot/overview/master) [![license](https://img.shields.io/badge/license-GPL-blue.svg)](https://github.com/Bluefissure/OtterBot/blob/master/LICENSE)

A QQ bot for Final Fantasy XIV (mostly served for CN server).

## Install

Please read [wiki](https://github.com/Bluefissure/OtterBot/wiki/%E5%BC%80%E5%8F%91%E6%96%87%E6%A1%A3) for more details.

- python 3.9+
- redis-server 4.0+
- django, channels and so on (see [requirements.txt](https://github.com/Bluefissure/OtterBot/blob/master/requirements.txt) for details)
- [adminLTE](https://github.com/almasaeed2010/AdminLTE) for the front-end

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

## Bird hunt worker

Bird's MQTT ingestion and QQ group / QQ Guild delivery live in `utils/bird/`.
Run from the repository root, using the Python environment with the project dependencies:

```bash
python -m utils.bird --target group
python -m utils.bird --target guild
```

Use `--target both` to run both delivery adapters in one process instead. Do not
run a combined worker alongside the separate workers.

Credentials and channel routing are loaded from the ignored
`utils/secret/bird_config.json`, or a file selected by `--config`. Restrict this
file and the QQ Guild YAML to mode `0600`. Configuration fields:

- `mqtt.username`, `mqtt.password`: MQTT credentials. Environment variables
  `BIRD_MQTT_USERNAME` and `BIRD_MQTT_PASSWORD` take precedence.
- `mqtt.host`, `mqtt.port`, `mqtt.websocket_path`: default to
  `tree.garlandtools.cn`, `443`, and `/mqtt`; TLS is always enabled.
- `redis.host`, `redis.port`, `redis.db`: default to the existing local/Docker
  Redis service, port `6379`, database `0`.
- `guild.config`: path to the botpy YAML containing `appid` and `secret`.
  Relative paths resolve from the JSON file, not the working directory.
  `BIRD_GUILD_CONFIG` overrides it.
- `guild.area_channels`, `guild.world_channels`: objects mapping existing
  database area IDs or world IDs to lists of channel-ID strings. Area IDs here
  are the database's IDs, not the new MQTT datacenter IDs.

The worker subscribes to `h/+/+/+`, checks the broker's subscription response,
and parses `h/datacenter_id/world_id/monster_id`. Root `#` subscriptions and
legacy name-based topics are no longer used. Existing Sonar deduplication keys
and the one-hour suppression period are preserved. Failed sends are logged,
not automatically retried; QQ group enqueueing is not a delivery receipt.

```bash
python -m utils.bird --target both --check
python -m utils.bird --target both --dry-run --duration 15
python -m unittest discover -s utils/bird -p 'test_*.py'
```

`--check` validates local configuration, database connectivity, and Redis
without connecting to MQTT or QQ. `--dry-run` additionally receives live MQTT
hunts and resolves them against the database, but does not write hunt logs,
claim deduplication keys, log in to QQ, or send notifications.

### Supervisor on the current production host

`utils/bird/supervisor.conf` defines the independent `bird-group` and
`bird-guild` programs. Its installed copy is
`/etc/supervisor/conf.d/bird.conf`. The interpreter and application paths are
specific to the current host; adjust them when moving to another machine.

Supervisor starts both workers at boot and restarts them after an exit. It sends
`SIGTERM` to the process group and allows 90 seconds for shutdown. Combined
stdout/stderr logs are stored in `/var/log/supervisor/bird-group.log` and
`bird-guild.log`, with 10 MB rotation and five backups per worker.

```bash
supervisorctl status bird-group bird-guild
supervisorctl tail -f bird-group
supervisorctl tail -f bird-guild
supervisorctl restart bird-group
supervisorctl restart bird-guild
```

Do not also start these workers in screen or run `--target both` while the
Supervisor programs are active. For a screen-to-Supervisor cutover, load the
configuration with `supervisorctl reread`, then stop each old worker before
running `supervisorctl update bird-group` or `supervisorctl update bird-guild`.
Only exit the empty screen sessions after the corresponding workers are ready.
