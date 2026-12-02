"""派发回执领域服务：主审提交派发后生成回执，跟踪领取、阻断与建议来源。

派发按证据视图幂等：同一视图重复提交或恢复会话都返回原回执，
只为缺失的段落补齐任务与风险条目，不重复派单。
"""
from __future__ import annotations

from typing import Any

from app.services.base import BaseModuleService
from app.store import store


class DispatchService(BaseModuleService):
    MODULE = "dispatch"
    ENTITY = "派发回执"
    LIST_FIELDS = ["所属合同", "证据视图", "任务数", "已领取", "已办结", "登记编号", "负责人", "生效版本", "备注说明"]
    STATUS_ORDER = ["已派发", "办理中", "已撤回", "已办结"]
    ACTION_RULES = {"撤回记录": "已撤回"}
    NEGATIVE_ACTIONS = ["撤回记录"]

    def _create_entry(self, values: dict[str, Any]) -> tuple[dict[str, Any] | None, list[str]]:
        return None, ["派发回执由证据视图提交派发后自动生成，不接受手工登记"]

    # ---------- 派发（幂等） ----------

    def dispatch_view(
        self, view: dict[str, Any], seqs: list[str] | None
    ) -> tuple[dict[str, Any], bool, list[str]]:
        """为证据视图创建（或恢复）派发回执，返回（回执, 是否新建, 备注）。"""
        created = False
        with store.edit(self.MODULE):
            rows = store.rows(self.MODULE)
            receipt = next(
                (r for r in rows
                 if r.get("_view_id") == view.get("id") and r.get("status") != "已撤回"),
                None,
            )
            if receipt is None:
                new_id = max((int(r.get("id", 0)) for r in rows), default=0) + 1
                receipt = {
                    "id": new_id,
                    "所属合同": view.get("所属合同", ""),
                    "证据视图": view.get("登记编号", ""),
                    "任务数": 0,
                    "已领取": 0,
                    "已办结": 0,
                    "登记编号": f"DISP-{new_id:04d}",
                    "负责人": view.get("负责人", ""),
                    "生效版本": view.get("合同版本", ""),
                    "备注说明": f"主审{view.get('负责人', '')}提交派发",
                    "status": "已派发",
                    "pending": True,
                    "abnormal": False,
                    "_view_id": view.get("id"),
                    "_contract_id": view.get("_contract_id"),
                }
                rows.append(receipt)
                created = True
            receipt = dict(receipt)

        # 选出本次要派发的段落（默认全部已生成条款）
        generated: list[dict[str, Any]] = []
        missing_notes: list[str] = []
        for chapter in view.get("_chapters", []):
            for clause in chapter.get("clauses", []):
                item = {**clause, "chapter_title": chapter.get("title", "")}
                if clause.get("generated"):
                    generated.append(item)
                elif seqs and clause.get("seq") in seqs:
                    missing_notes.append(
                        f"§{clause.get('seq')}未生成（{clause.get('reason', '')}），无法派发")
        if seqs is not None:
            known = {c["seq"] for c in generated}
            selected = [c for c in generated if c["seq"] in seqs]
            for seq in seqs:
                if seq not in known and not any(seq in n for n in missing_notes):
                    missing_notes.append(f"指定段落§{seq}不存在，已跳过")
        else:
            selected = generated

        from app.services.review_task import ReviewTaskService
        from app.services.risk_entry import RiskEntryService
        task_svc = ReviewTaskService()
        task_svc.ensure_tasks(receipt, view, selected)
        tasks = [t for t in store.rows("review_task") if t.get("_dispatch_id") == receipt["id"]]
        RiskEntryService().ensure_entries_for_tasks(receipt, view, tasks)
        self.refresh(receipt["id"])

        receipt = store.find(self.MODULE, receipt["id"]) or receipt
        receipt = dict(receipt)
        receipt["_blocked_count"] = sum(1 for t in tasks if t.get("_blocked"))
        return receipt, created, missing_notes

    # ---------- 状态汇总 ----------

    def refresh(self, dispatch_id: int) -> None:
        """按任务实况刷新回执计数与状态，并联动证据视图办结。"""
        with store.edit(self.MODULE):
            receipt = store.find(self.MODULE, dispatch_id)
            if receipt is None or receipt.get("status") == "已撤回":
                return
            tasks = [t for t in store.rows("review_task")
                     if t.get("_dispatch_id") == dispatch_id]
            receipt["任务数"] = len(tasks)
            receipt["已领取"] = sum(1 for t in tasks if t.get("status") in ("已领取", "已办结"))
            receipt["已办结"] = sum(1 for t in tasks if t.get("status") == "已办结")
            if tasks and all(t.get("status") == "已办结" for t in tasks):
                receipt["status"] = "已办结"
                receipt["pending"] = False
            elif any(t.get("status") in ("已领取", "已办结") for t in tasks):
                receipt["status"] = "办理中"
            done = receipt["status"] == "已办结"
            view_id = receipt.get("_view_id")
        if done and view_id:
            with store.edit("evidence_view"):
                view = store.find("evidence_view", view_id)
                if view is not None and view.get("status") == "已派发":
                    view["status"] = "已办结"
                    view["pending"] = False

    # ---------- 回执明细 ----------

    def get_entry(self, entry_id: int) -> dict[str, Any] | None:
        """回执详情：逐任务列出领取状态、缺件期间的阻断理由和办理后的建议来源。"""
        receipt = store.find(self.MODULE, entry_id)
        if receipt is None:
            return None
        detail = dict(receipt)
        tasks = [t for t in store.rows("review_task") if t.get("_dispatch_id") == entry_id]
        risk_rows = store.rows("risk_entry")
        repl_rows = store.rows("replacement")
        items: list[dict[str, Any]] = []
        for task in sorted(tasks, key=lambda t: str(t.get("_paragraph_seq", ""))):
            risk = next((r for r in risk_rows if r.get("_task_id") == task.get("id")), None)
            suggestion = next(
                (r for r in repl_rows if risk and r.get("_risk_id") == risk.get("id")), None)
            items.append({
                "task_id": task.get("id"),
                "登记编号": task.get("登记编号", ""),
                "章节段落": task.get("章节段落", ""),
                "推断类别": task.get("推断类别", ""),
                "核验状态": task.get("核验状态", ""),
                "任务状态": task.get("status", ""),
                "来源版本": task.get("_source_version", ""),
                "领取状态": None if risk is None else {
                    "风险条目": risk.get("登记编号", ""),
                    "status": risk.get("status", ""),
                    "负责人": risk.get("负责人", ""),
                    "处置状态": risk.get("处置状态", ""),
                },
                "阻断记录": list(task.get("_block_log") or []),
                "建议来源": None if suggestion is None else {
                    "登记编号": suggestion.get("登记编号", ""),
                    "说明": suggestion.get("备注说明", ""),
                },
            })
        detail["tasks"] = items
        detail["未生成段落"] = self._missing_paragraphs(receipt)
        return detail

    def _missing_paragraphs(self, receipt: dict[str, Any]) -> list[dict[str, Any]]:
        """回执注明未生成段落的原因，并按当前版本标注是否已补齐。"""
        view = store.find("evidence_view", receipt.get("_view_id") or -1)
        if view is None:
            return []
        from app.services.review_task import current_paragraphs
        contract = store.find("contract", receipt.get("_contract_id"))
        paragraphs, version = current_paragraphs(contract or {})
        missing: list[dict[str, Any]] = []
        for chapter in view.get("_chapters", []):
            for clause in chapter.get("clauses", []):
                if clause.get("generated"):
                    continue
                note = "仍在更正，未具备可回查文本"
                ref = (paragraphs or {}).get(str(clause.get("seq", "")))
                if ref is not None and ref.get("state") != "更正中" and str(ref.get("text") or "").strip():
                    note = f"当前版本{version}已补齐，可重新生成证据视图后派发"
                missing.append({
                    "chapter": chapter.get("title", ""),
                    "seq": clause.get("seq", ""),
                    "title": clause.get("title", ""),
                    "reason": clause.get("reason", ""),
                    "current_note": note,
                })
        return missing
