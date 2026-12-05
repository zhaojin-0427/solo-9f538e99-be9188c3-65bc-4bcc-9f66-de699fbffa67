"""同一组演示接缝与可直接粘进 /docs 的三组试玩请求。

三组试用共用 ``DEMO_SEAMS`` 这 6 道接缝（对应题面“同一组接缝”）：

1. ``zero-transfer`` 零转托：``max_transfers=0``、交工第 16 轮，
   全部留夹，基线恰好 16 轮完工。
2. ``rush`` 赶工：交工收紧到第 11 轮、转托上限 3，
   排程器选择 3 次转托、11 轮完工（零转托最快也要 16 轮）。
3. ``transfer-delay`` 转托后延期：交工第 12 轮、上限 4，
   基线选用 2 次转托、12 轮完工；随后在第 6 轮对 S2 的托架养护报延期 3 轮，
   实况预测越过第 12 轮，触发停派新活。
"""
from __future__ import annotations

DEMO_SEAMS: list[dict] = [
    {
        "id": "S1",
        "name": "底座接缝",
        "predecessors": [],
        "keep_clamp_rounds": 3,
        "rack_rounds": 2,
    },
    {
        "id": "S2",
        "name": "左拼缝",
        "predecessors": ["S1"],
        "keep_clamp_rounds": 4,
        "rack_rounds": 2,
    },
    {
        "id": "S3",
        "name": "右拼缝",
        "predecessors": ["S1"],
        "keep_clamp_rounds": 2,
        "rack_rounds": 3,
    },
    {
        "id": "S4",
        "name": "主模合缝",
        "predecessors": ["S2", "S3"],
        "keep_clamp_rounds": 3,
        "rack_rounds": 1,
    },
    {
        "id": "S5",
        "name": "细部接缝",
        "predecessors": ["S4"],
        "keep_clamp_rounds": 2,
        "rack_rounds": 2,
    },
    {
        "id": "S6",
        "name": "收口接缝",
        "predecessors": ["S4"],
        "keep_clamp_rounds": 2,
        "rack_rounds": 2,
    },
]

SCENARIO_ZERO_TRANSFER = {
    "key": "zero-transfer",
    "title": "试一 · 零转托（全部留夹，交工轮次 16）",
    "description": (
        "max_transfers=0 强制所有接缝走留夹路线。唯一的定位夹逐道串行，"
        "预计第 16 轮完工、转托 0 次。创建后可逐轮 claim + dry 报工走完整流程。"
    ),
    "request": {
        "name": "演示·零转托",
        "deadline_round": 16,
        "max_transfers": 0,
        "seams": DEMO_SEAMS,
    },
}

SCENARIO_RUSH = {
    "key": "rush",
    "title": "试二 · 赶工（交工轮次 11，转托上限 3）",
    "description": (
        "同一组接缝把交工收紧到第 11 轮。零转托需 16 轮，排程器在 3 次转托限额内"
        "选出 3 条转托路线，夹具只各占 1 轮、托架并行养护，预计 11 轮完工。"
    ),
    "request": {
        "name": "演示·赶工",
        "deadline_round": 11,
        "max_transfers": 3,
        "seams": DEMO_SEAMS,
    },
}

SCENARIO_RUSH_IMPOSSIBLE = {
    "key": "rush-beyond-cap",
    "title": "附 · 极限赶工（交工轮次 10，上限 3）——限额内不可行",
    "description": (
        "同一组接缝在转托上限 3 时最短也要 11 轮，因此回包 feasible=false、"
        "expected_finish_round=11，同时给出限额内最优排程，便于核对边界。"
    ),
    "request": {
        "name": "演示·极限赶工(不可行)",
        "deadline_round": 10,
        "max_transfers": 3,
        "seams": DEMO_SEAMS,
    },
}

SCENARIO_DELAY = {
    "key": "transfer-delay",
    "title": "试三 · 转托后延期（交工轮次 12，上限 4，随后报延期）",
    "description": (
        "基线选择 S2、S6 转托，预计 12 轮完工。按逐轮领单推进：第 4 轮领 S2 的"
        "1 轮夹固票并报 dry（释放夹具）；第 5、6 轮托架上做 S2 养护，第 6 轮到期时"
        "对 seam_id=S2 提交 result=delay、delay_rounds=3。延期继续占用托架到第 9 轮，"
        "重排后预测完工越过第 12 轮，方案转为 halted：S4/S5/S6 等未开工缝不再领新票，"
        "在做的 S2 仍可在第 9 轮报 dry 收尾。"
    ),
    "request": {
        "name": "演示·转托后延期",
        "deadline_round": 12,
        "max_transfers": 4,
        "seams": DEMO_SEAMS,
    },
    "delay_drill": {
        "report_round": 6,
        "seam_id": "S2",
        "result": "delay",
        "delay_rounds": 3,
        "note": "S2 托架养护到期，延期 3 轮，继续占托架",
    },
}

