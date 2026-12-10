# 狩猎转发

`utils/hunt_relay/` 处理 Bird MQTT 和 Sonar WebSocket。两条来源共用狩猎查询、Redis 去重，以及旧的 QQ 群和频道出口。Bird 的特殊 FATE 只发到已订阅的旧群；Sonar 继续支持群和已配置频道里的特殊 FATE。官方 QQ 群是单独的、需要主动开启的 Sonar 出口。

在仓库根目录、项目 Python 环境中：

```sh
python -m utils.hunt_relay --source bird --target both --check
python -m utils.hunt_relay --source sonar --target group --dry-run --duration 15
hatch run test
```

必须显式选择 `--check`、`--dry-run` 或 `--send`。

- `--check` 只检查配置、数据库和 Redis，不连接来源或 QQ。
- `--dry-run` 读取来源并解析上报，不写狩猎日志或 Redis，不登录 QQ，也不发送。
- `--target both` 同时走旧群和旧频道，不包含官方群。

## 配置

默认私有文件是 `utils/secret/bird_config.json` 和 `utils/secret/sonar_config.json`。用 `--config` 换文件。私有配置和机器人 YAML 保持 `0600`。

- Bird 的 `mqtt.username` 和 `mqtt.password` 可用 `BIRD_MQTT_USERNAME`、`BIRD_MQTT_PASSWORD` 覆盖。默认端点是 `tree.garlandtools.cn:443/mqtt`，走 TLS。群 worker 除 `h/+/+/+` 外还订阅特殊 FATE。`maps.catalog_url` 默认是 SilverDasher 目录；`maps.cache_dir` 默认是私有 JSON 旁边的 `bird-map-cache`。
- Sonar 使用 `sonar_url` 或 `SONAR_API`，默认 `wss://api.ffxivsonar.com/feed/relay`。
- `redis.host`、`redis.port`、`redis.db` 默认是本机或 Docker 的 Redis，端口 `6379`，库 `0`。旧群和旧频道的键跨来源共用；狩猎日志和官方群认领各自有命名空间。认领一小时后过期。发送失败不自动重试。
- `guild.config` 是 botpy YAML 路径，相对 JSON 文件；绝对路径则直接使用。`BIRD_GUILD_CONFIG` 或 `SONAR_GUILD_CONFIG` 优先。
- `guild.area_channels` 和 `guild.world_channels` 把数据库区域 ID 或世界 ID 映射到频道 ID 字符串列表。Sonar FATE 使用单独的 `guild.fate_area_channels` 和 `guild.fate_world_channels`。同一频道命中两条路由时只发一份。

官方群的选群和世界过滤见 [官方 QQ 群](official-qq.md)。那个出口只发满血 S 级，按狩猎去重，没有按群冷却。

## 切换

[`utils/hunt_relay/supervisor.conf`](https://github.com/Bluefissure/OtterBot/blob/build/hatch/utils/hunt_relay/supervisor.conf) 是默认禁用的模板。先验证两个来源和各自的私有路由。切换时，先停同一来源、同一出口的旧 worker，再启动替代进程。不要为了试跑把模板装成常驻任务。
