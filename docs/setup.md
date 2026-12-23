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
签发或轮换时可用 `--ttl-days` 指定 1–3650 天，或显式加 `--no-expiry` 选择无上限。
应用所有者可在开发者中心添加、修改或清空密钥备注（最多 128 字），不要在备注中填写机密。
`admin rotate "$KEY_ID"` 继承备注，默认允许新旧密钥重叠一小时；旧密钥即使原为永久也会到期，
原剩余期限更短时不会延长。泄露时立即 `admin revoke-key "$KEY_ID"`。
从 0012 降级到 0011 会清除备注并让永久密钥立即过期，已有有限期限不变。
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
上线前按 [Docker 入口与发布](docker.md#入口与发布) 配置可信代理、旧站分流和静态资源保留；
默认直连模式忽略转发头，放在代理后会按代理地址共享邮箱限流。

- 在 API 环境设置 `OTTERBOT_WEB_ORIGIN`（HTTPS 站点源，无尾斜杠）。未启用任何登录方式时仍可访问公开页面。
  反向代理应覆盖客户端提供的转发头，API 仅信任受控代理的来源地址，以便按客户端限速。不要记录认证请求正文。
- 邮箱登录和人工重置：数据库升级至 0011 或更新版本。已有的已验证邮箱账号可直接用密码登录，不依赖发信服务。
  未配置 SMTP 时不开放邮箱注册或绑定。不会自动导入旧站账号，也不能用重置码注册。
- 忘记密码的用户在交流群私聊管理员。管理员须通过已验证邮箱、已关联身份等独立渠道核实账号归属和私聊对象；
  不能仅凭自报邮箱、昵称、QQ 号或截图签发。无法核实就拒绝，不向申请人透露账号是否存在。不要索要密码。
  仅授权人员可在与 API 使用同一数据库的受控交互终端执行
  `python -m backend.password_reset --reviewer <管理员标识>`，按提示输入已核实邮箱并确认。
  终端必须关闭录屏和会话日志；不要通过群聊、工单、命令参数或日志传递重置码。
  将重置码私发给本人，在个人中心「忘记密码」设置新密码。重置码 10 分钟内有效，单次使用，错误 5 次或重新签发即失效。
  重设成功后退出所有设备。审核记录保留管理员标识、账号 ID、时间、错误次数和结果，不记录密码或重置码。
- 如需启用邮箱注册和绑定，在 API 环境同时提供 `OTTERBOT_SMTP_HOST`、`OTTERBOT_SMTP_PORT`、
  `OTTERBOT_SMTP_TLS`（`ssl` 通常用 465，`starttls` 通常用 587）、`OTTERBOT_SMTP_FROM`、
  `OTTERBOT_SMTP_USERNAME` 和 `OTTERBOT_SMTP_PASSWORD`，重启 API。使用受信任证书和专用发信账号，
  密码通过部署环境注入，不写入仓库。验证码有效期 10 分钟，每个邮箱每分钟最多申请一次、每小时最多五次。
  即使启用 SMTP，密码重置仍须人工审核。
- QQ 互联可选：设置 `OTTERBOT_QQ_CONNECT_APP_ID` 和 `OTTERBOT_QQ_CONNECT_APP_SECRET`，
  登记回调地址为站点源加 `/api/account/callback`。已有账号请先登录再绑定另一种方式；不会按邮箱合并账号。
- `SEE_API_KEY` 只交给 API 服务。图库列表需登录，上传到 S.EE 的原图链接则可公开访问；
  从图库移除不会撤销外链。数据库升级不会自动导入历史图片或旧账号。
- 如需补充公开领养名单，在 API 进程中设置 `OTTERBOT_PUBLIC_BOTS_FILE` 指向只读 UTF-8 JSON 数组文件。
  容器部署需单独只读挂载该文件。仅允许公开的机器人记录，字段为 `public`（必须为 true）、
  `name`、`user_id`（数字字符串）、`auto_accept_friend` 和 `auto_accept_invite`（布尔值）。
  不要直接挂载旧版配置或数据库备份。
- 在「我的领养」提交、更新或撤回申请。未登录时先到个人中心用邮箱和密码登录，或使用已启用的 QQ 登录。
  每个账号最多两只，待核验的申请也占用名额。申请默认不公开，提交不代表机器人已接入。
  网站不接收客户端密码、Token 或回调地址，也不会修改已有的 OneBot 配置。
- 运营人员在与 API 使用相同数据库和公开名单的受限终端运行 `python -m backend.adoption list`，
  不要公开输出。通过所填机器人 QQ 私下核对当前申请编号，独立确认申请人控制该账号、OneBot 已接入，
  且昵称和自动接受设置与申请一致。若只读名单中已有相同号码，先从名单源移除该条目，
  再运行 `python -m backend.adoption verify <申请UUID>`。仅核验通过且申请人同意公开的申请会展示。
  修改昵称或自动接受设置会生成新申请编号，需要重新核验。仅修改公开范围无需重审。
  取消核验用 `python -m backend.adoption revoke <申请UUID>`，原编号失效。撤回领养只删除本站记录，不会关闭客户端。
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

## 群主管理

「个人中心 → 我的群聊」仅管理已登记官方群的 Sonar 满血 S 级狩猎订阅。按服务器选择所有 S 级或具体版本，
关闭某一项不会关闭其他匹配项。推送仍需单独启用接收、队列和发送进程。

先为官方机器人申请[获取群基本信息](https://bot.q.qq.com/wiki/develop/api-v2/autogen/api/v2_groups_group_openid_info.get.html)
白名单。仅在已确认应用关联后向 API 安全注入 `QQ_APP_ID`、`QQ_APP_SECRET` 和 `OTTERBOT_GROUP_UNION_ISSUER`
（群主统一标识的已核验签发范围）。现有群登记和同范围的 `union` 身份绑定只用于筛选候选，
不会通过群号、群成员、开发者身份或网站登录自动登记。每次查看和修改都实时向 QQ 核对群和群主；
未获权限、缺少群主统一标识或核验失败时不开放管理。

Compose 仅将 `OTTERBOT_GROUP_QQ_APP_ID`、`OTTERBOT_GROUP_QQ_APP_SECRET` 映射为 API 内的
`QQ_APP_ID`、`QQ_APP_SECRET`，另传同名 `OTTERBOT_GROUP_UNION_ISSUER`。默认留空，不继承
agent 的凭据，也不使用 QQ 互联登录密钥。通过部署密钥管理单独授权最小权限应用，确认它能访问
登记的应用范围内群 OpenID；不能隔离权限时不要开通。禁止把展开后的 Compose 配置写入日志。
仅由授权管理员根据可审计的官方应用登记和同签发方身份核验记录维护 `OfficialGroup` 和 `union`
绑定；退出群或授权撤销时同步撤销登记或绑定。上线用已登记测试群分别验证群主可见、非群主不可见和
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

仅收 HTTPS 直链，域名限 `i.loli.net`、`s2.loli.net`、旧别名 `i.loli.io`（规范为 `i.loli.net`）
和演练域名 `gallery.invalid`，不接受查询参数、片段或凭据。分类最多 32 字符。
用 `POSTGRES_*` 指向已完成迁移的独立测试库，`--database` 必须与 `POSTGRES_DB` 一致。

```sh
hatch run api:python -m backend.import_gallery sample.jsonl --database gallery_test
hatch run api:python -m backend.import_gallery sample.jsonl --database gallery_test --apply batch.json
hatch run api:python -m backend.import_gallery sample.jsonl --database gallery_test --rollback batch.json
```

默认只预检，`missing` 为待新增数。同一地址在输入中有冲突则整批拒绝；库内已有地址始终跳过，
不覆盖分类或归属。新增记录无所有者。每次写入使用全新回执文件，妥善保管原始输入和回执，
仅对成功提交的批次回滚。回滚校验输入摘要、目标表、批次行号和行版本，任一记录已改动则整批拒绝。
删除索引不会删除外链文件。

## 导入新版任务和天气

网站任务、MCP 和 QQ 助手共用 PostgreSQL 的 `game_*` 目录，和下文的 MySQL 镜像相互独立。
迁移只建表，不填数据。空库查询不可用；升级时先备份，迁移并完成首次发布，再切换服务。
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
也不要把只有游戏目录的恢复库当成整个应用库切换。正式回退要停写并恢复一致的应用备份，重启读服务；
降级到 `0012` 会删除整个游戏目录，不是数据回滚。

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
