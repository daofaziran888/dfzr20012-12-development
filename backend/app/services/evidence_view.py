"""证据视图领域服务：按合同章节排列自动归类的条款，支持提交派发分段复核。

证据视图从合同可回查的版本快照生成：每个段落的归类与原文都落在
生成时的合同版本上；更正中的段落不生成，必须说明原因。
"""
from __future__ import annotations

import re
from typing import Any

from app.services.base import BaseModuleService
from app.services.rule_engine import scan_clause
from app.store import store


def classify_paragraph(text: str) -> dict[str, Any]:
    """用本地规则引擎推断段落类别，返回归类、命中规则和风险等级。"""
    findings = scan_clause(text)
    if not findings:
        return {
            "category": "一般条款",
            "rule_name": "",
            "risk_level": "低风险",
            "suggestion": "",
            "resolution": "",
        }
    top = findings[0]
    return {
        "category": top["risk_category"],
        "rule_name": top["rule_name"],
        "risk_level": top["risk_level"],
        "suggestion": top["suggestion"],
        "resolution": top["resolution"],
    }


def parse_paragraph_seqs(remark: str | None) -> list[str] | None:
    """把「§1.1、2.1」这类备注解析成段落号列表；空备注返回 None 表示全部。"""
    if not remark or not remark.strip():
        return None
    parts = re.split(r"[,，、;；\s]+", remark.strip())
    seqs = [part.lstrip("§") for part in parts if part.strip("§ ")]
    return seqs or None


