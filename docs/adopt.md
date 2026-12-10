## 领养过程

1. 你需要准备的：

   - 一个QQ小号(当然用QQ大号也行，只是手机QQ就不能登陆了，否则会顶掉机器人)
   - 一台接入了互联网的Windows平台电脑(Linux也行)

2. 申请獭の机器人：

   登陆 [[獭の后台](https://xn--v9x.net/)]。

   在领养/更新机器人中添加对应的参数如下：

   - 昵称(长度>2)：机器人的名字，你可以叫他獭獭2号，或者自己起名字
   - QQ账号：机器人QQ号
   - 主人QQ：你自己的QQ号
   - Access Token(长度>5)：自定义这个机器人连接时的认证码，可以任意但不得为空。后续会用到请务必记下。
   - Tuling Token：是否采用自定义的图灵机器人token，如不使用请留空，将自动移交獭獭的聊天机器人。
   - Http API Post URL：HTTP通信模式的上报地址，请填写酷Q客户端的公网地址与端口（例如：`http://123.132.213.231:5700`）。如使用Websocket通信模式请留空，否则会出现API回调问题。

   填写完毕后点击添加机器人保存。

   请注意，提交后修改要保证机器人QQ号和Token填写正确，如果遗忘了Token请私信我。

## 客户端

感谢 [@yimo0908](https://github.com/yimo0908) 的 [get-your-own-otterbot](https://github.com/yimo0908/get-your-own-otterbot) 项目，目前支持的客户端如下：

- [mcl (mirai console loader) + onebot-mirai](mirai.md)
  - 优点：持续更新，且可通过对应脚本指令下载更新本体；可自行加载其他mirai插件，缝合想要的功能
  - 缺点：需要安装`jre (Java SE Runtime Environment 11)`
- [OICQ](oicq.md)
  - 优点：简单
  - 缺点：即将停止更新（2022/4/30）；需要安装`node.js`
- [Go-cqhttp](go-cqhttp.md)
  - 优点：持续更新，不需要下载安装其他依赖
  - 缺点：无法自动更新（有更新提示）

## 通信方式

可以通过两种方法与服务进行通信。

   ### Websocket

   请注意，使用Websocket方式连接的话请确保领养时申请的“**Http API Post URL**”是空的。如填写了奇怪的东西可以通过更新清空。

   ### HTTP

   请注意，使用HTTP方式连接需要防火墙开放"Port"参数指定的端口，并在网站中填写回调地址，并且回调地址公网可访问。

## 注意事项

- 必须打开了客户端机器人才在工作，如果需要机器人24小时在线请考虑(众筹)购买服务器(推荐腾讯云￥10/月的学生机)。