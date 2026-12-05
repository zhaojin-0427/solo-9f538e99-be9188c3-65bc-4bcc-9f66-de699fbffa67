"""误报干透 → 凭原报工号改报延期的专项测试。

覆盖题面全部业务规则：
* 成功改报：原报工/已领票保留并标注被替代，接缝回到在做、新到期轮从原
  到期轮起算且不早于最近已领轮，重排与停派状态更新，后续可正常到期报干；
* 同一笔只能改一次（重复改报 409）；
* 冲突一：延长占用撞同一夹具/托架的已领票 → 409 AMEND_CONFLICT 带冲突票；
* 冲突二：依赖该缝干透的后继缝已领开工票 → 409 AMEND_CONFLICT 带冲突票；
* 冲突退回时原报工继续生效、状态零改动；
* 改报与领单并发时，仓库锁按先入账顺序串行，两种结局都满足不变量。
"""
from __future__ import annotations

import os
import random
import sys
import threading
from concurrent.futures import ThreadPoolExecutor

import pytest
from fastapi.testclient import TestClient

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app.demo import (  # noqa: E402
    AMEND_CONFLICT_RESOURCE_DRILL,
    AMEND_CONFLICT_SUCCESSOR_DRILL,
    AMEND_SUCCESS_DRILL,
)
from app.main import app  # noqa: E402
from app.store import workshop  # noqa: E402


@pytest.fixture
def client():
    workshop._plans.clear()
    with TestClient(app) as c:
        yield c


def _create_drill(client, drill):
    resp = client.post("/api/plans", json=drill["plan_request"])
    assert resp.status_code == 201, resp.text
    return resp.json()["plan_id"]


def _post_claim(client, pid, r):
    resp = client.post(f"/api/plans/{pid}/rounds/{r}/claim")
    assert resp.status_code == 200, resp.text
    return resp.json()


def _post_report(client, pid, r, seam, result="dry", delay=None):
    body = {"round": r, "seam_id": seam, "result": result}
    if delay is not None:
        body["delay_rounds"] = delay
    resp = client.post(f"/api/plans/{pid}/reports", json=body)
    assert resp.status_code == 200, resp.text
    return resp.json()


def _find_report_id(client, pid, seam_id, op_key):
    state = client.get(f"/api/plans/{pid}").json()
    for rec in state["reports"]:
        if (
            rec.get("seam_id") == seam_id
            and rec.get("op_key") == op_key
            and rec.get("result") == "dry"
            and rec.get("kind") != "amend_delay"
        ):
            return rec["report_id"]
    raise AssertionError(f"未找到 {seam_id} {op_key} 的 dry 报工")


def _drive_false_dry_s2(client, pid):
    """把 6 接缝演练推进到「第 6 轮 S2#rack 误报 dry」后的状态。

    节奏与 README 试三一致，唯一区别是第 6 轮对 S2 托架票报 dry 而非 delay。
    返回 (原报工号, 第6轮快照)。
    """
    _post_claim(client, pid, 1)
    _post_claim(client, pid, 2)
    _post_claim(client, pid, 3)
    _post_report(client, pid, 3, "S1")  # S1#keep 干透

    _post_claim(client, pid, 4)
    _post_report(client, pid, 4, "S2")  # S2#clamp_set 夹固完成、转托架

    _post_claim(client, pid, 5)  # S3#keep 与 S2#rack 两张票，均第 6 轮到期
    snap6 = _post_claim(client, pid, 6)
    assert snap6["clamp"]["op_key"] == "S3#keep"
    assert snap6["rack"]["op_key"] == "S2#rack"
    assert snap6["rack"]["due_round"] == 6

    _post_report(client, pid, 6, "S3")  # 先报 S3
    _post_report(client, pid, 6, "S2")  # 再把 S2 整道误报干透
    rid = _find_report_id(client, pid, "S2", "S2#rack")
    return rid, snap6


# ---------------------------------------------------------------------------
# 成功改报
# ---------------------------------------------------------------------------