class EvidenceViewService(BaseModuleService):
    MODULE = "evidence_view"
    ENTITY = "证据视图"
    OPERATION_TERM = "提交派发"
    LIST_FIELDS = ["所属合同", "合同版本", "章节数", "已归类条款", "登记编号", "负责人", "生效版本", "备注说明"]
    REQUIRED_FIELDS = ["所属合同"]
    STATUS_ORDER = ["草稿", "已派发", "已撤回", "已办结"]
    ACTION_RULES = {"提交派发": "已派发", "撤回记录": "已撤回"}
    NEGATIVE_ACTIONS = ["撤回记录"]

    # ---------- 生成 ----------

    def _create_entry(self, values: dict[str, Any]) -> tuple[dict[str, Any] | None, list[str]]:
        contract = self._find_contract(values.get("所属合同"))
        if contract is None:
            return None, ["所属合同（未找到匹配合同）"]
        existing = self._active_view_for(contract["id"], str(contract.get("生效版本", "")))
        if existing is not None:
            return None, [f"当前版本已存在证据视图{existing.get('登记编号', '')}，无需重复生成"]
        built = self.build_view_values(contract)
        if built is None:
            return None, ["合同没有可回查的版本内容，无法生成证据视图"]
        merged = {**built, **{k: v for k, v in values.items() if k in self.LIST_FIELDS and v}}
        merged["所属合同"] = contract.get("合同名称", "")
        entry, missing = super()._create_entry(merged)
        if entry is None:
            return None, missing
        entry["登记编号"] = f"VIEW-{entry['id']:04d}"
        entry["_contract_id"] = contract["id"]
        entry["_chapters"] = built["_chapters"]
        return entry, []

    def _find_contract(self, key: Any) -> dict[str, Any] | None:
        text = str(key or "").strip()
        if not text:
            return None
        for row in store.rows("contract"):
            if str(row.get("id")) == text or row.get("合同名称") == text:
                return row
        return None

    def _active_view_for(self, contract_id: int, version: str) -> dict[str, Any] | None:
        return self.find_active_view(contract_id, version)

    def find_active_view(self, contract_id: int, version: str) -> dict[str, Any] | None:
        for row in store.rows(self.MODULE):
            if (row.get("_contract_id") == contract_id
                    and row.get("合同版本") == version
                    and row.get("status") != "已撤回"):
                return row
        return None

    def build_view_values(self, contract: dict[str, Any]) -> dict[str, Any] | None:
        """从合同当前版本快照生成章节结构；更正中的段落不生成并说明原因。"""
        version = str(contract.get("生效版本", ""))
        versions = contract.get("_versions") or {}
        snapshot = versions.get(version)
        if not snapshot:
            return None
        chapters: list[dict[str, Any]] = []
        generated_count = 0
        missing_count = 0
        for chapter in sorted(snapshot.get("chapters", []), key=lambda c: c.get("order", 0)):
            clauses: list[dict[str, Any]] = []
            for clause in chapter.get("clauses", []):
                base = {
                    "seq": clause.get("seq", ""),
                    "title": clause.get("title", ""),
                    "version": version,
                    "depends_on": list(clause.get("depends_on") or []),
                }
                text = str(clause.get("text") or "").strip()
                if clause.get("state") == "更正中":
                    clauses.append({**base, "generated": False,
                                    "reason": "该段正在更正，缺少可回查的稳定文本"})
                    missing_count += 1
                    continue
                if not text:
                    clauses.append({**base, "generated": False,
                                    "reason": "段落文本为空，无法归类"})
                    missing_count += 1
                    continue
                classified = classify_paragraph(text)
                clauses.append({
                    **base,
                    "generated": True,
                    "original": text,
                    "category": classified["category"],
                    "rule_name": classified["rule_name"],
                    "risk_level": classified["risk_level"],
                    "suggestion": classified["suggestion"],
                    "resolution": classified["resolution"],
                })
                generated_count += 1
            chapters.append({"order": chapter.get("order", 0),
                             "title": chapter.get("title", ""), "clauses": clauses})
        note = f"按{version}生成，共{len(chapters)}章{generated_count}条"
        if missing_count:
            note += f"，{missing_count}段未生成（原因见各段）"
        return {
            "所属合同": contract.get("合同名称", ""),
            "合同版本": version,
            "章节数": len(chapters),
            "已归类条款": generated_count,
            "负责人": contract.get("负责人", ""),
            "生效版本": version,
            "备注说明": note,
            "_chapters": chapters,
        }

    # ---------- 派发 ----------

    def run_action(self, entry_id: int, action: str, remark: str | None = None) -> tuple[dict[str, Any] | None, str]:
        if action == "提交派发":
            return self._submit_dispatch(entry_id, remark)
        return super().run_action(entry_id, action, remark)

    def _submit_dispatch(self, entry_id: int, remark: str | None) -> tuple[dict[str, Any] | None, str]:
        """主审提交派发：整份合同或备注指定的段落。恢复已派出的会话不重复派单。"""
        with store.edit(self.MODULE):
            view = store.find(self.MODULE, entry_id)
            if view is None:
                return None, f"{self.ENTITY} {entry_id} 不存在或已归档"
            if view.get("status") == "已撤回":
                return None, "证据视图已撤回，不能提交派发"
            if view.get("status") == "已办结":
                return None, "证据视图已办结，不再派发"
            generated = [c for ch in view.get("_chapters", []) for c in ch["clauses"]
                         if c.get("generated")]
            if not generated:
                return None, "证据视图没有可派发的条款"
            view["status"] = "已派发"
            view["pending"] = True
            view_snapshot = dict(view)

        from app.services.dispatch import DispatchService
        seqs = parse_paragraph_seqs(remark)
        receipt, created, notes = DispatchService().dispatch_view(view_snapshot, seqs)

        with store.edit(self.MODULE):
            view = store.find(self.MODULE, entry_id)
            if view is not None and not view.get("_dispatch_id"):
                view["_dispatch_id"] = receipt["id"]

        if created:
            message = (
                f"已提交派发，生成回执{receipt.get('登记编号', '')}："
                f"任务{receipt.get('任务数', 0)}项（阻断{receipt.get('_blocked_count', 0)}项）"
            )
        else:
            message = (
                f"证据视图已派发过，恢复原回执{receipt.get('登记编号', '')}，未重复派单；"
                f"当前任务{receipt.get('任务数', 0)}项"
            )
        if notes:
            message += "；" + "；".join(notes)
        return view, message
