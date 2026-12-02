"""风险记录领域服务：接收扫描结果、办理分段复核任务、触发修正建议生成。

分段复核任务来源的风险条目：
- 领取时实时核验任务阻断状态（引用段落必须都能核验）；
- 登记风险前验证实际领取段落，改版后不能把另一个段落塞给同事。
"""
from __future__ import annotations

from typing import Any

from app.services.base import BaseModuleService
from app.store import store


class RiskEntryService(BaseModuleService):
    MODULE = "risk_entry"
    ENTITY = "风险条目"
    OPERATION_TERM = "登记风险"
    LIST_FIELDS = ["风险类型", "涉及条款", "严重程度", "处置状态", "登记编号", "负责人", "生效版本", "备注说明"]
    REQUIRED_FIELDS = ["风险类型", "涉及条款", "严重程度"]
    STATUS_ORDER = ["草稿", "待确认", "已确认", "已撤回"]
    ACTION_RULES = {"登记风险": "已确认", "领取任务": "待确认", "提交确认": "待确认", "撤回记录": "已撤回"}
    NEGATIVE_ACTIONS = ["撤回记录"]

    def query_by_contract(self, contract_name: str) -> list[dict[str, Any]]:
        """按合同名称查询关联的所有风险记录。"""
        rows = store.rows(self.MODULE)
        return [
            row for row in rows
            if contract_name in str(row.get("涉及条款", ""))
        ]

    def query_by_risk_level(self, risk_level: str) -> list[dict[str, Any]]:
        """按风险等级查询风险记录。"""
        rows = store.rows(self.MODULE)
        return [
            row for row in rows
            if row.get("严重程度") == risk_level
        ]

    def get_risk_statistics(self) -> dict[str, Any]:
        """返回风险统计汇总：按等级和处置状态分组。"""
        rows = store.rows(self.MODULE)
        by_level = {"高风险": 0, "中风险": 0, "低风险": 0}
        by_disposal: dict[str, int] = {}
        for row in rows:
            level = row.get("严重程度", "")
            if level in by_level:
                by_level[level] += 1
            disposal = row.get("处置状态", "未处置")
            by_disposal[disposal] = by_disposal.get(disposal, 0) + 1

        return {
            "total": len(rows),
            "by_level": by_level,
            "by_disposal": by_disposal,
            "pending": sum(1 for row in rows if row.get("pending")),
            "abnormal": sum(1 for row in rows if row.get("abnormal")),
        }

    # ---------- 动作入口 ----------

    def run_action(self, entry_id: int, action: str, remark: str | None = None) -> tuple[dict[str, Any] | None, str]:
        if action == "领取任务":
            return self._claim_task(entry_id, remark)
        entry = store.find(self.MODULE, entry_id)
        if entry is None:
            return None, f"{self.ENTITY} {entry_id} 不存在或已归档"
        if entry.get("_task_id"):
            guard = self._guard_task_entry(entry, action)
            if guard is not None:
                return None, guard
        with store.edit(self.MODULE):
            entry, msg = self._run_action(entry_id, action, remark)
        # 在 edit 上下文外创建跨模块记录
        if entry and action == "登记风险":
            self._create_replacement_suggestion(entry)
        if entry and entry.get("_task_id"):
            if action == "登记风险":
                self._finish_task(entry)
            elif action == "撤回记录":
                from app.services.review_task import ReviewTaskService
                ReviewTaskService().release(entry["_task_id"], entry["id"])
        return entry, msg

    def _run_action(self, entry_id: int, action: str, remark: str | None = None) -> tuple[dict[str, Any] | None, str]:
        return super()._run_action(entry_id, action, remark)

    def _guard_task_entry(self, entry: dict[str, Any], action: str) -> str | None:
        """任务来源条目的额外约束；返回阻断信息，None 表示放行。"""
        if action == "提交确认":
            return "分段复核任务须通过「领取任务」办理，不能直接提交确认"
        if action == "登记风险":
            ok, msg = self._verify_claimed_paragraph(entry)
            if not ok:
                return msg
        return None

    # ---------- 任务条目生成（派发调用，幂等） ----------

    def ensure_entries_for_tasks(
        self,
        receipt: dict[str, Any],
        view: dict[str, Any],
        tasks: list[dict[str, Any]],
    ) -> list[dict[str, Any]]:
        """为复核任务生成待领取的风险条目；同一任务只生成一个条目。"""
        created: list[dict[str, Any]] = []
        with store.edit(self.MODULE):
            rows = store.rows(self.MODULE)
            max_id = max((int(row.get("id", 0)) for row in rows), default=0)
            for task in tasks:
                if any(r.get("_task_id") == task.get("id") for r in rows):
                    continue
                max_id += 1
                blocked = bool(task.get("_blocked"))
                note = (f"推断类别：{task.get('_category', '')}；"
                        f"来源：{view.get('登记编号', '')}/{receipt.get('登记编号', '')}")
                if blocked:
                    note += f"\n{task.get('备注说明', '')}"
                note += f"\n原文：{str(task.get('_original_text', ''))[:60]}"
                entry = {
                    "id": max_id,
                    "风险类型": task.get("_rule_name") or task.get("_category") or "待归类",
                    "涉及条款": f"{view.get('所属合同', '')}{task.get('章节段落', '')}",
                    "严重程度": task.get("_risk_level") or "低风险",
                    "处置状态": "阻断中" if blocked else "待领取",
                    "登记编号": f"RISK-{max_id:04d}",
                    "负责人": "待领取",
                    "生效版本": task.get("_source_version", ""),
                    "备注说明": note,
                    "status": "草稿",
                    "pending": True,
                    "abnormal": task.get("_risk_level") == "高风险",
                    "_task_id": task.get("id"),
                    "_dispatch_id": receipt.get("id"),
                    "_paragraph_seq": task.get("_paragraph_seq"),
                    "_original_text": task.get("_original_text"),
                    "_source_version": task.get("_source_version"),
                    "_category": task.get("_category"),
                    "_resolution": task.get("_resolution"),
                }
                rows.append(entry)
                created.append(dict(entry))
        return created

    # ---------- 领取 ----------

    def _claim_task(self, entry_id: int, remark: str | None) -> tuple[dict[str, Any] | None, str]:
        """从风险记录列表领取分段复核任务；领取时按当前版本实时核验。"""
        entry = store.find(self.MODULE, entry_id)
        if entry is None:
            return None, f"{self.ENTITY} {entry_id} 不存在或已归档"
        task_id = entry.get("_task_id")
        if not task_id:
            return None, "该风险条目不是分段复核任务，不能领取"
        if entry.get("status") != "草稿":
            return None, f"风险条目{entry.get('登记编号', '')}已领取或已办理，不能重复领取"
        claimant = (remark or "").strip() or "接手法务"
        from app.services.review_task import ReviewTaskService
        task, msg = ReviewTaskService().claim(task_id, entry["id"], claimant)
        if task is None:
            return None, msg
        with store.edit(self.MODULE):
            fresh = store.find(self.MODULE, entry_id)
            if fresh is None or fresh.get("status") != "草稿":
                ReviewTaskService().release(task_id, entry_id)
                return None, "风险条目状态已变化，领取已回退"
            fresh["status"] = "待确认"
            fresh["负责人"] = claimant
            fresh["处置状态"] = "办理中"
            fresh["_claimed"] = True
            fresh["_claim_time"] = task.get("_claim_time")
            result = dict(fresh)
        from app.services.dispatch import DispatchService
        DispatchService().refresh(task.get("_dispatch_id"))
        return result, (
            f"已领取分段复核任务{task.get('登记编号', '')}"
            f"（{task.get('章节段落', '')}），请核验原文后登记风险"
        )

    # ---------- 登记前核验 ----------

    def _verify_claimed_paragraph(self, entry: dict[str, Any]) -> tuple[bool, str]:
        """登记风险之前验证实际领取段落：绑定关系、段落一致、版本未改版。"""
        if entry.get("status") != "待确认":
            return False, "任务尚未领取，请先从风险记录列表领取再登记风险"
        task = store.find("review_task", entry.get("_task_id"))
        if task is None:
            return False, "关联的分段复核任务不存在"
        if task.get("_risk_entry_id") != entry.get("id"):
            return False, "该条目未绑定实际领取的复核任务"
        seq = str(task.get("_paragraph_seq", ""))
        if f"§{seq}" not in str(entry.get("涉及条款", "")):
            return False, f"涉及条款与实际领取段落§{seq}不一致，不能把另一个段落塞给同事"
        if str(entry.get("_original_text", "")) != str(task.get("_original_text", "")):
            return False, "条目原文与任务原文不一致，不能登记"
        from app.services.review_task import current_paragraphs
        contract = store.find("contract", task.get("_contract_id"))
        if contract is None:
            return False, "所属合同不存在或已归档"
        paragraphs, version = current_paragraphs(contract)
        own = (paragraphs or {}).get(seq)
        if own is None:
            return False, f"段落§{seq}在当前版本{version}中不存在（合同已改版），需重新派发"
        if own.get("state") == "更正中":
            return False, f"段落§{seq}正在更正，不能登记"
        if str(own.get("text", "")) != str(task.get("_original_text", "")):
            return False, (
                f"段落§{seq}已改版（来源版本{task.get('_source_version', '')}，"
                f"当前版本{version}），不能把另一个段落塞给同事，需重新派发"
            )
        return True, ""

    def _finish_task(self, entry: dict[str, Any]) -> None:
        """风险登记办结后，把复核任务标记为已办结并刷新回执。"""
        from app.services.dispatch import DispatchService
        from app.services.review_task import ReviewTaskService
        task = ReviewTaskService().complete(entry["_task_id"])
        if task:
            DispatchService().refresh(task.get("_dispatch_id"))

    # ---------- 修正建议 ----------

    def _create_replacement_suggestion(self, risk_entry: dict[str, Any]) -> None:
        """根据风险记录生成修正建议；任务来源的条目注明建议来源。"""
        resolution = risk_entry.get("_resolution", "")
        note = risk_entry.get("备注说明", "")

        task = None
        if risk_entry.get("_task_id"):
            task = store.find("review_task", risk_entry["_task_id"])
        if task is not None:
            resolution = resolution or task.get("_resolution", "")
            source = (
                f"源自分段复核任务{task.get('登记编号', '')}"
                f"（{risk_entry.get('涉及条款', '')}，版本{task.get('_source_version', '')}，"
                f"推断类别：{task.get('_category', '')}）"
            )
        else:
            source = f"基于风险记录 {risk_entry.get('登记编号', '')} 自动生成"

        with store.edit("replacement"):
            repl_rows = store.rows("replacement")
            max_id = max((int(row.get("id", 0)) for row in repl_rows), default=0) + 1

            repl_record = {
                "id": max_id,
                "原文摘录": str(risk_entry.get("涉及条款", "")),
                "风险说明": f"风险类型：{risk_entry.get('风险类型', '')}，严重程度：{risk_entry.get('严重程度', '')}",
                "修正方案": resolution or "请根据风险提示调整相关条款",
                "增补条款": "",
                "登记编号": f"REPL-{max_id:04d}",
                "负责人": risk_entry.get("负责人", "系统自动"),
                "生效版本": risk_entry.get("生效版本", ""),
                "备注说明": f"{source}\n{note}",
                "status": "草稿",
                "pending": True,
                "abnormal": risk_entry.get("严重程度") == "高风险",
                "_risk_id": risk_entry.get("id"),
                "_linked_risk": risk_entry.get("登记编号", ""),
                "_task_id": risk_entry.get("_task_id"),
            }
            repl_rows.append(repl_record)
