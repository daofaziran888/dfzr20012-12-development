"""证据视图 → 派发回执 → 分段复核任务 → 风险记录 全链路测试

场景合同（seed id=4，系统集成服务合同 v1.0）：
- 第一章 §1.1 保密范围：独立段落，可独立复核；
- 第二章 §2.1 成果归属：引用第三章 §3.1；
- 第三章 §3.1 项目成果定义：正在更正，不具备可回查文本。
"""
from __future__ import annotations

import os
import pytest

os.environ["WORKBENCH_DB"] = "runtime/test_workbench.sqlite3"

pytestmark = pytest.mark.usefixtures("clean_db")

CONTRACT_ID = 4


def _services():
    from app.services.contract import ContractService
    from app.services.evidence_view import EvidenceViewService
    from app.services.review_task import ReviewTaskService
    from app.services.dispatch import DispatchService
    from app.services.risk_entry import RiskEntryService
    return (ContractService(), EvidenceViewService(), ReviewTaskService(),
            DispatchService(), RiskEntryService())


def _make_view():
    contract_svc, view_svc, *_ = _services()
    _, msg = contract_svc.run_action(CONTRACT_ID, "生成证据视图")
    from app.store import store
    views = [v for v in store.rows("evidence_view") if v.get("_contract_id") == CONTRACT_ID]
    assert views, f"应生成证据视图：{msg}"
    return views[0]


def _dispatch(view_id, remark=None):
    _, view_svc, *_ = _services()
    view, msg = view_svc.run_action(view_id, "提交派发", remark=remark)
    assert view is not None, f"派发失败：{msg}"
    from app.store import store
    receipts = store.rows("dispatch")
    assert receipts, "应生成派发回执"
    return receipts[0], msg


def _risk_entries():
    from app.store import store
    return [r for r in store.rows("risk_entry") if r.get("_task_id")]


def _entry_for_seq(seq):
    return next(r for r in _risk_entries() if r.get("_paragraph_seq") == seq)


# ============================================================
# 1. 证据视图生成：按章节排列、自动归类、原文可回查、未生成说明原因
# ============================================================
def test_evidence_view_generation():
    view = _make_view()
    assert view["所属合同"] == "系统集成服务合同"
    assert view["合同版本"] == "v1.0"
    assert view["章节数"] == 3
    assert view["已归类条款"] == 2

    chapters = view["_chapters"]
    assert [c["order"] for c in chapters] == [1, 2, 3], "应按合同章节排列"

    from app.store import store
    contract = store.find("contract", CONTRACT_ID)
    snapshot = contract["_versions"]["v1.0"]
    texts = {c["seq"]: c["text"] for ch in snapshot["chapters"] for c in ch["clauses"]}

    first = chapters[0]["clauses"][0]
    assert first["generated"] is True
    assert first["category"] == "保密条款", "应自动归类"
    assert first["original"] == texts["1.1"], "归类与证据必须来自真实可回查的合同版本"
    assert first["version"] == "v1.0"

    second = chapters[1]["clauses"][0]
    assert second["generated"] is True
    assert second["category"] == "知识产权"
    assert second["depends_on"] == ["3.1"]

    third = chapters[2]["clauses"][0]
    assert third["generated"] is False, "更正中的段落不生成"
    assert "更正" in third["reason"], "未生成的段要说明原因"


def test_evidence_view_idempotent_per_version():
    contract_svc, view_svc, *_ = _services()
    _, msg1 = contract_svc.run_action(CONTRACT_ID, "生成证据视图")
    assert "已生成" in msg1
    _, msg2 = contract_svc.run_action(CONTRACT_ID, "生成证据视图")
    assert "已存在" in msg2 and "无需重复生成" in msg2
    from app.store import store
    assert len(store.rows("evidence_view")) == 1


def test_evidence_view_requires_traceable_version():
    contract_svc, _, *_ = _services()
    # 合同1没有版本内容，无法生成证据视图
    entry, msg = contract_svc.run_action(1, "生成证据视图")
    assert entry is None
    assert "版本" in msg


