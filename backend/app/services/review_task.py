"""分段复核任务领域服务：派发生成、领取核验、阻断与解除。

任务的可领取状态始终按合同当前版本实时核验：
- 本段原文必须与任务来源版本一致（改版即失效）；
- 需要合读的引用段落必须全部能核验（存在、非更正、文本非空）。
"""
from __future__ import annotations

from datetime import datetime
from typing import Any

from app.services.base import BaseModuleService
from app.store import store


def _now() -> str:
    return datetime.now().isoformat(timespec="seconds")


def current_paragraphs(contract: dict[str, Any]) -> tuple[dict[str, dict[str, Any]] | None, str]:
    """返回合同当前生效版本的段落索引；版本不可回查时返回 None。"""
    version = str(contract.get("生效版本", ""))
    snapshot = (contract.get("_versions") or {}).get(version)
    if snapshot is None:
        return None, version
    paragraphs = {
        str(clause.get("seq", "")): clause
        for chapter in snapshot.get("chapters", [])
        for clause in chapter.get("clauses", [])
    }
    return paragraphs, version


class ReviewTaskService(BaseModuleService):
    MODULE = "review_task"
    ENTITY = "复核任务"
    LIST_FIELDS = ["派发回执", "所属合同", "章节段落", "推断类别", "核验状态", "登记编号", "负责人", "生效版本", "备注说明"]
    STATUS_ORDER = ["待领取", "已领取", "已撤回", "已办结"]
    ACTION_RULES: dict[str, str] = {}

    def _create_entry(self, values: dict[str, Any]) -> tuple[dict[str, Any] | None, list[str]]:
        return None, ["分段复核任务由证据视图提交派发后自动生成，不接受手工登记"]

    # ---------- 派发生成（幂等） ----------

    def ensure_tasks(
        self,
        receipt: dict[str, Any],
        view: dict[str, Any],
        clauses: list[dict[str, Any]],
    ) -> list[dict[str, Any]]:
        """为指定段落生成复核任务；同一段同一次派发只保留一个任务。"""
        created: list[dict[str, Any]] = []
        with store.edit(self.MODULE):
            rows = store.rows(self.MODULE)
            max_id = max((int(row.get("id", 0)) for row in rows), default=0)
            for clause in clauses:
                seq = str(clause.get("seq", ""))
                if any(t.get("_dispatch_id") == receipt["id"] and t.get("_paragraph_seq") == seq
                       for t in rows):
                    continue
                max_id += 1
                task = {
                    "id": max_id,
                    "派发回执": receipt.get("登记编号", ""),
                    "所属合同": view.get("所属合同", ""),
                    "章节段落": f"{clause.get('chapter_title', '')}§{seq} {clause.get('title', '')}",
                    "推断类别": clause.get("category", ""),
                    "核验状态": "可核验",
                    "登记编号": f"TASK-{max_id:04d}",
                    "负责人": "待领取",
                    "生效版本": clause.get("version", ""),
                    "备注说明": "",
                    "status": "待领取",
                    "pending": True,
                    "abnormal": False,
                    "_dispatch_id": receipt["id"],
                    "_view_id": view.get("id"),
                    "_contract_id": view.get("_contract_id"),
                    "_paragraph_seq": seq,
                    "_chapter_title": clause.get("chapter_title", ""),
                    "_original_text": clause.get("original", ""),
                    "_category": clause.get("category", ""),
                    "_rule_name": clause.get("rule_name", ""),
                    "_risk_level": clause.get("risk_level", ""),
                    "_resolution": clause.get("resolution", ""),
                    "_suggestion": clause.get("suggestion", ""),
                    "_source_version": clause.get("version", ""),
                    "_depends_on": list(clause.get("depends_on") or []),
                    "_blocked": False,
                    "_block_log": [],
                    "_risk_entry_id": None,
                }
                rows.append(task)
                created.append(task)
            for task in created:
                blocked, reason = self.evaluate_block(task)
                if blocked:
                    task["_blocked"] = True
                    task["核验状态"] = "阻断中"
                    task["备注说明"] = f"阻断：{reason}"
                    task["_block_log"].append({"time": _now(), "reason": f"派发时阻断：{reason}"})
        return created

    # ---------- 核验 ----------

    def evaluate_block(self, task: dict[str, Any]) -> tuple[bool, str]:
        """按合同当前版本核验任务本段与引用段落，返回（是否阻断, 原因）。"""
        contract = store.find("contract", task.get("_contract_id"))
        if contract is None:
            return True, "所属合同不存在或已归档"
        paragraphs, version = current_paragraphs(contract)
        if paragraphs is None:
            return True, f"合同版本{version}不可回查，无法核验"
        seq = str(task.get("_paragraph_seq", ""))
        own = paragraphs.get(seq)
        if own is None:
            return True, f"段落§{seq}在当前版本{version}中不存在（合同已改版）"
        if own.get("state") == "更正中":
            return True, f"段落§{seq}正在更正，无法核验"
        if str(own.get("text", "")) != str(task.get("_original_text", "")):
            return True, f"段落§{seq}已改版，原文与来源版本{task.get('_source_version', '')}不一致"
        for dep in task.get("_depends_on") or []:
            ref = paragraphs.get(str(dep))
            if ref is None:
                return True, f"引用段落§{dep}在当前版本{version}中不存在，不具备完整依据"
            if ref.get("state") == "更正中":
                return True, f"引用段落§{dep}正在更正，不具备完整依据"
            if not str(ref.get("text") or "").strip():
                return True, f"引用段落§{dep}文本为空，无法核验"
        return False, ""

    # ---------- 领取 / 释放 / 办结 ----------

    def claim(self, task_id: int, risk_entry_id: int, claimant: str) -> tuple[dict[str, Any] | None, str]:
        """领取任务：实时核验阻断状态，同一次派发同一段只允许一个领取。"""
        with store.edit(self.MODULE):
            task = store.find(self.MODULE, task_id)
            if task is None:
                return None, f"复核任务 {task_id} 不存在"
            bound = task.get("_risk_entry_id")
            if bound and bound != risk_entry_id:
                return None, f"该段任务已被风险条目 {bound} 绑定，同一次派发只能有一个可领取任务"
            if task.get("status") != "待领取":
                return None, f"任务{task.get('登记编号', '')}已被领取或办结，不能重复领取"
            blocked, reason = self.evaluate_block(task)
            if blocked:
                task["_blocked"] = True
                task["核验状态"] = "阻断中"
                task["备注说明"] = f"阻断：{reason}"
                task.setdefault("_block_log", []).append(
                    {"time": _now(), "reason": f"领取被阻断：{reason}"})
                return None, f"任务阻断中：{reason}"
            task["status"] = "已领取"
            task["负责人"] = claimant
            task["_risk_entry_id"] = risk_entry_id
            task["_claimed_by"] = claimant
            task["_claim_time"] = _now()
            return dict(task), "ok"

    def release(self, task_id: int, risk_entry_id: int) -> None:
        """风险条目撤回时释放任务绑定，任务回到待领取。"""
        with store.edit(self.MODULE):
            task = store.find(self.MODULE, task_id)
            if task is None or task.get("_risk_entry_id") != risk_entry_id:
                return
            if task.get("status") == "已领取":
                task["status"] = "待领取"
                task["负责人"] = "待领取"
            task["_risk_entry_id"] = None
            task.pop("_claimed_by", None)
            task.pop("_claim_time", None)

    def complete(self, task_id: int) -> dict[str, Any] | None:
        """风险登记办结后，任务标记为已办结。"""
        with store.edit(self.MODULE):
            task = store.find(self.MODULE, task_id)
            if task is None:
                return None
            task["status"] = "已办结"
            task["pending"] = False
            task["_finish_time"] = _now()
            return dict(task)

    def reevaluate_for_contract(self, contract_id: int, new_version: str) -> list[dict[str, Any]]:
        """合同更正完成后，重新核验该合同所有阻断中的待领取任务。"""
        unblocked: list[dict[str, Any]] = []
        with store.edit(self.MODULE):
            for task in store.rows(self.MODULE):
                if task.get("_contract_id") != contract_id:
                    continue
                if not task.get("_blocked") or task.get("status") != "待领取":
                    continue
                blocked, reason = self.evaluate_block(task)
                if blocked:
                    continue
                task["_blocked"] = False
                task["核验状态"] = "可核验"
                task["备注说明"] = f"阻断已解除（{new_version}），可领取"
                task.setdefault("_block_log", []).append(
                    {"time": _now(), "reason": f"阻断解除：引用段落已补齐，版本{new_version}"})
                unblocked.append(dict(task))
        return unblocked
