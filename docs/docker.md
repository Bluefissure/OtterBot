# Docker

**本地只启动 `db`、`api` 和 `frontend`。** 生产使用[独立生产编排](#生产宿主-caddy-与独立编排)，不执行下面的开发命令。

## 独立启动新版网站

在仓库根目录使用 Compose v2。选独立开发主机或 Docker 上下文，确认没有同名容器、旧项目和生产卷。
`db` 固定名为 `otterbot-db`，换项目名不能隔离同名容器。项目卷 `postgres18-data` 首次创建时才初始化
PostgreSQL 18；已有卷会复用，改环境变量不会重置已有口令。卷来源不明就停下核对，不删卷重试。
仅在当前终端注入开发专用 `POSTGRES_PASSWORD`，或放在未入库、权限 `0600` 的开发 `.env`；不要带入生产配置。

```sh
export COMPOSE_FILE=docker-compose.yml
export COMPOSE_PROJECT_NAME=otterbot-v2-dev
docker compose build api
docker compose up -d --wait db
docker compose run --rm api alembic upgrade head
docker compose --profile frontend up -d --build --wait frontend
curl -fsS http://127.0.0.1:8001/health/ready
```

每步成功后再继续。只需 API 时，把启动 `frontend` 那行改为 `docker compose up -d --wait api`。
`db` 不发布宿主端口，容器内使用 `db:5432`；不要用默认连接 `localhost` 的宿主 Hatch 命令迁移这套库。
API 不自动迁移。`/health/live` 只说明进程存活；`/health/ready` 需要数据库可用且唯一 revision 等于镜像
head，否则返回 503，前端会等待 API 健康。失败时用同一项目的 `docker compose run --rm api alembic current`
和 `docker compose run --rm api alembic heads` 对照，不手改版本号。迁移只建结构，业务数据见[环境配置](setup.md)。

**不要省略服务名运行 `docker compose up`。** 默认不会启动带 profile 的前端，却会拉起 Django `web`、
Redis、RabbitMQ 和 `hunt-retention`。旧入口自动执行 Django 迁移，清理器启动即删除过期历史；
`8000` 和 `4369/5671/5672/15671/15672` 未限制在回环地址。加 profile 也不会排除默认服务。
以下开发命令沿用同一项目；停止网站用 `docker compose --profile frontend stop frontend api db`，先确认没有其他用库进程。

### 可选服务与配置边界

只启动所需服务及其依赖。宿主环境或 `.env` 可供 Compose 插值，不代表每个进程都收到了变量或文件。

| 开发服务 | 默认传入或连接 | 需要另行配置 |
| --- | --- | --- |
| `db`、`api` | `POSTGRES_DB`、`POSTGRES_USER`、`POSTGRES_PASSWORD`；API 指向 `db`，发布 `127.0.0.1:8001` | API 按需传网站来源、QQ 互联、SMTP、图库和管理变量 |
| `api` 群核验 | 宿主 `OTTERBOT_GROUP_QQ_APP_ID`、`OTTERBOT_GROUP_QQ_APP_SECRET` 映射为 `QQ_APP_ID`、`QQ_APP_SECRET`，另传 `OTTERBOT_GROUP_UNION_ISSUER` | 不负责监听群登记套接字 |
| `frontend` | `OTTERBOT_WEB_HOST`、`OTTERBOT_WEB_READ_ONLY` 映射为 `WEB_HOST`、`READ_ONLY` | 证书与可信代理分别见下文；不要把 API 密钥传给前端 |
| `mcp` | PG 和 `MCP_REDIS_URL`，依赖 `redis`，发布 `127.0.0.1:8002` | 默认不传 `MCP_ALLOWED_HOSTS`、`MCP_ALLOWED_ORIGINS`；自定义时须显式加入该服务环境，保留内部调用及探活所需 Host |
| `relay` | 仅 PG，默认 Sonar 只收不发，仍写历史 | 来源变量、配置挂载、AMQP、发送凭据和水位均未配置，见[狩猎转发](hunt-relay.md) |
| `hunt-retention` | 仅 PG，立即清理后定期运行 | 确认库、保留策略和备份后才单独启用；只运行一份 |

完成迁移并配置授权后，可用 `docker compose --profile mcp up -d --build mcp` 启动 MCP。
网站不依赖 MCP。不要为试跑中继打开开发 RabbitMQ。

## 入口与发布

开发前端由同一个 Caddy 提供静态文件并代理 `/api/`，默认仅发布
`http://127.0.0.1:8080`。HTTP 接受 localhost、127.0.0.1 和 `OTTERBOT_WEB_HOST`
（默认 `v2.xn--v9x.net`，只填一个受控 DNS 名，不含端口、通配符或空白）。
`OTTERBOT_WEB_ORIGIN` 设置为浏览器实际使用的 HTTPS 来源，非标准外部端口须包含端口。
转发上限 20 MiB，不预读整个上传；不要在任一层记录访问详情、查询串、认证头、正文或重定向头。

联调前设置 `OTTERBOT_WEB_READ_ONLY=1` 后重建容器，只接受 GET/HEAD；仅放行
任务搜索、数字任务详情和路径、`/api/image`、`/api/account/status`
和 `/api/account/me`，不转交 Cookie、Authorization、方法覆盖头，不下发 Cookie。
放行路径不代表匿名授权：图库列表仍需会话，`/api/image` 在此入口无法取得登录态。
只读入口直接拒绝 `/api/hunt` 的 GET 和 POST，也不放行 `/api/hunt/events` 或 `/api/admin/*`。
这只是入口限制；不要另行开放 API、启用登录或连接生产库。

### QQ 互联回调

仅在正常 HTTPS 网站启用。API 配置 `OTTERBOT_WEB_ORIGIN`（无尾斜杠）、
`OTTERBOT_QQ_CONNECT_APP_ID` 和 `OTTERBOT_QQ_CONNECT_APP_SECRET`，不是机器人的应用凭据。

- **独立应用用直连。** 在 QQ 互联登记本站来源加 `/api/account/callback`，该路径交给 v2 API。
  `OTTERBOT_QQ_CONNECT_REDIRECT_URI` 和 `OTTERBOT_QQ_BRIDGE_SECRET` 均留空，不需要旧站。
- **共享旧应用必须先部署并验收外部签名桥。** 只支持 `OTTERBOT_WEB_ORIGIN=https://v2.xn--v9x.net`，
  保留原登记地址 `https://xn--v9x.net/api/qqcallback`，把 `OTTERBOT_QQ_CONNECT_REDIRECT_URI` 设为该地址。
  两端安全注入相同的 `OTTERBOT_QQ_BRIDGE_SECRET`（独立随机生成，至少 32 个非空白可打印 ASCII 字符，
  不得复用应用密钥）。仅填一项或组合不合法会停用 QQ 登录和绑定，不会自动切换到直连。

旧域的 `/api/qqcallback` 必须仍到已验收的旧站桥。桥保留原登录流程，只将验签、时效检查通过的 v2
请求重定向到固定的 `https://v2.xn--v9x.net/api/account/callback`，由浏览器带回原 `state` 和授权码，
由 v2 换码；无效的 v2 请求不得按旧登录处理。本分支 `web` 直接换码登录 Django，不做签名分流；
新版前端也明确拒绝 `/api/qqcallback*`。两者都不能代替桥。

两端校时，禁用回调缓存及查询串、重定向头日志。重建受影响服务后先查 `/api/account/status`，
再用隔离账号从新旧站分别发起登录，核对各自会话、取消授权、篡改或超过 5 分钟的 v2 `state` 被拒绝。
共享桥未就绪或验收失败时停用新版 QQ 登录与绑定，保留旧站登记地址和原路由；不要只清空桥配置误切直连。
恢复配对配置并重新验收后从头登录，不回放授权码。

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
@mcp path /mcp /mcp/
handle @mcp {
    rewrite * /mcp
    reverse_proxy 127.0.0.1:8002 {
        header_up Host mcp:8002
        header_up -Cookie
        header_up -Forwarded
        header_up X-Forwarded-For {remote_host}
        header_up X-Real-IP {remote_host}
        flush_interval -1
    }
}
@notPost not method POST
handle /qq {
    respond @notPost 405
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

优先使用独立域名。以下仅是已有 Nginx 的部分页面分流，**不提供 v2 管理中心**，也不是共享登录桥。
旧站保留 `/`、`/admin`、`/admin/` 及其子路径、旧静态和媒体；明确拒绝 v2 管理 API，不能让它落回旧站。
要开放新版管理中心，请在独立站点同时提供 `/admin`、`/admin/` 和受保护的 `/api/admin/*`。

示例假定 `8000` 是原有受限旧入口（共享登录时须已含外部桥），`8080` 是新版前端，不是让你启动 `web`。
先在受控 HTTPS server 核对 Host 白名单和上游 Host，覆盖转发头、禁用敏感日志、限制 20 MiB，
拒绝原始路径中的歧义编码、点段和重复斜杠；按需另配 `/mcp`、`/mcp/` 和 `POST /qq`。
保留旧站 `location /`，移除冲突的 `^~ /api/` 等规则，把以下正则放在其他正则之前：

```nginx
location ^~ /api/qqcallback { proxy_pass http://127.0.0.1:8000; }
location ~ ^/api/admin(/|$) { return 404; }
location ~ ^/api/(account|developer|hunt|image|quest)(/|$) {
    proxy_buffering off;
    proxy_cache off;
    proxy_pass http://127.0.0.1:8080;
}
location ~ ^/api(/|$) { proxy_pass http://127.0.0.1:8000; }
location ~ ^/(tata|quest|hunt|image|links|developer|account(/groups)?)/?$ {
    proxy_pass http://127.0.0.1:8080;
}
location ^~ /assets/ { proxy_pass http://127.0.0.1:8080; }
location ~ ^/((account|developer|hunt|image|quest)(-scene)?[.]svg|links-scene[.]svg|otter[.]svg|tata[.](svg|webp)|limsa[.]webp|hunt-notify[.]js|apple-touch-icon[.]png)$ {
    proxy_pass http://127.0.0.1:8080;
}
```

根页仍属旧站，`/hunt/sonar/`、`/hunt/bird/`、`/hunt/relay/`、`/http/`、`/oauth/`、`/rest/`
等继续由旧站处理。核对新登录回调 `/api/account/callback`、会话 Cookie 和流式通知；
`/assets/`、`/hunt-notify.js`（移动通知脚本）、`/apple-touch-icon.png` 和示例中列出的根图像均由新版独占，
不能用旧文件或 HTML 兜底。新增页面、根静态文件或 API 前缀需同步分流。任何路径或会话冲突都应改用独立域名。

### 升级与回退

1. 备份并演练恢复，记录当前镜像、路由及静态文件。开发库使用新版 API 镜像执行上面的容器内迁移；
   生产库按[数据库版本门禁](#数据库版本门禁)另行审批。核对 `alembic current` 与 `heads` 一致，不能仅看数据库连通性。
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
编排不发布任何端口，不启动旧站、登录桥、QQ WebSocket、附加时钟进程或前端容器。
在独立部署环境执行，不继承开发终端的 `COMPOSE_*`、`.env` 或应用变量。以下步骤须经批准后执行。

### 外部绑定

使用独立的非机密 Compose 参数文件，例如 `/etc/otterbot/production.conf`。下面仅为示例，不要照抄卷名或网段：

```ini
PG_VOLUME=example-pg18
REDIS_VOLUME=example-redis
RABBIT_VOLUME=example-rabbit
PG_SOCKET_DIR=/srv/example/pgsocket
GROUP_UID=61542
GROUP_GID=61542
WEB_NET=10.217.62
GROUP_NET=10.217.63
PUSH_NET=10.217.64
MCP_NET=10.217.86
OTTERBOT_MCP_IMAGE=otterbot-mcp:release-1
OTTERBOT_API_IMAGE=otterbot-api:release-1
OTTERBOT_API_GREEN_IMAGE=otterbot-api:release-2
OTTERBOT_RELAY_IMAGE=otterbot-relay:release-1
```

- 前四项必填。核对已备份且演练过恢复的三个外部卷及其内容：PG 18 → `/var/lib/postgresql`、
  Redis 8.4 AOF → `/data`、RabbitMQ 4.2 → `/var/lib/rabbitmq`。核对原节点名 `rabbit@pushmq`、
  cookie、vhost 和队列，不要因节点名变化误启空节点。`PG_SOCKET_DIR` 是原有专用套接字目录，
  读写挂到 `/var/run/postgresql`，不是数据备份。禁止双挂写入、用空卷代替或自动初始化。
- `GROUP_UID`、`GROUP_GID` 必须与宿主原有 `/run/ob-group-registry` 的属主、属组相符；
  宿主启动时先重建专用目录（0700），仅 `background` 中的 `group-worker` 同路径读写，创建 `events.sock`（0600）。
  保留[旧端唯一事件发送路径](official-qq.md)，不要停掉仍负责递交事件的机器人或另开第二个。
  停机期间数据报可能丢失，恢复后按[群主管理](setup.md#群主管理)补查。
- 网段参数为互不重叠的私网 IPv4 前三段。WEB 和 MCP 各预留首个 /28，GROUP 和 PUSH 分别预留前两个和前七个 /28。
  API 只监听 `WEB_NET.5:8001`（蓝）
  或 `WEB_NET.6:8001`（可选绿，各自独占地址），
  仅信任 `WEB_NET.1`。宿主必须隔离非受信进程，确认 Caddy 来源确为该网关，覆盖来访转发头；
  按原站点保留旧回调和受保护路由，核对登录门禁、图库 GET 与写操作的分流，禁止匿名回退。
- `egress` 仅连接九个内部目的网和独立外联网，不接数据库。`GROUP_NET` 下 `.2/.6`（蓝/绿）经 `.4` 到
  `graph.qq.com`；`.18/.22`（蓝/绿）及 `.19`（登记）经 `.21` 到 `api.bot.qq.com`。
  `PUSH_NET` 下仅发送器经 `.3/.20/.37/.54/.71` 分别到 `bots.qq.com`、`api.sgroup.qq.com`、
  `api.ffxivsonar.com`、部署者自建的 HTTPS 图片中转、`nest.garlandtools.cn`。每条路只接受指定源。共享服务重启会同时中断所有出口。
  使用自建中转时，将 `backend/egress.py` 的 `.54` 目标和生产编排中 `worker.extra_hosts` 的 `.54` 主机名
  一起改成 `QBOT_RELAY_URL` 对应的域名，重新构建出口镜像并更新发送器。只改 URL 不会改变固定出口。
  `background` 经 `.83/.99` 长连接至 `tree.garlandtools.cn:443`、`api.ffxivsonar.com:443`。
  不解密 TLS，不按路径过滤。不得为 SMTP、图床上传或代理故障增设直连。各后台进程共享容器网络，
  都能接触数据库、消息总线和以上两个源及 QQ 群出口；进程间隔离的是凭据和文件，不是网络。

### 服务变量

在 `/etc/otterbot/secrets/` 按下表创建相互独立的 `<角色名>.env`。仅同一网站角色的 `api`、`api-green`
共用 `api.env`。独立服务按 Compose env_file 语法写入，字面值用单引号。
`background` 按原角色名只读挂载五份 dotenv 文件和 `bird.json`，由监督进程检查文件权限后降权启动。
五份 dotenv 仅允许表列变量（不展开 `${...}`）。文件须为普通文件，权限 0400 或 0600，属主和属组分别为：
`group-worker` 用 GROUP_UID/GROUP_GID，`bird` 和 `bird.json` 用 65534:65534，`sonar` 用 61543:61543，
`publisher` 用 61544:61544，`hunt-retention` 用 61545:61545。登记账号不得为 root 或与其他角色重合。
宿主密钥目录只允许部署管理员进入，核对容器 UID 映射。挂载缺失或权限不符时整组拒启。
默认将三项 QQ 配置与 PG 客户端变量一起放入 `group-worker.env`。生产编排**没有挂载** `group-qq.env`。
若授权必须拆分，须先为 `background` 另配受审的单文件只读绑定到 `/run/roles/group-qq.env`
（禁止自动创建源路径），属主、属组、权限与 `group-worker.env` 相同。该文件只放完整的三项 QQ 配置，
此时 `group-worker.env` 仅提供数据库配置，不允许重复覆盖。
不要跨角色复用整份文件、从运行容器导出或把 `compose config` 展开结果写入日志。
**PG 客户端**各给 `POSTGRES_DB`、`POSTGRES_USER`、`POSTGRES_PASSWORD`，非默认端口另给 `POSTGRES_PORT`；
`POSTGRES_HOST=db` 由编排设置。各自使用既有最小权限角色，不使用库主或迁移角色。
Bird 和 Sonar 的接收角色除写入历史外还需 `SELECT (id) ON hunt_history`，用于
`INSERT ... RETURNING id`；只授予 `INSERT` 会导致事件无法落库。不要为此授予整表读取权限。

| 服务 | 文件内容与授权范围 |
| --- | --- |
| `db` | 原 `POSTGRES_DB`、`POSTGRES_USER` 供探活；不要用初始化变量建库或轮换现有口令 |
| `redis` | 无必填变量，可为空文件；保留 AOF，独立内网，不向应用分发 Redis 凭据 |
| `rabbit` | 沿用原卷的节点配置与授权，可为空文件；不靠默认用户变量重置已有用户 |
| `api` | PG 客户端（网站）、`OTTERBOT_WEB_ORIGIN`；登录按[QQ 互联回调](#qq-互联回调)二选一，只有共享模式才配旧回调与桥密钥。群管理另配 `QQ_APP_ID`、`QQ_APP_SECRET`、`OTTERBOT_GROUP_UNION_ISSUER`；按需 `OTTERBOT_ADMIN_USER_IDS` |
| `mcp` | 独立 PG 客户端、`MCP_REDIS_URL`（主机 `redis`，使用现有 MCP 缓存卷）、`MCP_ALLOWED_HOSTS`，可选 `MCP_ALLOWED_ORIGINS`；宿主 Caddy 将 `/mcp`、`/mcp/` 内部重写为 `/mcp` 转至 `MCP_NET.5:8002`，设置 Host `mcp:8002`，不转发 Cookie |
| `group-worker` | PG 客户端（仅登记所需列和序列）、`QQ_APP_ID`、`QQ_APP_SECRET`、`OTTERBOT_GROUP_UNION_ISSUER`；不授予登录桥密钥 |
| `hunt-retention` | PG 客户端（过期清理） |
| `bird` | PG 客户端（Bird 历史及 outbox 入队）；另将 MQTT 配置 `bird.json` 单文件只读挂到 `/run/bird/config.json`，仅授权容器 UID 65534 读取 |
| `sonar` | PG 客户端（Sonar 历史及 outbox 入队）；生产编排使用默认 WSS 地址 |
| `publisher` | PG 客户端（读待发 ID、记发布）、`AMQP_URL`（专用 vhost、发布角色，主机 `pushmq`） |
| `worker` | PG 客户端（订阅、投递认领）、独立 `AMQP_URL`（消费及重试、死信发布）、`QQ_APP_ID`、`QQ_APP_SECRET`、`QBOT_RELAY_URL`（获准的 HTTPS 图片中继）、`QBOT_RELAY_TOKEN`、`WATERMARK` |

代理不接收凭据。水位是[推送切换前记录的 outbox ID](hunt-relay.md#切换)，首次启用前核准并持久保存；
仅发送大于此值且未过期的任务。缺失不得启用，重启不重算、不设默认零。换密时核对配对端并重建对应容器，
单纯重启不会更新创建时的环境变量。

### 冷启动与恢复

1. 先在受控构建环境以同一版本的 `Dockerfile.api`（分别构建 API、`ENVIRONMENT=mcp`）、`Dockerfile.relay` 构建并核对镜像；
   部署机预置上述三个本地镜像及三种基础镜像。核对绑定、备份、数据库授权与迁移版本。以下简写仅用于生产文件：
   ```sh
   prod() { docker compose --env-file /etc/otterbot/production.conf -f docker-compose.prod.yml "$@"; }
   prod --profile push config --quiet
   ```
2. 关闭发送和写入口，停旧单例与原卷使用者，保留回退材料。`prod up -d --no-build db redis rabbit`，
   确认三者健康、数据及队列正确。用单独获批的迁移身份核对 Alembic head，不由业务容器自动升级。
3. 冷启动默认蓝槽：`prod up -d --no-build api mcp`。若上次切至绿槽，改用
   `prod --profile green up -d --no-build api-green mcp`，不要同时启动蓝槽。
   核对出口、MCP 未认证 POST 返回 401 与当前槽的 `/health/ready`。用宿主 Caddy 验证 HTTPS、登录、回调及访问控制后再切流。
4. 不需要推送时不要开启 `push`。其 `background` 会同时启动双源入队、发布、群登记监听和历史清理，
   不能拿来单独试跑登记或只收不发。切换前确认被替代的接收器、发布、消费者、登记监听和清理都已停，
   保留唯一的群事件发送端。确认[目录、订阅和水位](hunt-relay.md)、
   积压年龄、在途、死信、未确认投递与出口。授权后先 `prod --profile push up -d --no-build worker`，
   确认唯一消费者和五条推送出口就绪，再 `prod --profile push up -d --no-build background`。
   检查登记套接字、清理日志、双源订阅、入队、发布确认及去重。`background` 健康仅代表五个进程均存活至少两秒。
5. 宿主重启后先复核存储、目录、基础服务和入口。日志使用 `local`（每容器 5 × 10 MiB）。`background`
   不自动重启；两个接收器自行退避。银山雀在断网或 WebSocket 握手失败后按 1、2、4 秒递增重试，最长间隔 30 秒，
   订阅确认后重置。证书校验失败、MQTT 鉴权或订阅被明确拒绝时停止。接收进程退出后整组标记不健康，
   其他任务继续。排除拒绝原因后人工重启整组；
   群登记、清理和发布进程退出时按 1–60 秒退避重启。独立消费容器仅异常退出时最多自动重试三次，宿主重启后
   重新执行推送审批检查。结果未知不重发。回退先停推送与写入，切回兼容入口，确认无双写再恢复原单例；
   不删卷、不降级数据库、不批量重放。

### 网站登录有效期

网页登录和主屏幕应用共用同一规则：登录后 30 天有效，在前台使用时自动续期，最多每小时刷新一次，
从本次登录起最长 180 天。后台狩猎上报、SSE 和推送不续期。退出登录和密码重置仍立即撤销相应会话。
升级到 `0017` 时保留原会话的到期时间，未到期用户首次使用可续期。迁移身份需要 `web_sessions`
表的所有权，网站 API 角色需能读取 `issued_at` 并更新 `expires_at`。降级将会话限制为原登录后 7 天。

### 网站管理中心

宿主反代需将 `/admin/` 和 `/admin` 加入 v2 网站页面列表，`/api/admin/*` 与其他私有 API
一样仅走正常网站入口，不列入只读白名单。勿改旧站同名路径。在网站服务配置
`OTTERBOT_ADMIN_USER_IDS`（逗号分隔的本站账号 UUID）；未配置时不授予任何账号管理权限。

分权部署时，除原网站权限外，网站数据库角色需能读取 `mcp_clients` 的申请及状态字段，
更新 `status, approved_at, updated_at`，读取 `mcp_usage_logs`，并对 `mcp_permissions`
拥有 SELECT、INSERT、DELETE 和 UPDATE(tool)（用于行锁）。不要给 MCP 查询进程这些管理权限。
在开放入口前用隔离申请验证审核、撤权和普通账号拒绝访问。

### 狩猎时钟后台通知

登录后打开狩猎时钟，选好服务器，在「通知」中开启后台通知并允许系统通知。
iPhone/iPad 需 iOS/iPadOS 16.4 或更高版本，从主屏幕打开网站。
已有的页面通知和管理员测试订阅不会自动开启真实上报推送。每台设备独立设置，退出后需重新订阅。

前台和后台通知都跟随选服、版本、来源、搜索词和「只看收藏」。「触发期」和「冷却中」只筛选列表。
开启后，设备的筛选条件（包括搜索词及启用收藏过滤时的目标）会同步到服务器。
同一服务器、地区、目标和分线的多来源上报在 60 秒内去重，超过 60 秒的旧上报不补发。
页面仍会实时刷新，不重复弹出本地通知。不使用后台推送时，可选择「仅开启前台通知」。
两种方式均需系统通知权限。未允许通知时页面只刷新列表，不弹出提醒。
网页通知与 QQ 群订阅相互独立。

管理员可在「通知测试」中立即测试前台通知，无需后台订阅。后台通知可立即或延迟 15 秒、60 秒测试；
延迟期间可锁屏。推送服务接受请求不等于系统已经展示通知。
推送订阅地址和设备密钥不得写入日志。

生产启用前：

1. 按下节完成 `0018` 迁移。迁移账号需能更改 `push_subscriptions` 表和创建索引。
   除原有 SELECT、INSERT、DELETE 外，网站 API 角色还需要该表的 UPDATE(filters, tracking_since, recent)。
   准备一个持久、独立的 P-256 VAPID 私钥（PEM），
   仅在首次配置时生成，勿覆盖现有文件。保存在宿主 `/etc/otterbot/secrets/webpush.pem`，
   仅宿主管理员和 API 容器的 UID 65534 可读。两个槽位共用同一把钥匙，不放入镜像或仓库。
   设置 Compose 变量 `VAPID_SUBJECT=mailto:运维联系邮箱`，使用可联系的实际地址。
2. 仅生产编排附加 `-f docker-compose.prod.yml -f docker-compose.webpush.yml`（替换原单文件参数）。
   `GROUP_NET` 下预留 `.32/28`、`.48/28`、`.64/28` 三个内部网络，分别对应 Apple、FCM、Mozilla。
   防火墙仅放行蓝/绿 API 的 `.34/.38 → .36`、`.50/.54 → .52`、`.66/.70 → .68` TCP 443。
   出口仅转发至 `web.push.apple.com`、`fcm.googleapis.com`、`updates.push.services.mozilla.com`；
   不要给 API 增加公网直连。其他推送域名暂不支持。
3. 在维护窗口更新 `egress` 和 API 镜像及网络，核对原 QQ、狩猎数据源出口仍可用。
   `/api/push/` 仅由正常网站代理，不加到只读白名单。用测试设备确认锁屏接收、点击返回时钟、
   撤销和退出后的行为。密钥轮换需重新订阅；停用时移除附加编排并重建相关服务。

### 数据库版本门禁

`/health/ready` 要求库内唯一 revision 与镜像 head **完全相等**。先按各自镜像的 `alembic heads`
和获准的只读 `alembic current` 核对；禁止改版本标记、放宽检查或用 `/health/live` 代替。

- **0014 → 0015** 同样需要维护窗。0015 仅修改 `mcp_permissions` 的工具名约束，不自动授权。
  即使不启动 MCP，网站也要使用与 0015 匹配的 API 镜像。先备份、暂停授权操作并排空旧 API，
  由迁移角色升级；验证新 API 就绪、旧应用权限不变，再恢复入口。降级将删除九项新工具的授权。
- **0013 → 0014 不是同 head 蓝绿**。0014 仅增加触发器及函数，表、列不变，旧 SQL 可用不等于旧 API 就绪。
  即使新旧容器都在运行，升级后 0013 的 readiness 也会返回 503。先在隔离恢复副本验收，
  备妥可在 0014 就绪的修复镜像和兼容的旧静态；安排维护窗，暂关入口、排空在途并协调所有写方。
  迁移由独立流程单独审批执行，发布命令不操作库。核对实际 head，在原槽启动匹配的新 API，
  验收 readiness、历史和目录通知、登录与旧客户端后再恢复入口和原单例。失败时按实际 head 选已验收版本；
  已到 0014 而没有兼容镜像就保持维护、修复前进，不切回 0013，不自动降级、恢复卷或重放写入。
- `hunt_history`、`worlds`、`territories`、`monsters` 的写入和 TRUNCATE 在提交后通知。
  迁移身份需表所有权或 TRIGGER 权限、schema CREATE 和 plpgsql USAGE；确认写入角色可执行
  `pg_catalog.pg_notify`，不为通知扩大读权。触发通知的事务不能做两阶段 PREPARE。
  每个 API 进程另需一个会话级直连用于 `LISTEN otterbot_hunt`，不能走事务级连接池。

### 宿主入口与流式通知

不要用开发 `frontend/Caddyfile` 替换宿主配置。保留既有站点、TLS、回调（共享模式旧域仍到已验收的外部桥）、
只读回环、原始路径防歧义、鉴权和其他分流。只在原生产站点 `/api/hunt(?:/.*)?` 分支内，
**经过原有安全检查之后、内层精确 `/api/hunt`（可带查询串）及其兜底拒绝之前**，在有序 `route` 中加入：

```caddyfile
@huntEvents expression `{http.request.method} == "GET" && {http.request.orig_uri}.matches("^/api/hunt/events[?]world_id=[1-9][0-9]*(,[1-9][0-9]*){0,63}$")`
route @huntEvents {
    request_header -Forwarded
    request_header -X-Forwarded-*
    reverse_proxy {
        import api-upstream.caddy
        header_up X-Forwarded-For {remote_host}
        header_up X-Real-IP {remote_host}
        header_down Cache-Control "private, no-store"
    }
}
```

示例为宿主直接接入 HTTPS；如有可信前置，沿用原已验证的真实来源提取，不能信任来访者自填的头。
`api-upstream.caddy` 是与宿主 `Caddyfile` 同目录的独立文件，示例内容仅一行 `to 10.217.62.5:8001`
（按真实 WEB_NET 及当前槽填写，以换行结束）。不使用蓝绿也可直接填现有 v2 地址。
保留 Cookie，凭会话鉴权，禁止参数令牌、额外参数、其他方法或子路径，不把拒绝请求转给旧站。
Caddy 原生对 `text/event-stream` 逐次刷新；该路径全链路关闭缓存、压缩和响应缓冲，空闲超时须大于心跳间隔，
不记录请求细节。验收登录后先收到 `ready`，无需等到 `update` 或连接结束；匿名、过期会话不得收到数据。
只读回环一律拒绝该流。

### 同 head 单机 API 蓝绿（可选）

正常只运行一槽，切换时短时两槽，不是主机或数据库高可用。不要使用 `--scale`、全栈 `up`、`down`
或开启 `push`。不重启登记、清理、接收器、发布或消费服务。仅在以下条件都满足时使用：

1. 两槽均是预置的不可变版本，蓝用 `OTTERBOT_API_IMAGE`，绿用 `OTTERBOT_API_GREEN_IMAGE`。
   **先**在单独维护窗切换到统一 `egress` 并核对防火墙，确认放行绿槽的 `.6` 和 `.22`，
   如需重建统一代理须评估全部出口中断，不得绕过出口。每槽一个进程，按默认值两槽为数据库预留至少
   `2 × (5 + 5 + 1) = 22` 个连接，另留其他服务和管理余量；QQ 限额跨槽合计，不能翻倍。
2. 宿主由本地受限管理员管理，使用同一 Caddy 二进制、环境和本机受限管理端点，可手动 validate/reload。
   在宿主 `Caddyfile` 的每个 **v2 API** `reverse_proxy` 块内只将原上游地址换成独占一行的
   `import api-upstream.caddy`，包括上面的通知流。保留所有其他指令，不使用通配导入。
   先按原槽验收此配置。脚本要求这两个文件为普通文件，目录可信、可写、支持硬链接与原子改名；
   禁止配置自动监听、并发发布和 `--resume`，启动时使用该磁盘配置。先核对实际流向和磁盘一致。
3. 核对两版与库同 head，冻结迁移和会话密钥变更，验证新旧客户端、权限、写入及回退兼容。
   用上文的 `prod` 函数，以下示例蓝转绿，`NET` 与 `DIR` 必须替换为已核准的网段前三段和绝对目录：

```sh
NET=10.217.62
DIR=/etc/caddy
prod --profile green config --quiet
prod --profile green up -d --no-deps --no-build --wait api-green
```

用宿主直连 `http://$NET.6:8001/health/ready` 验证 200，并在受控入口验收会话、群出口、公开读和流式通知；
任一步失败均不切，确认仍指蓝后只停候选。确认通过才单独执行：

```sh
bash deploy/switch-api.sh switch-same-head green "$NET" "$DIR"
```

脚本只改这一行上游，要求目标就绪、配置验证通过、切前两槽仍就绪才 reload。
失败时恢复磁盘片段；若管理请求超时、进程中断或磁盘异常，实际流向可能不明，保留两槽，
核对磁盘、运行配置与实测流量后再处理。禁止盲重试或重放在途操作。

- 切后从站点验收新请求、登录桥和旧标签页，观察错误、延迟、连接和额度；验证通过才发布新 HTML
  （`no-store`），保留两版哈希资源直至旧标签页与回退窗口结束。回退时先恢复兼容 HTML，不删新资源。
- 绿故障且蓝仍兼容时，重新核实双方镜像 head 与当前库一致、蓝槽健康，才执行
  `bash deploy/switch-api.sh recover-same-head blue "$NET" "$DIR"`；此模式只免除故障源的就绪检查，
  不绕过目标检查。没有就绪兼容槽则保持维护并修复。核实回切后才停绿。
- 成功保留绿时，等蓝的普通请求排空、回退观察结束再 `prod stop api`；绿槽停用用
  `prod --profile green stop api-green`。旧流可能跨 reload 存活，停止时 API 最多等待 25 秒处理请求，
  Compose 给 35 秒；断开的 SSE 由客户端重连并在 `ready` 后补查，不重放写入。
  记录服务名、镜像、head、静态版本和当前地址。下次反向发布只更新空闲蓝镜像，
  `prod up -d --no-deps --no-build --wait api`，按相同步骤切 `blue`，不要按默认服务名猜活动槽。

## 本地检查

本地用 `hatch run api-test:typecheck` 和 `hatch run api-test:test` 检查后端。
集成测试默认跳过；仅在独立测试库设置 `POSTGRES_HOST`、`POSTGRES_PORT`、
`POSTGRES_DB`、`POSTGRES_USER`、`POSTGRES_PASSWORD` 和 `OTTERBOT_TEST_POSTGRES=1` 后运行。

## 初始化

新版按[独立启动新版网站](#独立启动新版网站)迁移，不执行 Django 初始化，也不启动 Pika。
维护旧站时才查阅[历史容器、初始化与队列消费者](legacy/docker.md#初始化)。