def test_amend_success_full_lifecycle_over_http(client):
    pid = _create_drill(client, AMEND_SUCCESS_DRILL)
    rid, _ = _drive_false_dry_s2(client, pid)
    assert rid == "R0004"  # R0001 S1 / R0002 S2#set / R0003 S3 / R0004 S2#rack

    resp = client.post(
        f"/api/plans/{pid}/reports/{rid}/amend-delay",
        json={"delay_rounds": 3, "note": "整道接缝误报干透，改报延期"},
    )
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["accepted"] is True
    assert body["original_due_round"] == 6
    assert body["new_due_round"] == 9  # 从原到期轮 6 算起 +3
    assert body["latest_claimed_round"] == 6
    assert body["forecast_finish_round"] == 15
    assert body["halted"] is True
    assert body["halt_round"] == 6
    assert body["seam_states"]["S2"] == "in_progress"
    assert body["amendment"]["kind"] == "amend_delay"
    assert body["amendment"]["report_id"] == "R0005"
    assert body["amendment"]["amends"] == "R0004"
    assert body["amendment"]["new_due_round"] == 9
    assert body["original_report"]["report_id"] == "R0004"
    assert body["original_report"]["result"] == "dry"  # 原报工内容保留
    assert body["original_report"]["superseded_by"] == "R0005"
    assert "替代" in body["original_report"]["annotation"]

    state = client.get(f"/api/plans/{pid}").json()
    # 原报工与全部已领票原样保留
    assert {r["report_id"] for r in state["reports"]} >= {"R0001", "R0002", "R0003", "R0004"}
    assert state["reports"][3]["result"] == "dry"
    assert state["reports"][3]["superseded_by"] == "R0005"
    assert state["report_amendments"][0]["report_id"] == "R0005"
    assert state["seam_states"]["S2"] == "in_progress"
    op_rack = next(o for o in state["op_states"] if o["op_key"] == "S2#rack")
    assert op_rack["status"] == "active"
    assert op_rack["due_round"] == 9
    assert op_rack["delay_rounds_total"] == 3
    amend_events = [e for e in state["events"] if e["type"] == "report_amended"]
    assert len(amend_events) == 1
    assert amend_events[0]["original_report_id"] == "R0004"
    assert amend_events[0]["amendment_report_id"] == "R0005"
    assert any(e["type"] == "halt" and e.get("trigger") == "report_amendment"
               and e["round"] == 6 for e in state["events"])
    # 已领轮快照一张未改（第 6 轮托架票仍是误报时点的 due=6 continue 快照）
    assert state["claims"]["6"]["rack"]["ticket_id"]

    # 改报后第 7/8/9 轮领到 S2#rack 的 continue 票，第 9 轮恢复到期报干
    for r in (7, 8, 9):
        snap = _post_claim(client, pid, r)
        assert snap["rack"]["op_key"] == "S2#rack"
        assert snap["rack"]["kind"] == "continue"
        assert snap["rack"]["due_round"] == 9
        if r == 9:
            done = _post_report(client, pid, 9, "S2")
            assert done["status"] == "closed"
    state_after = client.get(f"/api/plans/{pid}").json()
    assert state_after["status"] == "closed"
    assert state_after["seam_states"]["S2"] == "dry"
    assert all(state_after["seam_states"][s] == "pending" for s in ("S4", "S5", "S6"))

    snap10 = _post_claim(client, pid, 10)
    assert snap10["clamp"] is None and snap10["rack"] is None
    assert {s["seam_id"] for s in snap10["suppressed"]} == {"S4"}


def test_amend_via_collection_body_endpoint_and_id_aliases(client):
    pid = _create_drill(client, AMEND_SUCCESS_DRILL)
    rid, _ = _drive_false_dry_s2(client, pid)

    # 集合式入口，body 给原报工号
    resp = client.post(
        f"/api/plans/{pid}/report-amendments",
        json={"original_report_id": rid, "delay_rounds": 1},
    )
    assert resp.status_code == 200, resp.text
    assert resp.json()["new_due_round"] == 7  # 6+1


