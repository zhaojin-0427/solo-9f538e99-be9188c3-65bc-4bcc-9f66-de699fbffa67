#!/usr/bin/env python3
"""端到端自检：对正在运行的派工 API 跑三组规定动作。

用法::

    python3 scripts/e2e_check.py                 # 打 http://127.0.0.1:8000
    BASE_URL=http://localhost:8000 python3 scripts/e2e_check.py

只使用 Python 标准库，因此在容器外/宿主机上无需安装依赖即可运行；
它覆盖与 /docs 手工操作完全相同的 HTTP 调用序列：

  1. 同一组 6 道接缝：零转托（deadline=16, cap=0）→ 逐轮领单报干 → 第16轮完工；
  2. 赶工（deadline=11, cap=3）→ 3 次转托、第11轮完工；
  3. 转托后延期（deadline=12, cap=4）：第6轮 S2 托架报延期3轮
     → 预测15轮、触发 halted → S2 续占托架到第9轮报干 → 方案 closed，
     S4/S5/S6 停派，第10轮领单返回 suppressed。
  4. 误报改报（deadline=12, cap=4）：第6轮把 S2#rack 误报 dry，凭原报工号
     改报延期3轮 → 成功（新到期9、预测15、原报工标注被 R0005 替代、第9轮收尾
     closed、第10轮压制 S4）；重复改报/未知报工号/非末道报工均被拒。
  5. 冲突一：两缝留夹案中 A 误报后 B 已领第3轮夹票 → 改报 409 AMEND_CONFLICT
     并指出 B#keep 冲突票；新到期早于最近已领轮 → AMEND_DUE_TOO_EARLY。
  6. 冲突二：A 转托误报干透后后继 B 已领第3轮开工票 → 409 AMEND_CONFLICT
     并指出 B#keep 开工票；退回后原报工继续生效。
  7. 并发：10 组全新方案上改报与第7轮领单真实 HTTP 并发竞速，核对两种
     「先入账」结局的全部不变量。
"""
from __future__ import annotations

import json
import os
import random
import sys
import threading
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor

BASE = os.environ.get("BASE_URL", "http://127.0.0.1:8000").rstrip("/")
TIMEOUT = 20

PASS = 0
FAIL = 0


def check(name: str, ok: bool, detail: str = "") -> None:
    global PASS, FAIL
    if ok:
        PASS += 1
        print(f"  [PASS] {name}" + (f" — {detail}" if detail else ""))
    else:
        FAIL += 1
        print(f"  [FAIL] {name}" + (f" — {detail}" if detail else ""))


def call(method: str, path: str, body=None):
    data = json.dumps(body).encode("utf-8") if body is not None else None
    headers = {"Content-Type": "application/json"} if data is not None else {}
    req = urllib.request.Request(BASE + path, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=TIMEOUT) as resp:
            raw = resp.read().decode("utf-8")
            return resp.status, json.loads(raw) if raw else {}
    except urllib.error.HTTPError as exc:
        raw = exc.read().decode("utf-8")
        try:
            return exc.code, json.loads(raw)
        except json.JSONDecodeError:
            return exc.code, {"raw": raw}


def wait_for_health(retries: int = 40) -> bool:
    for i in range(retries):
        try:
            status, body = call("GET", "/health")
            if status == 200 and body.get("status") == "ok":
                return True
        except Exception:  # noqa: BLE001
            pass
        time.sleep(1)
    return False


