# 环境配置

当前开发版本使用 Python 3.14、Hatch 和 uv。依赖范围在 [`pyproject.toml`](https://github.com/Bluefissure/OtterBot/blob/build/hatch/pyproject.toml)，精确版本在锁文件里。不要再安装已删除的 `requirements.txt`。

旧 Wiki 里的宝塔、LNMP 和 Python 3.9 步骤已停用。[Windows 历史教程](setup-windows.md) 只作对照。

## 注册机器人使用 MCP

先迁移 PostgreSQL（`hatch run api:alembic upgrade head`），再运行
`docker compose --profile mcp up --build -d mcp`。本机入口 `http://127.0.0.1:8002/mcp`
使用 Streamable HTTP，容器内地址为 `http://mcp:8002/mcp`。对外仅通过 HTTPS 反向代理，
转发 Authorization，设置上游 Host 为 `mcp:8002` 或通过 `MCP_ALLOWED_HOSTS` 配置允许的
Host JSON 列表。限制边缘请求频率和连接数，不记录认证头和请求体。不接受浏览器跨域调用。

管理员核实申请者和用途后，用已有网站用户 UUID 注册应用。官方和第三方机器人都需独立注册；
AppID 只是登记信息，不是身份证明。以下命令使用本地 Hatch 环境和已配置的 PostgreSQL：

```sh
admin() { hatch run mcp:python -m backend.mcp_admin "$@"; }
admin register --owner "$OWNER_ID" --name example --client-type third_party
admin list-clients
admin approve "$CLIENT_ID"
admin grant "$CLIENT_ID" hunt_history
admin issue "$CLIENT_ID"
admin list-keys "$CLIENT_ID"
```

签发和轮换只返回一次密钥，直接交付给应用的密钥管理器，不要记录输出。默认有效期 90 天。
`admin rotate "$KEY_ID"` 允许新旧密钥重叠一小时；泄露时立即 `admin revoke-key "$KEY_ID"`。
`admin revoke "$CLIENT_ID" hunt_history` 撤销工具权限，`admin disable "$CLIENT_ID"` 停用整个应用。

每个请求都带 `Authorization: Bearer <应用密钥>`，不支持动态注册或 OAuth 登录。
`hunt_history` 使用游戏世界编号 `world_id`，`limit` 取 1–50，默认 20。授权只覆盖公开查询，
不代表用户或群。无效密钥返回 HTTP 401；未授权工具返回 MCP -32003，超额返回 -32029
和 `retry_after` 秒数。同一应用所有密钥共享 Redis 配额。
除市场价格每次 5 点外，所有工具每次 1 点。升级到 0007 不会自动扩权，
需分别 `admin grant "$CLIENT_ID" 工具名`。降级到 0006 会删除新增工具的授权。

| 工具 | 查询内容 |
|---|---|
| `world_search` | 按中文服名查游戏世界编号，留空列出可用世界 |
| `hunt_history` | 近 14 天公开狩猎时钟 |
| `weather_forecast` | 按中文区域名或别名查当前及后续天气 |
| `fishing_windows` | 按区域、前后天气和艾欧泽亚小时筛选未来 7 天的时段；需自行提供鱼的条件 |
| `ocean_fishing` | 海钓报名时间和航线 |
| `item_search` | 搜索中文物品及编号，需要访问 XIVAPI |
| `market_price` | 按世界和物品编号获取 Universalis 挂牌价及数据更新时间 |

标准、合作、内部应用每分钟分别 30、120、600 点，每个 UTC 日分别 2000、20000、100000 点，
并发分别 3、10、30。Redis 不可用时拒绝工具调用。审计只记录应用、工具、状态、时间与耗时。

## Pydantic AI 游戏助手

单独使用 `agent` 环境。`AGENT_PROVIDER` 可选 `openai`（默认，支持兼容接口）和
`anthropic`，通过 `AGENT_MODEL` 选择模型，`AGENT_BASE_URL` 可覆盖供应商地址。
独立注入 `AGENT_API_KEY` 和 `AGENT_MCP_KEY`，后者为已审核应用的密钥，按需授权上述工具。
`AGENT_MCP_URL` 默认 `http://127.0.0.1:8002/mcp`；跨主机务必使用可信 HTTPS 地址。
`AGENT_REDIS_URL` 指向会话库。应用、群和用户共同隔离上下文，私聊不复用群聊；
最近 4 轮可见问答在 Redis 保留 30 分钟。不把路由标识作为提示词发送给模型。
用户文本和工具结果会发给所选模型供应商，部署前确认其数据政策。

默认每轮最多 5 次模型请求、10 次工具调用、16000 个累计 token、40 秒。
可用 `AGENT_REQUESTS`、`AGENT_TOOL_CALLS`、`AGENT_TOKENS`、`AGENT_TIMEOUT` 调整。
支持定价的模型还可设置 `AGENT_COST_USD`。用量按模型响应统计，最后一次调用可能超出阈值；
需要严格账单上限时也要在供应商侧设置。

## QQ 官方机器人被动回复

在已授权 MCP 应用和模型配置之外，给 `agent` 单独注入 `QQ_APP_ID` 和 `QQ_APP_SECRET`。
不要把这些变量写入仓库或公开 Compose 展开结果。先完成数据库升级，再执行
`docker compose --profile agent up -d --build agent`。也可用 `hatch run agent:python -m uvicorn backend.qq_agent:create_app --factory --port 8003 --no-access-log`。
在官方平台开通群 @ 和私聊事件，配置 HTTPS 回调地址，仅代理 `POST /qq` 至
`127.0.0.1:8003/qq`。保留原始请求体、签名和时间戳头，保持服务器时钟同步。
回调完成平台验证后用测试群和私聊分别验收。不要同时运行另一个消费相同事件的旧机器人。

单个应用部署一个实例。仅处理文本，超过 2000 字符或同一发送者一分钟内超过 10 条时不回复。
事件验签后先写入专用 Redis，再确认回调；按会话分配到四条顺序队列。等待超过 180 秒的消息丢弃。
回复前取走任务，发送结果不明不重发；取走后发生进程中断可能丢失这一次回复。
Redis 数据卷包含消息路由和对话数据，限制访问和备份留存；键过期不等于磁盘立即擦除。
被动回复不调用狩猎主动订阅推送，也不能代替用户更改订阅。

## 新版网站

在 `frontend/` 使用 Node.js 24，执行 `npm ci`、`npm run build` 和 `npm run preview`。
本机开发使用 `npm run dev`，`/api/` 代理到 `127.0.0.1:8001`。先对目标 PostgreSQL
运行 `hatch run api:alembic upgrade head`，再用 `hatch run api:uvicorn backend.main:app --port 8001 --no-access-log` 启动 API。
使用 Compose 时，完成数据库迁移后运行 `docker compose --profile frontend up -d --build frontend`；
站点仅监听 `127.0.0.1:8080`，由外部 HTTPS 反向代理提供同源访问。不要记录 OAuth 回调的查询参数。

- 在 API 环境设置 `OTTERBOT_WEB_ORIGIN`（HTTPS 站点源，无尾斜杠）、`OTTERBOT_QQ_CONNECT_APP_ID`
  和 `OTTERBOT_QQ_CONNECT_APP_SECRET`。在 QQ 互联登记回调地址为站点源加 `/api/account/callback`。
  未配置时仍可访问公开页面；开发者中心和图库需要登录。
- `SEE_API_KEY` 只交给 API 服务。图库列表需登录，上传到 S.EE 的原图链接则可公开访问；
  从图库移除不会撤销外链。数据库升级不会自动导入历史图片或旧账号。
- 如需补充公开领养名单，在 API 进程中设置 `OTTERBOT_PUBLIC_BOTS_FILE` 指向只读 UTF-8 JSON 数组文件。
  容器部署需单独只读挂载该文件。仅允许公开的机器人记录，字段为 `public`（必须为 true）、
  `name`、`user_id`（数字字符串）、`auto_accept_friend` 和 `auto_accept_invite`（布尔值）。
  不要直接挂载旧版配置或数据库备份。
- 开发者可提交应用、管理已批准应用的密钥。审批和授权仍通过管理员命令完成。

## 开发检查

```sh
uv python install 3.14
uv tool install --python 3.14 hatch==1.18.2
hatch run test
hatch run typecheck
hatch run docs:build
```

改完依赖声明后运行 `UV_CONFIG_FILE="$PWD/.github/lock-target.toml" hatch env lock`。
CI 用同样的目标平台执行 `hatch env lock --check`，避免因不同 Linux 主机的 glibc 版本导致轮子哈希列表不同。
此设置仅用于生成和检查锁文件，不要全局设置。`agent` 和 `mcp` 使用各自的独立锁。

## 容器

开发栈是 PostgreSQL 18、Redis 和 RabbitMQ 4.2，见 [Docker](docker.md)。这是空库，不导入线上 MySQL。

## 从 MySQL 5.7 迁移到 PostgreSQL 18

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

## 手动运行

不需要编译数据库客户端。`psycopg` 使用二进制轮子。

```sh
hatch shell runtime
cp FFXIV/settings_example.py FFXIV/settings.py
cp ffxivbot/config_example.json ffxivbot/config.json
```

`settings.py` 从 `POSTGRES_DB`、`POSTGRES_USER`、`POSTGRES_PASSWORD`、`POSTGRES_HOST` 和 `POSTGRES_PORT` 读取连接。默认库名和用户是 `otterbot`，主机是 `127.0.0.1:5432`。

```sh
export POSTGRES_PASSWORD=dev
python manage.py makemigrations ffxivbot
python manage.py migrate
python manage.py loaddata db/*.json
python manage.py check
python manage.py createsuperuser
python manage.py runserver 0.0.0.0:8080
```

`db/*.json` 是 Boss、天气、服务器等基础数据。结构不匹配时先看迁移错误，不要改锁文件来绕过。

管理员登录如果报 `User has no QQ user`，到 `/admin` 给该用户绑定一个 QQ。

## 业务配置

编辑 `ffxivbot/config.json`：

- `WEB_BASE_URL`：站点地址，用来生成上报地址。
- `QQ_BASE_URL`：旧的云吸图片地址。
- `ACCESS_TOKEN`、`SECRET_KEY`：遗留项。
- `RANDOMORG_TOKEN`：[random.org](https://www.random.org/) token，`/lottery` 使用。
- `WHATANIME_TOKEN`：[trace.moe](https://trace.moe/) token，以图搜番使用。
- `TULING_API_KEY`：图灵聊天 token。
- `OCR_TYPE`：`"baidu"` 或 `"tencent"`。
- `BAIDU_OCR_ACCESSTOKEN`：百度 OCR token，按百度云鉴权文档获取。
- `TENCENT_OCR_SECRET*`：腾讯云 OCR 密钥。
- `CONFIG_GROUP_ID`：管理群号。
- `ADMIN_ID`、`ADMIN_BOT`：留言推送使用的主人 QQ 和机器人 QQ。
- `BOT_FATHER`、`BOT_MOTHER`、`USER_NICKNAME`：聊天替换用的默认称呼。

Redis 和 RabbitMQ 仍是运行依赖。RabbitMQ 管理端口默认是 `15672`，`guest` 只能从本机登录。
