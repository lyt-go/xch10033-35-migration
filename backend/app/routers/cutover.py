"""持久卷切换与受理流程路由。

固定路径必须在 resource 通配路由之前注册（见 app/main.py 与 routers/__init__.py）。
"""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel, Field

from app.services.cutover import cutover_service

router = APIRouter(prefix="/api/cutover", tags=["持久卷切换"])


class ReceiptIn(BaseModel):
    receipt_id: str
    quarter: str
    source_path: str
    target_path: str
    source_sha256: str
    target_sha256: str
    row_counts: dict[str, int] = Field(default_factory=dict)
    status: str
    failure_reason: str = ""
    previous_receipt_id: str = ""
    issued_at: str = ""
    confirmed_at: str = ""


class PublishIn(BaseModel):
    values: dict[str, Any]
    idempotency_key: str


class FeedbackIn(BaseModel):
    content: str
    idempotency_key: str


class ArchiveIn(BaseModel):
    idempotency_key: str


@router.get("/receipts", summary="切换回执列表，可按季度过滤")
def list_receipts(quarter: str | None = Query(default=None)):
    return {"items": cutover_service.list_receipts(quarter)}


@router.get("/receipts/{receipt_id}", summary="按编号核查切换回执（旧地址/新实例均可查）")
def get_receipt(receipt_id: str):
    receipt = cutover_service.get_receipt(receipt_id)
    if receipt is None:
        raise HTTPException(status_code=404, detail=f"切换回执 {receipt_id} 不存在")
    return receipt


@router.post("/receipts", summary="迁移工具登记持久卷切换回执")
def record_receipt(payload: ReceiptIn):
    receipt = cutover_service.record_receipt(payload.model_dump())
    return {"ok": True, "receipt": receipt}


@router.post("/receipts/{receipt_id}/confirm", summary="确认切换成功")
def confirm_receipt(receipt_id: str):
    receipt = cutover_service.confirm_receipt(receipt_id)
    if receipt is None:
        raise HTTPException(status_code=404, detail=f"切换回执 {receipt_id} 不存在")
    return {"ok": True, "receipt": receipt}


@router.post("/publish", summary="幂等发布信息公开公告（同一原请求重做不产生两份有效公告）")
def publish_disclosure(payload: PublishIn):
    entry, created = cutover_service.publish_disclosure(
        payload.values, payload.idempotency_key
    )
    return {
        "ok": True,
        "message": "公告已发布" if created else "原请求已受理，返回首次发布结果",
        "created": created,
        "entry": entry,
    }


@router.post("/public-disclose/{disclose_id}/feedback", summary="对原公告提交意见，进入原季度与原公开范围")
def add_feedback(disclose_id: int, payload: FeedbackIn):
    feedback, message = cutover_service.add_feedback(
        disclose_id, payload.content, payload.idempotency_key
    )
    if feedback is None:
        raise HTTPException(status_code=404, detail=message)
    return {"ok": True, "message": message, "feedback": feedback}


@router.get("/public-disclose/feedback", summary="意见受理列表")
def list_feedback(disclose_id: int | None = Query(default=None)):
    return {"items": cutover_service.list_feedback(disclose_id)}


@router.post("/data-summary/{summary_id}/archive", summary="归档请求第一阶段：受理")
def request_archive(summary_id: int, payload: ArchiveIn):
    request, message = cutover_service.request_archive(
        summary_id, payload.idempotency_key
    )
    if request is None:
        raise HTTPException(status_code=409, detail=message)
    return {"ok": True, "message": message, "request": request}


@router.post("/archive-requests/{request_id}/confirm", summary="归档请求第二阶段：回包确认")
def confirm_archive(request_id: str):
    request, message = cutover_service.confirm_archive(request_id)
    if request is None:
        raise HTTPException(status_code=404, detail=message)
    return {"ok": True, "message": message, "request": request}


@router.get("/archive-requests", summary="归档受理列表，可按季度过滤")
def list_archive_requests(quarter: str | None = Query(default=None)):
    return {"items": cutover_service.list_archive_requests(quarter)}


@router.get("/pairing", summary="已发布公告与原汇总配对核查")
def pairing():
    return {"items": cutover_service.paired_disclosures()}


@router.get("/summary-page", summary="数据汇总页（关联持久卷切换回执）")
def summary_page():
    return {"items": cutover_service.summary_page()}
