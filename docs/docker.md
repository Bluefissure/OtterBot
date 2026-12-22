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

## 入口与发布

默认新站独立域名，旧域名、回调注册和旧后端保持不变。新站 HTTPS 虚拟主机只允许已登记的 Host，
使用下列 server 内片段；未启用 MCP 或 QQ 时将对应位置改为 `return 404;`。不要记录查询串、令牌或正文。

```nginx
access_log off;
client_max_body_size 20m;
proxy_set_header Host $http_host;
proxy_set_header X-Forwarded-For $remote_addr;
proxy_set_header X-Real-IP $remote_addr;
proxy_set_header X-Forwarded-Proto https;
proxy_set_header Forwarded "";
location = /mcp {
    proxy_pass http://127.0.0.1:8002;
    proxy_set_header Host mcp:8002;
    proxy_set_header X-Forwarded-For $remote_addr;
    proxy_set_header X-Real-IP $remote_addr;
    proxy_set_header X-Forwarded-Proto https;
    proxy_set_header Forwarded "";
    proxy_buffering off;
}
location = /qq { proxy_pass http://127.0.0.1:8003; }
location / { proxy_pass http://127.0.0.1:8080; }
```

示例使用 MCP 默认允许的内部 Host；保留 Authorization、QQ 签名头、时间戳与原始正文。
外层必须是直接接收客户端连接的受控入口，不可拼接来访 XFF。默认前端和 API 均不信任 TCP 转发头。
仅当宿主专用且只有受控 HTTPS 代理能访问回环 8080、实测容器看到的来源为宿主网桥网关时，
才启用 `docker compose -f docker-compose.yml -f docker-compose.edge.yml --profile frontend`（后接 Compose 子命令，
包括后续重建）。新建专用前端网络前设置 `OTTERBOT_EDGE_SUBNET` 为未占用私网 IPv4 CIDR，
`OTTERBOT_EDGE_GATEWAY` 和 `OTTERBOT_FRONTEND_IP` 为其中两个不同的固定单地址，分别给网关和前端。
仅将 API 与前端接入该网络。不要信任整个子网、通配符或共享 NAT；不能隔离宿主来访者时保留默认值。
上线前用两个不同来源伪造相同 XFF，确认邮箱限流仍按真实来源分开，直连 API 伪造头无效。

### 必须沿用旧域名时

在旧 HTTPS server 保留旧站 `location /`、旧静态与媒体规则，沿用上面的头覆盖、日志、体积限制和
`/mcp`、`/qq` 精确入口。**不使用**上面的新站 `location /`，改为以下分流（放在其他正则之前，
移除冲突的 `^~ /api/` 等规则；8000 指原 Django 入口，须限制为仅代理可达）：

```nginx
location ^~ /api/qqcallback { proxy_pass http://127.0.0.1:8000; }
location ~ ^/api/(account|developer|hunt|image|quest|tata)(/|$) {
    proxy_pass http://127.0.0.1:8080;
}
location ~ ^/api(/|$) { proxy_pass http://127.0.0.1:8000; }
location ~ ^/(tata|quest|hunt|image|links|developer|account(/groups)?)/?$ {
    proxy_pass http://127.0.0.1:8080;
}
location ^~ /assets/ { proxy_pass http://127.0.0.1:8080; }
location ~ ^/((account|developer|hunt|image|quest)(-scene)?\\.svg|otter\\.svg|tata\\.(svg|webp)|limsa\\.webp)$ {
    proxy_pass http://127.0.0.1:8080;
}
```

根页仍属旧站，`/hunt/sonar/`、`/hunt/bird/`、`/hunt/relay/`、`/http/`、`/oauth/`、`/rest/`
等继续由旧站处理。核对旧静态命名空间与登录 Cookie 无冲突，新登录回调为 `/api/account/callback`；
新增页面、根静态文件或 API 前缀需同步分流。不能确认兼容时使用独立域名。

### 升级与回退

1. 备份并演练恢复，记录当前镜像、路由及静态文件。先执行 `docker compose run --rm api alembic upgrade head`
   （使用新版 API 镜像），核对 `alembic current` 与 `heads` 一致，不能仅看数据库连通性。
2. 先换 MCP、API 和管理 CLI，再开放永久密钥和新版前端。API 容器换址时同步重建前端以刷新上游地址。
   切换前在隔离入口验收新旧客户端、群核验、回调与限流。
3. HTML 每次重验证，CDN 不得强缓存。切流前将新旧构建的 `dist/assets` 按哈希合并到受控目录，
   在所有新旧前端只读挂载为 `/srv/previous/assets`（Compose `frontend.volumes`，或由外层统一托管
   `/assets/`）。保留至旧标签页和回退窗口结束；缺失文件返回 404，不返回入口 HTML。
4. 回退先切回兼容旧前端并保留两版资源，保持升级后的库及兼容永久密钥的服务。不能直接降级 0012：
   会清除备注并令永久密钥失效。必须回退不兼容服务时先停写、保存并核对新增数据，演练恢复和增量回放
   后再切流；不能无损恢复则修复前进，不重放签发请求。

## 本地检查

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
