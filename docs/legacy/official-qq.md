# 官方 QQ 群

> 历史文档：旧 Sonar 单群出口，不是 v2 订阅推送。[返回新版官方 QQ 群](../official-qq.md)。不要和新版消费者向同一群发送同一批狩猎。

## Sonar S 级

沿用[单次推送的私有配置和群别名](../official-qq.md#主动推送)，确认机器人已入群、群主允许主动发言，并已取得来源和目标群授权。旧版的[来源与 Redis 配置](hunt-relay.md#配置)不等于新版 PostgreSQL 登记或订阅。

从仓库根目录运行共用狩猎转发，选择一个群别名和至少一个世界 ID。官方出口与现有 Sonar、Bird 的群和频道 worker 分开：

```sh
python -m utils.hunt_relay --source sonar --target official --group test --world 1044 --dry-run --duration 15
```

试跑读取实时上报并解析命中的狩猎，但不登录 QQ，不写 Redis 或狩猎日志，也不发送。监听器不会自动启动。仅在维护原出口、群已同意接收且替代发送器已停时，才把 `--dry-run --duration 15` 换成 `--send`。

只有所选世界里的满血 S 级会发送。同一世界、同一怪物、同一分线一小时内去重。不同怪物、世界或分线各自发送，没有按群冷却。失败的上报不排队补发。发送模式需要 Sonar relay JSON 里的 Redis。狩猎推送只显示地图图片，不附加跳转链接。
