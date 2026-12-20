#!/bin/bash
# 发布后核对（specs/production-operations「发布后核对」）。
#
# 依次核对：健康检查（主机回环端口）→ worker 就绪 → 对外访问（.env 配置了
# SITE_URL 时）。任一项失败即以非零退出并指明失败项——发布命令不说「通过」
# 就不算发布完成。
#
# 用法：ops/verify.sh            # 全部适用的项
#       ops/verify.sh --internal # 只做前两项（反向代理还没配好时）
#
# 只读：不启动、不重启任何容器。写法兼容 macOS 自带的 bash 3.2。

set -euo pipefail
cd "$(dirname "$0")/.."
export COMPOSE_FILE="${COMPOSE_FILE:-compose.prod.yaml}"

# 按键取 .env 里的值；不 source 整个文件——值里可能有空格或特殊字符
env_value() { sed -n "s/^$1=//p" .env 2>/dev/null | tail -n 1; }

internal_only=false
for arg in "$@"; do
  case "$arg" in
    --internal) internal_only=true ;;
    *) echo "未知参数：$arg（可用：--internal）" >&2; exit 2 ;;
  esac
done

port="$(env_value APP_PORT)"; port="${port:-8000}"
site_url="$(env_value SITE_URL)"
log_hint() { echo "    看日志：docker compose logs $1"; }

failed=0
pass() { echo "  ✓ $1"; }
fail() { echo "  ✗ $1" >&2; failed=1; }

if [[ -n "$site_url" ]] && ! $internal_only; then
  steps=3
else
  steps=2
fi

# --- 1. 健康检查：从主机侧经端口映射访问，映射错了这里就会暴露
echo "[1/${steps}] 健康检查：http://127.0.0.1:${port}/healthz/"
status=""
for _ in $(seq 1 30); do
  status="$(curl -s -m 5 -o /dev/null -w '%{http_code}' "http://127.0.0.1:${port}/healthz/" || true)"
  [[ "$status" == "200" ]] && break
  sleep 2
done
if [[ "$status" == "200" ]]; then
  pass "健康检查返回 200"
else
  fail "健康检查返回 ${status:-无响应}（60 秒内未返回 200）"
  log_hint app
fi

# --- 2. worker 就绪：必须是主机上这个 worker 自己应答——队列是共享实例时，
#     别的机器上的 worker 也会回 pong，不能拿它们的 pong 当自己的就绪。
#     worker 刚启动时要先连上 broker 才能应答，给足启动时间（最多约 60 秒）
echo "[2/${steps}] worker 就绪：celery inspect ping"
node="$(docker compose exec -T worker hostname 2>/dev/null || true)"
pong=""
for _ in $(seq 1 8); do
  pong="$(docker compose exec -T worker /app/backend/.venv/bin/celery \
    -A config inspect ping --timeout 5 2>/dev/null || true)"
  if [[ -n "$node" ]] && grep -q "^-> .*@${node}: OK" <<<"$pong"; then
    break
  fi
  sleep 3
done
if [[ -n "$node" ]] && grep -q "^-> .*@${node}: OK" <<<"$pong"; then
  pass "worker ${node} 应答 pong"
else
  fail "worker 在限定时间内没有应答就绪探测"
  log_hint worker
fi

# --- 3. 对外访问：经反向代理与证书这条路，从主机自己走一遍公网入口
if $internal_only || [[ -z "$site_url" ]]; then
  echo "[3/3] 对外访问：未配置 SITE_URL（或指定了 --internal），跳过"
else
  echo "[3/${steps}] 对外访问：${site_url}"
  status="$(curl -s -m 15 -o /dev/null -w '%{http_code}' "${site_url}/healthz/" || true)"
  if [[ "$status" == "200" ]]; then
    pass "经站点地址访问健康检查返回 200"
  else
    fail "经站点地址访问健康检查返回 ${status:-无响应}（反向代理是否已指向 127.0.0.1:${port}？）"
  fi

  # 读者页面：语料层只读已入库的转录，语料为空时是说明页（200），不是错误页。
  # 入口还指着静态站点时返回 404，入口自己出错是 5xx，都不算。
  for path in /videos/ /search/; do
    status="$(curl -s -m 15 -o /dev/null -w '%{http_code}' "${site_url}${path}" || true)"
    if [[ "$status" == "200" ]]; then
      pass "${path} 返回 200"
    else
      fail "${path} 返回 ${status:-无响应}"
    fi
  done

  if [[ "$site_url" == https://* ]]; then
    host="${site_url#https://}"; host="${host%%/*}"
    headers="$(curl -s -m 15 -o /dev/null -D - "http://${host}/healthz/" || true)"
    if grep -qiE '^location: *https://' <<<"$headers"; then
      pass "明文 HTTP 跳转到 HTTPS"
    else
      fail "明文 HTTP 没有跳转到 HTTPS"
    fi

    headers="$(curl -s -m 15 -o /dev/null -D - "${site_url}/" || true)"
    if grep -qi '^strict-transport-security:' <<<"$headers"; then
      pass "响应带 HSTS 头"
    else
      fail "响应缺少 HSTS 头"
    fi
  fi

  # WebSocket 握手：对不存在或无权观看的运行，未登录的连接会被应用拒绝——消费者在
  # accept() 之前就关闭，表现为 HTTP 403（公开示例与匿名提问对未登录连接开放，会是 101）。
  # 只认这两个值：入口还指着静态站点时返回的是 404，
  # 入口自己出错是 5xx，都不能算「升级请求已转发」。--http1.1：HTTP/2 不带 Upgrade
  status="$(
    curl -s -m 15 -o /dev/null -w '%{http_code}' --http1.1 \
      -H 'Connection: Upgrade' -H 'Upgrade: websocket' \
      -H 'Sec-WebSocket-Version: 13' -H "Sec-WebSocket-Key: $(openssl rand -base64 16)" \
      "${site_url}/ws/runs/1/" || true
  )"
  if [[ "$status" == "403" || "$status" == "101" ]]; then
    pass "WebSocket 握手到达应用（HTTP ${status}）"
  else
    fail "WebSocket 握手返回 HTTP ${status:-无响应}（入口尚未把升级请求转发到应用）"
  fi
fi

echo
if (( failed )); then
  echo "核对未通过：见上方 ✗ 项" >&2
  exit 1
fi
echo "核对通过"
