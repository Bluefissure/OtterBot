# OtterBot

国服为主的 Final Fantasy XIV QQ 机器人。

已发布的文档在 <https://bluefissure.github.io/OtterBot/>。源文件在仓库的 `docs/`，用 ProperDocs 生成。GitHub Wiki 不再是文档来源。

```sh
uv python install 3.14
uv tool install --python 3.14 hatch==1.18.2
hatch run docs:build
hatch run docs:serve
```

`hatch run docs:build` 把站点写到 `site/`。这个目录不入库。

## 文档

- [使用文档](use.md)：命令、聊天和联动
- [狩猎转发](hunt-relay.md)：Bird 与 Sonar 的共用转发
- [官方 QQ 群](official-qq.md)：官方机器人的主动推送
- [领养文档](adopt.md)：历史 CoolQ / OneBot 客户端
- [开发文档](develop.md)：安装、部署和接口

## 相关项目

- [Django](https://github.com/django/django)
- [Channels](https://github.com/django/channels)
- [Daphne](https://github.com/django/daphne)
- [Caddy](https://caddyserver.com/)（新版入口）
- [nginx](https://github.com/nginx/nginx)（旧站）
