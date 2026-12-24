> **v1 历史客户端**。以下是 OneBot 接入方式，并非[当前官方 QQ 机器人](../official-qq.md)。

# [go-cqhttp](https://github.com/Mrs4s/go-cqhttp)

#### 1. 先请自行下载[`go-cqhttp`](https://file.bluefissure.com/OtterBot/go-cqhttp) （dev版本）

#### 2. 新建一个文件夹(以英文命名, eg. `tata`)，将`go-cqhttp.exe`放入其中，从獭窝下载配置文件并放在同路径（客户端选择go-cqhttp）

修改`config.yml`（只需要在意带注释的字段，其余字段请不要更改）

```yaml
# go-cqhttp 默认配置文件

account: # 账号相关
  uin: 1233456 # 机器人的QQ账号
  password: '' # 机器人的qq密码（推荐使用密码登录）
  encrypt: false
  status: 0      # 在线状态 请参考 https://github.com/Mrs4s/go-cqhttp/blob/dev/docs/config.md#在线状态
  relogin:
    disabled: false
    delay: 3
    interval: 0
    max-times: 0
  use-sso-address: true

......
```
#### 3. 从 `protocol-versions` 目录下载对应版本协议（目前为8.9.73）的 json 文件，置于 `data/versions` 目录下，并根据协议更改为 `1.json` 或 `6.json`。
#### 4. 返回到 gocqhttp 目录下打开cmd或powershell，运行`./go-cqhttp`即可。  

### 注意事项
> 1. 推荐使用密码登录(即填写password字段)
> 2. 当提示“上网环境异常”等字样时，删除目录下的`device.json`文件，或切换登录协议，再尝试扫码登录
> 3. 更换服务器/迁移bot请备份`device.json`文件
> 4. 扫码登录时若看不清/看不全/看不见二维码，打开目录下`qrcode.png`，扫描即可

### 事件过滤器

关于`事件过滤器启动失败: open filter.json: The system cannot find the file specified.`报错

一般不用管，若要启用事件过滤器，请看[相关文档](https://github.com/Mrs4s/go-cqhttp/blob/a417ff08818650cc101e612d82c61d58eef88713/docs/EventFilter.md)

### 更改登录设备版本

找到设备信息 `device.json`文件，更改`protocol`字段即可:

| 值   | 类型  | 登录状态 | 限制                                           |
| ---- | --------|----- | ---------------------------------------------- |
| 0   | iPad          | 苹果平板在线 | 无 |
| 1    | Android Phone| 安卓手机在线 | 无法接收新版表情如 `/吃瓜`、`/汪汪`, 会自动转换为字符串          |
| 2 | Android Watch | 安卓手表在线 | 除`Android Phone`的限制外, 无法接收 `notify` 事件、无法接收口令红包、无法接收撤回消息 |
| 3 | MacOS | 苹果电脑在线 | 无 |
| 6 | Android Pad | 安卓平板在线 | 无 |


> 注意, 根据协议的不同, 各类消息有所限制
>
> 更改`protocol`字段后需要重新进行登录认证，也需要下载对应协议文件。
