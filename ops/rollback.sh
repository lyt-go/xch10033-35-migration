#!/usr/bin/env bash
# 可核查回滚：切换中断或新实例异常时，把服务切回旧实例（legacy 卷）。
# 回滚后仍能查到已办完的发布与切换回执；同一原请求凭幂等键重做不会产生两份有效公告。
set -euo pipefail

QUARTER="${1:?用法: ./rollback.sh <季度，如 2026年Q3>}"
COMPOSE=(docker compose -f docker-compose.yml)
LEGACY=(docker compose -f docker-compose.yml -f docker-compose.legacy.yml)

echo "[rollback] 1/4 停掉挂载命名卷的新实例（不删除卷，保留现场供核查）"
"${COMPOSE[@]}" stop backend || true

echo "[rollback] 2/4 以旧实例配置拉起 backend（WORKBENCH_DB 指向容器内旧库）"
"${LEGACY[@]}" up -d --force-recreate backend

echo "[rollback] 3/4 健康检查"
for _ in $(seq 1 30); do
  if curl -fsS http://127.0.0.1:8000/api/health >/dev/null 2>&1; then break; fi
  sleep 1
done
curl -fsS http://127.0.0.1:8000/api/health
echo

echo "[rollback] 4/4 核查已办完的发布、归档受理与切换回执（含失败回执）"
echo "  季度回执: curl 'http://127.0.0.1:8000/api/cutover/receipts?quarter=${QUARTER}'"
echo "  归档受理: curl 'http://127.0.0.1:8000/api/cutover/archive-requests?quarter=${QUARTER}'"
echo "  配对核查: curl  http://127.0.0.1:8000/api/cutover/pairing"
echo "[rollback] 完成。故障排除后可重跑 ops/cutover.sh ${QUARTER}（复用同名卷，未受理记录可接续）"
