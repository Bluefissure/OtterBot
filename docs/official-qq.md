# 官方 QQ 群

先区分事件接收、群登记和主动发言。**同一应用的同一批消息只交给一个接收端**。不要为登记群、发公告或推送狩猎再启动一份机器人。

| 需要的功能 | 运行方式 |
| --- | --- |
| 保留已有群 @ 指令 | 沿用下文的 WebSocket 机器人，核实旧查询接口仍可用 |
| 群主选择服务器和等级 | [登记群并核验群主](#群登记与订阅)，由群主在网站启用 |
| 持续推送 S 级狩猎 | 按[狩猎转发](hunt-relay.md)单独启用入队、发布和消费，不需要再开 WebSocket |
| 发送一条已获准的公告 | 使用[主动推送](#主动推送)命令，不启动常驻进程 |

网站的 QQ 互联只用于登录或绑定，和机器人的应用凭据、`POST /qq` 事件回调不同。独立登录与共享旧站签名桥的条件见 [Docker 回调配置](docker.md#qq-互联回调)。

## 现有 WebSocket 机器人（过渡）

仅在维护现有指令时使用。在仓库根目录进入运行环境；首次配置才从示例创建文件，不覆盖已有私有配置：

```sh
hatch shell runtime
cd qqbot
umask 077
cp -n example.env .env
cp -n config_example.yaml config.yaml
```

将应用配置填入本地 `config.yaml`，在 `.env` 或进程环境中配置 `API_BASE`。这些文件及下文的推送配置保持 `0600`，不进仓库、镜像或公开日志。旧程序默认有调试输出，先限制日志访问和留存，不公开消息内容或身份信息。

`/search`、`/luck`、`/quest` 等指令会向部署指定的 `API_BASE` 发送 POST 请求。先确认目标可信、仍提供[旧查询契约](webapi.md)，不能直接替换为新版 `/api/`、MCP 地址或登录回调。旧接口的查询令牌不是 v2 会话或 MCP 密钥。

确认同一应用没有其他接收端后，在 `qqbot/` 内运行 `python main.py`。在测试群 @ 机器人发送 `/ping` 验证连接，再用 `/search` 等验证后端；能回复 `Pong!` 不代表查询接口正常。已有常驻实例时不要为验收再启动一个。

## 群登记与订阅

1. 机器人须已入群。先申请获取群基本信息的接口权限，确认平台已关联 QQ 互联网站应用。网站和登记进程分别配置该机器人的 `QQ_APP_ID`、`QQ_APP_SECRET`，`OTTERBOT_GROUP_UNION_ISSUER` 填关联的 **QQ 互联应用 ID**，不是机器人 ID。开发 Compose 网站的宿主变量另有前缀，见[服务配置](docker.md#可选服务与配置边界)。
2. 登录不会自动登记群。按[群主管理](setup.md#群主管理)用已核实的私有清单导入，或让现有接收端把加群、退群、群 @ 事件交给同机唯一的登记监听器。不要把群号或用户自报的标识当作 `group_openid`。
3. 群主登录网站，在「个人中心 → 我的群聊」选择服务器和全部 S 级或具体版本。每次查看、修改都要实时核验群主；普通群管理员、群成员和开发者没有代管权。转让、接口失权或身份冲突时不沿用旧授权。逐项取消订阅，仍匹配其他已启用规则时仍会收到推送。
4. 主动发言还需群主打开「机器人主动在群聊内发言」。登记、订阅、网页通知都不会自动启动发送器。启用前按[水位与切换](hunt-relay.md#切换)核对所有匹配群，确认旧单群出口已停。多个匹配项不会向同群重复发送。

### 事件交接与恢复

独立部署时，现有事件发送端和 `backend.group_registry listen` 使用同一 `OTTERBOT_GROUP_SOCKET=/run/ob-group-registry/events.sock`。专用父目录归监听 UID 所有，权限 `0700`；套接字 `0600`，发送端须为同一 UID 或宿主 root。

生产 `push` 的 `background` 已包含登记监听、历史清理、双源入队和发布，不包含接收 QQ 消息的机器人。保留旧端唯一的事件发送路径，不再另起 `listen`，也不要为登记单独拉起整组。停机或过载会漏掉数据报；已登记群可由授权人员 `refresh`，新群可重新 @ 或经核实后导入。恢复后用已登记测试群验证群主可见、非群主不可见、撤权后不可写；空列表不等于核验成功。

## 主动推送

这是**单次指定群发送**，不读取网站的狩猎订阅。先取得目标群同意并核实主动发言权限。在上文的 `runtime` 环境、`qqbot/` 目录中使用机器人 `config.yaml`，无需启动 `main.py`。在其旁创建 `push_targets.yaml`，别名对应这个机器人自己群事件里的 `group_openid`，不是数字群号。图片中转由部署者自建，以下域名仅作示例：

```yaml
groups:
  test: "0123456789ABCDEF0123456789ABCDEF"
relay_url: https://relay.example.com/ffxiv
```

下列命令**任选一条**，每次执行都会尝试真实发送，不启动或重启 WebSocket 机器人：

```sh
python push_group.py --group test --text '公告'
python push_group.py --group test --markdown $'## 公告\n正文'
python push_group.py --group test --image map.jpg --link https://ff14.huijiwiki.com/
```

带图片时，把 `QBOT_RELAY_TOKEN` 放在环境变量或私有 `.push.env`。PNG 或 JPEG 先上传到图片中转缓存。`--link` 仅可搭配图片，须为中转允许的 HTTPS 地址，作为图片跳转，不显示成正文链接。

中转服务需兼容 `qqbot/push_group.py` 的上传与取图接口，并让 QQ 能通过 HTTPS 获取图片。是否需要在机器人管理后台添加域名白名单，以当前平台要求为准。使用生产编排时，还要同步修改[发送器的固定出口](docker.md)。

成功时打印 QQ 消息 ID，失败时非零退出。超时或结果不确定时先核查回执，不自动重试，不换另一条命令补发。

## Sonar S 级

旧版按群别名与世界过滤的命令见[历史单群出口](legacy/official-qq.md#sonar-s-级)。新版使用[群主订阅与双来源推送](hunt-relay.md)，不要并行发送。
