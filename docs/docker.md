# Docker

开发镜像用仓库里的 `Dockerfile` 构建，运行依赖来自 `pylock.runtime.toml`，不包含 `ty`。Compose 文件在仓库根目录，不要再从 `master` 下载旧的 `docker-compose.yml`。

```sh
POSTGRES_PASSWORD=dev docker compose up --build
```

`POSTGRES_PASSWORD` 必须在环境变量或未入库的 `.env` 里。这会新建一个空的 PostgreSQL 18 数据卷，不读取、不修改线上的 MySQL 5.7。

只启动独立的 FastAPI 和 PostgreSQL：设置 `POSTGRES_PASSWORD` 后运行
`docker compose up --build -d api`。访问 `http://127.0.0.1:8001/health/live`
检查进程，访问 `/health/ready` 检查数据库连接。服务不自动修改表结构。
在独立开发库上用 `docker compose run --rm api alembic upgrade head` 执行迁移。

本地用 `hatch run api-test:typecheck` 和 `hatch run api-test:test` 检查后端。
集成测试默认跳过；仅在独立测试库设置 `POSTGRES_HOST`、`POSTGRES_PORT`、
`POSTGRES_DB`、`POSTGRES_USER`、`POSTGRES_PASSWORD` 和 `OTTERBOT_TEST_POSTGRES=1` 后运行。

服务：

| 服务 | 容器 | 说明 |
| --- | --- | --- |
| web | otterbot-web | 宿主 `8000` 转发到容器 `8002` |
| api | Compose 自动命名 | FastAPI，仅监听宿主 `127.0.0.1:8001` |
| db | otterbot-db | PostgreSQL 18，数据卷 `postgres18-data` |
| redis | otterbot-redis | Redis |
| rabbit | otterbot-rbq | RabbitMQ 4.2，管理端口 `15672` |

## 初始化

```sh
docker exec -it otterbot-web bash
python manage.py loaddata db/*.json
python manage.py createsuperuser
```

然后通过 `http://127.0.0.1:8000` 访问。管理员登录如果报 `User has no QQ user`，到 `/admin` 绑定 QQ。

队列消费者：

```sh
python /FFXIVBOT/ffxivbot/pika_rabbit.py
```

需要多个消费者时另开进程。容器重启后 `nohup` 不会留下来；长期运行用 supervisor 或 Compose 命令，不要靠一次后台启动。
