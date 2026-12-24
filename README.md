# OtterBot v2

[![CI](https://github.com/Bluefissure/OtterBot/actions/workflows/python-3.14.yml/badge.svg?branch=v2)](https://github.com/Bluefissure/OtterBot/actions/workflows/python-3.14.yml) [![license](https://img.shields.io/badge/license-GPL-blue.svg)](https://github.com/Bluefissure/OtterBot/blob/v2/LICENSE)

A website, QQ bot and MCP server for Final Fantasy XIV, focused on Chinese servers.

- [使用指南](docs/use.md) · [狩猎时钟与提醒](docs/hunt-clock.md) · [API 与 MCP](docs/webapi.md)
- [开发指南](docs/develop.md) · [环境与数据](docs/setup.md) · [Docker 部署](docs/docker.md)
- [v1 历史文档](docs/legacy/index.md) — for the Django site and older bot integrations, not for new deployments.

Documentation is generated from [`docs/`](docs/index.md) with ProperDocs:

```sh
uv python install 3.14
uv tool install --python 3.14 hatch==1.18.2
hatch run docs:build
hatch run docs:serve
```

For the v2 backend, run `hatch run api-test:typecheck` and `hatch run api-test:test`.
For the frontend, run `npm ci` and `npm run build` in `frontend/`.
See the [development guide](docs/develop.md) for integration prerequisites and relay checks.
