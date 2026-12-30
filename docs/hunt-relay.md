# 狩猎转发

## v2 独立接收与官方推送

只更新[网页时钟](hunt-clock.md)时，运行接收器即可。`receive` 默认**写入 PostgreSQL 历史，但不入队、不发 QQ**，不依赖 Django、Channels、Redis 或 RabbitMQ。网页通知和官方群订阅互相独立。

按部署方式选一条路径：下文 Hatch 命令用于独立进程；开发容器只示范限时接收；生产 `push` 已编排整条推送链路，按 [Docker 首次启动与验收](docker.md#首次启动与验收)操作，不要再运行同职责的独立进程。没有发送授权时不要启动生产 `background`。

### 准备目录与验收库

1. 在获准的独立 PostgreSQL 18 验证库上配置 `POSTGRES_*`，用迁移身份执行 `hatch run api:alembic upgrade head`。开发 Compose 请改用[容器内迁移](docker.md#独立启动新版网站)，`db` 没有宿主端口。迁移、导入、接收和验收必须指向同一个目标库。
2. 按[导入狩猎目录和历史](setup.md#导入狩猎目录和历史)使用授权离线副本和只读源账号，先对账，核准后执行 `backend.import_legacy --apply`，再对账验收。无授权数据时先取得可用目录，不要直连线上源库。`import_game` 的任务和天气数据不能代替 `worlds`、`territories`、`monsters`。
3. 核对游戏世界编号、目标编号和区域映射。找不到世界、怪物或对应区域会跳过事件，日志显示 `Skipping unknown world` 或 `Skipping unknown monster`。旧账号、群和订阅不会随迁；[官方群登记与订阅](official-qq.md)需另行办理。

## 配置

以下是接收进程读取的来源配置，不是 Compose 自动透传清单。独立运行时默认路径为 `utils/secret/bird_config.json` 和 `utils/secret/sonar_config.json`，可在 `receive bird` 或 `receive sonar` 后加 `--config` 指向受限文件。私有文件保持 `0600`，不要提交或打入镜像。

- **Sonar**：默认 `wss://api.ffxivsonar.com/feed/relay`。`SONAR_API` 优先于 JSON 的 `sonar_url`，使用不含凭据的 WSS 地址。
- **银山雀（Bird）**：MQTT 经 TLS 连接 `tree.garlandtools.cn:443/mqtt`。`BIRD_MQTT_USERNAME`、`BIRD_MQTT_PASSWORD` 优先于 JSON 的 `mqtt.username`、`mqtt.password`。只收狩猎时设 `BIRD_HUNTS_ONLY=1`，不订阅特殊 FATE。每次启动使用随机 MQTT 客户端 ID；并行观察前仍须确认来源许可。

开发 Compose 的 `relay` 只传 PG 连接配置。自定义来源须向该服务显式传入变量，或把私有配置单文件只读挂载到容器内、授权 UID 65534 读取，并用容器内路径指定 `--config`。生产 `background` 使用专用 Bird 挂载、只订阅狩猎，Sonar 使用默认地址；不要往角色文件里加未允许的键。

### 限时接收，不发送

在仓库根目录按来源选用，省略 `--duration` 会持续接收。限时参数只接受正的有限秒数，不能和 `--enqueue` 同用。

```sh
hatch run relay:python -m backend.relay receive sonar --duration 60
BIRD_HUNTS_ONLY=1 hatch run relay:python -m backend.relay receive bird --duration 60
```

开发容器可改用 `docker compose run --rm --build relay receive sonar --duration 60`。这些命令都不是无写入试跑。用独立库对照来源和 `世界编号_目标编号_分线`：可识别的首次狩猎应出现 `history=recorded outbox=shadow`，重复为 `history=duplicate`。实时历史使用负 ID；旧库同步和 `--prune` 只处理正 ID。不要直接合计两条链路的重复观测。

狩猎按来源、世界、目标和分线一小时内记一次历史。官方狩猎推送只接收等级为数字加 S 的狩猎：Sonar 要求满血，Bird 使用有坐标的实时目击，允许省略 HP，忽略死亡、纯血量更新和订阅时回送的保留消息。两来源各记历史，但同一世界、目标和分线共享一小时推送窗口。首次合格入队决定来源和地图，重复不延长窗口；只收不发和不合格事件不占用推送窗口。

特殊 FATE 单独记录，不占狩猎窗口。各阶段每场保留一条摘要，更新进度，不保留进度序列。
仅最终战首次实时发现且未完成时提醒，进度 99% 仍可提醒。已知订阅前开始的场次、完成报告、历史补录不提醒。
按群及设备分别去重。异常恢复后，若对账仍无法辨认有效实时报告是否属于新场次，允许再提醒一次并记录；
这不代表可以直接重发投递结果未知的消息。参考窗口基于同服同线已确认的完成时间，不保证一定出现。

### 推送角色与权限

同一套库每个来源只设一个入队进程，共用一个发布进程和一个官方发送消费者。分别注入最小权限 PG 身份，均不使用迁移账号。生产的角色文件、属主、目录和受限出口见 [Docker 服务变量](docker.md#服务变量)。

| 角色 | 所需权限与配置 |
| --- | --- |
| 接收器 | 读取世界、怪物和区域目录；读写 `relay_dedup` 完成认领；写 `hunt_history`、`USAGE` 于 `hunt_history_relay_id_seq`，并授予 `SELECT (id) ON hunt_history` 供 `RETURNING` 使用，不必开放整表读取。入队另需 `relay_outbox` 的 `INSERT`、`SELECT(id)` 和 `relay_outbox_id_seq` 的 `USAGE`。无需 QQ 或队列凭据 |
| `publish` | 读取并锁定待发 outbox ID，确认后更新 `published_at`；专用 `AMQP_URL`，不持有 QQ 凭据 |
| `worker` | 读任务、群和订阅，认领并更新 `relay_deliveries`；独立 `AMQP_URL`，允许消费、重试及死信发布。单独提供 `QQ_APP_ID`、`QQ_APP_SECRET`、[部署者自建的 HTTPS 图片中转](official-qq.md)地址 `QBOT_RELAY_URL` 和 `QBOT_RELAY_TOKEN`；不传 `--qq-root` 时不读取旧 QQ 文件 |

发布和消费使用同一专用 RabbitMQ vhost，两者都要能声明持久队列 `otterbot.relay` 和 `otterbot.relay.dead`。正常队列只传任务 ID，不传群清单。数据库历史写入还须满足[通知触发器要求](docker.md#数据库版本门禁)。

## 切换

首次启用或从单群扩到全部已订阅群时，先核实群主授权、主动发言权限、目标订阅和出口，停掉重叠的旧发送器，核查在途、积压、死信和未确认投递。旧 Redis 与新版数据库不共享去重记录。切换时由获准的操作者只读查询，计入已分配但尚未提交的 ID：

```sql
SELECT greatest(coalesce((SELECT max(id) FROM relay_outbox), 0),
                (SELECT CASE WHEN is_called THEN last_value ELSE 0 END FROM relay_outbox_id_seq));
```

将核准结果持久保存为 `WATERMARK`。重启沿用，不重算，不以零兜底。只投递 ID **大于**水位且入队不足 300 秒的任务；水位不按事件发生时间过滤。不要把限时观察当作试发。

**仅独立进程部署**：分别在各自授权的运行环境启动下列常驻命令，每行一个进程。先确认唯一消费者及图片、QQ 出口可用，再启发布和所需来源；同一来源若已有只收进程，先停再换。生产 Compose 改为先启动 `worker`，再启动 `background`，不要执行此命令组。

```sh
hatch run relay:python -m backend.relay worker --send --after-outbox-id "$WATERMARK"
hatch run relay:python -m backend.relay publish
hatch run relay:python -m backend.relay receive sonar --enqueue
BIRD_HUNTS_ONLY=1 hatch run relay:python -m backend.relay receive bird --enqueue
```

已有 **v2 Sonar 独立进程** 增加 Bird 时，保留原水位与去重记录，Sonar 可持续入队。先替换为支持双来源的唯一消费者，再停原 Bird 接收器，核准新增入队权限后启动唯一 Bird 入队进程。回退先停 Bird 入队，不重放旧事件。此步骤不适用于旧版单群出口或合并管理的生产 `background`。

### 验收与恢复

- 以获准的测试应用和群核对入队、发布确认、消费与回执。发送范围是**同一机器人应用下所有匹配的已订阅群**，不是单个测试别名。世界与等级（如 `90S` 或通配 `S`）均须匹配；多条命中每群只发一次，发送前再查是否取消。地图准备失败可退为文字，不因 QQ 投递结果不明而改发文字。
- 明确失败最多尝试三次，持续失败的任务进 `otterbot.relay.dead`。超时或进程中断可能留下未知结果，先核查 `relay_deliveries` 中长期 `sent_at IS NULL` 的认领及回执，不能据此判定没发出。不要清空认领、降低水位或直接重发。
- 恢复前核对原水位、积压年龄、未发布 ID、队列、死信与在途任务。回退先停发送和入队，确认没有重叠写入和发送，再恢复原单例。生产 `background` 同时承担登记、清理与发布，停启前一并评估；停机期间漏掉的群事件须单独补查。

## 旧版群和频道转发

旧群、频道、特殊 FATE 和 Redis 路由见[历史转发说明](legacy/hunt-relay.md#旧版群和频道转发)。新版仍复用 `utils/hunt_relay` 的来源解析和 `qqbot` 的发送组件；保留依赖不代表要同时启动旧 worker。
