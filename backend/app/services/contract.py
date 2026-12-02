"""合同登记领域服务：支持基于模板创建、生成证据视图、完成段落更正，与条款扫描和版本比对联动。"""
from __future__ import annotations

import copy
import re
from typing import Any

from app.services.base import BaseModuleService
from app.store import store


class ContractService(BaseModuleService):
    MODULE = "contract"
    ENTITY = "合同"
    OPERATION_TERM = "登记合同"
    LIST_FIELDS = ["合同名称", "签约主体", "合同金额", "签署日期", "登记编号", "负责人", "生效版本", "备注说明", "基于模板"]
    REQUIRED_FIELDS = ["合同名称", "签约主体", "合同金额"]
    STATUS_ORDER = ["草稿", "待确认", "已确认", "已撤回"]
    ACTION_RULES = {"登记合同": "已确认", "提交确认": "待确认", "撤回记录": "已撤回"}
    NEGATIVE_ACTIONS = ["撤回记录"]

    def _create_entry(self, values: dict[str, Any]) -> tuple[dict[str, Any] | None, list[str]]:
        entry, missing = super()._create_entry(values)
        if entry is None:
            return None, missing

        # 如果指定了模板ID，从模板复制字段
        template_id = values.get("基于模板")
        if template_id:
            template_rows = store.rows("template")
            for tmpl in template_rows:
                if str(tmpl.get("id")) == str(template_id):
                    entry["模板名称"] = tmpl.get("模板名称", "")
                    entry["备注说明"] = f"基于模板「{tmpl.get('模板名称', '')}」创建"
                    break

        # 基于模板的合同标记为已确认
        if template_id:
            entry["status"] = "已确认"
            entry["pending"] = False

        return entry, []

    def create_from_template(self, template_id: int, contract_name: str, party: str, amount: float) -> dict[str, Any] | None:
        """从模板创建合同。"""
        from app.store import store

        tmpl = store.find("template", template_id)
        if tmpl is None:
            return None
        values = {
            "合同名称": contract_name,
            "签约主体": party,
            "合同金额": amount,
            "基于模板": str(template_id),
        }
        entry_result, missing = self.create_entry(values)
        if entry_result is None:
            return None
        return entry_result

    # 与 compare 联动：返回当前合同的版本信息供比对
    def get_contract_versions(self) -> list[dict[str, Any]]:
        """返回所有已确认合同的版本列表，供版本比对模块使用。"""
        rows = store.rows(self.MODULE)
        return [
            {"id": row["id"], "name": row.get("合同名称", ""), "party": row.get("签约主体", ""),
             "version": row.get("生效版本", ""), "date": row.get("签署日期", "")}
            for row in rows if row.get("status") == "已确认"
        ]

    # ---------- 证据视图入口 ----------

    def run_action(self, entry_id: int, action: str, remark: str | None = None) -> tuple[dict[str, Any] | None, str]:
        if action == "生成证据视图":
            return self._generate_evidence_view(entry_id)
        if action == "完成更正":
            return self._complete_corrections(entry_id)
        return super().run_action(entry_id, action, remark)

    def _generate_evidence_view(self, entry_id: int) -> tuple[dict[str, Any] | None, str]:
        """按合同条款生成审查证据视图；同一版本只保留一份有效视图。"""
        contract = store.find(self.MODULE, entry_id)
        if contract is None:
            return None, f"{self.ENTITY} {entry_id} 不存在或已归档"
        from app.services.evidence_view import EvidenceViewService
        svc = EvidenceViewService()
        version = str(contract.get("生效版本", ""))
        existing = svc.find_active_view(contract["id"], version)
        if existing is not None:
            return contract, (
                f"当前版本{version}已存在证据视图{existing.get('登记编号', '')}，无需重复生成"
            )
        entry, missing = svc.create_entry({"所属合同": contract.get("合同名称", "")})
        if entry is None:
            return None, "；".join(missing) or "生成证据视图失败"
        return store.find(self.MODULE, entry_id), (
            f"已生成证据视图{entry.get('登记编号', '')}（{entry.get('备注说明', '')}），"
            "请到证据视图模块核对并提交派发"
        )

    # ---------- 段落更正 ----------

    def _complete_corrections(self, entry_id: int) -> tuple[dict[str, Any] | None, str]:
        """补齐正在更正的段落：生成新版本快照，并解除依赖段落的任务阻断。"""
        with store.edit(self.MODULE):
            contract = store.find(self.MODULE, entry_id)
            if contract is None:
                return None, f"{self.ENTITY} {entry_id} 不存在或已归档"
            versions = contract.get("_versions") or {}
            current = str(contract.get("生效版本", ""))
            snapshot = versions.get(current)
            if snapshot is None:
                return None, "合同没有可回查的版本内容，无法完成更正"
            new_snapshot = copy.deepcopy(snapshot)
            corrected: list[str] = []
            target_version = ""
            for chapter in new_snapshot.get("chapters", []):
                for clause in chapter.get("clauses", []):
                    correction = clause.get("correction")
                    if clause.get("state") == "更正中" and correction:
                        clause["text"] = correction.get("text", "")
                        clause["state"] = "正常"
                        target_version = correction.get("target_version") or target_version
                        del clause["correction"]
                        corrected.append(str(clause.get("seq", "")))
            if not corrected:
                return None, "没有正在更正的段落"
            new_version = target_version or self._next_version(current)
            versions[new_version] = new_snapshot
            contract["生效版本"] = new_version
            note = str(contract.get("备注说明", ""))
            contract["备注说明"] = f"{note}；{new_version}补齐段落§{'、§'.join(corrected)}"
            contract_id = contract["id"]

        # 解除因缺件被阻断的复核任务，并同步风险条目处置状态
        from app.services.review_task import ReviewTaskService
        unblocked = ReviewTaskService().reevaluate_for_contract(contract_id, new_version)
        if unblocked:
            with store.edit("risk_entry"):
                risk_rows = store.rows("risk_entry")
                for task in unblocked:
                    entry = next((r for r in risk_rows if r.get("_task_id") == task.get("id")), None)
                    if entry is not None and entry.get("处置状态") == "阻断中":
                        entry["处置状态"] = "待领取"
                        entry["备注说明"] = (
                            f"{entry.get('备注说明', '')}\n阻断已解除（{new_version}），可领取"
                        )
        message = (
            f"已完成更正{len(corrected)}段（§{'、§'.join(corrected)}），"
            f"生效版本{current}→{new_version}"
        )
        if unblocked:
            message += f"；解除阻断任务{len(unblocked)}项"
        return store.find(self.MODULE, entry_id), message

    @staticmethod
    def _next_version(current: str) -> str:
        match = re.fullmatch(r"v(\d+)\.(\d+)", current or "")
        if match:
            return f"v{match.group(1)}.{int(match.group(2)) + 1}"
        return f"{current or 'v1.0'}-rev1"
