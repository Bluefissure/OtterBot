# 开发指南

使用仓库的 `v2` 分支。只想使用机器人或接入智能体，不必搭建整套服务，见[使用指南](use.md)和 [API 与 MCP](webapi.md)。

## 网页设计系统

保留 OtterBot 的插画、指南针与英文副标题、宋体中文标题和青绿色导航。页面以阅读和操作为主，优先让玩家快速定位目标、时间与提醒范围。不要把每一行数据拆成卡片。

### 样式与主题

各页保留与插画呼应的颜色。獭獭列表用海蓝，任务用松绿，狩猎和特殊 FATE 共用琥珀色，图库用鸢尾紫，个人中心用浅紫，开发者中心用靛蓝。公共导航、友情链接和群管理沿用青绿。新页面在 `frontend/src/styles/palettes.css` 为主内容区指定明暗两套强调色和选中底色，不要在公共按钮内判断路由。下拉菜单和确认框需继承当前页面主题；状态色与危险操作色不随页面变化。

- 从 `frontend/src/styles/tokens.css` 取语义变量。页面用 `--ui-page`，内容和浮层用 `--ui-surface`，文字用 `--ui-text`、`--muted`。分隔线用 `--line`，需要能辨认的表单边界用 `--field-line`。
- 主操作用 `--accent` 搭配 `--ui-on-accent`；轻量分组、已选项分别用 `--ui-subtle`、`--ui-selected`。成功、警告、危险用 `--ui-success`、`--ui-warning`、`--ui-danger`，配文字或图标，不只靠颜色。怪物等级、触发期、冷却和 FATE 进度属于业务语义，不覆盖全站变量。
- 正文 16px、行高 1.6；常规控件 14px，辅助文字 13px，一级页签比筛选项醒目。表格计时用等宽数字。间距以 4px 为单位，控件内留 8–12px，操作组间留 16–24px。
- 小型、常规、大型控件高度为 32、38、44px，圆角为 6、8、10px，图标一般为 14、16、18px。触屏操作区至少 44px，可通过内边距扩展。小屏先换行、收紧组间距，不挤压触控区域。给长名称留出换行或查看全文的方式。
- 沿用 `style.css` 的安全区域与内容容器。阴影用于区分面板或浮层，不层层叠加。优先用原生对话框顶层或组件的浮层容器，避免页面各自抬高层级。反馈用 `--ui-fast` 过渡颜色或透明度，减少动态效果时立即切换。

### 如何选择组件

| 意图 | 交互约定 |
| --- | --- |
| 切换网址 | 用导航链接，当前页靠下划线和 `aria-current` 标识。保留地址、历史与新标签页操作。 |
| 切换同页内容 | 互斥内容面板使用带方向键操作的 Tabs。只筛选当前列表时使用按钮组和 `aria-pressed`，不要伪装成页面导航。 |
| 执行操作 | 用按钮。普通操作描边，次要操作弱化；主要提交才使用实心强调。图标按钮提供可访问名称，提交中防止重复执行。 |
| 设置值 | 单项枚举选择用 Select，互斥选项用单选，多选及部分选中用复选框，即时开关需要能读出状态。搜索框提供标签与清空操作，清空后焦点回到输入框。 |
| 提示与确认 | 错误就近说明如何恢复；轻量成功提示不抢焦点。危险操作明确说明对象和后果。弹窗关闭后把焦点交还给触发控件。 |

在 `frontend/src/components/ui/` 按真实用例增补通用组件，以原生 HTML 和 CSS 为主，复杂交互可参考 shadcn/ui 并使用 Radix，保留来源和许可。组件自带局部样式，不绑定接口、选服、账号或订阅规则；路由负责数据和布局。新增变体前先确认现有组件不能表达，避免为单页复制一套控件或引入全局选择器。

### 共用控件约定

