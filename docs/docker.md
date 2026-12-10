# Docker

开发镜像用仓库里的 `Dockerfile` 构建，运行依赖来自 `pylock.runtime.toml`，不包含 `ty`。Compose 文件在仓库根目录，不要再从 `master` 下载旧的 `docker-compose.yml`。

```sh
docker compose up --build
```

服务：

| 服务 | 容器 | 说明 |
| --- | --- | --- |
| web | otterbot-web | 宿主 `8000` 转发到容器 `8002` |
| db | otterbot-db | MySQL 8.4，数据卷 `mysql84-data` |
| redis | otterbot-redis | Redis |
| rabbit | otterbot-rbq | RabbitMQ 4.2，管理端口 `15672` |

MySQL 8.4 使用新卷。要从 MySQL 5.7 开发库搬数据，先导出再导入，不要把旧数据目录挂进 8.4。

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