# ============================================================
# 2. 派发：生成回执与任务，阻断引用缺失段落的合读条款
# ============================================================
def test_dispatch_creates_receipt_tasks_and_risk_entries():
    view = _make_view()
    receipt, msg = _dispatch(view["id"])
    assert receipt["登记编号"].startswith("DISP-")
    assert receipt["任务数"] == 2, "第三章未生成，只派发两段"

    from app.store import store
    tasks = store.rows("review_task")
    assert len(tasks) == 2
    by_seq = {t["_paragraph_seq"]: t for t in tasks}

    assert by_seq["1.1"]["status"] == "待领取"
    assert by_seq["1.1"]["核验状态"] == "可核验"
    assert by_seq["1.1"]["推断类别"] == "保密条款"

    assert by_seq["2.1"]["核验状态"] == "阻断中", "引用正在更正的第三章，不具备完整依据"
    assert by_seq["2.1"]["_blocked"] is True
    assert any("3.1" in log["reason"] for log in by_seq["2.1"]["_block_log"])

    entries = _risk_entries()
    assert len(entries) == 2, "任务交给风险记录办理"
    e1 = _entry_for_seq("1.1")
    assert e1["处置状态"] == "待领取"
    assert e1["风险类型"] == "保密条款范围过宽", "风险记录从任务取推断类别"
    assert texts_contain(e1["备注说明"], "原文"), "风险记录从任务取原文"
    e2 = _entry_for_seq("2.1")
    assert e2["处置状态"] == "阻断中"


def texts_contain(haystack, needle):
    return needle in str(haystack)


def test_dispatch_idempotent_and_resume():
    view = _make_view()
    receipt1, _ = _dispatch(view["id"])
    from app.store import store
    counts = (len(store.rows("review_task")), len(_risk_entries()), len(store.rows("dispatch")))

    _, view_svc, *_ = _services()
    view2, msg = view_svc.run_action(view["id"], "提交派发")
    assert view2 is not None
    assert "未重复派单" in msg, "恢复已经派出的会话不重复派单"
    assert (len(store.rows("review_task")), len(_risk_entries()), len(store.rows("dispatch"))) == counts
    assert store.rows("dispatch")[0]["id"] == receipt1["id"], "应返回原派发回执"

    # 同一段同一次派发只能有一个可领取任务
    tasks = store.rows("review_task")
    for seq in ("1.1", "2.1"):
        assert sum(1 for t in tasks if t["_paragraph_seq"] == seq) == 1
        assert sum(1 for r in _risk_entries() if r["_paragraph_seq"] == seq) == 1


def test_dispatch_selected_paragraphs_and_resume_completion():
    view = _make_view()
    receipt, msg = _dispatch(view["id"], remark="1.1")
    from app.store import store
    assert len(store.rows("review_task")) == 1, "只派发指定段落"

    # 恢复会话并补齐其余段落，不重复派单
    _, view_svc, *_ = _services()
    view_svc.run_action(view["id"], "提交派发")
    tasks = store.rows("review_task")
    assert len(tasks) == 2
    assert sum(1 for t in tasks if t["_paragraph_seq"] == "1.1") == 1


# ============================================================
# 3. 领取：独立段可领取，合读段被阻断并记录理由
# ============================================================
def test_claim_independent_paragraph():
    view = _make_view()
    _dispatch(view["id"])
    _, _, _, _, risk_svc = _services()
    entry = _entry_for_seq("1.1")
    claimed, msg = risk_svc.run_action(entry["id"], "领取任务", remark="李法务")
    assert claimed is not None, f"独立的第一段应可领取：{msg}"
    assert claimed["status"] == "待确认"
    assert claimed["负责人"] == "李法务"

    again, msg2 = risk_svc.run_action(entry["id"], "领取任务")
    assert again is None and "重复" in msg2, "同一段同一次派发只能领取一次"


