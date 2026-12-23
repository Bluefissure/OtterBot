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
新版 Bird 接收器每次启动使用独立的随机 MQTT 客户端 ID。并行接收前仍需确认来源许可。
仅为时钟接收狩猎时，设置 `BIRD_HUNTS_ONLY=1` 可不订阅特殊 FATE。
默认只收不发：写入狩猎历史，不生成推送任务，也不连接 RabbitMQ 或 QQ。省略 `--duration`
持续接收。容器可用 `docker compose run --rm --build relay receive sonar --duration 60`。
对照旧站日志中的来源及 `世界编号_目标编号_分线` 核验。新历史使用负 ID，旧库同步和
`--prune` 只处理正 ID。并行验收使用独立库，不能直接合计两条链路的重复观测。

同一来源、世界、目标和分线一小时内记一次。特殊 FATE 解析后只记录日志，不写狩猎历史，
不推送官方群。官方推送仅限等级为数字加 S 的狩猎。Sonar 要求满血；银山雀（Bird）使用带坐标的
实时目击，允许省略 HP，忽略死亡、纯血量更新与订阅时回送的保留消息。
同一世界、目标和分线由两来源共享一小时推送窗口，首次合格入队决定来源和地图，后续重复不延长窗口。
两来源分别记录历史；只收不发、非满血 Sonar 和不合格事件不会占用推送窗口。

启用双来源时，分别运行两个接收进程，共用一个发布进程和一个官方推送消费者。仅发布进程
和消费者需要 `AMQP_URL`，使用专用 RabbitMQ 虚拟主机。消费者单独注入 `QQ_APP_ID`、`QQ_APP_SECRET`、
`QBOT_RELAY_URL`（可信 HTTPS 图片中继）和 `QBOT_RELAY_TOKEN`，不传 `--qq-root` 时不读取配置文件。
首次启用或从单群扩展到所有已订阅群前，记录切换水位，重启沿用该水位。仅发送 ID 大于水位且入队
不足 300 秒的任务。接收进程持续入队时，须计入已分配但尚未提交的 ID；由有权限的操作者只读查询：

```sql
SELECT greatest(coalesce((SELECT max(id) FROM relay_outbox), 0),
                (SELECT CASE WHEN is_called THEN last_value ELSE 0 END FROM relay_outbox_id_seq));
```

```sh
hatch run relay:python -m backend.relay receive sonar --enqueue
BIRD_HUNTS_ONLY=1 hatch run relay:python -m backend.relay receive bird --enqueue
hatch run relay:python -m backend.relay publish
hatch run relay:python -m backend.relay worker --send --after-outbox-id "$WATERMARK"
```

从已有 Sonar 推送升级时，保留去重记录，Sonar 无需停机。先切换支持双来源的消费者，
再停止旧 Bird 接收器并以原授权启动唯一的 Bird 入队进程。Bird 接收角色在原历史写入权限外需
`relay_outbox` 的 `INSERT` 和 `SELECT(id)`、`relay_outbox_id_seq` 的 `USAGE`，无需 QQ 或队列凭据。
回退前先停 Bird 入队；不要重放旧事件。

消费者向同一机器人应用下所有主动启用匹配世界和等级（例如 `90S` 或通配 `S`）订阅的群推送，
不会自动开通订阅。一个群同时命中多条订阅仍只发一次，发送前重新检查是否已取消。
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