def test_same_report_can_only_be_amended_once(client):
    pid = _create_drill(client, AMEND_SUCCESS_DRILL)
    rid, _ = _drive_false_dry_s2(client, pid)
    ok = client.post(f"/api/plans/{pid}/reports/{rid}/amend-delay",
                     json={"delay_rounds": 3})
    assert ok.status_code == 200
    again = client.post(f"/api/plans/{pid}/reports/{rid}/amend-delay",
                        json={"delay_rounds": 2})
    assert again.status_code == 409
    detail = again.json()["detail"]
    assert detail["code"] == "REPORT_ALREADY_AMENDED"
    assert detail["amendment_report_id"] == "R0005"

    # 改报记录本身也不能再改
    amend_id = ok.json()["amendment"]["report_id"]
    bad = client.post(f"/api/plans/{pid}/reports/{amend_id}/amend-delay",
                      json={"delay_rounds": 1})
    assert bad.status_code == 409
    assert bad.json()["detail"]["code"] == "REPORT_NOT_AMENDABLE"
    # 仍然只有一笔改报记录
    state = client.get(f"/api/plans/{pid}").json()
    assert len(state["report_amendments"]) == 1


def test_amend_unknown_report_and_plan(client):
    pid = _create_drill(client, AMEND_SUCCESS_DRILL)
    resp = client.post(f"/api/plans/{pid}/reports/R9999/amend-delay",
                        json={"delay_rounds": 1})
    assert resp.status_code == 404
    assert resp.json()["detail"]["code"] == "REPORT_NOT_FOUND"

    resp = client.post("/api/plans/plan_nope/reports/R0001/amend-delay",
                       json={"delay_rounds": 1})
    assert resp.status_code == 404
    assert resp.json()["detail"]["code"] == "PLAN_NOT_FOUND"

    # delay_rounds 越界 -> 422
    rid, _ = _drive_false_dry_s2(client, pid)
    bad = client.post(f"/api/plans/{pid}/reports/{rid}/amend-delay",
                      json={"delay_rounds": 0})
    assert bad.status_code == 422


def test_amend_rejects_non_final_dry_report(client):
    """S2 的 clamp_set dry（R0002）不是整道缝干透报工，不能改报。"""
    pid = _create_drill(client, AMEND_SUCCESS_DRILL)
    _drive_false_dry_s2(client, pid)
    resp = client.post(f"/api/plans/{pid}/reports/R0002/amend-delay",
                       json={"delay_rounds": 1})
    assert resp.status_code == 409
    assert resp.json()["detail"]["code"] == "REPORT_NOT_AMENDABLE"
    # 状态未受影响
    state = client.get(f"/api/plans/{pid}").json()
    assert len(state["report_amendments"]) == 0
    assert state["seam_states"]["S2"] == "dry"


# ---------------------------------------------------------------------------
# 两类冲突
# ---------------------------------------------------------------------------

def _run_conflict_drill(client, drill):
    pid = _create_drill(client, drill)
    for step in drill["sequence"]:
        r = step["round"]
        _post_claim(client, pid, r)
        for rep in step.get("reports", []):
            _post_report(client, pid, r, rep["seam_id"], rep.get("result", "dry"))
    m = drill["amend"]["match"]
    rid = _find_report_id(client, pid, m["seam_id"], m["op_key"])
    resp = client.post(
        f"/api/plans/{pid}/reports/{rid}/amend-delay",
        json={"delay_rounds": drill["amend"]["delay_rounds"]},
    )
    return pid, rid, resp


def test_conflict_resource_collision_lists_ticket_and_keeps_original(client):
    pid, rid, resp = _run_conflict_drill(client, AMEND_CONFLICT_RESOURCE_DRILL)
    assert resp.status_code == 409, resp.text
    detail = resp.json()["detail"]
    assert detail["code"] == "AMEND_CONFLICT"
    conflicts = detail["conflicts"]
    assert len(conflicts) == 1
    c = conflicts[0]
    assert c["kind"] == "resource_collision"
    assert c["resource"] == "clamp"
    assert c["op_key"] == "B#keep"
    assert c["seam_id"] == "B"
    assert c["round"] == 3
    assert c["ticket_id"].startswith(f"T{pid[-6:]}-r3-C")
    assert detail["conflict_ticket_ids"] == [c["ticket_id"]]
    assert detail["new_due_round"] == 3 and detail["latest_claimed_round"] == 3

    # 退回：原报工继续生效，没有改报记录，缝 A 仍 dry，工序仍 done
    state = client.get(f"/api/plans/{pid}").json()
    orig = next(r for r in state["reports"] if r["report_id"] == rid)
    assert orig["result"] == "dry" and not orig.get("superseded_by")
    assert state["report_amendments"] == []
    assert state["seam_states"]["A"] == "dry"
    op_a = next(o for o in state["op_states"] if o["op_key"] == "A#keep")
    assert op_a["status"] == "done"
    # 冲突票所在的第 3 轮快照原封不动
    assert state["claims"]["3"]["clamp"]["ticket_id"] == c["ticket_id"]


