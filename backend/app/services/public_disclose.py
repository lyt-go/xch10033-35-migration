"""信息公开领域服务：字段、状态和动作来自业务配置，数据处理骨架由基类复用。"""
from __future__ import annotations

from app.services.base import BaseModuleService


class PublicDiscloseService(BaseModuleService):
    MODULE = "public_disclose"
    ENTITY = "公开档案"
    OPERATION_TERM = "编制公开"
    ACTION_HOLD = None
    LIST_FIELDS = [
        "公开事项", "公开内容", "公开渠道", "公开时间", "反馈情况", "发布人",
        "发布日期", "备注说明",
        # 持久卷切换相关字段：保留原季度、原公开范围与切换回执，
        # 用于重新打开迁移前发布的季度公告。
        "所属季度", "关联汇总", "公开范围标签", "切换回执",
    ]
    REQUIRED_FIELDS = ["公开事项", "公开内容", "公开渠道"]
    STATUS_ORDER = ["待公开", "已公开", "已反馈", "已处理"]
    ACTION_RULES = {"编制公开": "已公开", "发布公示": "已反馈", "收集反馈": "已处理", "处理反馈": "待公开"}
    NEGATIVE_ACTIONS = []
