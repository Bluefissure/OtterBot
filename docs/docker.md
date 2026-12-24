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
只读入口直接拒绝 `/api/hunt` 的 GET 和 POST，也不放行 `/api/hunt/events`，不能用于登录后的狩猎时钟联调。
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
@mcp path /mcp /mcp/
handle @mcp {
    rewrite * /mcp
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
  保持旧端唯一事件发送路径；停机期间数据报可能丢失，不要另启消费者。
- 网段参数为互不重叠的私网 IPv4 前三段。WEB 和 MCP 各预留首个 /28，GROUP 和 PUSH 分别预留前两个和前七个 /28。
  API 只监听 `WEB_NET.5:8001`（蓝）
  或 `WEB_NET.6:8001`（可选绿，各自独占地址），
  仅信任 `WEB_NET.1`。宿主必须隔离非受信进程，确认 Caddy 来源确为该网关，覆盖来访转发头；
  按原站点保留旧回调和受保护路由，核对登录门禁、图库 GET 与写操作的分流，禁止匿名回退。
- `egress` 仅连接九个内部目的网和独立外联网，不接数据库。`GROUP_NET` 下 `.2/.6`（蓝/绿）经 `.4` 到
  `graph.qq.com`；`.18/.22`（蓝/绿）及 `.19`（登记）经 `.21` 到 `api.bot.qq.com`。
  `PUSH_NET` 下仅发送器经 `.3/.20/.37/.54/.71` 分别到 `bots.qq.com`、`api.sgroup.qq.com`、
  `api.ffxivsonar.com`、`bluefissure.cn`、`nest.garlandtools.cn`。每条路只接受指定源。共享服务重启会同时中断所有出口。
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
若 QQ 授权由独立服务管理，可将三项 QQ 配置单独只读挂载为 `/run/roles/group-qq.env`，
属主、属组、权限与 `group-worker.env` 相同。此时 `group-worker.env` 仅提供数据库配置，不允许重复覆盖。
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
| `api` | PG 客户端（网站）、`OTTERBOT_WEB_ORIGIN`、`OTTERBOT_QQ_CONNECT_APP_ID`、`OTTERBOT_QQ_CONNECT_APP_SECRET`、`OTTERBOT_QQ_CONNECT_REDIRECT_URI`、`OTTERBOT_QQ_BRIDGE_SECRET`（与宿主旧站桥配对）、下行群应用三项；按需 `OTTERBOT_ADMIN_USER_IDS` |
| `mcp` | 独立 PG 客户端、`MCP_REDIS_URL`（主机 `redis`，使用现有 MCP 缓存卷）、`MCP_ALLOWED_HOSTS`，可选 `MCP_ALLOWED_ORIGINS`；宿主 Caddy 将 `/mcp`、`/mcp/` 内部重写为 `/mcp` 转至 `MCP_NET.5:8002`，设置 Host `mcp:8002`，不转发 Cookie |
| `group-worker` | PG 客户端（仅登记所需列和序列）、`QQ_APP_ID`、`QQ_APP_SECRET`、`OTTERBOT_GROUP_UNION_ISSUER`；不授予登录桥密钥 |
| `hunt-retention` | PG 客户端（过期清理） |
| `bird` | PG 客户端（Bird 历史及 outbox 入队）；另将 MQTT 配置 `bird.json` 单文件只读挂到 `/run/bird/config.json`，仅授权容器 UID 65534 读取 |
| `sonar` | PG 客户端（Sonar 历史及 outbox 入队）；生产编排使用默认 WSS 地址 |
| `publisher` | PG 客户端（读待发 ID、记发布）、`AMQP_URL`（专用 vhost、发布角色，主机 `pushmq`） |
| `worker` | PG 客户端（订阅、投递认领）、独立 `AMQP_URL`（消费及重试、死信发布）、`QQ_APP_ID`、`QQ_APP_SECRET`、`QBOT_RELAY_URL`（获准的 HTTPS 图片中继）、`QBOT_RELAY_TOKEN`、`WATERMARK` |

代理不接收凭据。水位是[推送切换前记录的 outbox ID](hunt-relay.md)，首次启用前核准并持久保存；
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
4. `push` 同时控制群登记、清理和推送。核查旧接收器、发布、消费者、登记和清理都已停，确认水位、
   积压年龄、在途、死信、未确认投递与出口。授权后先 `prod --profile push up -d --no-build worker`，
   确认唯一消费者和五条推送出口就绪，再 `prod --profile push up -d --no-build background`。
   检查登记套接字、清理日志、双源订阅、入队、发布确认及去重。`background` 健康仅代表五个进程均存活至少两秒。
5. 宿主重启后先复核存储、目录、基础服务和入口。日志使用 `local`（每容器 5 × 10 MiB）。`background`
   不自动重启；两个接收器自行退避，进程退出后整组标记不健康，其他任务继续。排除拒绝原因后人工重启整组；
   群登记、清理和发布进程退出时按 1–60 秒退避重启。独立消费容器仅异常退出时最多自动重试三次，宿主重启后
   重新执行推送审批检查。结果未知不重发。回退先停推送与写入，切回兼容入口，确认无双写再恢复原单例；
   不删卷、不降级数据库、不批量重放。

### 网站管理中心

宿主反代需将 `/admin/` 和 `/admin` 加入 v2 网站页面列表，`/api/admin/*` 与其他私有 API
一样仅走正常网站入口，不列入只读白名单。勿改旧站同名路径。在网站服务配置
`OTTERBOT_ADMIN_USER_IDS`（逗号分隔的本站账号 UUID）；未配置时不授予任何账号管理权限。

分权部署时，除原网站权限外，网站数据库角色需能读取 `mcp_clients` 的申请及状态字段，
更新 `status, approved_at, updated_at`，读取 `mcp_usage_logs`，并对 `mcp_permissions`
拥有 SELECT、INSERT、DELETE 和 UPDATE(tool)（用于行锁）。不要给 MCP 查询进程这些管理权限。
在开放入口前用隔离申请验证审核、撤权和普通账号拒绝访问。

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

不要用开发 `frontend/Caddyfile` 替换宿主配置。保留既有站点、TLS、登录桥（仍指向 v1）、回调、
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
   必要时只重建这两个代理，不得绕过出口。每槽一个进程，按默认值两槽为数据库预留至少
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
