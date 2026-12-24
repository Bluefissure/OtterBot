# Docker

> 历史文档：仅供维护旧 Django、RabbitMQ 和 Pika 时查阅。[返回新版 Docker](../docker.md)。不要把本页作为 v2 启动、迁移或生产恢复步骤。

## 旧开发栈

仓库根目录的 `Dockerfile` 构建旧站，运行依赖来自 `pylock.runtime.toml`，不包含 `ty`。不要从其他分支下载编排文件拼装环境。下表用于辨认 `docker-compose.yml` 中的旧依赖，不是启动清单。

| 服务 | 容器 | 说明 |
| --- | --- | --- |
| `web` | `otterbot-web` | 宿主 `8000` 转发到容器 `8002`，入口自动执行 Django 迁移 |
| `db` | `otterbot-db` | PostgreSQL 18，项目卷 `postgres18-data`，已有卷会复用 |
| `redis` | `otterbot-redis` | 旧站 Redis |
| `rabbit` | `otterbot-rbq` | RabbitMQ 4.2，管理端口 `15672` |

旧开发栈要求 `POSTGRES_PASSWORD`。`8000` 和 RabbitMQ 的 `4369/5671/5672/15671/15672` 未限制在回环地址；先隔离网络、数据库、卷和凭据。不要全量启动：还可能运行历史清理。这里的 `web` 处理旧站 QQ 登录，**不是**新版共享应用的签名转发桥。

## 初始化

仅在确认是隔离的旧站初始化库、已备份且允许写入后，在已运行的旧容器中执行一次：

```sh
docker exec -it otterbot-web bash
python manage.py loaddata db/*.json
python manage.py createsuperuser
```

然后通过 `http://127.0.0.1:8000` 访问。管理员登录如果报 `User has no QQ user`，到旧站 `/admin` 绑定 QQ。这不授予 v2 管理权限。

旧站队列消费者（在容器内）：

```sh
python /FFXIVBOT/ffxivbot/pika_rabbit.py
```

仅按旧队列的并发设计另开消费者，不接 v2 的狩猎队列。容器重启后 `nohup` 不会留下来；长期运行由 supervisor 或 Compose 管理，切换前确认没有遗留进程。
