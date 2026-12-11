#!/usr/bin/env zsh
# 啟動正式網站：備份資料庫 → migrate → collectstatic → gunicorn（只聽本機）→ Cloudflare Tunnel
# 按 Ctrl-C 會同時停止網站與 tunnel。紀錄在 logs/。
set -euo pipefail

ROOT=${0:A:h:h}
cd $ROOT
[[ -f .env.production ]] || { print -u2 "找不到 .env.production，請先執行 deploy/init.sh <網址>"; exit 1; }
set -a; source .env.production; set +a
CF_CONFIG=$HOME/.cloudflared/aia2026.yml
[[ -f $CF_CONFIG ]] || { print -u2 "找不到 $CF_CONFIG，請先執行 deploy/init.sh"; exit 1; }
[[ -f api.key || -n ${ANTHROPIC_API_KEY:-} ]] || print -u2 "⚠️  沒有 API 金鑰：AI 功能會改用預設回覆"
if ss -ltn | grep -q "127.0.0.1:$AIA_PORT "; then
  print -u2 "連接埠 $AIA_PORT 已被使用，可能網站已經在執行。先停止它（logs/start.pid 記錄上次的程序）再啟動"
  exit 1
fi

mkdir -p logs
uv sync --frozen -q
uv run manage.py backup_db
uv run manage.py migrate --noinput -v0
uv run manage.py collectstatic --noinput -v0
uv run manage.py check --deploy --fail-level ERROR >/dev/null 2>&1 || { print -u2 "❌ 部署檢查失敗：uv run manage.py check --deploy"; exit 1; }

# 直接執行 .venv 裡的 gunicorn（不經過 uv run），停止訊號才會直接送到 gunicorn
.venv/bin/gunicorn config.wsgi:application \
  --bind 127.0.0.1:$AIA_PORT --workers 3 --timeout 90 \
  --access-logfile logs/access.log --error-logfile logs/web.log \
  --access-logformat '%({cf-connecting-ip}i)s %(t)s "%(r)s" %(s)s %(b)s %(L)ss "%(a)s"' &
WEB_PID=$!
cloudflared tunnel --config $CF_CONFIG --loglevel warn --logfile logs/tunnel.log run >>logs/tunnel.log 2>&1 &
TUNNEL_PID=$!
print $$ > logs/start.pid

STOPPED=0
stop() {
  (( STOPPED )) && return
  STOPPED=1
  print "\n正在停止…"
  kill -TERM $TUNNEL_PID $WEB_PID 2>/dev/null || true
  wait $TUNNEL_PID $WEB_PID 2>/dev/null || true
  rm -f logs/start.pid
  print "已停止"
}
# 不論是 Ctrl-C、kill 或程式出錯結束，都會一併停止 gunicorn 與 tunnel
TRAPINT()  { stop; exit 130 }
TRAPTERM() { stop; exit 143 }
TRAPHUP()  { stop; exit 129 }
trap stop EXIT

ready=0
for _ in {1..40}; do
  if curl -fs -o /dev/null -H "Host: $AIA_HOST" -H "X-Forwarded-Proto: https" http://127.0.0.1:$AIA_PORT/accounts/welcome/ 2>/dev/null; then
    ready=1; break
  fi
  sleep 0.5
done
(( ready )) || { print -u2 "❌ gunicorn 沒有回應，請看 logs/web.log"; exit 1; }
print "✅ 網站已啟動：https://$AIA_HOST （Ctrl-C 停止；紀錄在 logs/）"

# 任一個程序結束就全部停止
while kill -0 $WEB_PID 2>/dev/null && kill -0 $TUNNEL_PID 2>/dev/null; do sleep 2; done
print -u2 "⚠️  gunicorn 或 cloudflared 已結束，請看 logs/web.log、logs/tunnel.log"
exit 1