def test_claim_blocked_paragraph_records_reason():
    view = _make_view()
    _dispatch(view["id"])
    _, _, _, _, risk_svc = _services()
    entry = _entry_for_seq("2.1")
    claimed, msg = risk_svc.run_action(entry["id"], "领取任务", remark="李法务")
    assert claimed is None
    assert "阻断" in msg and "3.1" in msg and "更正" in msg

    from app.store import store
    task = next(t for t in store.rows("review_task") if t["_paragraph_seq"] == "2.1")
    assert task["status"] == "待领取", "阻断的领取不能生效"
    assert any("领取被阻断" in log["reason"] for log in task["_block_log"]), \
        "缺件期间的阻断理由要留痕"


def test_claim_before_dispatch_fails_gracefully():
    _make_view()  # 法务已打开证据视图，但主审尚未提交派发
    _, _, _, _, risk_svc = _services()
    entry, msg = risk_svc.run_action(999, "领取任务")
    assert entry is None and "不存在" in msg


# ============================================================
# 4. 登记风险：验证实际领取段落，改版/换段都拒绝
# ============================================================
def test_register_requires_claim():
    view = _make_view()
    _dispatch(view["id"])
    _, _, _, _, risk_svc = _services()
    entry = _entry_for_seq("1.1")
    done, msg = risk_svc.run_action(entry["id"], "登记风险")
    assert done is None and "领取" in msg, "登记风险之前要验证实际领取段落"

    bypass, msg2 = risk_svc.run_action(entry["id"], "提交确认")
    assert bypass is None and "领取任务" in msg2, "不能绕过领取直接提交确认"


def test_register_after_claim_creates_suggestion_with_source():
    view = _make_view()
    receipt, _ = _dispatch(view["id"])
    _, _, _, _, risk_svc = _services()
    entry = _entry_for_seq("1.1")
    risk_svc.run_action(entry["id"], "领取任务", remark="李法务")
    done, msg = risk_svc.run_action(entry["id"], "登记风险")
    assert done is not None, f"已领取段落应可登记：{msg}"
    assert done["status"] == "已确认"

    from app.store import store
    task = next(t for t in store.rows("review_task") if t["_paragraph_seq"] == "1.1")
    assert task["status"] == "已办结"

    suggestions = [r for r in store.rows("replacement") if r.get("_risk_id") == entry["id"]]
    assert len(suggestions) == 1
    assert "分段复核任务" in suggestions[0]["备注说明"], "办理后的建议来源要可回查"
    assert "TASK-" in suggestions[0]["备注说明"]

    from app.services.dispatch import DispatchService
    detail = DispatchService().get_entry(receipt["id"])
    assert detail["已领取"] == 1 and detail["已办结"] == 1
    item = next(i for i in detail["tasks"] if "1.1" in i["章节段落"])
    assert item["领取状态"]["负责人"] == "李法务"
    assert item["建议来源"]["登记编号"] == suggestions[0]["登记编号"]


def test_register_rejects_version_change():
    view = _make_view()
    _dispatch(view["id"])
    _, _, _, _, risk_svc = _services()
    entry = _entry_for_seq("1.1")
    risk_svc.run_action(entry["id"], "领取任务")

    # 模拟合同再次改版：当前版本的 §1.1 文本被改动
    from app.store import store
    with store.edit("contract"):
        contract = store.find("contract", CONTRACT_ID)
        snapshot = contract["_versions"][contract["生效版本"]]
        snapshot["chapters"][0]["clauses"][0]["text"] = "改版后的保密条款文本"

    done, msg = risk_svc.run_action(entry["id"], "登记风险")
    assert done is None
    assert "改版" in msg and "另一个段落" in msg, "改版后不能把另一个段落塞给同事"


