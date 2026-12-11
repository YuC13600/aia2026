#!/usr/bin/env zsh
# 第一次部署：建立 Cloudflare Tunnel、設定 DNS、產生正式環境設定。只需要執行一次。
#   用法：deploy/init.sh fitness.example.com
#   事前：先執行 cloudflared tunnel login（瀏覽器授權，選擇網域）
set -euo pipefail

HOST=${1:?"用法：deploy/init.sh <網址主機名稱，例如 fitness.example.com>"}
TUNNEL=aia2026
PORT=${AIA_PORT:-8000}
ROOT=${0:A:h:h}
CF_DIR=$HOME/.cloudflared
ENV_FILE=$ROOT/.env.production

[[ -f $CF_DIR/cert.pem ]] || { print -u2 "找不到 $CF_DIR/cert.pem，請先執行：cloudflared tunnel login"; exit 1; }

# 1. 建立 tunnel（已存在就沿用）
if ! cloudflared tunnel info $TUNNEL >/dev/null 2>&1; then
  cloudflared tunnel create $TUNNEL
fi
TUNNEL_ID=$(cloudflared tunnel list --name $TUNNEL --output json | python3 -c 'import json,sys; print(json.load(sys.stdin)[0]["id"])')

# 2. DNS：把主機名稱指到 tunnel（已存在時 cloudflared 會提示，不影響）
cloudflared tunnel route dns $TUNNEL $HOST || print -u2 "（DNS 紀錄可能已存在，若網址連不上請到 Cloudflare 後台確認）"

# 3. tunnel 設定：只轉送到本機的 gunicorn
cat > $CF_DIR/$TUNNEL.yml <<YML
tunnel: $TUNNEL_ID
credentials-file: $CF_DIR/$TUNNEL_ID.json
ingress:
  - hostname: $HOST
    service: http://127.0.0.1:$PORT
  - service: http_status:404
YML

# 4. Django 正式環境設定（已存在就只更新網址，保留原本的 SECRET_KEY）
if [[ -f $ENV_FILE ]]; then
  SECRET=$(grep '^DJANGO_SECRET_KEY=' $ENV_FILE | cut -d= -f2-)
else
  SECRET=$(python3 -c 'import secrets; print(secrets.token_urlsafe(50))')
fi
umask 077
cat > $ENV_FILE <<ENV
# 由 deploy/init.sh 產生，內含密鑰，不要 commit
DJANGO_DEBUG=0
DJANGO_SECRET_KEY=$SECRET
DJANGO_ALLOWED_HOSTS=$HOST
DJANGO_CSRF_TRUSTED_ORIGINS=https://$HOST
DJANGO_BEHIND_PROXY=1
DJANGO_TRUST_CF_IP=1
AIA_HOST=$HOST
AIA_PORT=$PORT
ENV

print "完成：tunnel $TUNNEL（$TUNNEL_ID）→ https://$HOST"
print "之後用 deploy/start.sh 啟動網站"
