# OtterBot

[![CI](https://github.com/Bluefissure/OtterBot/actions/workflows/python-3.14.yml/badge.svg?branch=v2)](https://github.com/Bluefissure/OtterBot/actions/workflows/python-3.14.yml) [![CodeFactor](https://www.codefactor.io/repository/github/bluefissure/otterbot/badge/master)](https://www.codefactor.io/repository/github/bluefissure/otterbot/overview/master) [![license](https://img.shields.io/badge/license-GPL-blue.svg)](https://github.com/Bluefissure/OtterBot/blob/master/LICENSE)

A QQ bot for Final Fantasy XIV (mostly served for CN server).

Documentation is generated from [`docs/`](docs/index.md) with ProperDocs:

```sh
uv python install 3.14
uv tool install --python 3.14 hatch==1.18.2
hatch run docs:build
hatch run docs:serve
```

Development checks are `hatch run test` and `hatch run typecheck`.
See [环境配置](docs/setup.md).
