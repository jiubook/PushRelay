#!/bin/sh
set -eu

# 带参数时直接执行子命令，便于手动测试：docker compose run --rm pushrelay send --group daily --text "hello"
if [ "$#" -gt 0 ]; then
  exec python /app/pushrelay.py "$@"
fi

CONFIG="${PUSHRELAY_CONFIG:-/data/config.json}"
JOBS="${PUSHRELAY_JOBS:-/data/jobs.json}"

if [ ! -f "$CONFIG" ]; then
  echo "pushrelay: missing config: $CONFIG" >&2
  exit 1
fi

if [ ! -f "$JOBS" ]; then
  echo "pushrelay: missing jobs: $JOBS" >&2
  exit 1
fi

mkdir -p /etc/crontabs
python /app/pushrelay.py crontab --jobs "$JOBS" --config "$CONFIG" > /etc/crontabs/root

echo "pushrelay: crontab installed, starting crond"
exec crond -f -l 2