SCENARIO_FALSE_DRY_AMEND = {
    "key": "false-dry-amend",
    "title": "试四 · 整道接缝误报干透 → 凭原报工号改报延期",
    "description": (
        "请求体与「试三」完全相同（交工 12、上限 4，基线 S2/S6 转托、12 轮完工），"
        "但演练动作不同：第 1–5 轮照常领单报工（第 3 轮报 S1 dry、第 4 轮报 "
        "S2 的 clamp_set dry）；第 6 轮 claim 后有两张到期票（S3#keep 与 "
        "S2#rack，均 due 6），先报 S3 dry，再对 S2#rack 提交 result=dry —— "
        "这就是把整道 S2 误报为干透。随后 GET /api/plans/{id}，在 reports 中"
        "找到 S2#rack 那笔 dry 报工的 report_id（本序列中为 R0004），调用 "
        "POST /api/plans/{id}/reports/R0004/amend-delay，请求体 "
        '{"delay_rounds": 3, "note": "整道接缝误报干透，实测未干，改报延期"}。'
        "此时最近已领轮=6，延长尾段 7–9 轮尚无已领票、S4 尚未领开工票，故改报成功："
        "原 R0004 保留并带 superseded_by=R0005，新增 R0005(kind=amend_delay) 替代它；"
        "S2 回到 in_progress，新到期轮 9（原到期 6+3），预测完工 15、halted/halt_round=6。"
        "之后第 7/8/9 轮 claim 领到 S2#rack 的 continue 票，第 9 轮报 S2 dry 收尾；"
        "方案转 closed，S4/S5/S6 保持 pending，第 10 轮领单返回 suppressed=['S4']。"
    ),
    "request": {
        "name": "演示·误报改报延期",
        "deadline_round": 12,
        "max_transfers": 4,
        "seams": DEMO_SEAMS,
    },
    "amend_drill": {
        "setup": "drive_false_dry_s2_rack_at_round_6",
        "false_dry_report_match": {"seam_id": "S2", "op_key": "S2#rack", "round": 6},
        "amend": {"report_ref": "<reports 中 S2#rack 的 dry 报工 report_id，序列内为 R0004>",
                  "delay_rounds": 3},
        "expect": {
            "original_due_round": 6,
            "new_due_round": 9,
            "latest_claimed_round_at_amend": 6,
            "forecast_finish_round": 15,
            "halted": True,
            "halt_round": 6,
            "seam_states_S2": "in_progress",
            "original_report_superseded_by": "R0005",
            "continue_rounds": [7, 8, 9],
            "final_dry_round": 9,
            "final_status": "closed",
            "suppressed_at_round_10": ["S4"],
        },
    },
}


# ---------------------------------------------------------------------------
# 改报专项演练定义（成功 / 两类冲突 / 并发），供 /docs 与 scripts/e2e_check.py
# 共用同一份可粘贴的建方案请求与动作序列。
# ---------------------------------------------------------------------------

AMEND_SUCCESS_DRILL = {
    "key": "amend-success",
    "title": "改报成功：6 接缝演练中 S2 托架误报干透，第 6 轮改延 3 轮",
    "plan_request": SCENARIO_FALSE_DRY_AMEND["request"],
    "driver": "false_dry_s2_rack_then_amend",
    "amend": {"match": {"seam_id": "S2", "op_key": "S2#rack", "round": 6},
              "delay_rounds": 3},
    "expect": {
        "http": 200,
        "original_due_round": 6,
        "new_due_round": 9,
        "forecast_finish_round": 15,
        "halted": True,
        "halt_round": 6,
        "seam_state": {"S2": "in_progress"},
        "amendment_kind": "amend_delay",
        "then_continue": {"claim_rounds": [7, 8, 9], "dry_seam": "S2", "dry_round": 9,
                          "final_status": "closed", "claim_10_suppressed": ["S4"]},
    },
}

AMEND_CONFLICT_RESOURCE_DRILL = {
    "key": "amend-conflict-resource",
    "title": "冲突一：延长占用撞上同一定位夹的已领票（A 缝误报后 B 缝已领夹票）",
    "description": (
        "两道互不前置的留夹缝 A/B，各占定位夹 2 轮，基线 A[1-2]→B[3-4]。"
        "第 2 轮对 A#keep 误报 dry；第 3 轮领出 B#keep 新票（第 3–4 轮占夹）。"
        "凭 A 的原报工号改报延期 1 轮：原到期 2 → 新到期 3（=最近已领轮 3，满足下界），"
        "延长尾段第 3 轮的定位夹上正是 B 的已领票 → 409 AMEND_CONFLICT，"
        "conflicts[0].kind=resource_collision 并带冲突票号；原 A dry 报工继续生效。"
    ),
    "plan_request": {
        "name": "演示·改报冲突一(资源撞票)",
        "deadline_round": 16,
        "max_transfers": 0,
        "seams": [
            {"id": "A", "name": "甲缝", "predecessors": [],
             "keep_clamp_rounds": 2, "rack_rounds": 1},
            {"id": "B", "name": "乙缝", "predecessors": [],
             "keep_clamp_rounds": 2, "rack_rounds": 1},
        ],
    },
    "sequence": [
        {"round": 1, "claim": True, "reports": []},
        {"round": 2, "claim": True,
         "reports": [{"seam_id": "A", "result": "dry"}]},
        {"round": 3, "claim": True, "reports": []},
    ],
    "amend": {"match": {"seam_id": "A", "op_key": "A#keep", "round": 2},
              "delay_rounds": 1},
    "expect_error": {
        "http": 409,
        "code": "AMEND_CONFLICT",
        "conflict_kind": "resource_collision",
        "conflict_op_key": "B#keep",
        "conflict_round": 3,
        "conflict_resource": "clamp",
    },
}

