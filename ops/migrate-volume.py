#!/usr/bin/env python3
"""SQLite 持久卷存量迁移工具（在一次性迁移容器内运行）。

设计目标（对应用户验收要求）：
- 在线一致性复制：用 sqlite3 在线 backup API，复制前对源库执行 WAL 检查点，
  旧容器仍可提供服务时得到一致快照，复制期间旧库后续写入不会进入目标库；
- 可核查：复制前后分别计算规范化模块指纹（每模块 SHA-256 + 行数 + 总摘要），
  指纹一致才允许切换，不一致即失败，不改动源库；
- 回执持久：切换回执写入源库与目标库两边的 cutover_receipts 表，
  旧地址读到的回执在新实例（命名卷）继续可查；
- 受控失败：--fail-after-copy 复制成功后、切换确认前注入失败，
  用于演练「恢复一次失败切换」与回滚；
- 不覆盖：目标库已含同编号真实记录时拒绝覆盖（--force 除外）。

本工具刻意只依赖标准库，且通过 sys.path 仅复用应用侧的两处纯逻辑：
app.seed（模块清单）与 app.services.cutover.db_fingerprint（统一指纹口径）。
"""
from __future__ import annotations

import argparse
import json
import os
import sqlite3
import sys
import uuid
from datetime import datetime
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parents[1] / "backend"
sys.path.insert(0, str(BACKEND_DIR))

from app.services.cutover import db_fingerprint  # noqa: E402  (sys.path 引导后导入)
from app.store import EXTRA_DDL  # noqa: E402


def now() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def ensure_extra_tables(db_path: Path) -> None:
    conn = sqlite3.connect(db_path)
    try:
        conn.execute("CREATE TABLE IF NOT EXISTS modules (name TEXT PRIMARY KEY, records TEXT NOT NULL)")
        for ddl in EXTRA_DDL:
            conn.execute(ddl)
        conn.commit()
    finally:
        conn.close()


def checkpoint_source(db_path: Path) -> None:
    """把 WAL 合并回主库，保证 backup 拿到的是包含已确认发布的完整快照。"""
    conn = sqlite3.connect(db_path)
    try:
        conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        conn.commit()
    finally:
        conn.close()


def online_copy(src: Path, dst: Path, force: bool) -> None:
    dst.parent.mkdir(parents=True, exist_ok=True)
    if dst.exists():
        if not force:
            raise SystemExit(
                f"目标库 {dst} 已存在；为避免示例数据或二次迁移覆盖真实记录，"
                "请显式使用 --force 后再执行"
            )
        dst.unlink()
    # 顺带清理可能残留的 WAL 侧车文件。
    for suffix in ("-wal", "-shm"):
        side = Path(str(dst) + suffix)
        if side.exists():
            side.unlink()
    source = sqlite3.connect(src)
    target = sqlite3.connect(dst)
    try:
        source.backup(target)
        target.commit()
    finally:
        target.close()
        source.close()


def would_overwrite_real_rows(src: Path, dst: Path) -> str:
    """新实例不可用示例数据覆盖旧公告：检测同编号记录内容冲突。"""
    s = sqlite3.connect(src)
    d = sqlite3.connect(dst)
    try:
        src_rows = dict(s.execute("SELECT name, records FROM modules").fetchall())
        for name, encoded in d.execute("SELECT name, records FROM modules"):
            if name not in src_rows:
                continue
            if encoded != src_rows[name]:
                return f"模块 {name} 存在同编号但内容不同的记录，拒绝覆盖"
    finally:
        d.close()
        s.close()
    return ""


def write_receipt(db_path: Path, receipt: dict) -> None:
    ensure_extra_tables(db_path)
    conn = sqlite3.connect(db_path)
    try:
        conn.execute(
            """
            INSERT OR REPLACE INTO cutover_receipts
            (receipt_id, quarter, source_path, target_path, source_sha256,
             target_sha256, row_counts, status, failure_reason,
             previous_receipt_id, issued_at, confirmed_at)
            VALUES (?,?,?,?,?,?,?,?,?,?,?,?)
            """,
            (
                receipt["receipt_id"], receipt["quarter"],
                receipt["source_path"], receipt["target_path"],
                receipt["source_sha256"], receipt["target_sha256"],
                json.dumps(receipt["row_counts"], ensure_ascii=False),
                receipt["status"], receipt.get("failure_reason", ""),
                receipt.get("previous_receipt_id", ""),
                receipt.get("issued_at", now()),
                receipt.get("confirmed_at", ""),
            ),
        )
        conn.commit()
    finally:
        conn.close()


