"""审批流程领域服务：审批通过后触发签章流程，关联修正建议。"""
from __future__ import annotations

from typing import Any

from app.services.base import BaseModuleService
from app.store import store


class ApprovalService(BaseModuleService):
    MODULE = "approval"
    ENTITY = "审批节点"
    OPERATION_TERM = "审批通过"
    LIST_FIELDS = ["审批人", "审批意见", "审批时间", "流转状态", "登记编号", "负责人", "生效版本", "备注说明"]
    REQUIRED_FIELDS = ["审批人", "审批意见", "审批时间"]
    STATUS_ORDER = ["草稿", "待确认", "已确认", "已撤回"]
    ACTION_RULES = {"审批通过": "已确认", "提交确认": "待确认", "撤回记录": "已撤回"}
    NEGATIVE_ACTIONS = ["撤回记录"]

    def run_action(self, entry_id: int, action: str, remark: str | None = None) -> tuple[dict[str, Any] | None, str]:
        """审批通过后自动创建签章记录。"""
        with store.edit(self.MODULE):
            entry, msg = super()._run_action(entry_id, action, remark)
        # 在 edit 上下文外创建跨模块记录
        if entry and action == "审批通过":
            entry["流转状态"] = str(entry.get("流转状态", "")).replace("待审批", "已审批")
            self._create_stamp_record(entry)
        return entry, msg

    def _create_stamp_record(self, approval: dict[str, Any]) -> None:
        """审批通过后自动创建签章记录到签章管理模块。"""
        with store.edit("stamp"):
            stamp_rows = store.rows("stamp")
            max_id = max((int(row.get("id", 0)) for row in stamp_rows), default=0) + 1

            stamp_record = {
                "id": max_id,
                "签章类型": "合同专用章",
                "用章时间": approval.get("审批时间", ""),
                "用章人员": approval.get("审批人", ""),
                "审批单号": approval.get("登记编号", ""),
                "登记编号": f"STAM-{max_id:04d}",
                "负责人": approval.get("审批人", ""),
                "生效版本": approval.get("生效版本", ""),
                "备注说明": f"审批通过后自动生成签章申请\n"
                           f"关联审批：{approval.get('登记编号', '')}\n"
                           f"原修正建议：{approval.get('_replacement_code', '')}",
                "status": "草稿",
                "pending": True,
                "abnormal": False,
                "_approval_id": approval.get("id"),
                "_approval_code": approval.get("登记编号", ""),
            }
            stamp_rows.append(stamp_record)

    def get_approval_chain(self, replacement_id: int) -> list[dict[str, Any]]:
        """获取某个修正建议的审批流转链。"""
        rows = store.rows(self.MODULE)
        return sorted(
            [row for row in rows if row.get("_replacement_id") == replacement_id],
            key=lambda r: r.get("id", 0),
        )
