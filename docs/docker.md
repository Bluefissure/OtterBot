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

新版由同一个 Caddy 直接提供静态文件并代理 `/api/`，不改旧域名、回调注册和旧后端。
完成迁移后执行 `docker compose --profile frontend up -d --build frontend`，默认仅发布
`http://127.0.0.1:8080`。HTTP 接受 localhost、127.0.0.1 和 `OTTERBOT_WEB_HOST`
（默认 `v2.xn--v9x.net`，只填一个受控 DNS 名，不含端口、通配符或空白）。
`OTTERBOT_WEB_ORIGIN` 设置为浏览器实际使用的 HTTPS 来源，非标准外部端口须包含端口。
转发上限 20 MiB，不预读整个上传；不要在任一层记录访问详情、查询串、认证头、正文或重定向头。

联调前设置 `OTTERBOT_WEB_READ_ONLY=1` 后重建容器，只接受 GET/HEAD；仅放行
任务搜索、数字任务详情和路径、`/api/tata`、`/api/image`、`/api/account/status`
和 `/api/account/me`，不转交 Cookie、Authorization、方法覆盖头，不下发 Cookie。
只读入口直接拒绝 `/api/hunt` 的 GET 和 POST，不能用于登录后的狩猎时钟联调。
这只是入口限制；不要另行开放 API、启用登录或连接生产库。

### 同实例 HTTPS（可选）

管理员将仅含 `fullchain.pem` 和 `key.pem` 的独立目录绝对路径设为 `OTTERBOT_TLS_DIR`。
证书 SAN 须匹配域名，私钥不可公开，仅授权容器 UID 1000 读取。不要放进仓库或构建上下文。

```sh
docker compose -f docker-compose.yml -f docker-compose.tls.yml --profile frontend up -d --build frontend
```

另发布 `127.0.0.1:8443`，不占用旧站 80/443，也不强制 HTTP 跳转。持久保存 `caddy_data`、
`caddy_config` 卷及独立证书目录，备份时保护私钥。证书替换后用相同 Compose 参数
`restart frontend` 重新加载。开发客户端可将域名解析到客户端回环并通过 SSH 将客户端
443 转发至服务端 `127.0.0.1:8443`，此时来源为 `https://v2.xn--v9x.net`。
不修改服务器 hosts 或系统信任；自签证书仅限隔离测试客户端显式信任。

也可由管理员在容器外使用 Certbot 的 Cloudflare DNS 插件，通过 DNS-01 续签：
为目标区域单独授予最小 DNS 编辑权限，用密钥管理器提供仅管理员可读的插件凭据文件，
运行 `certbot certonly --dns-cloudflare --dns-cloudflare-credentials "$CF_CREDENTIALS_FILE" -d "$OTTERBOT_WEB_HOST"`。
通过续签部署钩子把 `fullchain.pem` 和 `privkey.pem` 的实际文件原子更新到上述目录
（后者改名 `key.pem`），再重启前端。不要挂载整个 ACME 目录、把令牌写入 Compose/Caddyfile
或传给前端容器。此方式不要求入口开放公网 80/443。

### 已有独立 HTTPS 入口

可改用宿主 Caddy 反代回环 HTTP。以下是受控虚拟主机内的示例，MCP、QQ 未启用时删除对应
handle；只读联调不要添加这两个入口。禁用访问日志和包含请求信息的错误日志。

