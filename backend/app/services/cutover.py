"""持久卷切换领域服务。

职责：
1. 持久卷切换回执的登记、查询与确认（随库复制，切换前后同一编号可查）；
2. 信息公开公告与数据汇总的配对，归档请求的两阶段受理（未受理可接续）；
3. 公告/意见/归档的幂等登记，同一原请求重做只返回首次结果，不产生第二份有效记录；
4. 库指纹（逐模块规范化 SHA-256 + 行数），供迁移工具与测试做可核查比对。
"""
from __future__ import annotations

import hashlib
import json
import sqlite3
from datetime import datetime
from typing import Any

from app.store import store

DISCLOSURE_MODULE = "public_disclose"
SUMMARY_MODULE = "data_summary"


def _now() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def db_fingerprint(db_path: str) -> dict[str, Any]:
    """对任意 SQLite 库计算模块行指纹，不依赖运行中的 store 单例。

    迁移工具与应用共用同一规范化口径，保证校验结果可复核。
    """
    conn = sqlite3.connect(db_path)
    try:
        tables = {
            row[0]
            for row in conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table'"
            ).fetchall()
        }
        if "modules" not in tables:
            return {"modules": {}, "row_counts": {}, "sha256": ""}
        modules: dict[str, str] = {}
        row_counts: dict[str, int] = {}
        digest = hashlib.sha256()
        for name, encoded in conn.execute(
            "SELECT name, records FROM modules ORDER BY name"
        ):
            rows = json.loads(encoded)
            canonical = json.dumps(rows, ensure_ascii=False, sort_keys=True)
            modules[name] = hashlib.sha256(canonical.encode("utf-8")).hexdigest()
            row_counts[name] = len(rows)
            digest.update(name.encode("utf-8"))
            digest.update(canonical.encode("utf-8"))
        return {
            "modules": modules,
            "row_counts": row_counts,
            "sha256": digest.hexdigest(),
        }
    finally:
        conn.close()


