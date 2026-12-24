> **v1 历史架构**。以下源码链接固定到 v2 分支创建前的版本。新版见[开发指南](../develop.md)。

### 处理逻辑

#### Event

1. django-channels接受到websocket传来的消息
2. 判断是否需要push到消息队列中，如果需要，则计算该消息的优先级后push到名为`ffxivbot`的queue中；如果不需要，判断是否是API的回调消息并进行数据更新
3. `pika_rabbit.py`通过读取queue中的消息进行处理，通过读取数据库机器人的channel name调用redis中的channels name发送API调用请求

#### API

1. django-channels接受到API请求
2. 直接传输对应数据

### Channels Consumer

[代码](https://github.com/Bluefissure/OtterBot/blob/27c07cd8bc2b4f80e30e4c5146a28ff6e200ffa8/ffxivbot/consumers.py)

目前通过[AsyncWebsocketConsumer](https://channels.readthedocs.io/en/latest/topics/consumers.html#asyncwebsocketconsumer)实现，处理Event上报消息与API回调消息，同时可以通过这个连接调用API。

Django 的 `CHANNEL_LAYER` 使用 RedisChannelLayer，其他进程可通过 Channels 发送消息，见 [API 处理器](https://github.com/Bluefissure/OtterBot/blob/27c07cd8bc2b4f80e30e4c5146a28ff6e200ffa8/ffxivbot/views/api/api.py)。

优先级相关设定为：

1. 优先级默认为1
2. 以`/`开头的消息，优先级+1
3. event事件（加群邀请等），优先级为3

PS：没有开启复读等相关功能的群没必要检测所有聊天内容，因此不以`/`开头的命令不会加入消息队列。

PPS：消息队列中的消息60s后仍未调度会被自动清除。

### 功能修改与添加

[`pika_rabbit.py`](https://github.com/Bluefissure/OtterBot/blob/27c07cd8bc2b4f80e30e4c5146a28ff6e200ffa8/ffxivbot/pika_rabbit.py)中通过`handlers`的模块提供不同的功能，具体调用方式参考对应代码（其实是简单的`getattr`）

不同的功能的代码存储于[`ffxivbot/handlers`](https://github.com/Bluefissure/OtterBot/tree/27c07cd8bc2b4f80e30e4c5146a28ff6e200ffa8/ffxivbot/handlers)文件夹下，如果有对功能的修改或是添加，需要修改功能的注册过程[`ffxivbot/__init__.py`](https://github.com/Bluefissure/FFXIVBOT/blob/master/ffxivbot/handlers/__init__.py)

架构很乱，即便已经重构过一次但是仍存在诸多问题，欢迎各位dalao批评指正/激情PR。



### 性能优化

主要的性能问题在于在数据库存储过多的沙雕聊天记录会导致下一次消息索引时间变长，目前优化了一下逻辑，但是最好也要在数据库层面操作定时清除聊天记录的事件。

目前的逻辑如下：

- 数据库中不存在的聊天消息会被计算hash（目前采用md5）作为索引存储到数据库，不存储原消息（因此数据库`ffxivbot_chatmessage`的`message`字段为空）。
- 如果一分钟内出现了第二条hash相同的消息，则会更新`message`字段，并按照群内设定的复读规则进行复读/口球。

在数据库中添加以下两个事件，每十分钟定时清除空白消息，每小时清除所有消息：

```sql
CREATE EVENT `clear empty message` ON SCHEDULE EVERY 10 MINUTE STARTS '2019-05-01 00:00:00.000000' ENDS '2023-05-01 00:00:00.000000' ON COMPLETION PRESERVE ENABLE DO DELETE FROM `ffxivbot_chatmessage` WHERE `message` LIKE ""
CREATE EVENT `clear chatmessage` ON SCHEDULE EVERY 1 HOUR STARTS '2019-02-28 03:00:00' ENDS '2022-01-01 03:00:00' ON COMPLETION PRESERVE ENABLE DO TRUNCATE `ffxivbot_chatmessage`
```

添加后需要进入数据库通过`SET GLOBAL event_scheduler="ON"`命令启动数据库定时事件，请注意这个操作最好由`root`用户进行，否则很可能权限不足。

