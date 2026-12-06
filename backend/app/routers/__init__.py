"""业务路由汇总：固定流程路由在前，通用资源通配路由在后。"""
from __future__ import annotations

from app.routers import cutover, resource

ROUTERS = [cutover, resource]
