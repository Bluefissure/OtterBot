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

### 静态资源与发布

HTML 使用 `no-store`，CDN 不得强缓存。按哈希发布 `dist/assets`，缺失资源返回 404，不返回入口 HTML。
发布时保留仍被打开的标签页引用的资源，直到回退窗口结束。可将多次构建的资源合并到受控目录，
在前端容器只读挂载为 `/srv/previous/assets`，或由外层统一托管 `/assets/`。
切流前验证登录、群核验、回调、限流和[数据库版本门禁](#数据库版本门禁)。

## 生产：宿主 Caddy 与独立编排

以 `docker-compose.prod.yml` 为基础，启用 Web Push 时叠加 `docker-compose.webpush.yml`。
**不要叠加开发、edge 或 TLS 文件**。宿主 Caddy 管理证书、静态版本和分流；
编排不发布任何端口，不启动旧站、登录桥、QQ WebSocket、附加时钟进程或前端容器。
在独立部署环境执行，不继承开发终端的 `COMPOSE_*`、`.env` 或应用变量。以下步骤须经批准后执行。

### 外部绑定

使用独立的非机密 Compose 参数文件，例如 `/etc/otterbot/production.conf`。下面仅为示例，不要照抄卷名或网段：

```ini
PG_VOLUME=example-pg18
REDIS_VOLUME=example-redis
RABBIT_VOLUME=example-rabbit
PG_SOCKET_DIR=/srv/example/pgsocket
OTTER_DB_NAME=otterbot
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

- 前四项必填。首次部署先用 `docker volume create` 分别创建三个具名外部卷，挂载位置为
  PostgreSQL 18 → `/var/lib/postgresql`、Redis 8.4 AOF → `/data`、RabbitMQ 4.2 → `/var/lib/rabbitmq`。
  每个卷只供一个服务实例写入。恢复服务时先确认卷名和数据内容，不能用空卷替代。
- `OTTER_DB_NAME` 默认为 `otterbot`，统一指定数据库探活、网站、MCP、后台任务和发送器连接的库名。
  `PG_SOCKET_DIR` 是宿主机预先创建的专用目录，读写挂到 `/var/run/postgresql`，供本机管理连接使用。
  套接字目录不包含数据库备份。
- `GROUP_UID`、`GROUP_GID` 必须与宿主 `/run/ob-group-registry` 的属主、属组相符；
  宿主启动时先重建专用目录（0700），仅 `background` 中的 `group-worker` 同路径读写，创建 `events.sock`（0600）。
  保留[旧端唯一事件发送路径](official-qq.md)，不要停掉仍负责递交事件的机器人或另开第二个。
  停机期间数据报可能丢失，恢复后按[群主管理](setup.md#群主管理)补查。
- 网段参数为互不重叠的私网 IPv4 前三段。WEB 和 MCP 各预留首个 /28，GROUP 和 PUSH 分别预留前两个和前七个 /28。
  API 只监听 `WEB_NET.5:8001`（蓝）
  或 `WEB_NET.6:8001`（可选绿，各自独占地址），
  仅信任 `WEB_NET.1`。宿主必须隔离非受信进程，确认 Caddy 来源确为该网关，覆盖来访转发头；
  按原站点保留旧回调和受保护路由，核对登录门禁、图库 GET 与写操作的分流，禁止匿名回退。
- 图库使用独立的固定出口：`GROUP_NET` 下 `.2/.6`（蓝/绿 API）经 `gallery-egress` 的 `.5:443` 到 `s.ee:443` 发布，经 `gallery-cdn` 的 `.7:443` 到 `i.see.you:443` 校验动图。TLS 由 API 直接校验。两个出口都只接 `graph` 和 `egress-out`，不接数据库、不传入图床密钥。更新时先启动出口，再重建 API 使主机映射生效。
- `egress` 仅连接九个内部目的网和独立外联网，不接数据库。`GROUP_NET` 下 `.2/.6`（蓝/绿）经 `.4` 到
  `graph.qq.com`；`.18/.22`（蓝/绿）及 `.19`（登记）经 `.21` 到 `api.bot.qq.com`。
  `PUSH_NET` 下发送器经 `.3/.20/.37/.54/.71` 分别到 `bots.qq.com`、`api.sgroup.qq.com`、
  `api.ffxivsonar.com`、部署者自建的 HTTPS 图片中转、`nest.garlandtools.cn`。每条路只接受指定源。共享服务重启会同时中断所有出口。
  使用自建中转时，将 `backend/egress.py` 的 `.54` 目标和生产编排中 `worker.extra_hosts` 的 `.54` 主机名
  一起改成 `QBOT_RELAY_URL` 对应的域名，重新构建出口镜像并更新发送器。只改 URL 不会改变固定出口。
  `background` 经 `.83/.99` 长连接至 `tree.garlandtools.cn:443`、`api.ffxivsonar.com:443`。
  特殊 FATE 对账另由 `background` 的 `.67` 经 `.71` 到 `nest.garlandtools.cn:443`。
  宿主防火墙需允许这条 TCP 443 路径，保留原发送器 `.66` 到 `.71` 的规则。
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
`POSTGRES_HOST=db` 由编排设置，`POSTGRES_DB` 与 `OTTER_DB_NAME` 保持一致。按服务创建最小权限角色，不使用库主或迁移角色。
Bird 和 Sonar 的接收角色除写入历史外还需 `SELECT (id) ON hunt_history`，用于
`INSERT ... RETURNING id`；只授予 `INSERT` 会导致事件无法落库。不要为此授予整表读取权限。

| 服务 | 文件内容与授权范围 |
| --- | --- |
| `db` | `POSTGRES_USER=postgres`，首次初始化空卷时通过受控凭据配置 `POSTGRES_PASSWORD`，库名由编排提供。初始化完成后移除容器中的初始化密码，保留管理员凭据的独立托管副本 |
| `redis` | 无必填变量，可为空文件；保留 AOF，独立内网，不向应用分发 Redis 凭据 |
| `rabbit` | 节点名 `rabbit@pushmq`。创建专用 vhost 和服务账号，分别授予队列声明、发布和消费权限。持久保存节点 cookie，禁止业务使用默认管理员账号 |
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

### 首次启动与验收

1. 先在受控构建环境以同一版本的 `Dockerfile.api`（分别构建 API、`ENVIRONMENT=mcp`）、`Dockerfile.relay` 构建并核对镜像；
   部署机预置上述三个本地镜像及三种基础镜像。核对外部卷、网络和凭据挂载。以下简写仅用于生产文件：
   ```sh
   prod() { docker compose --env-file /etc/otterbot/production.conf -f docker-compose.prod.yml "$@"; }
   prod --profile push config --quiet
   ```
2. 执行 `prod up -d --no-build db redis rabbit`，确认三个服务健康。首次部署时按
   [数据库初始化与管理](#数据库初始化与管理)创建表结构、分配权限并验证管理连接，再导入[业务数据](setup.md)。
   业务容器不会自动建表。恢复已有服务时核对数据库版本、队列和订阅，不重复初始化。
3. 冷启动默认蓝槽：`prod up -d --no-build api mcp`。若上次切至绿槽，改用
   `prod --profile green up -d --no-build api-green mcp`，不要同时启动蓝槽。
   核对出口、MCP 未认证 POST 返回 401 与当前槽的 `/health/ready`。用宿主 Caddy 验证 HTTPS、登录、回调及访问控制后再切流。
4. 不需要推送时不要开启 `push`。其 `background` 会同时启动双源入队、发布、群登记监听和历史清理，
   不能拿来单独试跑登记或只收不发。接收器、发布器、消费者、登记监听和清理进程各运行一个实例，
   群事件也只配置一个发送端。确认[目录、订阅和水位](hunt-relay.md)、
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
网站 API 角色需能读取 `web_sessions.issued_at` 并更新 `expires_at`。

### 网站管理中心

宿主反代需将 `/admin/` 和 `/admin` 加入 v2 网站页面列表，`/api/admin/*` 与其他私有 API
一样仅走正常网站入口，不列入只读白名单。勿改旧站同名路径。在网站服务配置
`OTTERBOT_ADMIN_USER_IDS`（逗号分隔的本站账号 UUID）；未配置时不授予任何账号管理权限。

分权部署时，除原网站权限外，网站数据库角色需能读取 `mcp_clients` 的申请及状态字段，
更新 `status, approved_at, updated_at`，读取 `mcp_usage_logs`，并对 `mcp_permissions`
拥有 SELECT、INSERT、DELETE 和 UPDATE(tool)（用于行锁）。不要给 MCP 查询进程这些管理权限。
在开放入口前用隔离申请验证审核、撤权和普通账号拒绝访问。

### 图库审核

升级前备份数据库，暂停投稿、批量导入及旧版网站和 MCP 的图库访问。迁移至 `0024` 时，已有图片标记为历史免审，之后写入的图片默认待审。同步更新 API、MCP 和前端后再开放访问；旧版查询不识别审核状态，不能混用或单独回退到旧版。降级会丢失审核状态和审核记录。

分权部署时，网站数据库角色需读取及更新 `gallery_images` 的审核字段、锁定投稿人对应的 `users` 行、读写 `gallery_upload_bans`，并能读取审核记录、写入 `gallery_review_logs` 和 `gallery_ban_logs`、使用对应 ID 序列。MCP 只需增加对 `gallery_images.review_status` 的读取权限，不授予审核日志或禁投列表访问权。请先确认至少有一个可登录的管理员，再开放投稿。

### 私有暂存与动图

从 `0024` 升级到 `0025` 前暂停投稿和审核，备份数据库并验证恢复。原有外链保持不变，不会变为私有。新投稿的静态原图和 GIF 动图私有存入 PostgreSQL。全站限 100 张、100 MiB，两者先到为准，另需为 WAL、备份和数据库维护预留空间。备份含未公开文件，请限制访问并按保留策略清理。已产生私有数据后不要直接降级。

网站数据库角色需能读写 `gallery_pending_files`、写入和清理 `gallery_upload_attempts`、使用其 ID 序列，且可更新 `gallery_images.url`、读取并写入图片尺寸、帧数和时长。MCP 仅额外读取 `gallery_images.frame_count`。私有预览 `/api/image/{id}/preview` 仅走登录站点，禁止 CDN 和代理缓存。

发布由 API 后台任务处理，审核通过后最多并发发布三张。过期清理每小时运行；发布失败仍占用容量，请在管理中心核对失败原因后重试或驳回。升级时用隔离账号验证私有预览、审核队列、发布和图片检索，确保未审核图片不出站。

### 特殊 FATE

登录后从狩猎时钟切换到「特殊 FATE」。首次打开时自动沿用狩猎选服，之后两页分别保存选服和筛选。
特殊 FATE 默认不通知。两类通知共用设备和通知方式，单独开关。查看历史或切换排序不改变订阅。
QQ群由群主单独确认服务器和具体目标，个人筛选不会改群订阅。新增版本不会自动扩展已保存的群目标。

- 先完成 `0021` 至 `0023` 迁移，更新站点、API、出口、发送器、队列和接收器。新消息入队前必须先更新消费者。
  生产反向代理需放行 `/fate`、`/fate/`、`GET /api/fate/catalog`、`POST /api/fate`、`POST /api/fate/alerts`
  及下述事件流，不加入只读白名单。应用返回的登录态及私有数据不得缓存。
- Bird 与 Sonar 接收角色需 `fate_occurrences` 的 SELECT、INSERT、UPDATE 和调用 `pg_notify` 的权限。
  API 和群发送器需读取 `fate_occurrences`、`worlds`。API 需读写 `fate_group_subscriptions`（SELECT、INSERT、DELETE）；
  群发送器需 SELECT。API 还需 `push_subscriptions` 新列 `fate_filters`、`fate_tracking_since` 的读写权限，
  Web Push 生产发送器需读取 `fate_occurrences`、`worlds` 和新订阅列，并需 `fate_push_claims` 的 SELECT、INSERT。
  接收器沿用 `push_jobs` 的 INSERT(kind,world_id,available_at,expires_at) 和对应序列 USAGE，Bird 另需 `fate_audit_cursor`
  的 SELECT、INSERT、UPDATE。断点保留未完成页，重启后继续；首次回查至少 24 小时，并非全量历史导入。
  外部清理任务不得删除 `relay_dedup` 的 `official:fate:` 键。回退前先停止新事件入队，再用新版消费者排空队列。
- 可在推送保护中单独暂停 `fate` 的 QQ 和 Web Push 发送，不影响狩猎。
- 确认数据源许可后启用。Bird 默认接收白名单主题。仅在 Bird 角色中设置 `FATE_AUDIT_SECONDS=3600` 可开启启动及周期对账。
  有效间隔为 3600 至 86400 秒，省略或 0 禁用。遇 401、403、429 时停止对账，核实授权和限流后再重启。
  `BIRD_HUNTS_ONLY=1` 停止 Bird 特殊 FATE 订阅和对账。分别在 Bird、Sonar 角色设置 `FATE_DISABLED=1` 可停用相应来源；
  改角色配置后重启接收器。不要降级删除已采集的场次。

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

1. 按[推送角色权限](#推送角色权限)授权。狩猎历史和待发送任务在同一事务中写入，
   即使不启用 Web Push，历史写入角色也必须有创建任务的权限。不要清空限速和开关状态表。
2. 为站点生成一对 P-256 VAPID 密钥并安全备份，保持密钥稳定以便设备续用已有订阅。
   `VAPID_PUBLIC_KEY` 是未压缩公钥点的无填充 base64url，
   `VAPID_SUBJECT` 为 `mailto:` 加实际运维邮箱。私钥 `/etc/otterbot/secrets/webpush.pem` 只读挂载到两个发送器，
   需容器 UID 65534 可读。API 只用公钥，不接 RabbitMQ 或推送出口；发布器没有签名密钥。
   API 环境文件不得包含私钥或 AMQP 凭据。
3. 生产编排叠加 `-f docker-compose.prod.yml -f docker-compose.webpush.yml --profile push`。
   `/etc/otterbot/secrets/` 下分别配置 `webpush-publisher.env`、`webpush-worker.env`、`webpush-test-worker.env`
   的独立 PostgreSQL 账号和 `AMQP_URL`。测试发送器还需与网站一致的 `OTTERBOT_ADMIN_USER_IDS`。
   正式与测试队列分别为 `otterbot.webpush`、`otterbot.webpush.test`，各带 `.dead`，不复用 QQ 队列。
   发布器可声明两组队列并发布，发送器只声明本组、消费主队列、发布重试与死信。限制默认交换机路由权限时
   注意 RabbitMQ 默认交换机写权限不等于按路由键隔离；严格隔离使用专用 vhost。消息只传任务编号。
4. 在 `GROUP_NET` 为正式和测试发送器预留 `.32/28`、`.48/28`、`.64/28` 三个出口网段。
   只许 `.34/.38 → .36`、`.50/.54 → .52`、`.66/.70 → .68` TCP 443，经 `egress` 分别到
   `web.push.apple.com`、`fcm.googleapis.com`、`updates.push.services.mozilla.com`。
   两个发送器和发布器合计最多占用 6 个数据库连接。核对就绪检查、QQ 和采集出口，再用授权测试设备验证
   锁屏、撤销、退出和点击返回。`/api/push/` 不加入只读白名单。每账号最多新增至 5 个有效设备，已有订阅不批量删除。

### 推送角色权限

在既有权限基础上，按服务分配 schema USAGE 和以下表权限。迁移账号需能建函数、触发器和索引。

- 所有写入狩猎历史的角色（含采集、导入、人工修正）需 `push_jobs` 的 INSERT
  和 `push_jobs_id_seq` 的 USAGE；API 也需这两项及任务表 SELECT。定时清理角色需任务表 SELECT、DELETE，
  无论是否启动发送器，都应运行狩猎清理服务，按批删除已过期一天的任务。
- 发布器需 `push_jobs` SELECT、UPDATE(published_at)。两类 Web 发送器需任务表 SELECT、UPDATE(finished_at)，
  `web_sessions` SELECT 和 `push_subscriptions` SELECT、DELETE。测试发送器还需任务表 UPDATE(claimed_at)。
  正式发送器还需 `worlds`、`territories`、`monsters`、`hunt_history` SELECT，
  `push_subscriptions` UPDATE(recent)。
- QQ 和 Web 发送器需 `push_guard` SELECT、UPDATE(next_at,until_at,failures,sent,failed,expired,blocked)。
  API 需该表 SELECT、UPDATE(paused,watermark) 和 `push_guard_audit` SELECT、INSERT。

### 运行保护

`/admin/#protection` 仅管理员可用。待发布只统计已到时间且未过期的任务；已发布未完成包括仍有效的排队、
处理和失败任务，不是 RabbitMQ 精确深度。两项持续增长时分别检查发布器和发送器，再查队列与死信。
暂停全部、QQ、Web Push 或狩猎需确认，操作写入数据库。恢复不补发暂停期消息；
已在途消息仍可能送达，前台 SSE 与本地通知不受影响。服务商返回 429 时尊重 Retry-After；
连续异常会暂停该通道，冷却后先放行一次探测。未知发送结果不自动重发。

`OTTERBOT_TRAFFIC_MODE` 默认 `observe`，先观察超限和误伤，再按需改为 `enforce` 并重启 API；
回退同理。连续补充令牌，账号/IP 每分钟查询 60/300、群读取 12/60、写入 10/50、
实时新连接 20/200，并发 8/100。公开搜索、详情每 IP 120、240；分类全局为 IP 额度的 100 倍。
管理员保护入口独立 60/300。账号同类 60 秒超限 5 次冷却 5 分钟，结束后 1 小时内再触发为 30 分钟。
执行模式返回 429 和 Retry-After。管理员可解除；释放记录仅存本进程最近 20 条。
配额、临时冷却和访问统计随进程重启清空，多实例不共享。仅信任受控反代提供的客户端地址，
启用前确认真实来源；不能代替入口防护。既有登录、推送专项配额和连接硬上限独立生效。

### 数据库初始化与管理

生产环境使用 PostgreSQL 18，默认库名 `otterbot`。数据库不发布宿主端口。管理命令通过本机 Unix
套接字连接，业务服务通过内网 `db:5432` 连接。

**初始化空库**

1. 使用 `postgres` 创建专用迁移角色 `otter_migrator`，授予目标库 `CONNECT`、`public` schema 的
   `USAGE` 和 `CREATE`，以及 `plpgsql` 的 `USAGE`。由该角色创建并持有业务表、函数、索引和触发器。
2. 在数据库内网中用与网站同版本的 API 镜像运行 `alembic upgrade head`。使用专用迁移环境文件
   提供 `POSTGRES_HOST=db`、`POSTGRES_DB`、`POSTGRES_USER` 和 `POSTGRES_PASSWORD`，不要使用网站账号。
   对照 `alembic current` 和 `alembic heads`，确认只有一个版本且两者一致。
3. 创建日常管理角色 `otter_admin` 和各服务角色。管理角色需要连接、读取业务表及序列的权限，
   以便执行备份；不授予超级用户或创建角色权限。业务账号按[服务变量](#服务变量)和
   [推送角色权限](#推送角色权限)分别授权。完成初始化后撤销迁移角色的常驻 schema `CREATE` 权限。
4. 配好管理凭据，验证两套登录并做一次备份恢复演练，再开放业务入口。

**管理凭据**

`postgres` 仅用于首次授权和紧急恢复。日常检查、查询和备份使用 `otter_admin`。为每个身份设置独立随机密码，
通过受控密码库保存异机恢复副本，不在命令行、仓库或日志中记录密码。

在宿主机 `/etc/otterbot/secrets/` 下分别配置两个 libpq 密码文件。目录权限 `0700`，文件属主 `root:root`、
权限 `0600`。每个文件仅匹配 `localhost:5432`、指定的数据库和对应角色，不用通配符。

| 文件 | 角色 | 用途 |
| --- | --- | --- |
| `otter-admin.pgpass` | `otter_admin` | 日常管理和备份 |
| `postgres-admin.pgpass` | `postgres` | 紧急管理 |

只将所需文件只读挂载到临时管理客户端，不挂载给业务服务。轮换后先验证登录，再撤销旧凭据。

**日常操作**

以下命令在宿主机以 root 执行。默认数据库容器为 `otterbot-db-1`，数据库名为 `otterbot`。

```bash
install -o root -g root -m 0700 deploy/otter-db /usr/local/sbin/otter-db
otter-db check-auth
otter-db status
otter-db roles
otter-db connect
```

`check-auth` 只验证角色和目标库，不显示密码。`connect` 打开日常管理会话，用 `\q` 退出。
只有需要超级管理员权限时才运行 `otter-db emergency`。`otter-db maintenance` 连接独立的 `postgres` 维护库，
需在 `postgres-admin.pgpass` 中另配 `localhost:5432` 上匹配 `postgres` 库和 `postgres` 角色的条目。
维护前单独验证该连接，不能依赖即将断开的业务库会话。

**备份和恢复**

```bash
dump=$(otter-db backup)
otter-db verify "$dump"
```

备份保存在 `/var/backups/otterbot-db`。`verify` 检查校验和，再将对象和数据恢复到断网的临时实例，
输出数据库版本和推送订阅数，不覆盖生产库。它不恢复角色、所有者、授权或服务配置。
单独保管这些配置和权限清单，将备份安全转存到异机。实际恢复时先在独立实例核对数据、授权和服务连接，
再切换入口；不要让两个实例同时写入同一数据卷。

### 数据库版本门禁

`/health/live` 仅表示进程存活。`/health/ready` 要求数据库可用且唯一的 Alembic 版本与镜像 head 完全一致。
不一致时保持入口关闭，核对目标数据库和镜像；不要手工改写版本标记或自动降级数据库。

`hunt_history`、`worlds`、`territories`、`monsters` 的写入和 TRUNCATE 在事务提交后触发通知。
写入角色需能执行 `pg_catalog.pg_notify`。这些事务不能做两阶段 PREPARE。每个 API 进程另需一个
会话级直连用于 `LISTEN otterbot_hunt` 和 `LISTEN otterbot_fate`，不能走事务级连接池。

### 宿主入口与流式通知

不要用开发 `frontend/Caddyfile` 替换宿主配置。保留既有站点、TLS、回调（共享模式旧域仍到已验收的外部桥）、
只读回环、原始路径防歧义、鉴权和其他分流。为 `/api/hunt` 和 `/api/fate` 两个分支配置同样的事件流规则。
**经过原有安全检查之后、各自普通查询及兜底拒绝之前**，在有序 `route` 中加入：

```caddyfile
@clockEvents expression `{http.request.method} == "GET" && {http.request.orig_uri}.matches("^/api/(hunt|fate)/events[?]world_id=[1-9][0-9]*(,[1-9][0-9]*){0,63}$")`
route @clockEvents {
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
不记录请求细节。保留 `X-Otter-Stream`、`X-Otter-Login` 请求头。登录后先收到 `ready`，
无需等到目标变化或连接结束；匿名、过期会话不得收到数据。按[时钟同步协议](setup.md#新版网站)验收增量。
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
  Compose 给 35 秒；断开的 SSE 由客户端重连并在 `ready` 后核对各服版本，必要时补查，不重放写入。
  记录服务名、镜像、head、静态版本和当前地址。下次反向发布只更新空闲蓝镜像，
  `prod up -d --no-deps --no-build --wait api`，按相同步骤切 `blue`，不要按默认服务名猜活动槽。

## 本地检查

本地用 `hatch run api-test:typecheck` 和 `hatch run api-test:test` 检查后端。
集成测试默认跳过；仅在独立测试库设置 `POSTGRES_HOST`、`POSTGRES_PORT`、
`POSTGRES_DB`、`POSTGRES_USER`、`POSTGRES_PASSWORD` 和 `OTTERBOT_TEST_POSTGRES=1` 后运行。

## 初始化

新版按[独立启动新版网站](#独立启动新版网站)迁移，不执行 Django 初始化，也不启动 Pika。
维护旧站时才查阅[历史容器、初始化与队列消费者](legacy/docker.md#初始化)。
