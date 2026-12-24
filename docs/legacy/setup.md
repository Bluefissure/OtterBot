# 环境配置（历史：Django）

> 历史资料，仅供维护旧站时对照。[返回新版环境配置](../setup.md)。
> 以下操作会修改旧库，只能在隔离的旧站副本中演练。不要指向 v2 数据库，不要提交本地配置。

## 手动运行

不需要编译数据库客户端。`psycopg` 使用二进制轮子。

```sh
hatch shell runtime
cp FFXIV/settings_example.py FFXIV/settings.py
cp ffxivbot/config_example.json ffxivbot/config.json
```

`settings.py` 从 `POSTGRES_DB`、`POSTGRES_USER`、`POSTGRES_PASSWORD`、`POSTGRES_HOST` 和 `POSTGRES_PORT` 读取连接。默认库名和用户是 `otterbot`，主机是 `127.0.0.1:5432`。

```sh
# 预先通过受控环境注入 POSTGRES_PASSWORD
python manage.py makemigrations ffxivbot
python manage.py migrate
python manage.py loaddata db/*.json
python manage.py check
python manage.py createsuperuser
python manage.py runserver 127.0.0.1:8080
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
