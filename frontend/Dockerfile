FROM node:24-alpine AS build
WORKDIR /frontend
COPY package*.json ./
RUN npm ci --no-audit --no-fund
COPY index.html tsconfig.json vite.config.ts ./
COPY src ./src
COPY public ./public
RUN npm run build

FROM caddy:2-alpine
RUN setcap -r /usr/bin/caddy && mkdir -p /etc/caddy/sites /data/caddy /config/caddy \
    && chown -R 1000:1000 /data /config
COPY Caddyfile /etc/caddy/Caddyfile
COPY --from=build /frontend/dist /srv/current
USER 1000:1000
EXPOSE 8080 8443
CMD ["caddy", "run", "--config", "/etc/caddy/Caddyfile", "--adapter", "caddyfile"]
