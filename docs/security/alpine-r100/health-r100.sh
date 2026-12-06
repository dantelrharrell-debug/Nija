#!/bin/bash
set -u
N=nija-r100-net; docker network rm $N >/dev/null 2>&1; docker network create --internal $N >/dev/null
printf -v POSTGRES_PASSWORD %s "$(openssl rand -hex 16)"; export POSTGRES_PASSWORD; JWT=$(openssl rand -hex 32)
docker rm -f r100-pg r100-redis r100-api r100-dashboard r100-gateway >/dev/null 2>&1
docker run -d --name r100-pg --network $N -e POSTGRES_USER=nija_user -e POSTGRES_PASSWORD -e POSTGRES_DB=nija postgres:15-alpine >/dev/null
docker run -d --name r100-redis --network $N redis:7-alpine >/dev/null
sleep 8
DB="-e POSTGRES_HOST=r100-pg -e POSTGRES_USER=nija_user -e POSTGRES_PASSWORD -e POSTGRES_DB=nija -e REDIS_URL=redis://r100-redis:6379/0 -e JWT_SECRET_KEY=$JWT -e ALLOW_NEW_ORDERS=false -e NIJA_ALLOW_NEW_ORDERS=false"
docker run -d --name r100-api --network $N --read-only --tmpfs /tmp --tmpfs /data/auth:uid=1000,gid=1000 -e NIJA_AUTH_USER_DB_PATH=/data/auth/users.db $DB nija-alpine-api:r100 >/dev/null
sleep 20
docker run -d --name r100-dashboard --network $N --read-only --tmpfs /tmp --tmpfs /app/logs:mode=1777 $DB nija-alpine-dashboard:r100 >/dev/null
docker run -d --name r100-gateway --network $N --read-only --tmpfs /tmp $DB nija-alpine-gateway:r100 >/dev/null
sleep 15
probe(){ docker exec $1 python3 -S -c "import urllib.request,sys
try: print(urllib.request.urlopen('http://127.0.0.1:'+sys.argv[1]+sys.argv[2],timeout=5).status)
except Exception as e: print(getattr(e,'code',e))" $2 $3 2>&1; }
echo "api user=$(docker exec r100-api id -un) /health=$(probe r100-api 8000 /health) alembic=$(docker exec r100-pg psql -U nija_user -d nija -tAc 'select version_num from alembic_version' 2>&1) tables=$(docker exec r100-pg psql -U nija_user -d nija -tAc "select count(*) from information_schema.tables where table_schema='public'")"
echo "dashboard user=$(docker exec r100-dashboard id -un) /api/health=$(probe r100-dashboard 5001 /api/health)"
echo "gateway uid=$(docker exec r100-gateway id -u) /health=$(probe r100-gateway 8000 /health)"
for c in api dashboard gateway; do echo "$c sqlite=$(docker exec r100-$c python3 -S -c 'import sqlite3;print(sqlite3.sqlite_version)') tracebacks=$(docker logs r100-$c 2>&1 | grep -c Traceback)"; done
docker rm -f r100-pg r100-redis r100-api r100-dashboard r100-gateway >/dev/null; docker network rm $N >/dev/null