```caddyfile
request_body {
    max_size 20971520
}
handle /mcp {
    reverse_proxy 127.0.0.1:8002 {
        header_up Host mcp:8002
        header_up -Forwarded
        header_up X-Forwarded-For {remote_host}
        header_up X-Real-IP {remote_host}
        flush_interval -1
    }
}
handle /qq {
    reverse_proxy 127.0.0.1:8003 {
        header_up -Forwarded
        header_up X-Forwarded-For {remote_host}
        header_up X-Real-IP {remote_host}
    }
}
handle {
    reverse_proxy 127.0.0.1:8080 {
        header_up -Forwarded
        header_up X-Forwarded-For {remote_host}
        header_up X-Real-IP {remote_host}
    }
}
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

以下仅是既有旧站 Nginx 的兼容分流，不属于新版容器。在旧 HTTPS server 保留旧站 `location /`、旧静态与媒体规则，沿用上面的头覆盖、日志、体积限制和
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
3. HTML 使用 `no-store`，CDN 不得强缓存。切流前将新旧构建的 `dist/assets` 按哈希合并到受控目录，
   在所有新旧前端只读挂载为 `/srv/previous/assets`（Compose `frontend.volumes`，或由外层统一托管
   `/assets/`）。保留至旧标签页和回退窗口结束；缺失文件返回 404，不返回入口 HTML。
4. 回退先切回兼容旧前端并保留两版资源，保持升级后的库及兼容永久密钥的服务。不能直接降级 0012：
   会清除备注并令永久密钥失效。必须回退不兼容服务时先停写、保存并核对新增数据，演练恢复和增量回放
   后再切流；不能无损恢复则修复前进，不重放签发请求。

## 生产：宿主 Caddy 与独立编排

只用 `docker-compose.prod.yml`，**不要叠加开发、edge 或 TLS 文件**。宿主 Caddy 管理证书、静态版本和分流；
编排不发布任何端口，不启动旧站、登录桥、附加时钟进程或前端容器。以下是经批准的切换步骤，不是开发启动命令。

### 外部绑定

使用独立的非机密 Compose 参数文件，例如 `/etc/otterbot/production.conf`。下面仅为示例，不要照抄卷名或网段：

```ini
PG_VOLUME=example-pg18
REDIS_VOLUME=example-redis
RABBIT_VOLUME=example-rabbit
PG_SOCKET_DIR=/srv/example/pgsocket
GROUP_UID=65534
GROUP_GID=65534
WEB_NET=10.217.62
GROUP_NET=10.217.63
PUSH_NET=10.217.64
OTTERBOT_API_IMAGE=otterbot-api:release-1
OTTERBOT_RELAY_IMAGE=otterbot-relay:release-1
```

- 前四项必填。核对已备份且演练过恢复的三个外部卷及其内容：PG 18 → `/var/lib/postgresql`、
  Redis 8.4 AOF → `/data`、RabbitMQ 4.2 → `/var/lib/rabbitmq`。核对原节点名 `rabbit@pushmq`、
  cookie、vhost 和队列，不要因节点名变化误启空节点。`PG_SOCKET_DIR` 是原有专用套接字目录，
  读写挂到 `/var/run/postgresql`，不是数据备份。禁止双挂写入、用空卷代替或自动初始化。
- `GROUP_UID`、`GROUP_GID` 必须与宿主原有 `/run/ob-group-registry` 的属主、属组相符；
  宿主启动时先重建专用目录（0700），仅 `group-worker` 同路径读写，创建 `events.sock`（0600）。
  保持旧端唯一事件发送路径；停机期间数据报可能丢失，不要另启消费者。
- 网段参数是互不重叠、未占用的私网 IPv4 前三段，各用 `.0/28`。API 只监听 `WEB_NET.5:8001`，
  仅信任 `WEB_NET.1`。宿主必须隔离非受信进程，确认 Caddy 来源确为该网关，覆盖来访转发头；
  按原站点保留旧回调和受保护路由，核对登录门禁、图库 GET 与写操作的分流，禁止匿名回退。
- `GROUP_NET.2`（API）经 `.4` 到 `graph.qq.com`，与 `.3`（登记）仅经 `.5` 到 `api.bot.qq.com`。
  `PUSH_NET.2`（worker）经 `.3` 至 `.7` 依次到 `bots.qq.com`、`api.sgroup.qq.com`、
  `api.ffxivsonar.com`、`bluefissure.cn`、`nest.garlandtools.cn`。每个代理仅接受指定源，固定目标 TCP 443，
  不解密 TLS，不按路径过滤。不得为 SMTP、图床上传或代理故障增设直连。Bird MQTT 和 Sonar WSS
  分用独立出口网，不接消息网；切换前另核对宿主出站规则与获准源站，独立桥本身不是域名白名单。

### 服务变量

在 `/etc/otterbot/secrets/` 按下表创建相互独立的 `<服务名>.env`（仅部署管理员可读，按 Compose
env_file 语法写入，字面值用单引号）。不要复用整份文件、从运行容器导出或把 `compose config` 展开结果写入日志。
**PG 客户端**各给 `POSTGRES_DB`、`POSTGRES_USER`、`POSTGRES_PASSWORD`，非默认端口另给 `POSTGRES_PORT`；
`POSTGRES_HOST=db` 由编排设置。各自使用既有最小权限角色，不使用库主或迁移角色。
Bird 和 Sonar 的接收角色除写入历史外还需 `SELECT (id) ON hunt_history`，用于
`INSERT ... RETURNING id`；只授予 `INSERT` 会导致事件无法落库。不要为此授予整表读取权限。

| 服务 | 文件内容与授权范围 |
| --- | --- |
| `db` | 原 `POSTGRES_DB`、`POSTGRES_USER` 供探活；不要用初始化变量建库或轮换现有口令 |
| `redis` | 无必填变量，可为空文件；保留 AOF，独立内网，不向应用分发 Redis 凭据 |
| `rabbit` | 沿用原卷的节点配置与授权，可为空文件；不靠默认用户变量重置已有用户 |
| `api` | PG 客户端（网站）、`OTTERBOT_WEB_ORIGIN`、`OTTERBOT_QQ_CONNECT_APP_ID`、`OTTERBOT_QQ_CONNECT_APP_SECRET`、`OTTERBOT_QQ_CONNECT_REDIRECT_URI`、`OTTERBOT_QQ_BRIDGE_SECRET`（与宿主旧站桥配对）、下行群应用三项；按需 `OTTERBOT_ADMIN_USER_IDS` |
| `group-worker` | PG 客户端（仅登记所需列和序列）、`QQ_APP_ID`、`QQ_APP_SECRET`、`OTTERBOT_GROUP_UNION_ISSUER`；不授予登录桥密钥 |
| `hunt-retention` | PG 客户端（过期清理） |
| `bird` | PG 客户端（Bird 历史及 outbox 入队）；另将 MQTT 配置 `bird.json` 单文件只读挂到 `/run/bird/config.json`，仅授权容器 UID 65534 读取 |
| `sonar` | PG 客户端（Sonar 历史及 outbox 入队）；可选 `SONAR_API`，仅批准的 WSS 地址 |
| `publisher` | PG 客户端（读待发 ID、记发布）、`AMQP_URL`（专用 vhost、发布角色，主机 `pushmq`） |
| `worker` | PG 客户端（订阅、投递认领）、独立 `AMQP_URL`（消费及重试、死信发布）、`QQ_APP_ID`、`QQ_APP_SECRET`、`QBOT_RELAY_URL`（获准的 HTTPS 图片中继）、`QBOT_RELAY_TOKEN`、`WATERMARK` |

代理不接收凭据。水位是[推送切换前记录的 outbox ID](hunt-relay.md)，首次启用前核准并持久保存；
仅发送大于此值且未过期的任务。缺失不得启用，重启不重算、不设默认零。换密时核对配对端并重建对应容器，
单纯重启不会更新创建时的环境变量。

### 冷启动与恢复

1. 先在受控构建环境以同一版本的 `Dockerfile.api`、`Dockerfile.relay` 构建并核对镜像；
   部署机预置上述两个本地镜像及三种基础镜像。核对绑定、备份、数据库授权与迁移版本。以下简写仅用于生产文件：
   ```sh
   prod() { docker compose --env-file /etc/otterbot/production.conf -f docker-compose.prod.yml "$@"; }
   prod --profile push config --quiet
   ```
2. 关闭发送和写入口，停旧单例与原卷使用者，保留回退材料。`prod up -d --no-build db redis rabbit`，
   确认三者健康、数据及队列正确。用单独获批的迁移身份核对 Alembic head，不由业务容器自动升级。
3. `prod up -d --no-build api group-worker hunt-retention`。核对两个群代理、登记套接字、保留任务与
   `http://WEB_NET.5:8001/health/ready`（替换为实际 IP）。用宿主 Caddy 验证 HTTPS、登录、回调及访问控制后再切流。
4. 推送须单独批准。核查旧接收器、发布及消费者均已停，确认水位、积压年龄、在途、死信、未确认投递与出口，
   再 `prod --profile push up -d --no-build worker`，确认唯一消费者和五个代理就绪后，
   `prod --profile push up -d --no-build publisher bird sonar`。逐源核验订阅、入队、确认和去重，不以进程存活代替业务验收。
5. 宿主重启后先复核存储、目录、基础服务和入口。常驻服务 `unless-stopped`，日志使用 `local`（每容器 5 × 10 MiB）；
   两个接收器自行退避，退出后查明原因再人工启动。发布与消费仅异常退出时最多自动重试三次，手动停机或宿主重启后
   重新执行推送审批检查。结果未知不重发。回退先停推送与写入，切回兼容入口，确认无双写再恢复原单例；
   不删卷、不降级数据库、不批量重放。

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