- `Button` 默认不提交表单，提交操作要写 `type="submit"`。纯图标操作用 `IconButton` 并提供可访问名称。邀请、登录等需要跳转的操作仍是链接，用 `data-slot="button"` 和 `data-variant` 共享按钮外观，不把链接放进按钮。
- `Input`、`Textarea` 和 `Checkbox` 保留原生表单属性。单个页面只让一个 `SearchField` 监听 `/`；弹窗和并排搜索框可传 `shortcut={false}`。`onClear` 会替代默认清空行为，适合还要重置搜索范围的场景。
- `NavigationTabs` 按路径判断当前页；仅查询参数不同的入口要明确传入 `current`。`ToggleGroup` 用于当前列表的互斥筛选。`Pagination` 从第 1 页开始计数，接口的偏移量在路由中换算；游标列表仍用「加载更多」。
- 使用 `useConfirm` 时在操作所在的组件中渲染返回的确认框。文案写清对象与不可撤销的后果，不展示完整密钥。仅确认后执行操作；等待期间若目标或权限变化，不能把原来的确认套用到新对象。

每次迁移用键盘和触摸验证默认、悬停、按下、焦点、选中、禁用、等待和错误状态。检查明暗两套主题、小屏和长文本、空数据、返回与刷新。时钟还要验证多窗口下导航不会更改订阅、打断监听或重复通知。

## 选择开发入口

| 要做的事 | 源码入口 | 先读 |
| --- | --- | --- |
| 修改网页 | `frontend/src/main.tsx`、`frontend/src/routes/` | [网站功能](use.md) |
| 修改网站 API 或数据库 | `backend/main.py`、`backend/migrations/` | [环境与数据](setup.md) |
| 增加 MCP 工具 | `backend/mcp_server.py`、`backend/mcp_registry.py` | [API 与 MCP](webapi.md) |
| 调试狩猎上报和群推送 | `backend/relay.py`、`utils/hunt_relay/` | [狩猎转发](hunt-relay.md) |
| 接入群事件 | `qqbot/`、`backend/group_registry.py` | [官方 QQ 机器人](official-qq.md) |

本地运行服务请按 [Docker 部署](docker.md) 选择开发环境。不要复用生产数据卷、机器人凭据或消息队列。旧站的 `manage.py` 不是 v2 数据库迁移入口。

## 本地检查

在仓库根目录准备工具：

```sh
uv python install 3.14
uv tool install --python 3.14 hatch==1.18.2
```

按改动范围选择检查。数据库、缓存和消息队列的集成测试需单独配置隔离服务；没有配置时，跳过不代表测试通过。

| 范围 | 命令 |
| --- | --- |
| 网站后端、MCP 与后台任务 | `hatch run api-test:typecheck`、`hatch run api-test:test` |
| 共用中继和推送 | `hatch run typecheck`、`hatch run test` |
| 前端 | 在 `frontend/` 运行 `npm ci`，再运行 `npm run build` |
| 文档 | `hatch run docs:build`，本地预览用 `hatch run docs:serve` |

## 维护文档

[文档站](https://bluefissure.github.io/OtterBot/) 用 ProperDocs 生成，源文件在 `docs/`，导航在 `properdocs.yml`。只改源文件，不提交 `site/` 构建产物。GitHub Wiki 不再是维护入口。

推送到 `v2` 后，Python 3.14 CI 全部通过才会发布。工作流对比上次发布的 `docs/`、`properdocs.yml`、`docs_redirects.py` 和 `pylock.docs.toml`，仅在有变化时将本次构建的站点同步到 `gh-pages`，并请求 GitHub Pages 构建。PR 只验证，不发布。仓库 Pages 来源保留为 `gh-pages` 的根目录。

默认页面说明 v2；旧教程放入 [legacy/](legacy/index.md)。站内搜索只收录归档索引，不把历史操作步骤混入新版结果。移走整页时保留原文件名，构建时会为原网址生成跳转。若新版沿用同名页面，则优先展示新版，并从正文链接旧版。发布前检查旧书签和章节链接。