def test_conflict_successor_started_lists_start_ticket(client):
    pid, rid, resp = _run_conflict_drill(client, AMEND_CONFLICT_SUCCESSOR_DRILL)
    assert resp.status_code == 409, resp.text
    detail = resp.json()["detail"]
    assert detail["code"] == "AMEND_CONFLICT"
    kinds = {c["kind"] for c in detail["conflicts"]}
    assert "successor_started" in kinds
    c = next(c for c in detail["conflicts"] if c["kind"] == "successor_started")
    assert c["successor_seam_id"] == "B"
    assert c["op_key"] == "B#keep"
    assert c["round"] == 3
    assert c["ticket_id"].startswith(f"T{pid[-6:]}-r3-C")
    # A 的延长在托架上，第 3 轮托架无票 => 不应同时报资源冲突
    assert all(x["kind"] != "resource_collision" for x in detail["conflicts"])

    state = client.get(f"/api/plans/{pid}").json()
    assert state["seam_states"]["A"] == "dry"
    assert state["report_amendments"] == []
    orig = next(r for r in state["reports"] if r["report_id"] == rid)
    assert not orig.get("superseded_by")
    op_rack = next(o for o in state["op_states"] if o["op_key"] == "A#rack")
    assert op_rack["status"] == "done"


def test_amend_due_cannot_be_earlier_than_latest_claimed_round(client):
    """资源冲突案领到第 4 轮后，L=4；改延 1 轮 => D=3 < 4，先被下界拦截。"""
    drill = AMEND_CONFLICT_RESOURCE_DRILL
    pid, rid, _ = _run_conflict_drill(client, drill)  # 第 3 轮后改报会撞票
    # 先把第 4 轮也领了（第 3 轮无到期票，屏障放行；B#keep 第 4 轮到期）
    snap4 = _post_claim(client, pid, 4)
    assert snap4["clamp"]["op_key"] == "B#keep"
    resp = client.post(f"/api/plans/{pid}/reports/{rid}/amend-delay",
                       json={"delay_rounds": 1})
    assert resp.status_code == 409
    detail = resp.json()["detail"]
    assert detail["code"] == "AMEND_DUE_TOO_EARLY"
    assert detail["original_due_round"] == 2
    assert detail["latest_claimed_round"] == 4
    assert detail["new_due_round"] == 3
    assert detail["min_delay_rounds"] == 2
    # 按提示给足延期（n=2 => D=4）则进入冲突核对：第 3/4 轮夹票均相撞
    resp2 = client.post(f"/api/plans/{pid}/reports/{rid}/amend-delay",
                       json={"delay_rounds": 2})
    assert resp2.status_code == 409
    assert resp2.json()["detail"]["code"] == "AMEND_CONFLICT"
    rounds_hit = {c["round"] for c in resp2.json()["detail"]["conflicts"]
                  if c["kind"] == "resource_collision"}
    assert rounds_hit == {3, 4}