AMEND_CONFLICT_SUCCESSOR_DRILL = {
    "key": "amend-conflict-successor",
    "title": "冲突二：依赖 A 干透的后继 B 已领开工票（A 转托，B 留夹）",
    "description": (
        "A 留夹需 5 轮但转托仅夹 1 轮+托架 1 轮；交工 5、转托上限 1，基线选 A 转托："
        "A#set 第 1 轮占夹，A#rack 第 2 轮占托架；B 以前置 A，B#keep 第 3 轮占夹。"
        "第 1 轮报 A#set dry（转托），第 2 轮对 A#rack 误报 dry（整道 A 误报干透）；"
        "第 3 轮 B#keep 开工票已领。凭 A#rack 原报工改延 2 轮：新到期 4 ≥ 最近已领轮 3，"
        "托架尾段 3–4 轮无票（不撞资源），但直接后继 B 的开工票已入账 → "
        "409 AMEND_CONFLICT，conflicts[0].kind=successor_started 并带 B 的第 3 轮夹票；"
        "原 A dry 报工继续生效。"
    ),
    "plan_request": {
        "name": "演示·改报冲突二(后继开工)",
        "deadline_round": 5,
        "max_transfers": 1,
        "seams": [
            {"id": "A", "name": "前缝", "predecessors": [],
             "keep_clamp_rounds": 5, "rack_rounds": 1},
            {"id": "B", "name": "后缝", "predecessors": ["A"],
             "keep_clamp_rounds": 1, "rack_rounds": 1},
        ],
    },
    "sequence": [
        {"round": 1, "claim": True,
         "reports": [{"seam_id": "A", "result": "dry"}]},
        {"round": 2, "claim": True,
         "reports": [{"seam_id": "A", "result": "dry"}]},
        {"round": 3, "claim": True, "reports": []},
    ],
    "amend": {"match": {"seam_id": "A", "op_key": "A#rack", "round": 2},
              "delay_rounds": 2},
    "expect_error": {
        "http": 409,
        "code": "AMEND_CONFLICT",
        "conflict_kind": "successor_started",
        "conflict_seam_id": "B",
        "conflict_op_key": "B#keep",
        "conflict_round": 3,
    },
}

AMEND_CONCURRENCY_DRILL = {
    "key": "amend-concurrency",
    "title": "并发：改报与第 7 轮领单同时入账，按先入账结果核对",
    "description": (
        "在「改报成功」同一状态（S2#rack 第 6 轮误报 dry、最近已领轮=6）上，"
        "两个请求并发：A=POST .../reports/{S2#rack 原报工号}/amend-delay {delay_rounds:3}；"
        "B=POST .../rounds/7/claim。仓库锁把二者串行化，只可能出现两种自洽结果："
        "① 改报先入账 → 改报 200（S2 回到在做、新到期 9、halted），随后领第 7 轮领到 "
        "S2#rack 的 continue 票；② 领单先入账 → 第 7 轮按误报排程发出 S4#keep 开工票，"
        "随后改报核对到后继 S4 已领开工票 → 409 AMEND_CONFLICT（冲突票即该 S4 第 7 轮夹票），"
        "原报工继续生效。脚本用多组全新方案重复竞速并逐条核对不变量。"
    ),
    "plan_request": SCENARIO_FALSE_DRY_AMEND["request"],
    "setup_driver": "false_dry_s2_rack_at_round_6",
    "race": {
        "amend": {"match": {"seam_id": "S2", "op_key": "S2#rack", "round": 6},
                  "delay_rounds": 3},
        "claim_round": 7,
        "branches": [
            {"order": "amend_first",
             "amend_http": 200,
             "claim_http": 200,
             "claim_rack_op": "S2#rack",
             "claim_rack_kind": "continue"},
            {"order": "claim_first",
             "amend_http": 409,
             "amend_code": "AMEND_CONFLICT",
             "conflict_op_key": "S4#keep",
             "claim_http": 200,
             "claim_clamp_op": "S4#keep",
             "claim_clamp_kind": "new"},
        ],
    },
}

AMEND_DRILLS = [
    AMEND_SUCCESS_DRILL,
    AMEND_CONFLICT_RESOURCE_DRILL,
    AMEND_CONFLICT_SUCCESSOR_DRILL,
    AMEND_CONCURRENCY_DRILL,
]

DEMO_SCENARIOS = [
    SCENARIO_ZERO_TRANSFER,
    SCENARIO_RUSH,
    SCENARIO_RUSH_IMPOSSIBLE,
    SCENARIO_DELAY,
    SCENARIO_FALSE_DRY_AMEND,
]