class CutoverService:
    # ---------- 切换回执 ----------

    @staticmethod
    def record_receipt(receipt: dict[str, Any]) -> dict[str, Any]:
        with store.transaction() as db:
            db.execute(
                """
                INSERT OR REPLACE INTO cutover_receipts
                (receipt_id, quarter, source_path, target_path, source_sha256,
                 target_sha256, row_counts, status, failure_reason,
                 previous_receipt_id, issued_at, confirmed_at)
                VALUES (?,?,?,?,?,?,?,?,?,?,?,?)
                """,
                (
                    receipt["receipt_id"],
                    receipt["quarter"],
                    receipt["source_path"],
                    receipt["target_path"],
                    receipt["source_sha256"],
                    receipt["target_sha256"],
                    json.dumps(receipt["row_counts"], ensure_ascii=False),
                    receipt["status"],
                    receipt.get("failure_reason", ""),
                    receipt.get("previous_receipt_id", ""),
                    receipt.get("issued_at", _now()),
                    receipt.get("confirmed_at", ""),
                ),
            )
        return CutoverService.get_receipt(receipt["receipt_id"])  # type: ignore[return-value]

    @staticmethod
    def get_receipt(receipt_id: str) -> dict[str, Any] | None:
        row = store.query_one(
            "SELECT * FROM cutover_receipts WHERE receipt_id=?", (receipt_id,)
        )
        return CutoverService._receipt_dict(row) if row else None

    @staticmethod
    def list_receipts(quarter: str | None = None) -> list[dict[str, Any]]:
        if quarter:
            rows = store.query_all(
                "SELECT * FROM cutover_receipts WHERE quarter=? ORDER BY issued_at",
                (quarter,),
            )
        else:
            rows = store.query_all(
                "SELECT * FROM cutover_receipts ORDER BY issued_at"
            )
        return [CutoverService._receipt_dict(row) for row in rows]

    @staticmethod
    def confirm_receipt(receipt_id: str) -> dict[str, Any] | None:
        with store.transaction() as db:
            row = db.execute(
                "SELECT receipt_id FROM cutover_receipts WHERE receipt_id=?",
                (receipt_id,),
            ).fetchone()
            if row is None:
                return None
            db.execute(
                "UPDATE cutover_receipts SET status='切换成功', confirmed_at=? "
                "WHERE receipt_id=?",
                (_now(), receipt_id),
            )
        return CutoverService.get_receipt(receipt_id)

    @staticmethod
    def latest_active_receipt() -> dict[str, Any] | None:
        """当前实例最近一次成功切换的回执，用于数据汇总页关联展示。"""
        row = store.query_one(
            "SELECT * FROM cutover_receipts WHERE status IN ('已复制','切换成功') "
            "ORDER BY issued_at DESC LIMIT 1"
        )
        return CutoverService._receipt_dict(row) if row else None

    @staticmethod
    def _receipt_dict(row: sqlite3.Row) -> dict[str, Any]:
        data = dict(row)
        data["row_counts"] = json.loads(data["row_counts"])
        return data

    # ---------- 幂等公告 ----------

    @staticmethod
    def publish_disclosure(
        values: dict[str, Any], idempotency_key: str
    ) -> tuple[dict[str, Any], bool]:
        """发布信息公开公告；同一幂等键重做返回首次结果，不产生第二份有效公告。

        返回 (公告, 首次创建?)。
        """
        existing = store.find_idempotency(idempotency_key)
        if existing is not None:
            return existing["response"]["entry"], False
        with store.edit(DISCLOSURE_MODULE):
            rows = store.rows(DISCLOSURE_MODULE)
            entry: dict[str, Any] = {
                "id": max((int(r.get("id", 0)) for r in rows), default=0) + 1
            }
            fields = [
                "公开事项", "公开内容", "公开渠道", "公开时间", "反馈情况",
                "发布人", "发布日期", "备注说明", "所属季度", "关联汇总",
                "公开范围标签", "切换回执",
            ]
            entry.update({field: values.get(field, "") for field in fields})
            if not entry["发布日期"]:
                entry["发布日期"] = _now().split(" ")[0]
            if not entry["公开时间"]:
                entry["公开时间"] = entry["发布日期"]
            entry["status"] = "已公开"
            entry["pending"] = False
            entry["abnormal"] = False
            rows.append(entry)
            store.remember_idempotency(
                idempotency_key,
                "publish_disclosure",
                {"entry": entry},
            )
        return entry, True

    # ---------- 原公告意见 ----------

    @staticmethod
    def add_feedback(
        disclose_id: int,
        content: str,
        idempotency_key: str,
    ) -> tuple[dict[str, Any] | None, str]:
        """对原公告提交意见，意见落入原季度与原公开范围；重做不重复受理。"""
        existing = store.find_idempotency(idempotency_key)
        if existing is not None:
            return existing["response"]["feedback"], "该意见请求已受理，返回首次受理回执"
        disclosure = store.find(DISCLOSURE_MODULE, disclose_id)
        if disclosure is None:
            return None, f"公开档案 {disclose_id} 不存在或已归档"
        quarter = disclosure.get("所属季度", "")
        scope_tag = disclosure.get("公开范围标签", disclosure.get("公开渠道", ""))
        receipt_id = disclosure.get("切换回执", "")
        with store.transaction() as db:
            cur = db.execute(
                """
                INSERT INTO disclose_feedback
                (idempotency_key, disclose_id, quarter, scope_tag, receipt_id, content)
                VALUES (?,?,?,?,?,?)
                """,
                (idempotency_key, disclose_id, quarter, scope_tag, receipt_id, content),
            )
            feedback_id = cur.lastrowid
            feedback = {
                "feedback_id": feedback_id,
                "idempotency_key": idempotency_key,
                "disclose_id": disclose_id,
                "quarter": quarter,
                "scope_tag": scope_tag,
                "receipt_id": receipt_id,
                "content": content,
                "公开事项": disclosure.get("公开事项", ""),
            }
            store.remember_idempotency(
                idempotency_key, "disclose_feedback", {"feedback": feedback}
            )
        return feedback, "意见已进入原季度与原公开范围"

    @staticmethod
    def list_feedback(disclose_id: int | None = None) -> list[dict[str, Any]]:
        if disclose_id is None:
            rows = store.query_all(
                "SELECT * FROM disclose_feedback ORDER BY feedback_id"
            )
        else:
            rows = store.query_all(
                "SELECT * FROM disclose_feedback WHERE disclose_id=? ORDER BY feedback_id",
                (disclose_id,),
            )
        return [dict(row) for row in rows]

    # ---------- 两阶段归档 ----------

    @staticmethod
    def request_archive(
        summary_id: int, idempotency_key: str
    ) -> tuple[dict[str, Any] | None, str]:
        """归档请求第一阶段：受理。同季度已有已确认归档则拒绝；未受理请求可接续确认。"""
        existing = store.find_idempotency(idempotency_key)
        if existing is not None:
            return existing["response"]["request"], "该归档请求已受理，返回首次受理回执"
        summary = store.find(SUMMARY_MODULE, summary_id)
        if summary is None:
            return None, f"汇总报表 {summary_id} 不存在或已归档"
        quarter = summary.get("时间周期", "")
        request_id = f"ARCH-{quarter}-{summary_id}"
        with store.transaction() as db:
            # 同季度两次归档临近切换：已确认的归档对第二请求构成硬约束。
            confirmed = db.execute(
                "SELECT request_id FROM archive_requests WHERE quarter=? AND status='已确认'",
                (quarter,),
            ).fetchone()
            if confirmed is not None or summary.get("status") == "已归档":
                return None, f"{quarter}已存在已确认归档（{confirmed[0] if confirmed else request_id}），不得重复归档"
            db.execute(
                """
                INSERT OR IGNORE INTO archive_requests
                (request_id, idempotency_key, summary_id, quarter, status, detail)
                VALUES (?,?,?,?,?,?)
                """,
                (
                    request_id, idempotency_key, summary_id, quarter,
                    "待受理", "归档请求已登记，等待对方回包确认",
                ),
            )
            row = db.execute(
                "SELECT * FROM archive_requests WHERE request_id=?", (request_id,)
            ).fetchone()
            request = dict(row)
            store.remember_idempotency(
                idempotency_key, "archive_request", {"request": request}
            )
        return request, "归档请求已受理，等待确认"

    @staticmethod
    def confirm_archive(request_id: str) -> tuple[dict[str, Any] | None, str]:
        """归档请求第二阶段：回包确认，驱动汇总状态到已归档；可接续未受理记录。"""
        with store.transaction() as db:
            row = db.execute(
                "SELECT * FROM archive_requests WHERE request_id=?", (request_id,)
            ).fetchone()
            if row is None:
                return None, f"归档请求 {request_id} 不存在"
            request = dict(row)
            if request["status"] == "已确认":
                return request, "该归档已确认，重复确认不再产生第二份有效归档"
            quarter = request["quarter"]
            other = db.execute(
                "SELECT request_id FROM archive_requests WHERE quarter=? AND status='已确认'",
                (quarter,),
            ).fetchone()
            if other is not None:
                return None, f"{quarter}已存在已确认归档 {other[0]}，确认被阻止"
            db.execute(
                "UPDATE archive_requests SET status='已确认', detail=?, confirmed_at=? "
                "WHERE request_id=?",
                ("回包已确认，归档完成", _now(), request_id),
            )
        # 状态流转放到模块自己的写事务中，路由层不做业务判断的约定由服务内部保持。
        with store.edit(SUMMARY_MODULE):
            summary = store.find(SUMMARY_MODULE, request["summary_id"])
            if summary is not None and summary.get("status") != "已归档":
                summary["status"] = "已归档"
                summary["pending"] = False
        final_request = store.query_one(
            "SELECT * FROM archive_requests WHERE request_id=?", (request_id,)
        )
        return dict(final_request), "归档已确认"  # type: ignore[arg-type]

    @staticmethod
    def list_archive_requests(quarter: str | None = None) -> list[dict[str, Any]]:
        if quarter:
            rows = store.query_all(
                "SELECT * FROM archive_requests WHERE quarter=? ORDER BY created_at",
                (quarter,),
            )
        else:
            rows = store.query_all(
                "SELECT * FROM archive_requests ORDER BY created_at"
            )
        return [dict(row) for row in rows]

    # ---------- 配对与页面关联 ----------

    @staticmethod
    def paired_disclosures() -> list[dict[str, Any]]:
        """迁移期间已确认发布的公告与其原汇总保持配对的核查视图。"""
        summaries = {row["id"]: row for row in store.rows(SUMMARY_MODULE)}
        paired = []
        for row in store.rows(DISCLOSURE_MODULE):
            link = row.get("关联汇总", "")
            summary_id = int(link) if str(link).isdigit() else None
            paired.append(
                {
                    "disclose_id": row["id"],
                    "公开事项": row.get("公开事项", ""),
                    "所属季度": row.get("所属季度", ""),
                    "公开范围标签": row.get("公开范围标签", ""),
                    "关联汇总": summary_id,
                    "汇总季度": summaries.get(summary_id, {}).get("时间周期", "")
                    if summary_id else "",
                    "切换回执": row.get("切换回执", ""),
                    "status": row.get("status", ""),
                    "配对完整": bool(summary_id and summary_id in summaries),
                }
            )
        return paired

    @staticmethod
    def summary_page() -> list[dict[str, Any]]:
        """数据汇总页面：每条汇总关联持久卷切换回执，确认按时发布的报告。"""
        latest = CutoverService.latest_active_receipt()
        result = []
        for row in store.rows(SUMMARY_MODULE):
            result.append(
                {
                    "summary_id": row["id"],
                    "时间周期": row.get("时间周期", ""),
                    "汇总范围": row.get("汇总范围", ""),
                    "status": row.get("status", ""),
                    "按时发布": row.get("status") in ("已发布", "已归档"),
                    "receipt": latest,
                }
            )
        return result


cutover_service = CutoverService()
