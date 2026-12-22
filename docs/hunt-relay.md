# 狩猎转发

## v2 独立接收与官方推送

新入口不依赖 Django、Channels 或 Redis。先按[环境配置](setup.md)设置 PostgreSQL 18，
在独立验证库上运行 `hatch run api:alembic upgrade head`，导入世界、区域和怪物目录。
不要让旧站和新站同时对外发送。

```sh
hatch run relay:python -m backend.relay receive sonar --duration 60
hatch run relay:python -m backend.relay receive bird --duration 60
```

Bird 使用下文的 MQTT 配置，Sonar 可用 `SONAR_API` 覆盖地址。可传 `--config` 指定来源配置。
默认只收不发：写入狩猎历史，不生成推送任务，也不连接 RabbitMQ 或 QQ。省略 `--duration`
持续接收。容器可用 `docker compose run --rm --build relay receive sonar --duration 60`。
对照旧站日志中的来源及 `世界编号_目标编号_分线` 核验。新历史使用负 ID，旧库同步和
`--prune` 只处理正 ID。并行验收使用独立库，不能直接合计两条链路的重复观测。

同一来源、世界、目标和分线一小时内记一次。特殊 FATE 解析后只记录日志，不写狩猎历史，
不推送官方群。只有 Sonar 满血且等级为数字加 S 的狩猎可以推送，推送去重与历史分开。
要启用发送，需显式运行以下三个独立进程，用进程管理器在异常退出时重启。仅发布进程
和消费者需要 `AMQP_URL`，使用专用 RabbitMQ 虚拟主机；仅消费者需要 QQ 配置目录
（`config.yaml`、`push_targets.yaml` 及图片中继凭据，见[官方 QQ 群](official-qq.md)）。

```sh
hatch run relay:python -m backend.relay receive sonar --enqueue
hatch run relay:python -m backend.relay publish
hatch run relay:python -m backend.relay worker --send --qq-root /run/otterbot/qq
```

消费者按机器人应用、世界记录 ID、等级（例如 `90S` 或通配 `S`）匹配已启用订阅。
RabbitMQ 队列 `otterbot.relay` 仅传递任务 ID。明确失败最多尝试三次，最终转到
`otterbot.relay.dead`。超时或进程中断可能使发送结果未知；先核查 `relay_deliveries`
中长期 `sent_at IS NULL` 的记录，不要直接重发。未完成的任务在停机期间可能积压，
恢复发送前检查待投递时间和队列，避免推送过期消息。

## 旧版群和频道转发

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
