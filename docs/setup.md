# 环境配置

当前开发版本使用 Python 3.14、Hatch 和 uv。依赖范围在 [`pyproject.toml`](https://github.com/Bluefissure/OtterBot/blob/build/hatch/pyproject.toml)，精确版本在锁文件里。不要再安装已删除的 `requirements.txt`。

旧 Wiki 里的宝塔、LNMP 和 Python 3.9 步骤已停用。[Windows 历史教程](setup-windows.md) 只作对照。

## 开发检查

```sh
uv python install 3.14
uv tool install --python 3.14 hatch==1.18.2
hatch run test
hatch run typecheck
hatch run docs:build
```

`pylock.toml` 锁定测试环境，`pylock.runtime.toml` 锁定 Docker 运行环境，`pylock.docs.toml` 锁定文档环境。改完 `pyproject.toml` 或 `properdocs.yml` 后运行 `hatch env lock`。CI 用 `hatch env lock --check` 检查这三份锁。

## 容器

开发栈是 MySQL 8.4、Redis 和 RabbitMQ 4.2，见 [Docker](docker.md)。不要把 MySQL 5.7 的数据目录直接挂进 8.4；先导出再导入。

## 手动运行

需要本机能编译 `mysqlclient`：安装 `build-essential`、`default-libmysqlclient-dev` 和 `pkg-config`。找不到客户端库时，把 `mysql_config --cflags` 和 `mysql_config --libs` 分别设到 `MYSQLCLIENT_CFLAGS`、`MYSQLCLIENT_LDFLAGS`。

```sh
hatch shell runtime
cp FFXIV/settings_example.py FFXIV/settings.py
cp ffxivbot/config_example.json ffxivbot/config.json
```

`settings.py` 至少要能连上 MySQL，并允许访问来源：

```python
ALLOWED_HOSTS = ["127.0.0.1", "*"]
DATABASES = {
    "default": {
        "ENGINE": "django.db.backends.mysql",
        "NAME": "FFXIV",
        "USER": "root",
        "PASSWORD": "PASSWORD",
        "HOST": "127.0.0.1",
        "PORT": "3306",
        "OPTIONS": {"charset": "utf8mb4"},
    }
}
```

数据库名、用户和密码按实际服务修改。字符集保持 `utf8mb4`。

```sh
mysql -uroot -p -e "CREATE DATABASE FFXIV CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci;"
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
