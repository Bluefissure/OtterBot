> **v1 历史联动**。不适用于 [v2](../webapi.md)，请勿向旧地址发送事件或令牌。

## Github Webhook

### 配置URL

方法与[ACT联动](act.md#配置url)中的配置方法相同。

### 配置Github Webhook

在项目的`Settings->Webhooks`中新建Webhook，Payload URL中填写上述URL，Content Type选择`application/json`，Secret留空。

在下面的events选择中，可选择只推送push，或自定义需要上报的内容，目前支持的事件如下：

- Forks
- Wiki
- Pull requests
- Pushes
- Stars

## [Uptime Kuma](https://github.com/louislam/uptime-kuma)

Uptime Kuma 的提醒中选择 Webhook 提醒，URL处输入以下内容：

```https://xn--v9x.net/api/?tracker=uptime-kuma&bot_qq=bot_qq_id&group=group_id&access_token=bot_access_token```

其中的`bot_qq_id`, `group_id`和`bot_access_token`分别替换成：

- `bot_qq_id`：机器人的QQ
- `group_id`：所推送群的群号
- `bot_access_token`：申请机器人时的 access token

需要提供 access token，也就意味着只有机器人的领养者能够设置此 WebHook。
如果不是在 [https://xn--v9x.net](https://xn--v9x.net) 这个网站申请的机器人，需要替换`https://xn--v9x.net`为对应的域名。

