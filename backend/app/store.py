"""Durable module records; a write transaction holds its snapshot through validation.

除业务模块表外，还承载迁移与受理流程所需的持久表：

- idempotency        幂等键 → 首次响应，保证同一原请求重做不产生第二份有效记录
- cutover_receipts   持久卷切换回执，随库复制，旧地址读到的回执在新实例继续可查
- archive_requests   数据汇总归档的两阶段受理（待受理/已确认），未受理记录可接续
- disclose_feedback  针对原公告提交的意见，保留原季度与原公开范围
"""

from contextlib import closing, contextmanager
from contextvars import ContextVar
import json
import os
from pathlib import Path
import sqlite3
from typing import Any, Iterator

from app.seed import SEED_ROWS

# 迁移/流程表结构同时被迁移工具（ops/migrate-volume.py）复用，
# 集中定义避免两边 DDL 漂移。
EXTRA_DDL = [
    """
    CREATE TABLE IF NOT EXISTS idempotency (
        idempotency_key TEXT PRIMARY KEY,
        scope TEXT NOT NULL,
        response TEXT NOT NULL,
        created_at TEXT NOT NULL DEFAULT (datetime('now'))
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS cutover_receipts (
        receipt_id TEXT PRIMARY KEY,
        quarter TEXT NOT NULL,
        source_path TEXT NOT NULL,
        target_path TEXT NOT NULL,
        source_sha256 TEXT NOT NULL,
        target_sha256 TEXT NOT NULL,
        row_counts TEXT NOT NULL,
        status TEXT NOT NULL,
        failure_reason TEXT NOT NULL DEFAULT '',
        previous_receipt_id TEXT NOT NULL DEFAULT '',
        issued_at TEXT NOT NULL DEFAULT (datetime('now')),
        confirmed_at TEXT NOT NULL DEFAULT ''
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS archive_requests (
        request_id TEXT PRIMARY KEY,
        idempotency_key TEXT NOT NULL UNIQUE,
        summary_id INTEGER NOT NULL,
        quarter TEXT NOT NULL,
        status TEXT NOT NULL,
        detail TEXT NOT NULL DEFAULT '',
        created_at TEXT NOT NULL DEFAULT (datetime('now')),
        confirmed_at TEXT NOT NULL DEFAULT ''
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS disclose_feedback (
        feedback_id INTEGER PRIMARY KEY AUTOINCREMENT,
        idempotency_key TEXT NOT NULL UNIQUE,
        disclose_id INTEGER NOT NULL,
        quarter TEXT NOT NULL,
        scope_tag TEXT NOT NULL,
        receipt_id TEXT NOT NULL DEFAULT '',
        content TEXT NOT NULL,
        created_at TEXT NOT NULL DEFAULT (datetime('now'))
    )
    """,
]


class Store:
    def __init__(self):
        self.path = Path(os.environ.get("WORKBENCH_DB", "runtime/workbench.sqlite3"))
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.active = ContextVar("workbench_transaction", default=None)
        with closing(self.connect()) as db, db:
            db.execute(
                "CREATE TABLE IF NOT EXISTS modules (name TEXT PRIMARY KEY, records TEXT NOT NULL)"
            )
            # 仅补齐缺失模块，INSERT OR IGNORE 永不覆盖同编号记录的实际内容，
            # 因此新实例启动时示例数据不会覆盖迁移前已发布的公告。
            db.executemany(
                "INSERT OR IGNORE INTO modules VALUES (?,?)",
                [
                    (name, json.dumps(rows, ensure_ascii=False))
                    for name, rows in SEED_ROWS.items()
                ],
            )
            for ddl in EXTRA_DDL:
                db.execute(ddl)

    def connect(self):
        return sqlite3.connect(self.path, timeout=10)

    @contextmanager
    def transaction(self) -> Iterator[sqlite3.Connection]:
        """通用写事务：迁移回执、受理单等非 modules 表使用。"""
        with closing(self.connect()) as db, db:
            db.row_factory = sqlite3.Row
            db.execute("BEGIN IMMEDIATE")
            token = self.active.set((db, "", []))
            try:
                yield db
            finally:
                self.active.reset(token)

    @contextmanager
    def edit(self, module):
        with closing(self.connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            records = self.read(db, module)
            token = self.active.set((db, module, records))
            try:
                yield
                db.execute(
                    "UPDATE modules SET records=? WHERE name=?",
                    (json.dumps(records, ensure_ascii=False), module),
                )
            finally:
                self.active.reset(token)

    @staticmethod
    def read(db, module):
        row = db.execute(
            "SELECT records FROM modules WHERE name=?", (module,)
        ).fetchone()
        return json.loads(row[0]) if row else []

    def query_all(self, sql: str, params: tuple = ()) -> list[sqlite3.Row]:
        with closing(self.connect()) as db:
            db.row_factory = sqlite3.Row
            return list(db.execute(sql, params).fetchall())

    def query_one(self, sql: str, params: tuple = ()) -> sqlite3.Row | None:
        with closing(self.connect()) as db:
            db.row_factory = sqlite3.Row
            return db.execute(sql, params).fetchone()

    def active_db(self) -> sqlite3.Connection | None:
        active = self.active.get()
        return active[0] if active else None

    # ---------- 幂等 ----------

    def find_idempotency(self, key: str) -> dict[str, Any] | None:
        row = self.query_one(
            "SELECT scope, response FROM idempotency WHERE idempotency_key=?",
            (key,),
        )
        if row is None:
            return None
        return {"scope": row["scope"], "response": json.loads(row["response"])}

    def remember_idempotency(self, key: str, scope: str, response: dict[str, Any]) -> None:
        db = self.active_db()
        if db is None:
            raise RuntimeError("remember_idempotency 必须在写事务内调用")
        db.execute(
            "INSERT OR IGNORE INTO idempotency (idempotency_key, scope, response) VALUES (?,?,?)",
            (key, scope, json.dumps(response, ensure_ascii=False)),
        )

    def module_names(self):
        return sorted(SEED_ROWS)

    def rows(self, module):
        active = self.active.get()
        if active:
            db, current, records = active
            return records if module == current else self.read(db, module)
        with closing(self.connect()) as db:
            return self.read(db, module)

    def find(self, module, entry_id):
        return next((row for row in self.rows(module) if row["id"] == entry_id), None)

    def overview(self):
        with closing(self.connect()) as db:
            modules = []
            for key, encoded in db.execute(
                "SELECT name, records FROM modules ORDER BY name"
            ):
                rows = json.loads(encoded)
                modules.append(
                    dict(
                        name=key,
                        created=len(rows),
                        pending=sum(bool(r.get("pending")) for r in rows),
                        abnormal=sum(bool(r.get("abnormal")) for r in rows),
                    )
                )
        cards = [{"label": "业务模块", "value": len(modules)}]
        for field, label in [
            ("created", "记录总数"),
            ("pending", "待处理"),
            ("abnormal", "异常量"),
        ]:
            cards.append({"label": label, "value": sum(row[field] for row in modules)})
        return {"cards": cards, "modules": modules}


store = Store()
