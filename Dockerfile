FROM python:3.13-alpine

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    TZ=Asia/Shanghai

# busybox crond 已在 alpine 基础镜像内；tzdata 用于让 cron 按东八区时间触发
RUN apk add --no-cache tzdata

WORKDIR /app

COPY pushrelay.py /app/pushrelay.py
COPY entrypoint.sh /app/entrypoint.sh
RUN chmod +x /app/entrypoint.sh

VOLUME ["/data"]

ENTRYPOINT ["/app/entrypoint.sh"]