def drive(pid: str, delay=None, max_rounds: int = 60):
    """逐轮 claim；对到期票报 dry，或在指定票上注入一次 delay。"""
    r = 1
    injected = False
    snapshots: dict[int, dict] = {}
    while r <= max_rounds:
        status, snap = call("POST", f"/api/plans/{pid}/rounds/{r}/claim")
        if status != 200:
            raise AssertionError(f"claim r{r} 失败: {status} {snap}")
        snapshots[r] = snap
        due = []
        for res in ("clamp", "rack"):
            ticket = snap.get(res)
            if ticket and ticket.get("due_round") == r:
                due.append(ticket)
        for ticket in due:
            body = {"round": r, "seam_id": ticket["seam_id"], "result": "dry"}
            if (
                delay
                and not injected
                and r == delay["round"]
                and ticket["seam_id"] == delay["seam_id"]
                and ticket["phase"] == delay["phase"]
            ):
                body = {
                    "round": r,
                    "seam_id": ticket["seam_id"],
                    "result": "delay",
                    "delay_rounds": delay["delay_rounds"],
                    "note": delay.get("note"),
                }
                injected = True
            status, rep = call("POST", f"/api/plans/{pid}/reports", body)
            if status != 200:
                raise AssertionError(f"report r{r} {ticket['seam_id']} 失败: {status} {rep}")
        status, state = call("GET", f"/api/plans/{pid}")
        if status != 200:
            raise AssertionError(f"GET plan 失败: {status} {state}")
        if state["status"] in ("completed", "closed"):
            return state, injected, snapshots
        r += 1
    raise AssertionError(f"方案 {pid} 在 {max_rounds} 轮内未收尾")


def get_state(pid: str) -> dict:
    status, state = call("GET", f"/api/plans/{pid}")
    if status != 200:
        raise AssertionError(f"GET plan {pid} 失败: {status} {state}")
    return state


def find_report_id(state: dict, seam_id: str, op_key: str) -> str:
    for rec in state.get("reports", []):
        if (
            rec.get("seam_id") == seam_id
            and rec.get("op_key") == op_key
            and rec.get("result") == "dry"
            and rec.get("kind") != "amend_delay"
        ):
            return rec["report_id"]
    raise AssertionError(f"未找到 {seam_id} {op_key} 的 dry 报工")


def setup_false_dry_s2(pid: str) -> str:
    """把 6 接缝方案推进到「第 6 轮 S2#rack 被误报干透」，返回原报工号。

    节奏与试三相同，唯一区别是第 6 轮对 S2 托架到期票报 dry（而非 delay）。
    """
    for r in (1, 2, 3):
        status, _ = call("POST", f"/api/plans/{pid}/rounds/{r}/claim")
        if status != 200:
            raise AssertionError(f"false-dry setup claim r{r} 失败: {status}")
    status, _ = call("POST", f"/api/plans/{pid}/reports",
                     {"round": 3, "seam_id": "S1", "result": "dry"})
    if status != 200:
        raise AssertionError(f"false-dry setup S1 r3 失败: {status}")

    status, _ = call("POST", f"/api/plans/{pid}/rounds/4/claim")
    if status != 200:
        raise AssertionError(f"false-dry setup claim r4 失败: {status}")
    status, _ = call("POST", f"/api/plans/{pid}/reports",
                     {"round": 4, "seam_id": "S2", "result": "dry"})  # S2#set
    if status != 200:
        raise AssertionError(f"false-dry setup S2#set r4 失败: {status}")

    for r in (5, 6):
        status, snap = call("POST", f"/api/plans/{pid}/rounds/{r}/claim")
        if status != 200:
            raise AssertionError(f"false-dry setup claim r{r} 失败: {status}")
    if snap["rack"]["op_key"] != "S2#rack" or snap["rack"]["due_round"] != 6:
        raise AssertionError(f"第6轮托架票不是 S2#rack due6: {snap.get('rack')}")

    status, _ = call("POST", f"/api/plans/{pid}/reports",
                     {"round": 6, "seam_id": "S3", "result": "dry"})
    if status != 200:
        raise AssertionError(f"false-dry setup S3 r6 失败: {status}")
    status, _ = call("POST", f"/api/plans/{pid}/reports",
                     {"round": 6, "seam_id": "S2", "result": "dry"})  # 误报整缝干透
    if status != 200:
        raise AssertionError(f"false-dry setup S2#rack 误报失败: {status}")
    return find_report_id(get_state(pid), "S2", "S2#rack")


