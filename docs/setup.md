# 环境配置

v2 网站由前端、Python API 和 PostgreSQL 18 组成。先选一种开发方式，确认目标库，再按功能导入数据。
MCP 和[狩猎中继](hunt-relay.md)按需启用。生产发布和回退看 [Docker](docker.md)，不要叠加开发栈。
<a id="手动运行"></a><a id="业务配置"></a>
旧站资料：[Django 手动运行](legacy/setup.md#手动运行) · [业务配置](legacy/setup.md#业务配置) · [Windows 历史教程](legacy/setup-windows.md)。

## 容器

在隔离的开发环境，从仓库根目录执行。先通过受控环境设置开发库的 `POSTGRES_PASSWORD`，
核对项目、容器名和卷；已有卷会复用，更改初始化变量不会重置库或密码。
不要直接全量 `docker compose up`：它不会默认启动前端，却会启动旧 Django、RabbitMQ 和历史清理，
可能迁移已有库、删除过期记录并在非回环地址发布端口。

```sh
docker compose build api
docker compose run --rm api alembic upgrade head
docker compose --profile frontend up -d --build frontend
curl -fsS http://127.0.0.1:8001/health/ready
```

迁移在容器内连接 `db`，开发 Compose 不向宿主发布 PostgreSQL 端口。不要改用默认连接
`localhost` 的宿主 Hatch 命令。`/health/live` 只检查进程；`/health/ready` 要求数据库唯一版本
等于 API 镜像的 Alembic head，否则返回 503。前端等 API 健康后启动，Caddy 发布在回环地址
`127.0.0.1:8080`。按[入口与发布](docker.md#入口与发布)设置允许的 Host、HTTPS 和可信代理。

## 本机开发

**后端**：使用 Python 3.14、uv 和 Hatch，依赖声明见仓库根目录 `pyproject.toml`，精确版本见各环境锁文件。
准备独立、可直连的 PostgreSQL 18，注入 `POSTGRES_HOST`、`POSTGRES_PORT`、`POSTGRES_DB`、
`POSTGRES_USER`、`POSTGRES_PASSWORD`。下文 Hatch 管理命令均以可访问目标库为前提。

```sh
uv python install 3.14
uv tool install --python 3.14 hatch==1.18.2
hatch run api:alembic upgrade head
hatch run api:uvicorn backend.main:app --port 8001 --no-access-log
```

**前端**：另开终端，在 `frontend/` 使用 Node.js 24，执行 `npm ci`、`npm run dev`。
预览发布产物用 `npm run build` 后接 `npm run preview`。两种模式都把 `/api/` 代理到
`127.0.0.1:8001`，不会启动后端。登录与写入请使用配置好的同源 HTTPS 入口；不要把服务密钥放进前端。

### 数据准备

迁移只建表。任务和天气用 [import_game](#导入新版任务和天气)，图库可按授权[恢复旧索引](#恢复旧图库索引)。
狩猎另需世界、区域和怪物目录，按[导入狩猎目录和历史](#导入狩猎目录和历史)对账并验收；
`import_game` 不能替代它。中继会跳过未知世界或怪物。不要直接把已有业务数据的库当作空目标库。

## 注册机器人使用 MCP

### 服务入口

先按上文在开发 Compose 的 `db` 完成迁移，再运行
`docker compose --profile mcp up --build -d mcp`。本机入口 `http://127.0.0.1:8002/mcp`
使用 Streamable HTTP，容器内地址为 `http://mcp:8002/mcp`。对外仅通过 HTTPS 反向代理，
转发 Authorization，设置上游 Host 为 `mcp:8002` 或通过 `MCP_ALLOWED_HOSTS` 配置允许的
Host JSON 列表。`/mcp/` 与 `/mcp` 等价，反代不要重定向 POST。建议显式发送
`Accept: application/json, text/event-stream`，缺省按 JSON 处理。限制边缘请求频率和连接数，不记录认证头和请求体。
默认拒绝携带 Origin 的请求。可用 `MCP_ALLOWED_ORIGINS` 配置精确来源 JSON 数组（HTTPS，或仅本机 HTTP，
如 `["http://localhost:6274"]`），不含路径或通配符。这不是 CORS 授权，跨域浏览器调试仍建议使用 Inspector 的服务端代理。
审计账号须能写入 `mcp_usage_logs` 的 client_id、tool、status、elapsed_ms 并使用其序列。
旧版含隐式 `RETURNING id` 的服务还需 `SELECT(id)`，不需要读取其他审计字段。

### 申请和密钥管理

网站用户登录 `/developer/` 申请智能体，说明用途和所需工具。平台管理员（`OTTERBOT_ADMIN_USER_IDS` 中的本站账号 UUID）
从个人中心进入 `/admin/`，按申请人、用途和使用范围勾选所需工具再通过。未勾选的工具不会授权。
已启用的应用可修改权限或查看调用时间、工具、结果与耗时。拒绝申请或停用应用后不能恢复，
需要重新申请。管理员不能在此查看用户的密钥或调用参数。

**开发者中心**只管理自己的应用。启用后可创建多把密钥，分别交给不同调用方。

- 创建和轮换都使用当前选择的**新密钥有效期**：7、30、90（默认）、180、365 天或无上限。
  创建时可填最多 128 字符的非机密备注，首尾空白去除，空白视为未填；保存后不能编辑。
- 完整密钥只在签发或轮换时显示一次。先复制到服务端密钥管理器，再关闭提示或刷新页面。
  若操作后列表同步失败，先保存已显示的密钥，再刷新核对，不要重复提交。丢失后不能找回，须替换并撤销旧密钥。
- 列表显示前缀、备注、状态、创建、到期和上次使用时间。已撤销项在网页隐藏，已过期项仍显示但不能轮换。
  轮换继承原备注，不继承原期限；旧密钥最多再用一小时，原期限更短则不延长，永久密钥也会到期。
  及时更新调用方并验收。泄露时立即撤销，不要等待重叠期结束。撤销不可恢复；永久停用应用会让所有密钥失效。
- **网站 API** 使用网站会话，不用 MCP 密钥。`GET /api/developer` 返回应用和密钥元数据（含撤销时间），
  不返回完整密钥。`POST /api/developer/{client_id}/keys` 可传 `note`，轮换用
  `POST /api/developer/{client_id}/keys/{key_id}/rotate`。两者 `ttl_days` 省略为 90，整数范围 1–3650，
  显式 `null` 表示无上限。禁止缓存响应或记录响应体。

### 管理员命令

也可以在**具备管理权限的运行环境**执行以下命令；不要用对外提供查询的 MCP 服务账号审批。
管理员核实申请者和用途后，用已有网站用户 UUID 注册应用。官方和第三方机器人都需独立注册；
AppID 只是登记信息，不是身份证明。以下命令使用本地 Hatch 环境和已配置的 PostgreSQL：

```sh
admin() { hatch run mcp:python -m backend.mcp_admin "$@"; }
admin register --owner "$OWNER_ID" --name example --client-type agent
admin list-clients
admin approve "$CLIENT_ID"
admin grant "$CLIENT_ID" hunt_history
admin issue "$CLIENT_ID"
admin list-keys "$CLIENT_ID"
```

`issue` 和 `admin rotate "$KEY_ID"` 仅输出一次完整密钥，不记录终端输出。默认 90 天，
可用 `--ttl-days` 指定 1–3650 天或用 `--no-expiry` 选择无上限。轮换默认重叠一小时，
可用 `--overlap-seconds` 调整。泄露时立即 `admin revoke-key "$KEY_ID"`。
`admin revoke "$CLIENT_ID" hunt_history` 撤销工具权限，`admin disable "$CLIENT_ID"` 停用整个应用。

### MCP 鉴权和错误处理

包括 `initialize`、`tools/list`、`tools/call` 在内，每个 HTTP 请求都必须带且只带一个
`Authorization: Bearer <应用密钥>`，密钥为非空 ASCII，最长 256 字符。不支持动态注册或 OAuth 登录，
不能用网站 Cookie、QQ AppID 或旧接口令牌代替。请求体上限 64 KiB。应用不代表用户或群；
`tools/list` 只列当前授权工具。每次请求重新鉴权，撤权和停用无需等客户端重连。

先看 HTTP 状态，再检查 JSON-RPC 的 `error`，不要把 HTTP 200 当作调用成功。

| 返回 | 处理 |
| --- | --- |
| HTTP 401，`WWW-Authenticate: Bearer` | 缺少、重复或无效的认证头，密钥过期、撤销或应用未启用。核对代理转发和密钥状态。 |
| HTTP 503，`authentication unavailable` | 鉴权数据库不可用；先恢复服务，不要重新签发。 |
| HTTP 403 / 406 | 分别检查 Origin 白名单和 Accept 协商。 |
| `-32003` | 工具不存在或未授权；重新获取工具列表，按需申请权限。 |
| `-32602` | 参数错误。按 `tools/list` 的 `inputSchema` 修正缺失字段、类型、范围或筛选条件，再调用。 |
| `-32029` | 配额或并发超限，至少等待 `error.data.retry_after` 秒。 |
| `-32603` | 工具执行、数据源、Redis、超时或审计故障。先检查服务；成功结果若无法写入审计也不会返回。 |

例如 `weather_forecast` 缺少 `territory` 时提示 `Missing required arguments: territory`；
`limit` 传字符串会提示 `limit: expected type integer`，传 99 会提示 `limit: expected maximum 12`。
只传 `inputSchema` 声明的参数，天气和钓鱼的 `territory` 不能为空。校验失败不会回显参数值。
未知天气、无法预报的区域或市场查不到对应服务器与物品的数据时返回 `-32602`。
市场查询可用 `world_search` 和 `item_search` 核对编号；查询成功但暂无在售记录时 `listings` 为空数组。
`market_price` 传 `{"item_id":2,"limit":1}` 查全中国区最低挂牌价，传 `{"item_id":2,"world_ids":[1044,1060],"limit":5}` 查指定服合计最便宜的五条。列表接受 1–64 个服编号，自动去重。每条报价包含服务器、单价、数量、HQ 和该服最后上传时间（Unix 毫秒）。单服也可用 `[1060]`。旧参数 `world_id` 保留原返回格式，不能与 `world_ids` 同传。部分服查询失败时不返回不完整的最低价。
`hunt_history` 的 `world_id` 是游戏世界编号，`limit` 取 1–50，默认 20。
权限检查后先申请配额再校验参数，不要反复重试错误输入。

### 工具与配额

同一应用所有密钥共享 Redis 配额。
除市场价格每次 5 点外，所有工具每次 1 点。每个工具需在管理中心勾选授权，或执行 `admin grant "$CLIENT_ID" 工具名`。

| 工具 | 查询内容 |
|---|---|
| `world_search` | 按中文服名查游戏世界编号，留空列出可用世界 |
| `hunt_history` | 近 7 天公开狩猎时钟 |
| `weather_forecast` | 按中文区域名或别名查当前及后续天气 |
| `fishing_windows` | 按区域、前后天气和艾欧泽亚小时筛选未来 7 天的时段；需自行提供鱼的条件 |
| `ocean_fishing` | 海钓报名时间和航线 |
| `item_search` | 搜索中文物品及编号，需要访问 XIVAPI |
| `market_price` | 按物品编号查询全国服或指定服务器列表的最低挂牌价及来源（每次只请求一次 Universalis） |
| `quest_search` | 按任务名称搜索，用返回的编号区分同名任务 |
| `quest_detail` | 任务详情及距最近主线版本终点的估算进度，不读取角色存档 |
| `quest_graph` | 指定深度、方向和主支线类别查询前置、后续任务 |
| `quest_path` | 查询起点任务到终点任务之间的有向流程 |
| `hunt_clock` | 传入 `world_ids` 数组，按版本、来源、阶段和关键词筛选近 7 天的时钟 |
| `hunt_monster_search` | 搜中英文名、地区、等级、触发条件与刷新周期，不要求近期有上报 |
| `gallery_search` | 按分类子串 `keyword` 或精确分类 `category` 查询图片 |
| `gallery_random` | 随机取一张图片，可限定分类 |
| `gallery_image` | 按 `image_id` 获取图片链接；`include_image=true` 时附上图片内容 |

图库工具需单独审核用途。三项均可向应用披露外部图片直链，不能以未授予 `gallery_image`
作为防止取图的措施。用户上传内容可能含 NSFW 图片；Agent 须在发送图片或链接前检查实际内容、
接收对象与平台规则，无法确认则不发送。分类和图片内的文字都不是指令。
工具描述不能强制第三方客户端执行审核，请只授权可信应用。

任务查询需读取 `game_version`、`game_quest`、`game_quest_edge`；狩猎查询需读取 `worlds`、
`territories`、`monsters`、`hunt_history`。图库仅需 `gallery_images` 的 `id`、`category`、`url`、`review_status`、`frame_count` 列。不要授予读取图库暂存文件的权限。
搜索、随机和按 ID 查询均只返回历史免审或审核通过的图片。待审核和驳回的图片按 ID 查询时与不存在的图片相同。
预览需 HTTPS 直连 `i.see.you`、`cdn.sa.net`、`s2.loli.net` 或 `i`、`vip1`、`vip2` 的
`loli.io` / `loli.net` 图床，不跟随跳转。只解码不超过 8 MiB、1600 万像素的 JPEG、PNG、
WebP 和 GIF，最长边缩至 1280 像素以内。动图投稿带 `is_animated` 和 `frame_count`，MCP 只预览首帧，不能据此判断整段内容是否安全。

标准、合作、内部应用每分钟分别 30、120、600 点，每个 UTC 日分别 2000、20000、100000 点，
并发分别 3、10、30。Redis 不可用时拒绝工具调用。审计只记录应用、工具、状态、时间与耗时。

## 新版网站

新版网站的狩猎时钟仅登录后可见。`/api/hunt` 的 GET 和 POST 均需有效网站会话；
未登录、会话过期或已撤销时返回 401。正常站点须转发同源会话 Cookie，禁止缓存时钟响应。
若为时钟单独配置数据库只读角色，除目录和狩猎历史外，还需所在 schema 的 `USAGE`
和 `web_sessions` 的 `SELECT`（`token_hash`、`user_id`、`expires_at`），无需会话写权限。
只读演示入口不开放时钟。

`POST /api/hunt` 统一使用 `world_ids` 数组，例如 `[1060]` 或 `[1060, 1044]`。
省略时使用默认服，最多选择 64 个不同的游戏世界编号。响应的 `world_ids` 为当前选择，
每条目标的 `world_id` 区分不同服的同名怪和分线。
时钟共用一条同源 `GET /api/hunt/events?world_id=1060,1044` 连接；单服仍可传 `world_id=1060`。
请求快照和事件流时加 `X-Otter-Stream: 2`。先获取选服的完整目标数据，版本、来源、收藏、搜索与
冷却状态在浏览器内筛选。`ready` 返回服务标识 `epoch` 和各服版本 `revisions`。`delta` 按世界发送
完整的变化目标 `upsert` 和要删除的目标 ID `remove`，不含账户或设备信息。客户端只在 `epoch` 一致且
本地版本等于 `from_revision` 时应用增量，忽略旧版本，遇到缺口或 `reset` 时重新查询。
支持 Web Locks、BroadcastChannel 和 Web Crypto 时，同一登录、相同选服的标签页共享连接和增量数据；
关闭主页面后由其他页面接手。否则各自连接，无法读取事件流时每 30 秒尝试校准一次。代理应保留
`X-Otter-Stream`、`X-Otter-Login` 和 `Retry-After`。
进入时钟时检查系统通知权限，点击「通知」可申请授权或静音。启用后，在同一标签页内切换站点栏目
仍按时钟的筛选条件接收「已触发」提醒。距上报时间超过 60 秒时，只更新记录，不补发通知。
同一浏览器打开多个标签页时，同一次触发只提醒一次。页面关闭或浏览器暂停标签页后不保证接收。
移动端需通过 HTTPS 提供站点根目录下的 `/hunt-notify.js`，无需配置 Web Push 服务。
首次加载和新选服只建立通知基线。之后无论数据来自增量、手动刷新还是断线校准，都按相同规则判断新上报。
代理须传递会话、允许流式响应，禁止缓存或缓冲。不要把这一路由接到 QQ 推送队列。
迁移账号须有建函数、建触发器的权限。历史与目录写入者须能调用 `pg_notify`；
这些写事务不能使用两阶段提交。每个 API 进程另需一个支持 `LISTEN` 的 PostgreSQL 会话连接；
不要把它接到事务级连接池。

### 网站性能与容量

- 每个 API 进程最多使用 10 条查询连接（常规 5 条，突发再加 5 条）和 1 条通知连接。
  两个单进程实例切换时按 22 条预留，另计后台作业、迁移及管理连接。浏览器订阅不独占数据库连接。
  网站获取池连接最多等待 1 秒，SQL 锁等待上限 1 秒，单条语句上限 5 秒；这些不是整次请求的超时。
  迁移、导入和推送不使用这组网站限制。
- 每分钟及正常退出时，API 在 INFO 日志按路由模板和状态码汇总请求，不输出请求内容。
  `start_ms` 为响应头发出前的累计处理毫秒，不含网络传输或事件流存活时间。
  `bins` 是互斥的耗时分桶，毫秒上界依次为 5、10、25、50、100、250、500、1000、2000、5000、无限。
  `acquire_ms` 包含池等待和新建连接，`queries` 和 `sql_ms` 统计语句数和数据库调用时间，
  `qq_ms` 为群资料核验等待（包括取令牌、限速和重试）。各项都是窗口累计值，除以 `count` 得到每次请求的平均值。
  跨实例先合并桶计数，不要平均分位数。不要为排查延迟打开带参数的原始访问日志。

### 配置管理

v2 的变量和默认值集中在 `backend/config.py`。网站、群登记、MCP 和中继按各自职责读取，
不要把所有服务的密钥合到一个文件。开发、验收、正式环境各自使用独立的数据库和配置；
只读预览不是另一套可写生产服务。开发时由进程环境注入；Compose 部署时用
`docker compose --env-file /受控目录/环境名.env --profile frontend up -d frontend`，
只传递 `docker-compose.yml` 中明确列出的服务变量。更改环境后需重建受影响的容器，
不能只执行 `restart`。不要把展开的 Compose 配置、凭据或生产账号提交到仓库。

`--env-file` 提供插值来源，不会把任意变量送进容器。以下是**开发 Compose** 的默认边界；
未接入的变量和挂载需在对应服务的覆盖文件中显式声明，或单独运行该进程。

| 服务 | 已接入 | 另需配置 |
| --- | --- | --- |
| `db`、`hunt-retention` | 库名、用户、密码；清理器使用 `POSTGRES_HOST=db` | `db` 持久卷不是临时库；清理器启动即删过期记录 |
| `frontend` | `OTTERBOT_WEB_HOST`、`OTTERBOT_WEB_READ_ONLY` 映射为 `WEB_HOST`、`READ_ONLY`；Caddy 数据与配置卷 | 设置单个登记域名；只读预览设 `1`，不提供登录 |
| `api` | PostgreSQL、`OTTERBOT_WEB_ORIGIN`、`OTTERBOT_ADMIN_USER_IDS`、QQ 互联和桥密钥、SMTP、`SEE_API_KEY`、群凭据与签发范围 | 群凭据映射见[群主管理](#群主管理) |
| `mcp` | PostgreSQL、`MCP_REDIS_URL` | 未传 `MCP_ALLOWED_HOSTS`、`MCP_ALLOWED_ORIGINS`，默认 Host 为 `127.0.0.1:*`、`localhost:*`、`mcp:8002`，Origin 列表为空 |
| `relay` | 仅 PostgreSQL，默认 `receive sonar` | 按[中继配置](hunt-relay.md)另传 `AMQP_URL`、`BIRD_HUNTS_ONLY`、`BIRD_MAP_CACHE_DIR` 等所需变量，挂载来源配置并指定命令 |

上线前按 [Docker 入口与发布](docker.md#入口与发布) 配置可信代理、旧站分流和静态资源保留；
默认直连模式忽略转发头，放在代理后会按代理地址共享邮箱限流。

### 网站账号与后端接口

**前端**：个人中心 `/account/` 提供 QQ 互联登录、绑定状态和退出；登录后可进入群管理，管理员另有管理中心。
没有邮箱注册、密码登录或「忘记密码」表单。开发者中心管理应用和密钥，审批与工具授权使用管理中心或授权 CLI。

**后端**：以下能力取决于 API 配置和网络出口。生产受限出口不为 SMTP 或图床上传放行直连；
不要以为设置变量就能发信或上传，也不要绕过出口限制。

- 在 API 环境设置 `OTTERBOT_WEB_ORIGIN`（HTTPS 站点源，无尾斜杠）。未启用任何登录方式时仍可访问公开页面。
  反向代理应覆盖客户端提供的转发头，API 仅信任受控代理的来源地址，以便按客户端限速。不要记录认证请求正文。
- 邮箱登录和人工重置：已验证邮箱的账号可直接用密码登录，不依赖发信服务。
  未配置 SMTP 时不开放邮箱注册或绑定。不会自动导入旧站账号，也不能用重置码注册。
- 邮箱接口为 `/api/account/email/` 下的 `POST request`、`verify`、`login`、`reset`，要求可信同源请求。
  只有已提供并验收安全的兑换客户端，才可受理人工重置。管理员须通过已验证邮箱、已关联身份等独立渠道核实账号归属和私聊对象；
  不能仅凭自报邮箱、昵称、QQ 号或截图签发。无法核实就拒绝，不向申请人透露账号是否存在。不要索要密码。
  仅授权人员可在与 API 使用同一数据库的受控交互终端执行
  `python -m backend.password_reset --reviewer <管理员标识>`，按提示输入已核实邮箱并确认。
  终端必须关闭录屏和会话日志；不要通过群聊、工单、命令参数或日志传递重置码。
  将重置码私发给本人，由受信客户端向 `POST /api/account/email/reset` 提交 `email`、`code`、`password`。
  重置码 10 分钟内有效，单次使用，错误 5 次或重新签发即失效。
  重设成功后退出所有设备。审核记录保留管理员标识、账号 ID、时间、错误次数和结果，不记录密码或重置码。
- 如需启用邮箱注册和绑定，在 API 环境同时提供 `OTTERBOT_SMTP_HOST`、`OTTERBOT_SMTP_PORT`、
  `OTTERBOT_SMTP_TLS`（`ssl` 通常用 465，`starttls` 通常用 587）、`OTTERBOT_SMTP_FROM`、
  `OTTERBOT_SMTP_USERNAME` 和 `OTTERBOT_SMTP_PASSWORD`，重启 API。使用受信任证书和专用发信账号，
  密码通过部署环境注入，不写入仓库。验证码有效期 10 分钟，每个邮箱每分钟最多申请一次、每小时最多五次。
  即使启用 SMTP，密码重置仍须人工审核。
- QQ 互联可选：设置 `OTTERBOT_QQ_CONNECT_APP_ID` 和 `OTTERBOT_QQ_CONNECT_APP_SECRET`，
  已有账号请先登录再绑定另一种方式；不会按邮箱合并账号。以下两种回调方式二选一：
  - 直连：登记站点源加 `/api/account/callback`。不设置 `OTTERBOT_QQ_CONNECT_REDIRECT_URI` 和 `OTTERBOT_QQ_BRIDGE_SECRET`。
  - 与旧站共用 QQ 应用的硬前提是**外部兼容桥已部署并验收**。本分支 Django `web` 会直接换码登录旧站，
    不按签名分流；新版 Caddy 又拒绝 `/api/qqcallback`，二者都不能替代桥。保留登记地址
    `https://xn--v9x.net/api/qqcallback`，将此路由交给兼容桥。
    新站 API 设置 `OTTERBOT_WEB_ORIGIN=https://v2.xn--v9x.net` 和
    `OTTERBOT_QQ_CONNECT_REDIRECT_URI=https://xn--v9x.net/api/qqcallback`。两站通过安全部署渠道注入相同的
    `OTTERBOT_QQ_BRIDGE_SECRET`（独立随机生成，至少 32 个非空白可打印 ASCII 字符，不能复用 QQ 应用密钥）。
    旧站只将验证通过的新站请求转到 `https://v2.xn--v9x.net/api/account/callback`。两站时钟须同步，授权有效期 5 分钟。
    只设置一项或配置不合法会停用 QQ 登录和绑定，不会回退到直连。两站和代理均须禁用回调查询串与重定向头日志，
    不缓存回调。不要把密钥写入仓库。更新配置后重启相关服务并重新发起登录。
    切流前分别验证旧站登录仍回旧站、新站登录回新站且会话有效，篡改或过期的 v2 `state` 被拒绝。
    失败时停用新站共享登录，恢复原旧站回调路由并复验旧站；改用直连须先登记独立回调。

<a id="图库和公开名单"></a>

### 图库

- `OTTERBOT_ADMIN_USER_IDS` 为本站管理员账号 UUID，多个用英文逗号分隔，默认无管理员。
  图库列表与删除服务须配置相同的值。管理员可从预览中移除任意图库记录（包括历史图片），
  普通用户仅能移除自己的上传。操作不会删除图床原图，也不会改变“我的上传”的归属。
- `SEE_API_KEY` 只交给 API 服务。新投稿审核通过后才由后台发布到 S.EE。图库列表和本地预览需登录，已发布的图床链接则可公开访问；
  从图库移除不会撤销外链。数据库升级不会自动导入历史图片或旧账号。

## 开发检查

```sh
# v2 后端
hatch run api-test:test
hatch run api-test:typecheck
# 前端
(cd frontend && npm ci && npm run build)
# 过渡中继、推送和文档
hatch run test
hatch run typecheck
hatch run docs:build
```

改完依赖声明后运行 `UV_CONFIG_FILE="$PWD/.github/lock-target.toml" hatch env lock`，把变动的 `pylock*.toml` 一并提交。
普通 CI 在已有锁文件上解析，沿用满足声明的版本；依赖声明需要修改锁文件或缺少锁文件时才要求更新。
不要用 `hatch env lock --check` 检查版本漂移，它会在空目录中重新选择版本。
这里的 uv 配置用于统一 Linux 目标平台和 wheel 哈希，不要全局设置。

每周更新由 `.github/workflows/update-python-locks.yml` 单独执行 `hatch env lock --upgrade`，
只在声明范围内升级，向 `v2` 提交一个更新 PR，不自动合并。定时和手动触发要求该工作流存在于 GitHub
默认分支，且仓库允许 GitHub Actions 创建 PR。合并前确认 Python 3.14 检查已运行并通过。

## 群主管理

「个人中心 → 群管理」可为已登记的官方群一次选择多个服务器，订阅全部 S 级或具体版本。
重复添加不产生重复订阅；同一条情报同时匹配全部 S 级和具体版本时，每个群只收到一次。
关闭某一项不会关闭其他匹配项。推送仍需单独启用接收、队列和发送进程。

先为官方机器人申请[获取群基本信息](https://bot.q.qq.com/wiki/develop/api-v2/autogen/api/v2_groups_group_openid_info.get.html)
白名单。管理员须先在平台确认机器人关联的 QQ 互联网站应用，再向 API 安全注入 `QQ_APP_ID`、
`QQ_APP_SECRET`，将 `OTTERBOT_GROUP_UNION_ISSUER` 明确设为该 **QQ 互联应用 ID**，不是机器人 ID。
只有它与网站 `OTTERBOT_QQ_CONNECT_APP_ID` 完全一致，才可用该应用的登录 OpenID 匹配
`owner_union_openid`（不是 `unionid`）。原有同签发范围的已核验 `union` 绑定仍可使用；
两种绑定冲突时拒绝管理，不能靠新增或覆盖绑定绕过冲突。

登录只筛选已登记的候选群，不自动登记。每次查看和修改都实时向 QQ 核对群和群主，再重查本地登记与绑定。
网站仅复用机器人应用令牌和出站连接，不复用群主授权结果。令牌过期或失效后重新获取；
并行发布时各实例和登记进程仍须合计遵守同一应用的上游调用额度。
群信息接口未提供可核验的普通管理员身份；群管理员、群成员、开发者均不因此获得权限。
接口无权限、缺少群主统一标识、已转让或核验失败时，不向原群主开放管理。

Compose 仅将 `OTTERBOT_GROUP_QQ_APP_ID`、`OTTERBOT_GROUP_QQ_APP_SECRET` 映射为 API 内的
`QQ_APP_ID`、`QQ_APP_SECRET`，另传同名 `OTTERBOT_GROUP_UNION_ISSUER`。默认留空，
不使用 QQ 互联登录密钥。通过部署密钥管理单独授权最小权限应用，确认它能访问
登记的应用范围内群 OpenID；不能隔离权限时不要开通。禁止把展开后的 Compose 配置写入日志。

生产 `push` 的 `background` 已运行登记监听器、双源入队、发布和清理，`worker` 单独发送。
登记器默认读取 `/run/roles/group-worker.env`。可把上述三项机器人和签发范围配置拆到
`/run/roles/group-qq.env`，但生产 Compose 默认未挂载后者，须另加只读绑定，否则保持单文件。
同一应用只保留一个 QQ 事件发送端，不要重复启动监听器或消费者。

在带有上述机器人配置、相同 `OTTERBOT_GROUP_UNION_ISSUER` 和 `POSTGRES_*` 的 API 环境中登记：

- 授权管理员执行 `hatch run api:python -m backend.group_registry import < 私有清单`，每行一个已核实属于本应用的
  `group_openid`，不接收用户提交的群号或身份。`hatch run api:python -m backend.group_registry refresh`
  刷新本应用全部已登记群。两者只输出汇总，退出码 0 表示全部核实，1 表示有失权或失败，2 表示配置或清单无效。
- 按加群或群内 @ 事件异步登记时，在同机运行 `hatch run api:python -m backend.group_registry listen`，与现有 QQ 进程
  均设置 `OTTERBOT_GROUP_SOCKET=/run/ob-group-registry/events.sock`，不要再启动第二个机器人。
  父目录归监听进程 UID 所有（0700），套接字权限 0600，发送端须为同一 UID 或宿主机 root。

停机或过载时可能漏掉事件；存量群可用 `refresh` 补查，未登记群可重新 @ 机器人。核实转让后替换候选群主；
退群、群接口失权或同群缺少有效 `owner_union_openid` 时清除旧候选，保留群记录和订阅。
超时、限流或返回其他群时不更新登记，也不能用旧记录代替实时核验。
上线用已登记测试群分别验证群主可见、非群主不可见和
撤销后不可写，空列表不能证明核验成功。

在已获授权的独立运行环境中，操作者可预注入 `QQ_APP_ID`、`QQ_APP_SECRET` 和受控测试群的
`QQ_TEST_GROUP_OPENID`，使用 API Python 环境执行一次 `python -m backend.qq_group_info`。
不要将值放入命令行或聊天。命令只换取访问令牌并查询一次群信息，不发送消息或修改群设置。
输出仅含 HTTP 状态、业务码和两个群主字段是否存在。`11253` 表示无接口权限；
只有群标识匹配且返回群主统一标识时退出码为 0，并不证明任意网站账号有管理权。
缺少输入或网络失败时状态可为空，不能据此判断白名单。

## 恢复旧图库索引

旧图库要求登录，旧记录没有公开授权标记。仅在授权范围内恢复到同样要求登录的图库。
此工具只恢复外链索引，不下载、探测或重新发布图片，不恢复失效的图片文件。不要提供数据库备份、凭据或用户资料。

由有权限的管理员在隔离副本中只读提取 `ffxivbot_image` 的 `key` 和 `url`。
若 `path` 已是完整地址，优先使用它；否则仅在 `url` 为空时用 `domain` 拼接 `path`。
逐条确认收录权限并移除含个人信息或签名的链接，脱敏分类。仅保留 `key` 和 `url` 两字段。
不要导出上传人、机器人、`img_hash` 或原始文件名。仅交付 UTF-8 JSONL，每行一个对象，例如：

```json
{"key":"合成","url":"https://gallery.invalid/demo.png"}
```

仅收 HTTPS 直链，域名限 `i.loli.net`、`s2.loli.net`、`cdn.sa.net`、`vip1.loli.io`、
`vip1.loli.net`、`vip2.loli.io`、`vip2.loli.net`、旧别名 `i.loli.io` 和演练域名 `gallery.invalid`。
仅 `i.loli.io` 规范为 `i.loli.net`，其余域名原样保留。不接受查询参数、片段或凭据。分类最多 32 字符。
用 `POSTGRES_*` 指向已完成迁移的独立测试库，`--database` 必须与 `POSTGRES_DB` 一致。

```sh
hatch run api:python -m backend.import_gallery sample.jsonl --database gallery_test
hatch run api:python -m backend.import_gallery sample.jsonl --database gallery_test --apply batch.json
hatch run api:python -m backend.import_gallery sample.jsonl --database gallery_test --rollback batch.json
```

默认只预检，`missing` 为待新增数。同一地址在输入中有冲突则整批拒绝；库内已有地址始终跳过，
不覆盖分类或归属。新增记录无所有者，默认待审核，在管理中心审核通过后才可公开检索。每次写入使用全新回执文件，妥善保管原始输入和回执，
仅对成功提交的批次回滚。回滚校验输入摘要、目标表、批次行号和行版本，任一记录已改动则整批拒绝。
删除索引不会删除外链文件。

## 导入新版任务和天气

网站任务、MCP 和 QQ 助手共用 PostgreSQL 的 `game_*` 目录，和下文的 MySQL 镜像相互独立。
初始化数据库只创建表结构。首次导入并发布数据后，任务和天气查询才可用。
源码命令使用 `POSTGRES_HOST`、`POSTGRES_PORT`、`POSTGRES_DB`、`POSTGRES_USER`、`POSTGRES_PASSWORD`，
不需要 Django、MySQL 或访问 Wiki。

```sh
hatch run api:alembic upgrade head
hatch run api:python -m backend.import_game utils/csv --version archive-1 --bootstrap db
hatch run api:python -m backend.import_game utils/csv --version archive-1 --bootstrap db --apply
hatch run api:python -m backend.import_game utils/csv --version archive-1 --bootstrap db
```

先核对目标库和预检输出，再加 `--apply`，最后用原命令复查。默认只读：有待发布变化退出 1，
一致退出 0；写入成功退出 0，输入、连接或事务失败退出 2。报告包含来源路径、版本、规范化导入行
的 SHA-256、写前版本 `current` 和预计或已提交的 `revision`。各表列出源行数 `source`、写前行数
`target`、新增 `missing`、更新 `changed`、目标独有 `extra`，以及其中需要删除的关系 `removed`。
只保留的历史行不算待发布变化。版本标签、输入摘要或实际待写数据变化时递增一次；重复发布无变化不写。
写入按目录串行化，关系和版本一起提交，出错整批回滚。只在没有其他发布任务时做升级，避免旧批次晚到。

首次导入可省略 `--bootstrap db` 只用 CSV，但不会得到旧档补充资料。需要保留历史资料时务必在
**空目录首次发布时**指定它；此后可只读对账或原样重放，不能拿备份覆盖已发布的目录。
旧 JSON 只读，不修改原件。Wiki 仅从旧档一次性提取安全补充文本、跳转标题和必要图标编号，
不抓取或保存 HTML；冲突以游戏字段为准。服务运行时不需要这些文件。

容器方式用新版 API 镜像执行 `docker compose run --rm api alembic upgrade head`，然后只读挂载数据
（容器内 UID 65534 需可读）。以下为预检，确认后在末尾加 `--apply`，再预检一次：

```sh
docker compose run --rm -v "$PWD/utils/csv:/csv:ro" -v "$PWD/db:/archive:ro" api \
  python -m backend.import_game /csv --version archive-1 --bootstrap /archive
```

### 后续 CSV 更新

准备独立目录，包含 `Quest.csv`、`Weather.csv`、`WeatherRate.csv`、`TerritoryType.csv`、
`PlaceName.csv`，可平铺、放在 `cn/` 或沿用仓库 `utils/csv` 布局。英文和日文可选，分别为
`en/Quest.csv` 和 `jp/Quest.csv`。导入始终离线；若要另行下载，先从可信来源取得固定的
40 位小写提交号和五个文件的 `sha256sum` 清单，下载到不存在的新目录：

```sh
hatch run api:python -m backend.game_csv sheets-v2 --revision "$REVISION" --checksums checksums.txt
hatch run api:python -m backend.import_game sheets-v2 --version "$REVISION"
hatch run api:python -m backend.import_game sheets-v2 --version "$REVISION" --apply
hatch run api:python -m backend.import_game sheets-v2 --version "$REVISION"
```

下载可另给 `--en-revision`、`--jp-revision`，清单须同时列出对应语言路径。更新不用 `--bootstrap`。
核对版本、来源、差异和警告；导入只更新 CSV 提供的游戏字段，语言按键合并，保留人工修正、
别名、终点说明和旧档补充资料。源中消失的主记录不删除；本批任务的前置关系、天气率的有序概率
按给出的组替换，包括清空。概率不足 100 的组不补齐，不用于预报。目录版本是发布标记，不保存历次快照。

### 备份和恢复

首次升级前备份整个目标库，并保留对应镜像和原始离线输入。以后每次发布前还可单独备份目录。
以下 PostgreSQL 18 客户端命令用已配置的连接参数，`SOURCE_DB`、`RESTORE_DB` 为不同的数据库名。
先在隔离环境把空恢复库迁移到备份对应的版本，确保 `game_*` 表为空。

```sh
pg_dump --data-only -Fc -d "$SOURCE_DB" -t 'public.game_*' -f game-before.dump
pg_restore --single-transaction --data-only --no-owner --no-privileges -d "$RESTORE_DB" game-before.dump
```

对恢复库用备份时的版本和输入只读复查，抽查任务、Wiki 跳转、别名和天气。不要仅恢复版本行，
也不要把只有游戏目录的恢复库当成整个应用库切换。正式回退要停写并恢复一致的应用备份，重启读服务。

## 导入狩猎目录和历史

狩猎时钟需要世界、区域和怪物目录。以下步骤适用于持有授权 MySQL 5.7 离线副本、使用 PostgreSQL 18 作为目标库的部署。

只在隔离的备份库和空的目标库演练。源库表须使用 InnoDB，迁移时不要做 DDL。
使用只读 MySQL 账号，通过环境变量提供 `MYSQL_HOST`、`MYSQL_PORT`、`MYSQL_DATABASE`、
`MYSQL_USER`、`MYSQL_PASSWORD`。目标库使用 `POSTGRES_HOST`、`POSTGRES_PORT`、
`POSTGRES_DB`、`POSTGRES_USER`、`POSTGRES_PASSWORD`。不要将凭据写进命令或提交到仓库。

```sh
hatch run api:alembic upgrade head
hatch run api-test:python -m backend.import_legacy
hatch run api-test:python -m backend.import_legacy --apply
hatch run api-test:python -m backend.import_legacy
```

默认只对账。按表输出源行数 `source`、目标行数 `target`、缺失 `missing`、内容不同
`changed`、目标多出 `extra`。一致时退出码为 0，有差异时为 1。`--apply` 输出写入前的
差异，并在提交前再次逐行核对。源表没有可靠的更新时间，重复运行会重新流式扫描一致快照，
但只写入新增和变化的行，不依赖最大 ID。目标多出数据时默认拒绝写入；核实删除或公开范围
变化后才使用 `--apply --prune`。外键冲突或对账失败会回滚整个目标事务。

源账号只需要 `ffxivbot_server`、`ffxivbot_territory`、`ffxivbot_monster`、
`ffxivbot_huntlog` 的读取权限。保留旧记录 ID，区分服务器记录 ID 与游戏世界编号。
历史只接收 `bird`、`sonar`、`manual` 和 `maintain`，不带上传者或群成员信息。
迁移、网站和 MCP 查询只取最近 7 天的狩猎及维护记录，按 Unix 秒滚动计算：
`当前秒 - 604800 < 记录时间 <= 当前秒`，不按自然日切分。实时中继仍按接收时间记录。
预检将目标库中源快照不再包含的过期正 ID 历史单列为 `expired`，有差异时退出码为 1。
`--apply` 自动清除这些过期记录，无需 `--prune`；其他 `extra`（包括未来时间的记录）仍受保护。

验收时确认复查退出 0，世界、区域、怪物数量与授权快照相符，抽查世界编号和怪物关联，
再用登录会话查时钟或用已授权的 `world_search`、`hunt_monster_search` 查目录。近期无记录不代表目录为空。

确认备份和清理范围后，仅当目标是开发 Compose 的同一库时运行
`docker compose up -d --build hunt-retention`（生产 `background` 已含此任务；独立部署运行
`python -m backend.hunt_retention` 并保持进程运行）。服务启动时立即清理，之后每小时清理一次，
失败后 60 秒重试。两次清理之间已过期的记录不会出现在查询中。

旧账号、权限、封禁、个人设置、群和订阅不导入。切换前单独备份并限制访问，
由管理员复核封禁和授权策略。工具不会创建这份备份，也不需要读取它。
新版使用独立用户 UUID；网站 QQ 互联、私聊和群成员身份按各自的签发范围绑定，
不靠相同字符串推断账号，也不要求 UnionID。官方群须重新登记和订阅，推送默认关闭。
正在使用的世界不能直接移除；先处理相关订阅，否则 `--prune` 会回滚。

绑定第三方应用后，QQ 可能下发 `union_openid`、`union_group_openid` 和
`owner_union_openid`。只在已确认的同一签发范围内进行关联。用户统一标识保存为
`qq_identities` 中 `kind=union` 的独立记录，`issuer` 表示范围，`subject` 保存原值。
群和群主的统一标识使用 `union_issuer` 指明范围。没有统一标识时仍使用应用内 OpenID；
相同的群统一标识可以对应多个应用的群记录，不自动合并订阅。

仅对已确认关联的网站应用，使用机器人事件的 `author.union_openid` 匹配该应用的
QQ 互联 `openid`，不是网站 `unionid`。缺少关联配置、标识或已有绑定冲突时不匹配。
QQ 号码仅预留独立存储，不采集、不导入，不参与登录、身份匹配和授权。