def latest_receipt_id(db_path: Path) -> str:
    if not db_path.exists():
        return ""
    conn = sqlite3.connect(db_path)
    try:
        rows = conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name='cutover_receipts'"
        ).fetchall()
        if not rows:
            return ""
        row = conn.execute(
            "SELECT receipt_id FROM cutover_receipts ORDER BY issued_at DESC LIMIT 1"
        ).fetchone()
        return row[0] if row else ""
    finally:
        conn.close()


def main() -> int:
    parser = argparse.ArgumentParser(description="SQLite 存量迁移到命名卷")
    parser.add_argument("--source", required=True, help="源库路径（旧实例匿名/绑定卷）")
    parser.add_argument("--target", required=True, help="目标库路径（命名卷挂载点）")
    parser.add_argument("--quarter", required=True, help="关联季度，如 2026年Q3")
    parser.add_argument("--fail-after-copy", action="store_true",
                        help="复制并校验成功后注入失败，演练失败切换与回滚")
    parser.add_argument("--force", action="store_true", help="允许覆盖已存在的目标库")
    parser.add_argument("--receipt-id", default="", help="复用回执编号（重试用）")
    args = parser.parse_args()

    src = Path(args.source)
    dst = Path(args.target)
    if not src.exists():
        print(f"[migrate] 源库不存在：{src}", file=sys.stderr)
        return 2

    print(f"[migrate] 1/6 源库 WAL 检查点：{src}")
    checkpoint_source(src)

    print("[migrate] 2/6 计算源库指纹")
    src_fp = db_fingerprint(str(src))
    print(f"          源摘要 {src_fp['sha256'][:16]}… 模块数 {len(src_fp['row_counts'])}")

    print(f"[migrate] 3/6 在线一致性复制 → {dst}")
    online_copy(src, dst, args.force)

    print("[migrate] 4/6 计算目标库指纹并逐模块比对")
    dst_fp = db_fingerprint(str(dst))
    if src_fp["modules"] != dst_fp["modules"] or src_fp["row_counts"] != dst_fp["row_counts"]:
        print("[migrate] 指纹不一致，迁移失败，源库未改动", file=sys.stderr)
        print(f"          src={src_fp}", file=sys.stderr)
        print(f"          dst={dst_fp}", file=sys.stderr)
        return 3
    print("          逐模块 SHA-256 与行数全部一致")

    conflict = would_overwrite_real_rows(src, dst)
    if conflict:
        print(f"[migrate] {conflict}", file=sys.stderr)
        return 4

    receipt_id = args.receipt_id or f"RCP-{args.quarter}-{uuid.uuid4().hex[:8]}"
    receipt = {
        "receipt_id": receipt_id,
        "quarter": args.quarter,
        "source_path": str(src),
        "target_path": str(dst),
        "source_sha256": src_fp["sha256"],
        "target_sha256": dst_fp["sha256"],
        "row_counts": dst_fp["row_counts"],
        "status": "已复制",
        "previous_receipt_id": latest_receipt_id(src),
        "issued_at": now(),
    }

    if args.fail_after_copy:
        receipt["status"] = "切换失败"
        receipt["failure_reason"] = "受控注入：复制成功后、切换确认前中断"
        write_receipt(src, receipt)
        write_receipt(dst, receipt)
        print("[migrate] 5/6 已注入失败：回执标记为「切换失败」并写入两侧库")
        print(f"          receipt_id={receipt_id}")
        print("[migrate] 6/6 未确认切换；请执行回滚流程回到源库", file=sys.stderr)
        return 5

    receipt["status"] = "切换成功"
    receipt["confirmed_at"] = now()
    # 先写目标（新实例要能查到），再写源（旧地址继续可查）。
    write_receipt(dst, receipt)
    write_receipt(src, receipt)
    print("[migrate] 5/6 切换回执已写入源库与目标库")
    print(f"          receipt_id={receipt_id} status=切换成功")
    print("[migrate] 6/6 完成：可将 WORKBENCH_DB 指向命名卷并重建容器")
    print(json.dumps({"ok": True, "receipt": receipt}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
