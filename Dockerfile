FROM ghcr.io/astral-sh/uv:0.13.13 AS uv
FROM python:3.14-slim-bookworm@sha256:e60ad028afdcdd14772a3d46decf0eaf616720f9102aeb4397a2045ff6718c3d

ENV PYTHONUNBUFFERED=1
RUN apt-get update \
    && apt-get install -y --no-install-recommends build-essential default-libmysqlclient-dev pkg-config \
    && rm -rf /var/lib/apt/lists/*
COPY --from=uv /uv /usr/local/bin/uv
WORKDIR /FFXIVBOT
COPY pylock.runtime.toml ./
RUN uv pip sync --system --no-cache pylock.runtime.toml
COPY . .
RUN cp FFXIV/settings_example.py FFXIV/settings.py \
    && cp ffxivbot/config_example.json ffxivbot/config.json
RUN sed -i 's/("127.0.0.1", 6379)/("redis", 6379)/' /FFXIVBOT/FFXIV/settings.py
RUN sed -i 's/127.0.0.1/db/' /FFXIVBOT/FFXIV/settings.py
RUN sed -i "s/'USER': 'FFXIV_DEV'/'USER': 'root'/" /FFXIVBOT/FFXIV/settings.py
RUN sed -i "s/'PASSWORD': 'PASSWORD'/'PASSWORD': 'root'/" /FFXIVBOT/FFXIV/settings.py
RUN sed -i 's/127.0.0.1/rabbit/' /FFXIVBOT/ffxivbot/consumers.py
RUN sed -i 's/localhost/rabbit/' /FFXIVBOT/ffxivbot/pika_rabbit.py
RUN sed -i 's/localhost/redis/' /FFXIVBOT/ffxivbot/handlers/QQGroupChat.py
RUN sed -i 's/localhost/redis/' /FFXIVBOT/ffxivbot/handlers/QQGroupCommand_wordcloud.py
RUN sed -i 's/localhost/redis/' /FFXIVBOT/ffxivbot/handlers/QQUtils.py
EXPOSE 8002