def test_register_rejects_paragraph_swap():
    view = _make_view()
    _dispatch(view["id"])
    _, _, _, _, risk_svc = _services()
    entry = _entry_for_seq("1.1")
    risk_svc.run_action(entry["id"], "领取任务")

    # 篡改条目，把另一段塞进来
    from app.store import store
    with store.edit("risk_entry"):
        row = store.find("risk_entry", entry["id"])
        row["涉及条款"] = "系统集成服务合同第二章 知识产权§2.1 成果归属"

    done, msg = risk_svc.run_action(entry["id"], "登记风险")
    assert done is None and "不一致" in msg


# ============================================================
# 5. 补齐第三段：解除阻断，原回执可检查全过程
# ============================================================
def test_full_scenario_reopen_receipt_after_correction():
    contract_svc, view_svc, *_ = _services()
    view = _make_view()
    receipt, _ = _dispatch(view["id"])
    _, _, _, _, risk_svc = _services()

    # 主审派发后：先领取独立的第一段并办结
    e1 = _entry_for_seq("1.1")
    risk_svc.run_action(e1["id"], "领取任务", remark="李法务")
    risk_svc.run_action(e1["id"], "登记风险")

    # 第二段引用正在更正的第三段，领取被阻断
    e2 = _entry_for_seq("2.1")
    blocked, block_msg = risk_svc.run_action(e2["id"], "领取任务", remark="李法务")
    assert blocked is None and "阻断" in block_msg

    # 补齐第三段
    contract, fix_msg = contract_svc.run_action(CONTRACT_ID, "完成更正")
    assert contract is not None, f"补齐失败：{fix_msg}"
    assert contract["生效版本"] == "v1.1"

    from app.store import store
    fresh = store.find("contract", CONTRACT_ID)
    assert "v1.0" in fresh["_versions"], "旧版本快照必须保留，真实可回查"
    v10_texts = {c["seq"]: c["text"] for ch in fresh["_versions"]["v1.0"]["chapters"] for c in ch["clauses"]}
    assert v10_texts["3.1"] == "", "v1.0 快照不被更正影响"

    task2 = next(t for t in store.rows("review_task") if t["_paragraph_seq"] == "2.1")
    assert task2["核验状态"] == "可核验", "第三段补齐后阻断解除"
    assert any("阻断解除" in log["reason"] for log in task2["_block_log"])
    assert _entry_for_seq("2.1")["处置状态"] == "待领取"

    # 现在可以领取并登记第二段
    claimed, msg = risk_svc.run_action(e2["id"], "领取任务", remark="李法务")
    assert claimed is not None, f"阻断解除后应可领取：{msg}"
    done, msg2 = risk_svc.run_action(e2["id"], "登记风险")
    assert done is not None, f"阻断解除后应可登记：{msg2}"

    # 再打开原派发回执：领取状态、缺件期间的阻断理由、办理后的建议来源
    from app.services.dispatch import DispatchService
    detail = DispatchService().get_entry(receipt["id"])
    assert detail["status"] == "已办结"
    assert detail["已领取"] == 2 and detail["已办结"] == 2

    item2 = next(i for i in detail["tasks"] if "2.1" in i["章节段落"])
    assert item2["领取状态"]["status"] == "已确认"
    assert item2["领取状态"]["负责人"] == "李法务"
    reasons = [log["reason"] for log in item2["阻断记录"]]
    assert any("更正" in r for r in reasons), "缺件期间的阻断理由要保留"
    assert any("阻断解除" in r for r in reasons)
    assert item2["建议来源"] is not None
    assert "分段复核任务" in item2["建议来源"]["说明"]

    missing = detail["未生成段落"]
    assert len(missing) == 1 and missing[0]["seq"] == "3.1"
    assert "更正" in missing[0]["reason"]
    assert "已补齐" in missing[0]["current_note"]

    # 证据视图全部办结
    view_row = store.find("evidence_view", view["id"])
    assert view_row["status"] == "已办结"


def test_complete_correction_without_pending():
    contract_svc, *_ = _services()
    entry, msg = contract_svc.run_action(3, "完成更正")
    assert entry is None
    assert "版本" in msg or "更正" in msg