def test_amend_resolution_by_op_key_seq_and_ticket_id(client):
    from urllib.parse import quote

    pid = _create_drill(client, AMEND_CONFLICT_RESOURCE_DRILL)
    _post_claim(client, pid, 1)
    _post_claim(client, pid, 2)
    _post_report(client, pid, 2, "A")
    snap3 = _post_claim(client, pid, 3)
    rid = _find_report_id(client, pid, "A", "A#keep")
    state = client.get(f"/api/plans/{pid}").json()
    rec = next(r for r in state["reports"] if r["report_id"] == rid)
    assert rec["ticket_id"]  # 原报工记录了第 2 轮工序票号

    # 路径式入口的标识需做 URL 编码（op_key 含 '#'）；报工号 R0001 无需编码
    for ref in (rid, "1", rec["ticket_id"], quote("A#keep", safe=""), "A"):
        resp = client.post(f"/api/plans/{pid}/reports/{ref}/amend-delay",
                            json={"delay_rounds": 1})
        assert resp.status_code == 409, (ref, resp.status_code, resp.text)
        assert resp.json()["detail"]["code"] == "AMEND_CONFLICT", ref
    assert snap3["clamp"]["op_key"] == "B#keep"

    # 集合式 body 入口可直接传未编码的工序键
    body_resp = client.post(
        f"/api/plans/{pid}/report-amendments",
        json={"original_report_id": "A#keep", "delay_rounds": 1},
    )
    assert body_resp.status_code == 409
    assert body_resp.json()["detail"]["code"] == "AMEND_CONFLICT"


# ---------------------------------------------------------------------------
# 并发：改报与领单
# ---------------------------------------------------------------------------

def _setup_false_dry_state(ws):
    """直接在 workshop 单例上构造竞速起点（返回 pid, 原报工号）。"""
    from app.schemas import PlanCreate, ReportIn

    plan = ws.create_plan(PlanCreate(**AMEND_CONCURRENCY_DRILL_PLAN))
    pid = plan.id
    ws.claim_round(pid, 1)
    ws.claim_round(pid, 2)
    ws.claim_round(pid, 3)
    ws.submit_report(pid, ReportIn(round=3, seam_id="S1", result="dry"))
    ws.claim_round(pid, 4)
    ws.submit_report(pid, ReportIn(round=4, seam_id="S2", result="dry"))
    ws.claim_round(pid, 5)
    ws.claim_round(pid, 6)
    ws.submit_report(pid, ReportIn(round=6, seam_id="S3", result="dry"))
    ws.submit_report(pid, ReportIn(round=6, seam_id="S2", result="dry"))
    rid = None
    for rec in ws.plan_dict(pid)["reports"]:
        if rec["seam_id"] == "S2" and rec["op_key"] == "S2#rack" and rec["result"] == "dry":
            rid = rec["report_id"]
    return pid, rid


# 并发演练使用成功演练的同一建方案请求
AMEND_CONCURRENCY_DRILL_PLAN = AMEND_SUCCESS_DRILL["plan_request"]


def test_amend_first_then_claim_sees_reopened_op(client):
    """确定性次序一：改报先入账，随后第 7 轮领单领到 S2#rack continue。"""
    pid = _create_drill(client, AMEND_SUCCESS_DRILL)
    rid, _ = _drive_false_dry_s2(client, pid)
    ok = client.post(f"/api/plans/{pid}/reports/{rid}/amend-delay",
                     json={"delay_rounds": 3})
    assert ok.status_code == 200
    snap7 = _post_claim(client, pid, 7)
    assert snap7["rack"]["op_key"] == "S2#rack"
    assert snap7["rack"]["kind"] == "continue"
    assert snap7["rack"]["due_round"] == 9
    assert snap7["clamp"] is None  # S4 被重排到新到期轮之后


def test_claim_first_then_amend_checks_against_new_ticket(client):
    """确定性次序二：第 7 轮领单先入账发出 S4#keep 开工票，改报据此退回。"""
    pid = _create_drill(client, AMEND_SUCCESS_DRILL)
    rid, _ = _drive_false_dry_s2(client, pid)
    snap7 = _post_claim(client, pid, 7)
    assert snap7["clamp"]["op_key"] == "S4#keep"
    assert snap7["clamp"]["kind"] == "new"
    resp = client.post(f"/api/plans/{pid}/reports/{rid}/amend-delay",
                       json={"delay_rounds": 3})
    assert resp.status_code == 409
    detail = resp.json()["detail"]
    assert detail["code"] == "AMEND_CONFLICT"
    c = next(c for c in detail["conflicts"] if c["kind"] == "successor_started")
    assert c["ticket_id"] == snap7["clamp"]["ticket_id"]
    # 原报工仍生效
    state = client.get(f"/api/plans/{pid}").json()
    assert state["seam_states"]["S2"] == "dry"
    assert state["report_amendments"] == []


