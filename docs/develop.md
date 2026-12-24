# 开发指南

使用仓库的 `v2` 分支。只想使用机器人或接入智能体，不必搭建整套服务，见[使用指南](use.md)和 [API 与 MCP](webapi.md)。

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
