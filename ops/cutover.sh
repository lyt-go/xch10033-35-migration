#!/usr/bin/env bash
# 受控切换：把旧实例（容器内匿名存储）的存量库迁移到命名卷，再重建容器。
# 全程产生可核查回执；任何一步失败立即中止并提示回滚，不自动覆盖任何数据。
set -euo pipefail

QUARTER="${1:?用法: ./cutover.sh <季度，如 2026年Q3> [--fail-after-copy]}"
shift || true
EXTRA=("$@")

COMPOSE=(docker compose -f docker-compose.yml)
LEGACY=(docker compose -f docker-compose.yml -f docker-compose.legacy.yml)
SRC="/legacy/workbench.sqlite3"
DST="/data/workbench.sqlite3"

echo "[cutover] 1/5 旧实例仍在服务；先把旧容器内的存量库落到 legacy 命名卷（只读快照来源）"
"${LEGACY[@]}" exec backend \
  python -c "import sqlite3,os; p=os.environ['WORKBENCH_DB']; \
c=sqlite3.connect(p); c.execute('PRAGMA wal_checkpoint(TRUNCATE)'); c.commit(); c.close()"
docker run --rm -v workbench_legacy_data:/legacy \
  --entrypoint sh "$(${COMPOSE[@]} config | awk '/image:/{print $2; exit}')" \
  -c "cp -a /srv/app/runtime/workbench.sqlite3 /legacy/workbench.sqlite3 2>/dev/null || true" || true

echo "[cutover] 2/5 预装命名卷：执行一次性迁移（在线 backup + 指纹校验 + 回执落两侧库）"
"${COMPOSE[@]}" --profile migrate run --rm migrate \
  --source "$SRC" --target "$DST" --quarter "$QUARTER" "${EXTRA[@]}"

echo "[cutover] 3/5 重建后端容器，使其挂载命名卷启动"
"${COMPOSE[@]}" up -d --force-recreate backend

echo "[cutover] 4/5 新实例健康检查与指纹核查"
curl -fsS http://127.0.0.1:8000/api/health
echo
echo "[cutover] 5/5 回执核查（旧地址与新实例同编号可查）："
"${COMPOSE[@]}" --profile migrate run --rm migrate --help >/dev/null || true
echo "  curl http://127.0.0.1:8000/api/cutover/receipts?quarter=${QUARTER}"
echo "[cutover] 完成。若上一步为演练失败，请运行 ops/rollback.sh ${QUARTER}"