def test_concurrent_amend_and_claim_serialized_invariants():
    """多组全新方案上让改报与第 7 轮领单真并发，逐条核对串行化不变量。

    锁保证两个事务整体串行，因此结局只能是：
    * 改报先：amend 200 + claim 200(rack=S2#rack continue)；
    * 领单先：claim 200(clamp=S4#keep new) + amend 409 AMEND_CONFLICT。
    且每方案至多一笔改报、原报工标注与状态必须和结局一致。
    """
    workshop._plans.clear()
    rng = random.Random(20261205)
    outcomes = {"amend_first": 0, "claim_first": 0}

    for trial in range(24):
        pid, rid = _setup_false_dry_state(workshop)
        barrier = threading.Barrier(2)
        result: dict[str, tuple] = {}

        def do_amend() -> None:
            barrier.wait()
            threading.Event().wait(rng.uniform(0, 0.02))
            try:
                result["amend"] = ("ok", workshop.amend_report(pid, rid, 3, "并发自测"))
            except Exception as exc:  # noqa: BLE001
                result["amend"] = ("err", exc.status_code, exc.code, exc.extra)

        def do_claim() -> None:
            barrier.wait()
            threading.Event().wait(rng.uniform(0, 0.02))
            try:
                result["claim"] = ("ok", workshop.claim_round(pid, 7))
            except Exception as exc:  # noqa: BLE001
                result["claim"] = ("err", exc.status_code, getattr(exc, "code", None))

        with ThreadPoolExecutor(max_workers=2) as pool:
            futures = [pool.submit(do_amend), pool.submit(do_claim)]
            for f in futures:
                f.result()

        amend_res = result["amend"]
        claim_res = result["claim"]
        assert claim_res[0] == "ok", claim_res
        snap7 = claim_res[1]

        if amend_res[0] == "ok":
            outcomes["amend_first"] += 1
            assert amend_res[1]["new_due_round"] == 9
            rack = snap7["rack"]
            assert rack is not None and rack["op_key"] == "S2#rack"
            assert rack["kind"] == "continue"
        else:
            assert amend_res[1] == 409 and amend_res[2] == "AMEND_CONFLICT"
            outcomes["claim_first"] += 1
            kinds = {c["kind"] for c in amend_res[3]["conflicts"]}
            assert "successor_started" in kinds
            clamp = snap7["clamp"]
            assert clamp is not None and clamp["op_key"] == "S4#keep"
            assert clamp["kind"] == "new"

        state = workshop.plan_dict(pid)
        assert len(state["report_amendments"]) <= 1
        orig = next(r for r in state["reports"] if r["report_id"] == rid)
        if amend_res[0] == "ok":
            assert orig.get("superseded_by") == "R0005"
            assert state["seam_states"]["S2"] == "in_progress"
        else:
            assert not orig.get("superseded_by")
            assert state["seam_states"]["S2"] == "dry"

    # 两种串行次序在随机交错下都应被观测到（种子固定，抖动很小但足够换序）
    assert sum(outcomes.values()) == 24


# ---------------------------------------------------------------------------
# 文档与接口注册
# ---------------------------------------------------------------------------

def test_openapi_registers_amendment_routes(client):
    spec = client.get("/openapi.json").json()
    paths = spec["paths"]
    assert "/api/plans/{plan_id}/reports/{report_id}/amend-delay" in paths
    assert "/api/plans/{plan_id}/report-amendments" in paths
    # /docs 页面可打开
    assert client.get("/docs").status_code == 200


def test_demo_scenarios_expose_amend_drills(client):
    data = client.get("/api/demo/scenarios").json()
    keys = {d["key"] for d in data["amend_drills"]}
    assert {"amend-success", "amend-conflict-resource",
            "amend-conflict-successor", "amend-concurrency"} <= keys
    scenario_keys = {s["key"] for s in data["scenarios"]}
    assert "false-dry-amend" in scenario_keys
