# 官方 QQ 群

在仓库根目录进入运行环境：

```sh
hatch shell runtime
cd qqbot
cp example.env .env
cp config_example.yaml config.yaml
```

改完 `.env` 和 `config.yaml` 后，用 `python main.py` 启动。

## 主动推送

在 `config.yaml` 旁边创建 `push_targets.yaml`。别名对应这个机器人自己群事件里的 `group_openid`，不是数字群号：

```yaml
groups:
  test: "0123456789ABCDEF0123456789ABCDEF"
relay_url: https://bluefissure.cn/ffxiv
```

机器人必须已经在群里，群主还要打开「机器人主动在群聊内发言」。命令只发一次，不启动或重启 WebSocket 机器人：

```sh
python push_group.py --group test --text '公告'
python push_group.py --group test --markdown $'## 公告\n正文'
python push_group.py --group test --image map.jpg --link https://ff14.huijiwiki.com/
```

带图片时，把 `QBOT_RELAY_TOKEN` 放在环境变量或私有 `.push.env`。PNG 或 JPEG 先上传到图片中转缓存。`--link` 可选；设置后必须被中转允许，并且作为图片跳转，不显示成正文链接。

成功时打印 QQ 消息 ID，失败时非零退出。投递结果不确定时不重试。

## Sonar S 级

从仓库根目录运行共用狩猎转发，选择一个群别名和至少一个世界 ID。官方出口与现有 Sonar、Bird 的群和频道 worker 分开：

```sh
python -m utils.hunt_relay --source sonar --target official --group test --world 1044 --dry-run --duration 15
```

试跑读取实时上报并解析命中的狩猎，但不登录 QQ，不写 Redis 或狩猎日志，也不发送。监听器不会自动启动。群已经同意接收后，把 `--dry-run --duration 15` 换成 `--send`。

只有所选世界里的满血 S 级会发送。同一世界、同一怪物、同一分线一小时内去重。不同怪物、世界或分线各自发送，没有按群冷却。失败的上报不排队补发。发送模式需要 Sonar relay JSON 里的 Redis。可点地图通过现有图片和跳转中转打开原始 Sonar 地图。