def run_conflict_drill(drill: dict):
    """按 amend_drills 中的 sequence 推进一个冲突演练，返回 (pid, rid, amend_status, amend_body)。"""
    status, plan = call("POST", "/api/plans", drill["plan_request"])
    assert status == 201, (status, plan)
    pid = plan["plan_id"]
    for step in drill.get("sequence", []):
        r = step["round"]
        st, _ = call("POST", f"/api/plans/{pid}/rounds/{r}/claim")
        assert st == 200, (r, st)
        for rep in step.get("reports", []):
            st, body = call("POST", f"/api/plans/{pid}/reports",
                            {"round": r, "seam_id": rep["seam_id"],
                             "result": rep.get("result", "dry")})
            assert st == 200, (r, rep, st, body)
    m = drill["amend"]["match"]
    rid = find_report_id(get_state(pid), m["seam_id"], m["op_key"])
    ast, abody = call(
        "POST",
        f"/api/plans/{pid}/reports/{rid}/amend-delay",
        {"delay_rounds": drill["amend"]["delay_rounds"],
         "note": drill.get("title", "")},
    )
    return pid, rid, ast, abody


def main() -> int:
    print(f"== 道具工坊派工 API 端到端自检，目标 {BASE} ==")
    if not wait_for_health():
        print(f"[FATAL] 服务未在 {BASE} 就绪（请先 docker compose up --build 或启动 uvicorn）")
        return 2
    _, health = call("GET", "/health")
    check("健康检查 /health", health.get("status") == "ok", str(health.get("resources")))

    status, demo = call("GET", "/api/demo/scenarios")
    check("演示场景接口", status == 200 and len(demo.get("scenarios", [])) >= 3)
    req_by_key = {s["key"]: s["request"] for s in demo["scenarios"]}
    drills_by_key = {d["key"]: d for d in demo.get("amend_drills", [])}
    check("改报专项演练定义齐全（成功/资源冲突/后继冲突/并发）",
          {"amend-success", "amend-conflict-resource",
           "amend-conflict-successor", "amend-concurrency"} <= set(drills_by_key),
          str(sorted(drills_by_key)))

    # ------------------------------------------------------------ 试一：零转托
    print("\n-- 试一：同一组接缝 · 零转托（deadline=16, cap=0）--")
    status, plan1 = call("POST", "/api/plans", req_by_key["zero-transfer"])
    check("创建零转托方案 201", status == 201, f"status={status}")
    pid1 = plan1.get("plan_id")
    check("转托次数=0", plan1.get("transfer_count") == 0, str(plan1.get("transfer_count")))
    check("预计完工=第16轮", plan1.get("expected_finish_round") == 16,
          str(plan1.get("expected_finish_round")))
    check("逐轮工序列出16轮且全程不用托架",
          len(plan1.get("rounds", [])) == 16 and all(row["rack"] is None for row in plan1["rounds"]))
    state1, injected1, _ = drive(pid1)
    check("零转托全程 dry 后 completed", state1["status"] == "completed", state1["status"])
    check("实际完工轮次=16", state1["forecast_finish_round"] == 16,
          str(state1["forecast_finish_round"]))
    check("6 道缝全部干透", all(v == "dry" for v in state1["seam_states"].values()),
          json.dumps(state1["seam_states"], ensure_ascii=False))
    check("零转托无延期注入", injected1 is False)

    # ------------------------------------------------------------ 试二：赶工
    print("\n-- 试二：同一组接缝 · 赶工（deadline=11, cap=3）--")
    status, plan2 = call("POST", "/api/plans", req_by_key["rush"])
    check("创建赶工方案 201", status == 201, f"status={status}")
    pid2 = plan2.get("plan_id")
    check("赶工方案可行", plan2.get("feasible_at_creation") is True)
    check("预计完工 <= 第11轮", plan2.get("expected_finish_round", 99) <= 11,
          str(plan2.get("expected_finish_round")))
    check("转托次数在限额内且>=1",
          1 <= plan2.get("transfer_count", 0) <= 3, str(plan2.get("transfer_count")))
    check("逐轮表中出现托架工序", any(row["rack"] for row in plan2["rounds"]))
    state2, _, snaps2 = drive(pid2)
    check("赶工循环 completed", state2["status"] == "completed", state2["status"])
    check("实际转托次数=方案次数", state2["transfers_done"] == plan2["transfer_count"],
          f"{state2['transfers_done']} vs {plan2['transfer_count']}")
    check("S2 先夹1轮（第4轮 clamp_set）",
          snaps2[4]["clamp"] and snaps2[4]["clamp"]["phase"] == "clamp_set",
          json.dumps(snaps2[4].get("clamp"), ensure_ascii=False))

    # 附：限额内不可行的极限赶工必须如实回报
    status, plan3b = call("POST", "/api/plans", req_by_key["rush-beyond-cap"])
    check("极限赶工(deadline=10,cap=3) 回包 feasible=false 且最优=11",
          status == 201 and plan3b.get("feasible_at_creation") is False
          and plan3b.get("expected_finish_round") == 11,
          f"feasible={plan3b.get('feasible_at_creation')} finish={plan3b.get('expected_finish_round')}")

    # ------------------------------------------------------- 试三：转托后延期
    print("\n-- 试三：同一组接缝 · 转托后延期（deadline=12, cap=4，S2 托架延3轮）--")
    status, plan3 = call("POST", "/api/plans", req_by_key["transfer-delay"])
    check("创建转托方案 201", status == 201, f"status={status}")
    pid3 = plan3.get("plan_id")
    check("基线预计12轮、2次转托",
          plan3.get("expected_finish_round") == 12 and plan3.get("transfer_count") == 2,
          f"finish={plan3.get('expected_finish_round')} tr={plan3.get('transfer_count')}")
    delay = {"round": 6, "seam_id": "S2", "phase": "rack", "delay_rounds": 3,
             "note": "S2 托架养护到期，延期3轮继续占托架"}
    state3, injected3, snaps3 = drive(pid3, delay=delay)
    check("延期票已注入", injected3 is True)
    check("延期后预测完工=第15轮（越过交工12轮）",
          state3["forecast_finish_round"] == 15, str(state3["forecast_finish_round"]))
    check("方案进入 halted/closed", state3["status"] == "closed" and state3["halted"] is True,
          state3["status"])
    check("停派触发轮次=第6轮", state3.get("halt_round") == 6, str(state3.get("halt_round")))
    check("S2 延期后第7-9轮仍以 continue 票占用托架（在做的仍可报工）",
          snaps3[7]["rack"] and snaps3[7]["rack"]["kind"] == "continue"
          and snaps3[9]["rack"]["due_round"] == 9,
          json.dumps(snaps3[7].get("rack"), ensure_ascii=False))
    check("S2 最终第9轮报干",
          state3["reports"][-1]["seam_id"] == "S2" and state3["reports"][-1]["result"] == "dry")
    check("未开工的 S4/S5/S6 保持 pending（停派新活）",
          all(state3["seam_states"][s] == "pending" for s in ("S4", "S5", "S6")),
          json.dumps(state3["seam_states"], ensure_ascii=False))

    status, snap10 = call("POST", f"/api/plans/{pid3}/rounds/10/claim")
    suppressed = {s["seam_id"] for s in snap10.get("suppressed", [])} if status == 200 else set()
    check("停工后第10轮领单无新票且压制 S4 等",
          status == 200 and snap10.get("clamp") is None and snap10.get("rack") is None
          and "S4" in suppressed,
          f"status={status} suppressed={sorted(suppressed)}")

    # ----------------------------------------------- 试四：误报干透改报延期（成功）
    print("\n-- 试四：S2#rack 第6轮误报 dry → 凭原报工号改报延期 3 轮（成功）--")
    drill_ok = drills_by_key["amend-success"]
    status, plan4 = call("POST", "/api/plans", drill_ok["plan_request"])
    check("创建改报演练方案 201", status == 201, f"status={status}")
    pid4 = plan4.get("plan_id")
    rid4 = setup_false_dry_s2(pid4)
    check("定位到误报的原报工号 R0004", rid4 == "R0004", rid4)

    status, amend4 = call("POST", f"/api/plans/{pid4}/reports/{rid4}/amend-delay",
                          {"delay_rounds": 3, "note": "整道接缝误报干透，实测未干，改报延期"})
    check("改报请求 200", status == 200, f"status={status} body={json.dumps(amend4, ensure_ascii=False)[:300]}")
    check("改报新到期轮=原到期6+3=9", amend4.get("new_due_round") == 9,
          str(amend4.get("new_due_round")))
    check("最近已领轮=6（下界核对基准）", amend4.get("latest_claimed_round") == 6,
          str(amend4.get("latest_claimed_round")))
    check("改报后预测完工=15 且 halted/halt_round=6",
          amend4.get("forecast_finish_round") == 15 and amend4.get("halted") is True
          and amend4.get("halt_round") == 6,
          f"fc={amend4.get('forecast_finish_round')} halted={amend4.get('halted')} halt_r={amend4.get('halt_round')}")
    check("S2 回到 in_progress", amend4.get("seam_states", {}).get("S2") == "in_progress",
          json.dumps(amend4.get("seam_states"), ensure_ascii=False))
    check("新增替代报工 R0005(amend_delay, amends=R0004)",
          amend4.get("amendment", {}).get("report_id") == "R0005"
          and amend4["amendment"].get("kind") == "amend_delay"
          and amend4["amendment"].get("amends") == "R0004",
          json.dumps(amend4.get("amendment"), ensure_ascii=False))
    check("原报工 R0004 保留且标注被 R0005 替代（result 仍为 dry）",
          amend4.get("original_report", {}).get("result") == "dry"
          and amend4["original_report"].get("superseded_by") == "R0005",
          json.dumps(amend4.get("original_report"), ensure_ascii=False)[:300])

    state4 = get_state(pid4)
    ledger_ids = [r.get("report_id") for r in state4["reports"]]
    check("报工台账保留全部原报工并含替代记录",
          {"R0001", "R0002", "R0003", "R0004", "R0005"} <= set(ledger_ids), str(ledger_ids))
    orig4 = next(r for r in state4["reports"] if r["report_id"] == "R0004")
    check("台账中原报工带 superseded_by 与说明",
          orig4.get("superseded_by") == "R0005" and "替代" in orig4.get("annotation", ""))
    check("事件流写入 report_amended 与带 trigger 的 halt",
          any(e["type"] == "report_amended" and e["amendment_report_id"] == "R0005"
              for e in state4["events"])
          and any(e["type"] == "halt" and e.get("trigger") == "report_amendment"
                  and e["round"] == 6 for e in state4["events"]))
    check("第6轮已领快照保持不变（已领票保留）",
          state4["claims"]["6"]["rack"]["op_key"] == "S2#rack"
          and state4["claims"]["6"]["rack"]["due_round"] == 6)
    op_rack = next(o for o in state4["op_states"] if o["op_key"] == "S2#rack")
    check("S2#rack 运行态恢复 active、due=9、累计延期3",
          op_rack["status"] == "active" and op_rack["due_round"] == 9
          and op_rack["delay_rounds_total"] == 3,
          json.dumps(op_rack, ensure_ascii=False))

    # 改报后恢复到期报工：7/8/9 轮 S2 托架 continue，第 9 轮报干 → closed
    cont_ok = True
    cont_detail = []
    for r in (7, 8, 9):
        st, snap = call("POST", f"/api/plans/{pid4}/rounds/{r}/claim")
        t = snap.get("rack") or {}
        cont_detail.append(f"r{r}:{t.get('op_key')}/{t.get('kind')}/due{t.get('due_round')}")
        if st != 200 or t.get("op_key") != "S2#rack" or t.get("kind") != "continue" or t.get("due_round") != 9:
            cont_ok = False
        if r == 9:
            rst, rep = call("POST", f"/api/plans/{pid4}/reports",
                            {"round": 9, "seam_id": "S2", "result": "dry"})
            if rst != 200 or rep.get("status") != "closed":
                cont_ok = False
                cont_detail.append(f"dry9 status={rst} {rep.get('status')}")
    check("第7-9轮 S2#rack continue 续占且第9轮报干后 closed", cont_ok, " | ".join(cont_detail))
    state4b = get_state(pid4)
    check("改报演练终态：S1/S2/S3 dry，S4/S5/S6 pending",
          state4b["status"] == "closed"
          and all(state4b["seam_states"][s] == "dry" for s in ("S1", "S2", "S3"))
          and all(state4b["seam_states"][s] == "pending" for s in ("S4", "S5", "S6")),
          json.dumps(state4b["seam_states"], ensure_ascii=False))
    st, snap10b = call("POST", f"/api/plans/{pid4}/rounds/10/claim")
    supp10 = {s["seam_id"] for s in snap10b.get("suppressed", [])}
    check("改报成功后第10轮领单仍压制 S4（停派状态按实况更新）",
          st == 200 and snap10b.get("clamp") is None and snap10b.get("rack") is None
          and supp10 == {"S4"}, f"suppressed={sorted(supp10)}")

    # 同一笔只能改一次
    st, again = call("POST", f"/api/plans/{pid4}/reports/R0004/amend-delay",
                    {"delay_rounds": 2})
    check("同一原报工第二次改报被 409 REPORT_ALREADY_AMENDED",
          st == 409 and again.get("detail", {}).get("code") == "REPORT_ALREADY_AMENDED"
          and again["detail"].get("amendment_report_id") == "R0005",
          f"status={st} body={json.dumps(again, ensure_ascii=False)[:200]}")
    st, amend_self = call("POST", f"/api/plans/{pid4}/reports/R0005/amend-delay",
                          {"delay_rounds": 1})
    check("改报记录本身不可再改 409 REPORT_NOT_AMENDABLE",
          st == 409 and amend_self.get("detail", {}).get("code") == "REPORT_NOT_AMENDABLE",
          f"status={st}")
    st, missing = call("POST", f"/api/plans/{pid4}/reports/R9999/amend-delay",
                       {"delay_rounds": 1})
    check("不存在的报工号 404 REPORT_NOT_FOUND",
          st == 404 and missing.get("detail", {}).get("code") == "REPORT_NOT_FOUND",
          f"status={st}")

    # ----------------------------------------------- 试五：冲突一 资源撞已领票
    print("\n-- 试五：改报延长占用撞同一定位夹已领票（A 误报后 B 已领夹票）--")
    pid5, rid5, ast5, abody5 = run_conflict_drill(drills_by_key["amend-conflict-resource"])
    d5 = abody5.get("detail", {})
    conf5 = d5.get("conflicts", [])
    check("资源冲突返回 409 AMEND_CONFLICT",
          ast5 == 409 and d5.get("code") == "AMEND_CONFLICT",
          f"status={ast5} code={d5.get('code')}")
    c5 = next((c for c in conf5 if c.get("kind") == "resource_collision"), None)
    check("冲突票指向 B#keep 第3轮定位夹票",
          c5 and c5.get("op_key") == "B#keep" and c5.get("round") == 3
          and c5.get("resource") == "clamp"
          and str(c5.get("ticket_id", "")).startswith(f"T{pid5[-6:]}-r3-C"),
          json.dumps(conf5, ensure_ascii=False)[:400])
    state5 = get_state(pid5)
    orig5 = next(r for r in state5["reports"] if r["report_id"] == rid5)
    check("冲突退回：原 A dry 报工继续生效、无改报记录、A 仍 dry",
          orig5.get("result") == "dry" and not orig5.get("superseded_by")
          and state5["report_amendments"] == [] and state5["seam_states"]["A"] == "dry",
          f"orig={orig5.get('result')} sup={orig5.get('superseded_by')}")

    # 下界校验：领到第4轮后 L=4，改延1 => D=3 < 4
    call("POST", f"/api/plans/{pid5}/rounds/4/claim")
    st, floor5 = call("POST", f"/api/plans/{pid5}/reports/{rid5}/amend-delay",
                      {"delay_rounds": 1})
    fd = floor5.get("detail", {})
    check("新到期早于最近已领轮 -> 409 AMEND_DUE_TOO_EARLY 且给出最小延期",
          st == 409 and fd.get("code") == "AMEND_DUE_TOO_EARLY"
          and fd.get("latest_claimed_round") == 4 and fd.get("min_delay_rounds") == 2,
          f"status={st} detail={json.dumps(fd, ensure_ascii=False)[:300]}")

    # ----------------------------------------------- 试六：冲突二 后继已领开工票
    print("\n-- 试六：依赖 A 干透的后继 B 已领开工票（第3轮 B#keep 夹票）--")
    pid6, rid6, ast6, abody6 = run_conflict_drill(drills_by_key["amend-conflict-successor"])
    d6 = abody6.get("detail", {})
    conf6 = d6.get("conflicts", [])
    c6 = next((c for c in conf6 if c.get("kind") == "successor_started"), None)
    check("后继冲突返回 409 AMEND_CONFLICT 且指出 B 开工票",
          ast6 == 409 and d6.get("code") == "AMEND_CONFLICT"
          and c6 and c6.get("successor_seam_id") == "B"
          and c6.get("op_key") == "B#keep" and c6.get("round") == 3
          and str(c6.get("ticket_id", "")).startswith(f"T{pid6[-6:]}-r3-C"),
          json.dumps(conf6, ensure_ascii=False)[:400])
    check("后继冲突案不附带资源冲突（A 延托架、第3轮托架无票）",
          all(c.get("kind") != "resource_collision" for c in conf6),
          str([c.get("kind") for c in conf6]))
    state6 = get_state(pid6)
    orig6 = next(r for r in state6["reports"] if r["report_id"] == rid6)
    check("冲突退回：原 A#rack dry 继续生效、A 仍 dry、无改报记录",
          not orig6.get("superseded_by") and state6["report_amendments"] == []
          and state6["seam_states"]["A"] == "dry",
          f"sup={orig6.get('superseded_by')} states={state6['seam_states']}")

    # ----------------------------------------------- 试七：改报与领单真并发
    print("\n-- 试七：改报与第7轮领单并发竞速（多组全新方案，按先入账核对）--")
    race_drill = drills_by_key["amend-concurrency"]
    race_counts = {"amend_first": 0, "claim_first": 0}
    race_violations = []
    RACE_TRIALS = 10
    race_rng = random.Random(20261205)
    for trial in range(RACE_TRIALS):
        status, planr = call("POST", "/api/plans", race_drill["plan_request"])
        if status != 201:
            race_violations.append(f"trial{trial}: create {status}")
            continue
        pidr = planr["plan_id"]
        ridr = setup_false_dry_s2(pidr)
        barrier = threading.Barrier(2)
        race_out: dict[str, tuple] = {}

        def race_amend() -> None:
            barrier.wait()
            time.sleep(race_rng.uniform(0, 0.03))
            race_out["amend"] = call(
                "POST", f"/api/plans/{pidr}/reports/{ridr}/amend-delay",
                {"delay_rounds": 3},
            )

        def race_claim() -> None:
            barrier.wait()
            time.sleep(race_rng.uniform(0, 0.03))
            race_out["claim"] = call("POST", f"/api/plans/{pidr}/rounds/7/claim")

        with ThreadPoolExecutor(max_workers=2) as pool:
            fs = [pool.submit(race_amend), pool.submit(race_claim)]
            for f in fs:
                f.result()

        ast_r, abody_r = race_out["amend"]
        cst_r, cbody_r = race_out["claim"]
        if ast_r == 200 and cst_r == 200:
            rack = cbody_r.get("rack") or {}
            if abody_r.get("new_due_round") == 9 and rack.get("op_key") == "S2#rack" \
                    and rack.get("kind") == "continue":
                race_counts["amend_first"] += 1
            else:
                race_violations.append(
                    f"trial{trial}: amend-first shape mismatch "
                    f"amend={abody_r.get('new_due_round')} rack={rack.get('op_key')}/{rack.get('kind')}")
        elif ast_r == 409 and abody_r.get("detail", {}).get("code") == "AMEND_CONFLICT" \
                and cst_r == 200:
            kinds = {c.get("kind") for c in abody_r["detail"].get("conflicts", [])}
            clamp = cbody_r.get("clamp") or {}
            if "successor_started" in kinds and clamp.get("op_key") == "S4#keep" \
                    and clamp.get("kind") == "new":
                race_counts["claim_first"] += 1
            else:
                race_violations.append(
                    f"trial{trial}: claim-first shape mismatch kinds={kinds} "
                    f"clamp={clamp.get('op_key')}/{clamp.get('kind')}")
        else:
            race_violations.append(f"trial{trial}: unexpected outcomes amend={ast_r} "
                                   f"claim={cst_r}")
        stater = get_state(pidr)
        if len(stater.get("report_amendments", [])) > 1:
            race_violations.append(f"trial{trial}: 出现多笔改报")
        origr = next(r for r in stater["reports"] if r["report_id"] == ridr)
        if ast_r == 200 and (not origr.get("superseded_by")
                             or stater["seam_states"]["S2"] != "in_progress"):
            race_violations.append(f"trial{trial}: 改报成功但标注/状态缺失")
        if ast_r == 409 and (origr.get("superseded_by")
                             or stater["seam_states"]["S2"] != "dry"):
            race_violations.append(f"trial{trial}: 改报被拒但状态已改动")

    check(f"并发 {RACE_TRIALS} 组竞速全部满足串行化不变量（改报先入 {race_counts['amend_first']} / "
          f"领单先入 {race_counts['claim_first']}）",
          not race_violations and sum(race_counts.values()) == RACE_TRIALS,
          "; ".join(race_violations[:3]) or json.dumps(race_counts, ensure_ascii=False))
    check("并发两种先入账次序均被真实 HTTP 竞速观测到",
          race_counts["amend_first"] >= 1 and race_counts["claim_first"] >= 1,
          json.dumps(race_counts, ensure_ascii=False))

    # ------------------------------------------------------------ 接口校验
    print("\n-- 接口边界与错误码 --")
    bad_deadline = dict(req_by_key["zero-transfer"], deadline_round=17)
    status, _ = call("POST", "/api/plans", bad_deadline)
    check("交工轮次>16 被 422 拒绝", status == 422, f"status={status}")

    seven = dict(req_by_key["zero-transfer"])
    seven["seams"] = DEMO_SEAMS7 = req_by_key["zero-transfer"]["seams"] + [
        {"id": "S7", "name": "第七道", "predecessors": [], "keep_clamp_rounds": 1, "rack_rounds": 1}
    ]
    status, _ = call("POST", "/api/plans", seven)
    check("接缝超过6道被 422 拒绝", status == 422, f"status={status}")

    cycle = {"deadline_round": 16, "max_transfers": 0, "seams": [
        {"id": "A", "predecessors": ["B"], "keep_clamp_rounds": 1, "rack_rounds": 1},
        {"id": "B", "predecessors": ["A"], "keep_clamp_rounds": 1, "rack_rounds": 1}]}
    status, body = call("POST", "/api/plans", cycle)
    check("前置环被 422 INVALID_SEAMS 拒绝",
          status == 422 and body.get("detail", {}).get("code") == "INVALID_SEAMS",
          f"status={status}")

    status, _ = call("GET", "/api/plans/plan_does_not_exist")
    check("不存在的方案返回 404", status == 404, f"status={status}")

    print(f"\n== 自检结果：{PASS} 通过 / {FAIL} 失败 ==")
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(main())
