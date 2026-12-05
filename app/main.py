"""道具工坊 · 粘石膏模型派工 API（FastAPI）。

启动（本地）::

    uvicorn app.main:app --host 0.0.0.0 --port 8000

Docker Compose::

    docker compose up --build

交互文档：http://localhost:8000/docs
"""
from __future__ import annotations

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, RedirectResponse

from .demo import AMEND_DRILLS, DEMO_SCENARIOS, DEMO_SEAMS
from .errors import ApiError
from .schemas import AmendDelayIn, PlanCreate, ReportAmendmentIn, ReportIn
from .store import workshop

app = FastAPI(
    title="道具工坊 · 粘石膏模型派工 API",
    description=(
        "定位夹与养护托架各一台；最多 6 道接缝，每道可走「留夹到底」或"
        "「先夹 1 轮再转托架」两条路线。创建方案返回限额内逐轮工序、预计完工轮次"
        "与转托次数；执行期按轮领单、到期报干透/延期，延期继续占用原资源并按实况重排，"
        "预测赶不上交工轮次时停止派发新活，在做工序仍可报工。"
        "若整道接缝被误报干透，可凭原报工号调用改报延期接口：每笔限改一次，"
        "新到期轮从原到期轮起算且不早于最近已领轮；延长占用撞同资源已领票、"
        "或依赖该缝干透的后继缝已领开工票时，带冲突票明细退回且原报工继续生效；"
        "改报成功后原报工与已领票保留并标注被替代，接缝回到在做、重排未领工序并更新停派状态。"
    ),
    version="1.1.0",
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.exception_handler(ApiError)
async def api_error_handler(_request: Request, exc: ApiError) -> JSONResponse:
    return JSONResponse(status_code=exc.status_code, content={"detail": exc.detail()})


@app.get("/", include_in_schema=False)
def root() -> RedirectResponse:
    return RedirectResponse(url="/docs")


@app.get("/health", tags=["meta"], summary="健康检查")
def health() -> dict:
    return {
        "status": "ok",
        "service": "prop-workshop-planning",
        "seam_limit": 6,
        "deadline_round_limit": 16,
        "resources": ["clamp(定位夹 x1)", "rack(养护托架 x1)"],
    }


@app.get(
    "/api/demo/scenarios",
    tags=["demo"],
    summary="同一组接缝的 /docs 试玩请求（三组原演练 + 误报改报专项演练）",
)
def demo_scenarios() -> dict:
    return {
        "seams": DEMO_SEAMS,
        "scenarios": DEMO_SCENARIOS,
        "amend_drills": AMEND_DRILLS,
    }


@app.post(
    "/api/plans",
    response_model=None,
    status_code=201,
    tags=["plans"],
    summary="录入接缝与限额，生成派工方案（含逐轮工序）",
)
def create_plan(payload: PlanCreate) -> dict:
    """录入最多 6 道接缝、各自前置缝与两种做法的干透轮数，以及交工轮次（≤16）
    和转托次数上限。回包 ``rounds`` 即限额内逐轮工序，另含
    ``expected_finish_round`` 与 ``transfer_count``。"""
    return workshop.create_plan_dict(payload)


@app.get("/api/plans", tags=["plans"], summary="列出全部派工方案")
def list_plans() -> dict:
    return {"plans": workshop.list_plans()}


@app.get("/api/plans/{plan_id}", tags=["plans"], summary="查看方案实况（逐轮表、状态、事件）")
def get_plan(plan_id: str) -> dict:
    return workshop.plan_dict(plan_id)


@app.post(
    "/api/plans/{plan_id}/rounds/{round_no}/claim",
    tags=["dispatch"],
    summary="工位逐轮领单：领取指定轮次的夹具/托架工单",
)
def claim_round(plan_id: str, round_no: int) -> dict:
    """严格逐轮：``round_no`` 必须等于下一应领轮次；重放已领轮返回原快照。
    领第 r 轮前，第 r-1 轮到期的报工必须齐备，否则 409 ``REPORTS_PENDING``。"""
    return workshop.claim_dict(plan_id, round_no)


@app.post(
    "/api/plans/{plan_id}/advance",
    tags=["dispatch"],
    summary="领取下一轮工单（等价于 claim 当前 next_claim_round）",
)
def claim_next(plan_id: str) -> dict:
    return workshop.claim_next(plan_id)


@app.post(
    "/api/plans/{plan_id}/reports",
    tags=["dispatch"],
    summary="到期报工：报干透(dry)或延期若干轮(delay)",
)
def report(plan_id: str, payload: ReportIn) -> dict:
    """延期时该工序继续占用原夹具/托架并推后到期轮；服务端立即按实况重排，
    返回新的预测完工轮次与停派标志。"""
    return workshop.report_dict(plan_id, payload)


@app.post(
    "/api/plans/{plan_id}/reports/{report_id}/amend-delay",
    tags=["amendment"],
    summary="误报干透后凭原报工号改报延期（同一笔限改一次）",
)
def amend_report_delay(
    plan_id: str, report_id: str, payload: AmendDelayIn
) -> dict:
    """把一笔“整道接缝误报干透”的原 dry 报工改报为延期。

    - ``report_id`` 为原报工号（如 ``R0004``）；也接受序号、原工序票号、
      工序键（``S2#rack``）或接缝 id（取该缝末道干透报工）。
    - 新到期轮 ``= 原到期轮 + delay_rounds``，且不得早于最近已领轮，
      否则 409 ``AMEND_DUE_TOO_EARLY``。
    - 延长尾段撞上同一夹具/托架的已领票，或依赖本缝干透的后继缝已领
      开工票时，返回 409 ``AMEND_CONFLICT`` 与 ``conflicts`` 冲突票明细，
      **不做任何改动**，原报工继续生效。
    - 成功后原报工保留并带 ``superseded_by`` 标注，新增一笔
      ``kind=amend_delay`` 的替代报工；接缝回到 ``in_progress``，
      服务端重排未领工序并刷新 halted/closed 停派状态。
    - 与领单并发时，所有状态核对与入账在同一把仓库锁内串行，
      按先入账的结果核对下一笔。
    """
    return workshop.amend_report_dict(plan_id, report_id, payload)


@app.post(
    "/api/plans/{plan_id}/report-amendments",
    tags=["amendment"],
    summary="改报延期（集合式入口；body 带 original_report_id，与路径式等价）",
)
def create_report_amendment(plan_id: str, payload: ReportAmendmentIn) -> dict:
    """与 ``POST /api/plans/{plan_id}/reports/{report_id}/amend-delay``
    完全等价，便于用请求体给出原报工标识的调用方使用。"""
    return workshop.amend_report_from_body(plan_id, payload)
