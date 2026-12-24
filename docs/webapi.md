# API 与 MCP 接入

**给机器人或应用查游戏数据，请用 MCP。** 只想在 QQ 或网页上使用獭獭，按[使用指南](use.md)操作，不需要申请密钥。

## 请求方式与鉴权

- **网站 `/api/*`** 供 v2 网页使用。任务查询可匿名访问；图库、时钟等需要网站登录会话，群管理还要核验群主。不要把浏览器 Cookie 交给第三方应用。
- **MCP `/mcp`** 供获批应用调用查询工具。应用密钥只授予指定工具的使用权，不能代用户登录、管理群或订阅推送。
- **旧版 WebAPI** 的 `tracker=webapi`、QQ 号和 token 只属于[旧版请求约定](legacy/webapi.md#请求方式与鉴权)。部分旧机器人仍可能调用旧服务，不要把这些参数发给 v2 网站或 MCP。

## 让应用发出第一次查询

1. 用 QQ 登录[开发者中心](https://v2.xn--v9x.net/developer/)（`/developer/`），点「申请应用」。填写名称、用途和需要的工具。例如，按服名查狩猎记录需要 `world_search` 和 `hunt_history` 两项权限。
2. 管理员审核并授权后，在「访问密钥」创建密钥。完整密钥只显示一次，立即存入密钥管理器。不要写进网页代码、仓库或 URL。泄露后立即撤销。
3. 在 MCP 客户端选择 **Streamable HTTP**，填写管理员提供的 HTTPS 服务地址（路径 `/mcp`，不一定与网站同域）。本机开发默认用 `http://127.0.0.1:8002/mcp`。每次请求都带以下请求头，由客户端填入实际密钥，不走 QQ 登录或 OAuth。

    ```http
    Authorization: Bearer <应用密钥>
    Accept: application/json, text/event-stream
    ```

4. 连接后先调用 `world_search`，参数 `{}` 可列出服务器。把选中服务器的 `world_id` 传给 `hunt_history`，查询近 7 天的公开记录。`limit` 可填 1–50，默认 20。

HTTP `401`：检查密钥是否正确、过期或已撤销。MCP `-32003`：请管理员确认工具授权。`-32029`：按 `retry_after` 指定的秒数等待，同一应用的密钥共享配额。更多工具和服务配置见[部署说明](setup.md)。

<a id="天气"></a><a id="请求参数"></a><a id="返回格式"></a>
<a id="dps"></a><a id="请求参数_1"></a><a id="返回格式_1"></a>
<a id="物品搜索"></a><a id="请求参数_2"></a><a id="返回格式_2"></a>
<a id="英雄榜"></a><a id="请求参数_3"></a><a id="返回格式_3"></a>
<a id="机器人列表"></a><a id="请求参数_4"></a><a id="返回格式_4"></a>

## 旧接口对照

旧版[天气](legacy/webapi.md#天气)和[物品搜索](legacy/webapi.md#物品搜索)在 MCP 中分别用 `weather_forecast` 和 `item_search`，参数和返回格式以 MCP 工具说明为准。旧版 [DPS](legacy/webapi.md#dps)、[英雄榜](legacy/webapi.md#英雄榜)和[机器人列表](legacy/webapi.md#机器人列表)没有同名 MCP 工具。
