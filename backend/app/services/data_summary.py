"""数据汇总领域服务：字段、状态和动作来自业务配置，数据处理骨架由基类复用。"""
from __future__ import annotations

from app.services.base import BaseModuleService


class DataSummaryService(BaseModuleService):
    MODULE = "data_summary"
    ENTITY = "汇总报表"
    OPERATION_TERM = "开始汇总"
    # 通用动作路径上的同季度归档防线：同一时间周期已有已归档报表时，
    # 「归档备案」被阻止；两阶段受理接口（/api/cutover/...）另有完整约束。
    ACTION_HOLD = {
        "action": "归档备案",
        "source": "data_summary",
        "match_field": "时间周期",
        "source_status": "已归档",
        "message": "同一季度已存在已归档汇总，不得重复归档",
    }
    LIST_FIELDS = ["汇总范围", "时间周期", "详查地块", "超标地块", "修复进度", "编制人", "编制日期", "备注说明"]
    REQUIRED_FIELDS = ["汇总范围", "时间周期", "详查地块"]
    STATUS_ORDER = ["待汇总", "已汇总", "已审核", "已发布", "已归档"]
    ACTION_RULES = {"开始汇总": "已汇总", "完成汇总": "已审核", "审核发布": "已发布", "归档备案": "已归档"}
    NEGATIVE_ACTIONS = []
