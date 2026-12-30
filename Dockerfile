FROM node:22-bookworm-slim

RUN apt-get update && apt-get install -y --no-install-recommends \
    python3 python3-requests ca-certificates procps bash \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app

COPY . /app/

RUN mkdir -p /home/user/Doubao/chats && ln -s /app /home/user/Doubao/chats/38461899184687618 \
    && chmod +x /app/docker-entrypoint.sh /app/container_watchdog.sh /app/youbangai_watchdog.sh \
    && cd /app/proton-vm && npm ci --omit=dev --no-audit --no-fund

EXPOSE 8765

ENTRYPOINT ["/app/docker-entrypoint.sh"]
