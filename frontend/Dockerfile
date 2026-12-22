FROM node:24-alpine AS build
WORKDIR /frontend
COPY package*.json ./
RUN npm ci --no-audit --no-fund
COPY . .
RUN npm run build

FROM nginx:stable-alpine
# No trusted TCP peer unless the TLS proxy is explicitly configured.
ENV EDGE_PROXY_IP=unix: NGINX_ENVSUBST_FILTER=^EDGE_PROXY_IP$
COPY nginx.conf /etc/nginx/templates/default.conf.template
COPY --from=build /frontend/dist /usr/share/nginx/html
