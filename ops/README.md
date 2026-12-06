# 持久卷迁移、受控切换与可核查回滚

把信息公开（public_disclose）与数据汇总（data_summary）所在的 SQLite 存量库，
从旧容器内的匿名/自建存储迁移到 Docker 命名卷，全过程可中断、可回滚、可核查。

## 目录

| 文件 | 作用 |
| --- | --- |
| `migrate-volume.py` | 一次性迁移任务：在线一致性复制、逐模块指纹校验、回执双写、受控失败注入 |
| `cutover.sh` | 受控切换编排（旧实例快照 → 预装命名卷 → 重建容器 → 健康/回执核查） |
| `rollback.sh` | 可核查回滚（切回旧实例，保留命名卷现场） |
| `sim_harness.py` | 无 Docker 环境下的卷/容器模拟测试台（目录↔卷、uvicorn 进程↔容器） |
| `test_e2e.py` | 端到端验收，覆盖题目全部场景 |

## 数据安全不变量

1. **示例数据永不覆盖真实记录**：`Store` 初始化只用 `INSERT OR IGNORE` 补缺失模块，
   同编号记录的实际公开内容、地块、日期保持迁移前状态。
2. **同编号双指纹校验**：迁移前后对每个模块做规范化 JSON 的 SHA-256 与行数比对，
   不一致即失败且不动源库；目标库已存在时无 `--force` 拒绝执行。
3. **回执随库复制**：切换回执写入源库与命名卷库两边的 `cutover_receipts` 表，
   旧地址读到的回执编号在新实例继续可查（`GET /api/cutover/receipts/{id}`）。
4. **原请求幂等**：公告发布、意见、归档、通用登记/动作均接受 `idempotency_key`，
   同一原请求重做只返回首次结果，不产生第二份有效公告。
5. **归档两阶段受理**：`待受理 → 已确认`。同季度已有已确认归档时，新请求 409；
   未受理请求在切换中断、回滚后仍可接续确认。

## 生产环境（有 Docker）

```bash
# 0. 旧实例以 legacy 形态运行（库在容器内 /srv/app/runtime）
docker compose -f docker-compose.yml -f docker-compose.legacy.yml up -d

# 1. 受控切换（演练失败可加 --fail-after-copy，见脚本透传）
./ops/cutover.sh 2026年Q3

# 2. 中断或异常时回滚（命名卷保留，不删现场）
./ops/rollback.sh 2026年Q3

# 3. 回执核查
curl 'http://127.0.0.1:8000/api/cutover/receipts?quarter=2026年Q3'
curl  http://127.0.0.1:8000/api/cutover/pairing
curl  http://127.0.0.1:8000/api/cutover/summary-page
```

直接调用迁移任务（等价 Compose 的 `migrate` 服务）：

```bash
python ops/migrate-volume.py \
  --source /legacy/workbench.sqlite3 \
  --target /data/workbench.sqlite3 \
  --quarter 2026年Q3            # 追加 --fail-after-copy 演练失败切换
```

## 无 Docker 环境的等价验收

测试台用两个目录模拟 legacy/named 卷、用 uvicorn 子进程模拟容器：

```bash
python3 -I ops/test_e2e.py
```

`-I` 以隔离模式运行，避免当前目录下的同名模块污染导入。验收通过会输出
「全部验收项通过」，覆盖：非示例公告发布与延迟归档、同季度两次归档、
失败切换与回滚、成功切换与容器重建、回执双库可查、seed 不覆盖、
幂等重做、原公告意见进入原季度与原公开范围、经办人继续受理。

## 新增接口

| 方法与路径 | 说明 |
| --- | --- |
| `GET  /api/cutover/receipts[?quarter=]` | 切换回执列表 |
| `GET  /api/cutover/receipts/{id}` | 按编号核查回执 |
| `POST /api/cutover/receipts` | 迁移工具登记回执 |
| `POST /api/cutover/receipts/{id}/confirm` | 确认切换成功 |
| `POST /api/cutover/publish` | 幂等发布公告 |
| `POST /api/cutover/public-disclose/{id}/feedback` | 原公告意见（原季度/原范围） |
| `GET  /api/cutover/public-disclose/feedback` | 意见列表 |
| `POST /api/cutover/data-summary/{id}/archive` | 归档请求受理 |
| `POST /api/cutover/archive-requests/{rid}/confirm` | 归档回包确认 |
| `GET  /api/cutover/archive-requests[?quarter=]` | 受理列表 |
| `GET  /api/cutover/pairing` | 公告-汇总配对核查 |
| `GET  /api/cutover/summary-page` | 数据汇总页（关联回执） |

通用 `POST /api/{module}` 与 `POST /api/{module}/{id}/actions` 的请求体新增可选
`idempotency_key` 字段；不带该字段时行为与历史版本完全一致。
