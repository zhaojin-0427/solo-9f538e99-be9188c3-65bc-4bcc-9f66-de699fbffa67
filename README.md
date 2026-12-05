# 道具工坊 · 粘石膏模型派工 API

道具工坊粘接石膏模型：**定位夹只有 1 台、养护托架只有 1 台**。本项目用
FastAPI 实现一套完整派工闭环：

1. 录入最多 **6 道接缝**、每道的**前置缝**，以及**留夹**、**转托**两种做法
   各需几轮干透；
2. 填入**交工轮次（最晚第 16 轮）**与**转托次数上限**；
3. 回包给出限额内的**逐轮工序**、**预计完工轮次**、**转托次数**；
4. 工位**逐轮领单**，到期报**干透**或**延期几轮**；延期继续占用原夹具/托架，
   余下工序按实况重排；
5. 预测赶不上交工轮次时**停派新活**，已在做的工序仍可继续报工；
6. **误报改报**：整道接缝被误报干透后，可凭**原报工号**把那笔 dry 报工
   改报为延期——同一笔限改一次，新到期轮从原到期轮起算且不早于最近已领轮；
   延长占用撞同夹具/托架已领票、或后继缝已领开工票时带冲突票退回、原报工
   继续生效；成功后保留原报工与已领票并标注替代关系，接缝回到在做、重排并
   更新停派状态；改报与领单并发按先入账顺序串行核对；
7. 提供 Docker Compose 一键启动，`/docs` 可直接用同一组接缝试
   **零转托 → 赶工 → 转托后延期 → 误报改报（成功/两类冲突/并发）**
   动作；`scripts/e2e_check.py` 把同样的操作做成了 **63 项 HTTP 自动断言**
   （含 10 组真实 HTTP 并发竞速）。

---

## 1. 轮次与资源模型（重要约定）

- 轮次 `r` 是离散的一轮施工/养护时段，从 **第 1 轮**开始编号。
- 一道工序占用资源的轮次是闭区间 `[start, end]`，时长
  `duration = end - start + 1`；`end` 就是该工序**到期报工轮**。
- 工序在第 `end` 轮报干透/完成后，资源即在该轮末腾出，**下一轮
  （`end + 1`）立刻可以接新活**——没有额外空转轮。
- 前置缝在第 `p` 轮报干透后，后继缝最早第 `p + 1` 轮开工。
- 两种工艺路线（每道缝创建方案时选定一种）：
  - `keep_clamp`（**留夹**）：一道 `keep` 工序全程占用唯一**定位夹**
    `keep_clamp_rounds` 轮，直到干透，转托 0 次。
  - `transfer`（**转托**）：先一道固定 **1 轮**的 `clamp_set` 工序占用定位夹
    （题面“先夹一轮”），下一轮起转唯一**养护托架**，`rack` 工序占用
    `rack_rounds` 轮直到干透，计 **1 次转托**。转托路线总历时
    = `1 + rack_rounds`，其中夹具只占第 1 轮，之后可接别的缝。
- 资源容量：`clamp`、`rack` 各自每轮至多一道工序（排程器强制区间不重叠）。

---

## 2. 快速启动

### 方式 A：Docker Compose（题面要求）

```bash
docker compose up --build
# 服务：http://localhost:8000
# 交互文档：http://localhost:8000/docs
# 健康检查：http://localhost:8000/health
```

`docker-compose.yml` 定义单服务 `workshop-api`，映射 8000 端口，内置
`python urllib` 健康检查（镜像基于 `python:3.11-slim`，无需在镜像里装 curl）。
停止：`docker compose down`。

> 本仓库在交付沙箱中开发时，沙箱**没有 Docker 守护进程/CLI，且禁止用户
> 命名空间**（`unshare -U` 被拒），因此未能在沙箱内实际执行 `docker compose up`；
> Dockerfile 与 compose 文件已做 YAML/语法核对，运行依赖在本地用**与镜像完全
> 相同的固定版本**（FastAPI 0.115.14 / Pydantic 2.14.4 / Uvicorn 0.34.3）
> 以 `uvicorn app.main:app` 实跑，`/docs`、`/openapi.json` 与 63 项 HTTP 自检
> 全部通过（见第 6 节）。在装有 Docker 的环境执行上面的命令即可验收；
> 也可直接跑 `BASE_URL=http://localhost:8000 python3 scripts/e2e_check.py`
> 对容器做自检（脚本仅用 Python 标准库）。

### 方式 B：本地虚拟环境

```bash
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt          # 运行依赖（已固定验证版本）
uvicorn app.main:app --host 0.0.0.0 --port 8000
```

一键自测（pytest + 临时起服务 + HTTP e2e）：

```bash
pip install -r requirements-dev.txt
bash scripts/selftest.sh
```

若服务已在运行（如 Compose）：

```bash
BASE_URL=http://localhost:8000 python3 scripts/e2e_check.py   # 仅需 Python 标准库
```

---

## 3. 在 `/docs` 用同一组接缝试四组动作

打开 `http://localhost:8000/docs`。为避免手填，`GET /api/demo/scenarios`
直接返回下面这组 **6 道接缝**、五个可粘贴的请求体（Swagger 里也可先调
该接口复制），以及 `amend_drills` 改报专项演练定义。

| 接缝 | 名称 | 前置缝 | 留夹轮数 `keep_clamp_rounds` | 转托后托架轮数 `rack_rounds` |
|------|------|--------|------------------------------|-------------------------------|
| S1 | 底座接缝 | — | 3 | 2 |
| S2 | 左拼缝 | S1 | 4 | 2 |
| S3 | 右拼缝 | S1 | 2 | 3 |
| S4 | 主模合缝 | S2,S3 | 3 | 1 |
| S5 | 细部接缝 | S4 | 2 | 2 |
| S6 | 收口接缝 | S4 | 2 | 2 |

前四个场景请求只改 `deadline_round` 与 `max_transfers`，`seams` 完全相同
（试四 `false-dry-amend` 的请求体与试三一致，差别只在执行动作：第 6 轮
先误报 dry 再改报延期）：

| 场景 | `deadline_round` | `max_transfers` | 排程结果（已实测） |
|------|------------------|-----------------|--------------------|
| 试一 零转托 `zero-transfer` | 16 | 0 | 全部留夹，**第 16 轮完工，转托 0** |
| 试二 赶工 `rush` | 11 | 3 | 选用 S2/S4/S6 转托（**3 次**），**第 11 轮完工** |
| 附 极限赶工 `rush-beyond-cap` | 10 | 3 | 限额内最短仍为 11 → `feasible=false`，如实回报 |
| 试三 转托后延期 `transfer-delay` | 12 | 4 | 基线选用 S2/S6 转托（2 次），第 12 轮完工；随后演练延期 |
| 试四 误报改报 `false-dry-amend` | 12 | 4 | 同试三基线；第 6 轮 S2#rack 误报 dry 后凭 `R0004` 改延 3 → 新到期 9、预测 15、halted，收尾同试三；另含两类冲突与并发演练 |

### 试一：零转托

`POST /api/plans` 粘贴 `zero-transfer` 的 request。回包关键字段：

- `transfer_count = 0`、`expected_finish_round = 16`、`feasible_at_creation = true`；
- `rounds` 是 16 轮逐轮表，每轮 `clamp` 有票、`rack` 恒为 `null`：
  S1 占 1–3 轮 → S2 占 4–7 → S3 占 8–9 → S4 占 10–12 → S5 占 13–14 →
  S6 占 15–16（唯一夹具紧凑串行，腾出当轮即可被下一道使用）。

然后在 `/docs` 里按轮次循环：
`POST /api/plans/{plan_id}/rounds/{r}/claim`（r=1…16）→ 对 `due_round == r`
的票调 `POST /api/plans/{plan_id}/reports`，body
`{"round": r, "seam_id": "Sx", "result": "dry"}`。最后 `GET /api/plans/{id}`
可见 `status=completed`、6 缝全部 `dry`、`forecast_finish_round=16`。

### 试二：赶工

粘贴 `rush` 请求（交工 11 轮、转托上限 3）。排程器在限额内优先选转托最少
且工期最短的路线，得到 S2/S4/S6 转托、11 轮完工：

| 轮 | 定位夹 `clamp` | 养护托架 `rack` |
|----|----------------|-----------------|
| 1–3 | S1 `keep`（due 3） | — |
| 4 | S2 `clamp_set`（仅 1 轮，due 4） | — |
| 5–6 | S3 `keep`（due 6） | S2 `rack`（due 6） |
| 7 | S4 `clamp_set`（due 7） | — |
| 8 | — | S4 `rack`（due 8，仅 1 轮） |
| 9 | S6 `clamp_set`（due 9） | — |
| 10–11 | S5 `keep`（due 11） | S6 `rack`（due 11） |

可见夹具在第 4 轮夹完 S2 后立即于第 5 轮接 S3；托架与夹具并行，关键路径
被压缩到 11 轮。逐轮领单/报干走完全程后 `status=completed`、
`transfers_done=3`。

> 若把交工改成第 10 轮（`rush-beyond-cap`），回包 `feasible=false`、
> `expected_finish_round=11`、方案初始 `status=halted`——API 不会假装能赶上。

### 试三：转托后延期（核心演练）

粘贴 `transfer-delay` 请求（交工 12、上限 4）。基线逐轮表如上一节的 C 案
（S2 转托在第 4 轮夹固、第 5–6 轮托架养护，第 6 轮到期；S6 同理在
10–12 轮）。按下面的节奏操作（`scripts/e2e_check.py` 已自动化同一序列）：

1. 第 1–5 轮正常 `claim` + 对到期票报 `dry`（第 3 轮报 S1；第 4 轮报
   S2 的 `clamp_set`——这表示夹固完成、已转托架，`transfers_done` 变 1）。
   第 5 轮领出 S3 `keep` 与 S2 `rack` 两张新票，二者都在第 6 轮到期，
   第 5 轮无需报工。
2. **第 6 轮** `claim` 后有两张到期票：夹具上 S3 `keep`（due 6）与托架上
   S2 `rack`（due 6）。先报 S3 `dry`，再对 S2 报延期：
   ```json
   POST /api/plans/{plan_id}/reports
   {"round": 6, "seam_id": "S2", "result": "delay", "delay_rounds": 3}
   ```
3. 回包立即给出：S2 托架工序新到期轮 **9**（继续占着托架 7–9 轮）、
   重排后 `forecast_finish_round=15`（> 交工 12）、`halted=true`。
   服务端事件流写入 `halt`（第 6 轮）。
4. 第 7、8、9 轮 `claim`，托架票都是 S2 的 `continue`（延期续占原托架）；
   第 9 轮对 S2 报 `dry`。此时已开工的 S1/S2/S3 全部收尾，而 S4/S5/S6
   从未开工 → 方案 `status=closed`，`seam_states` 中三者仍为 `pending`。
5. 再领第 10 轮：`clamp/rack` 均为 `null`，`suppressed` 列出被压制的
   `S4#keep`（含原计划区间与停派原因）——**停派新活，在做的已报工收尾**。

### 试四：整道接缝误报干透 → 凭原报工号改报延期（本次新增）

打开 `http://localhost:8000/docs`，先调 `GET /api/demo/scenarios`，其中
`scenarios` 多了 `false-dry-amend`（请求体与试三完全相同，可直接粘贴
`request`），`amend_drills` 则给出四个专项演练（成功 / 资源冲突 / 后继冲突 /
并发）的建方案请求与动作序列，`scripts/e2e_check.py` 逐条自动化。

**A. 成功改报（`amend-success`，与试三同一组 6 接缝）**

1. 按试三的节奏推进到第 6 轮：第 3 轮报 `S1` dry；第 4 轮报 `S2` 的
   `clamp_set` dry（转托，`transfers_done=1`）；第 5 轮领出 `S3#keep` 与
   `S2#rack`；第 6 轮 `claim` 后先报 `S3` dry，再对 **S2 托架票报
   `{"round": 6, "seam_id": "S2", "result": "dry"}`** —— 这就是把整道
   S2 **误报为干透**（该笔报工在 `GET /api/plans/{id}` 的 `reports` 中为
   `R0004`，带 `op_key=S2#rack`、`ticket_id=T…-r6-R`）。
2. 凭原报工号改报延期（Swagger 里展开
   `POST /api/plans/{plan_id}/reports/{report_id}/amend-delay`，
   `report_id` 填 `R0004`）：
   ```json
   {"delay_rounds": 3, "note": "整道接缝误报干透，实测未干，改报延期"}
   ```
   规则核对与回包（均已实测）：
   - 新到期轮 `= 原到期轮 6 + 3 = 9`；下界 `9 ≥ 最近已领轮 6` 通过；
   - 延长尾段第 7–9 轮尚无已领快照票，S4 等后继也未领开工票 → 无冲突；
   - 200 返回 `amendment.report_id=R0005`（`kind=amend_delay`、
     `amends=R0004`），原 `R0004` 原样保留 `result=dry` 并被打上
     `superseded_by=R0005` 与中文替代说明；`reports` 台账与
     `report_amendments` 都可查；事件流新增 `report_amended` 与
     `trigger=report_amendment` 的 `halt`（`halt_round=6`）；
   - `seam_states.S2` 回到 `in_progress`，`S2#rack` 回到 `active`、
     `due_round=9`、`delay_rounds_total=3`；重排后
     `forecast_finish_round=15 > 12` → `status=halted`。
3. 后续与试三收尾一致：第 7/8/9 轮 `claim` 领到的托架票都是
   `S2#rack` 的 `continue`（due 9）；第 9 轮对 S2 报 `dry` → 方案
   `closed`，S4/S5/S6 仍 `pending`；第 10 轮领单 `clamp/rack=null`、
   `suppressed=["S4"]`。
4. 再对 `R0004` 调一次改报 → **409 `REPORT_ALREADY_AMENDED`**（响应带
   `amendment_report_id=R0005`）；对 `R0005` 改报 → 409
   `REPORT_NOT_AMENDABLE`；不存在的报工号 → 404 `REPORT_NOT_FOUND`。
   另提供等价的集合式入口 `POST /api/plans/{id}/report-amendments`，
   body 为 `{"original_report_id": "R0004", "delay_rounds": 3}`；
   `original_report_id` 还接受序号 `4`、原工序票号、工序键 `S2#rack`
   （URL 中需把 `#` 编码为 `%23`，或走集合式 body）或接缝 id `S2`
   （取该缝末道干透报工）。

**B. 冲突一：延长占用撞同夹具的已领票（`amend-conflict-resource`）**

粘贴该演练的 `plan_request`（A/B 两道互不前置的留夹缝，各占夹 2 轮，
`max_transfers=0`）：基线 A[1–2]→B[3–4]。第 1 轮 claim；第 2 轮 claim 后
对 A 报 dry（误报）；第 3 轮 claim 领出 **B#keep 新票**（第 3–4 轮占定位夹，
票号 `T…-r3-C`）。对 A 的原报工（`R0001`，`A#keep`，原到期 2）改延 1 轮
（新到期 `2+1=3 = 最近已领轮 3`，满足下界）：延长尾段第 3 轮的定位夹上正是
B 的已领票 → **409 `AMEND_CONFLICT`**，`detail.conflicts[0]` 为
`kind=resource_collision`，带 `ticket_id/op_key=B#keep/round=3/resource=clamp`
与中文相撞说明，`conflict_ticket_ids` 列出票号。**请求不产生任何改动**：
原 A dry 报工无 `superseded_by`、`report_amendments=[]`、`seam_states.A=dry`、
第 3 轮快照不变。若再领第 4 轮（L=4）后只改延 1 轮（D=3<4），则先被
**409 `AMEND_DUE_TOO_EARLY`** 拦截，响应给出 `min_delay_rounds=2`；按提示
改延 2 轮后进入冲突核对，会同时列出第 3、4 轮两张 B 的夹具票。

**C. 冲突二：后继缝已领开工票（`amend-conflict-successor`）**

粘贴该演练请求（A 留夹 5 轮/转托托架 1 轮；B 以前置 A、留夹 1 轮；
`deadline_round=5, max_transfers=1`）：排程选 A 转托——`A#set` 第 1 轮占夹、
`A#rack` 第 2 轮占托架，`B#keep` 第 3 轮占夹。第 1 轮报 `A` dry（夹固完成）；
第 2 轮对 `A#rack` 报 dry（整道 A 误报干透）；第 3 轮 claim 领到
**B#keep 开工票**（`kind=new`，票号 `T…-r3-C`）。对 A#rack 原报工
（`R0002`，原到期 2）改延 2 轮（D=4≥L=3）：托架尾段 3–4 轮无票（不撞资源），
但直接后继 B 的开工票已入账 → **409 `AMEND_CONFLICT`**，冲突项
`kind=successor_started`、`successor_seam_id=B`、`op_key=B#keep`、
`round=3` 并带该票完整明细；原报工与 A 的 dry 状态同样保持不变。

**D. 并发改报 × 领单（`amend-concurrency`）**

在 A 的同一误报状态（S2#rack 第 6 轮误报 dry、L=6）上并发发起
`amend-delay {delay_rounds:3}` 与 `rounds/7/claim`。仓库内一把
`threading.RLock` 把两个事务的「核对→入账→重排」整体串行，只可能出现两种
自洽结局，e2e 用 10 组全新方案 + 线程屏障/抖动实测到两种次序（本次
**改报先入 4 组、领单先入 6 组**）且零不变量破坏：

- **改报先入账**：改报 200（S2 回在做、新到期 9、halted）；随后领第 7 轮
  领到 `S2#rack` 的 `continue` 票（重排已把 S4 推到第 10 轮之后）；
- **领单先入账**：第 7 轮按误报排程发出 `S4#keep` 开工票（`new`）；随后
  改报核对到后继 S4 已领开工票 → 409 `AMEND_CONFLICT`，冲突票正是该
  `S4#keep` 第 7 轮夹票；原报工继续生效。

---

## 4. API 一览

所有请求/响应均为 JSON；交互文档见 `/docs`（含字段中文说明与示例）。

| 方法 | 路径 | 说明 |
|------|------|------|
| GET | `/health` | 健康检查与限额常量 |
| GET | `/api/demo/scenarios` | 同一组 6 接缝 + 5 个场景请求体（含 `false-dry-amend`）+ `amend_drills` 四份改报演练定义 |
| POST | `/api/plans` | 创建方案；body 为 `PlanCreate`，201 返回完整方案（含 `rounds`） |
| GET | `/api/plans` | 方案摘要列表 |
| GET | `/api/plans/{plan_id}` | 方案完整实况：基线/实况逐轮表、领单快照、工序状态、事件、报工记录 |
| POST | `/api/plans/{plan_id}/rounds/{round_no}/claim` | 逐轮领单，返回本轮夹具/托架工单；已领轮重放返回原快照（`replay=true`） |
| POST | `/api/plans/{plan_id}/advance` | 领取 `next_claim_round`（便捷封装） |
| POST | `/api/plans/{plan_id}/reports` | 到期报工：`result="dry"` 或 `"delay"`（delay 必带 `delay_rounds>=1`）；每笔报工回写稳定 `report_id`（`R0001`…）与当时工序票号 `ticket_id` |
| POST | `/api/plans/{plan_id}/reports/{report_id}/amend-delay` | **误报改报**：凭原报工号把整缝 dry 报工改报为延期，body `{"delay_rounds": n, "note"?}`；每笔限改一次，冲突 409 带 `conflicts` 票明细 |
| POST | `/api/plans/{plan_id}/report-amendments` | 改报的集合式等价入口，body `{"original_report_id": <报工号/序号/票号/工序键/接缝id>, "delay_rounds": n, "note"?}` |

`POST /api/plans` 请求体：

```json
{
  "name": "演示·转托后延期",
  "deadline_round": 12,            // 1..16（最晚第16轮）
  "max_transfers": 4,              // 0..6 转托次数上限
  "seams": [
    {"id": "S1", "name": "底座接缝", "predecessors": [],
     "keep_clamp_rounds": 3, "rack_rounds": 2}
    // ... 最多 6 道；id 唯一、前置必须存在且无环；轮数 1..32
  ]
}
```

方案回包常用字段：`plan_id`、`status`、`feasible_at_creation`、
`halted`、`halt_round`、`halt_reason`、`deadline_round`、`max_transfers`、
`expected_finish_round`（基线预计完工）、`forecast_finish_round`（按实况重排）、
`transfer_count`（计划转托）、`transfers_done`（已实际转托）、`routings`
（每缝选定路线）、`rounds`/`baseline_rounds`（限额内逐轮工序）、
`live_rounds`（最新重排逐轮预测）、`claims`（各轮领单快照）、
`seam_states`、`op_states`、`outstanding_reports`、`events`、`reports`。

错误响应统一为 `{"detail": {"code": "...", "message": "..."}}`：

| HTTP | code | 触发条件 |
|------|------|----------|
| 422 | （Pydantic） | 轮次/数量越界、字段类型错误等 |
| 422 | `INVALID_SEAMS` | 接缝 id 重复、前置不存在、自前置、前置环 |
| 422 | `DELAY_ROUNDS_REQUIRED` | `result=delay` 未给 `delay_rounds` |
| 404 | `PLAN_NOT_FOUND` | 方案 id 不存在 |
| 409 | `ROUND_OUT_OF_ORDER` | 跳轮领单（响应带 `next_claim_round`） |
| 409 | `REPORTS_PENDING` | 上一轮到期票未报齐就领下一轮（响应带待报明细） |
| 409 | `REPORT_ROUND_NOT_CLAIMED` | 对尚未领到的轮次报工 |
| 409 | `NO_DUE_REPORT` | 该缝在指定轮没有到期工序（响应带当前到期信息） |
| 404 | `REPORT_NOT_FOUND` | 改报引用的原报工号/序号/票号/工序键/接缝 id 在本方案中不存在 |
| 409 | `REPORT_NOT_AMENDABLE` | 目标不是「整道接缝末道工序的原始 dry 报工」（如 `clamp_set` 的 dry、delay 报工、或改报记录本身） |
| 409 | `REPORT_ALREADY_AMENDED` | 该原报工已被一笔改报替代（响应带 `amendment_report_id`），同一笔只能改一次 |
| 409 | `AMEND_DUE_TOO_EARLY` | `原到期轮 + delay_rounds < 最近已领轮`；响应带 `min_delay_rounds` |
| 409 | `AMEND_CONFLICT` | 改报核对未过：`detail.conflicts[]` 为冲突票（`kind=resource_collision` 撞同夹具/托架已领票，或 `kind=successor_started` 后继缝已领开工票），并带 `conflict_ticket_ids`；**状态零改动，原报工继续生效** |

改报成功响应在普通报工回包字段之外另含：`amendment`（新替代报工记录，
`kind=amend_delay`）、`original_report`（带 `superseded_by` 标注的原报工）、
`original_due_round`、`new_due_round`、`latest_claimed_round`、
`delay_rounds`、`conflicts=[]`；方案实况中 `reports` 台账保留全部记录，
另在顶层 `report_amendments` 列出所有改报记录。冲突项结构示例：

```json
{"kind": "resource_collision", "resource": "clamp", "round": 3,
 "ticket_id": "Ta8ec9e-r3-C", "op_key": "B#keep", "seam_id": "B",
 "phase": "keep", "due_round": 4,
 "message": "改报后 A 的定位夹续占第 3–3 轮，第 3 轮该资源已有已领票 …（B keep，到期第 4 轮），占用相撞"}
```

---

## 5. 排程与运行时机制（代码地图）

```
app/
  schemas.py    # Pydantic 模型、轮次约定与字段约束（6 缝 / 交工≤16）；
                # ReportIn 到期报工、AmendDelayIn/ReportAmendmentIn 改报请求
  scheduler.py  # 纯函数排程引擎：DAG 校验、路线枚举(≤2^6)、
                # 固定路线的拓扑顺序 DFS + 资源区间最早插入（精确最小工期）、
                # 逐轮表展开、运行期 fixed/completed/min_start 重排
  store.py      # Workshop 内存仓库 + 状态机：建方案、逐轮领单、报工、
                # 延期续占、误报改报延期（冲突核对/一次性替代/原子入账）、
                # 实况重排、halt/closed 流转、事件与序列化；
                # 单把 RLock 串行化所有状态事务（含改报×领单并发）
  demo.py       # 同一组演示接缝与五组 /docs 试玩请求（含误报改报场景与
                # AMEND_DRILLS：成功/资源冲突/后继冲突/并发四份演练定义）
  errors.py     # ApiError(code,status,message)
  main.py       # FastAPI 路由（10 个操作 / 9 个路径模板，含两个改报路由）、
                # 异常处理、CORS、/ -> /docs 重定向
tests/          # test_scheduler.py（7 项纯引擎）+ test_api.py（9 项
                # TestClient 全链路）+ test_amendment.py（14 项改报专项：
                # 成功全链路/一次性/错误码/两类冲突/下界/标识别名/两种确定性
                # 入账次序/24 组线程并发竞速/OpenAPI/演示数据）
scripts/
  e2e_check.py  # 纯标准库 HTTP 端到端自检（63 断言，含 10 组真实 HTTP
                # 改报×领单并发竞速），可打 Compose 服务
  selftest.sh   # 一键：pytest + 起 uvicorn + e2e
Dockerfile      # python:3.11-slim + 固定依赖 + healthcheck
docker-compose.yml
```

关键算法说明：

- **基线选路**：枚举所有不超过 `max_transfers` 的路线组合（最多 64），
  对每条路线用 DFS 枚举就绪工序的派发顺序、每个工序按最早可行轮插入
  夹具/托架区间——顺序枚举覆盖资源争用的全部可能次序，故固定路线得到的是
  最小完工轮次。选择策略：交工轮次内可行的方案中取 `(转托次数↑, 完工轮次↑)`
  最小者；都不可行时取限额内工期最短者并标记 `feasible=false`。
- **运行期重排**：每次报工后，已开工未完成工序作为 `fixed` 区间（延期只推后
  其 `end`，资源继续被占），已完成工序作为 `completed` 放行前置；待排工序
  以 `min_start = next_claim_round`（车间时钟下界，不能排进已领轮次）重新
  求解，并合并已完成工序的实际区间用于逐轮表。
- **停派判定**：重排预测 `forecast_finish_round > deadline_round` 即
  `halted`；领单时对“未开工缝的首道工序”（`keep`/`clamp_set`）发压制明细、
  不发票；已开工缝的后续工序（如转托后的 `rack`）与跨轮 `continue` 票照常
  发放和报工。已开工缝全部收尾而仍有从未开工缝时方案转 `closed`；所有缝
  干透则 `completed`。
- **误报改报（amend）**：目标限定为某缝**末道工序**（留夹路线 `Sx#keep`、
  转托路线 `Sx#rack`）的原始 `dry` 报工，且该笔未被替代。新到期
  `D = 原报工轮 d + delay_rounds`，先校验 `D ≥ 最近已领轮 L`。冲突核对只
  读不可变的领单快照：① 对尾段 `[d+1, D]` 内每个已领轮，检查该工序资源
  快照票是否属于其他 `op_key`（`resource_collision`，逐张票列出）；
  ② 对每条以本缝为前置的后继缝，检查其首道工序（`T#keep`/`T#set`）是否
  已有 `kind=new` 的开工票（`successor_started`）。任一冲突即抛
  `AMEND_CONFLICT`，锁内尚未做任何写入。通过后在同一临界区：给原报工打
  `superseded_by` 标注（业务字段不动）、追加 `kind=amend_delay` 替代记录、
  把末道工序 runtime 翻回 `active` 并推后 `end=D`、接缝置 `in_progress`、
  重挂 `due_registry[D]`，随后复用 `_reschedule` 与状态刷新（可把
  `completed/closed` 按实况拉回 `running/halted`，并补发
  `report_amended`/`halt(trigger=report_amendment)` 事件）。
- **并发串行化**：`Workshop._lock` 为可重入锁，建方案/领单/报工/改报/序列化
  各公共入口均在锁内执行；FastAPI 的同步路由在线程池调用，故并发的改报与领单
  按锁获取顺序线性化——先入账事务提交后，后一笔的冲突核对与重排看到的就是
  新状态（e2e 第 7 节与 `test_concurrent_amend_and_claim_serialized_invariants`
  分别在真实 HTTP 与仓库层验证两种次序）。

---

## 6. 自测结果（本环境实测）

- `python3 -m pytest tests -q`：**30 passed**（原 16 个：7 个排程引擎用例 +
  9 个 API 全链路用例；新增 `tests/test_amendment.py` 14 个改报专项用例）。
  新增用例覆盖：成功改报 HTTP 全链路（R0004→R0005、原报工标注、S2 回
  in_progress、due 9、预测 15、halt_round=6、7–9 轮 continue、第 9 轮报干
  后 closed、第 10 轮压制 S4）、集合式 body 入口、同一笔二次改报
  `REPORT_ALREADY_AMENDED`、改报记录不可再改、404/422、非末道 dry
  `REPORT_NOT_AMENDABLE`、资源冲突与后继冲突的冲突票明细及零改动退回、
  `AMEND_DUE_TOO_EARLY` 下界与最小延期、五种标识解析（报工号/序号/票号/
  工序键/接缝 id）、两种确定性入账次序（改报先→第 7 轮领 S2 continue；
  领单先→改报被 S4 开工票退回）、24 组线程并发竞速不变量、OpenAPI 注册
  与演示数据。
- `bash scripts/selftest.sh`（先跑 pytest，再自建临时 uvicorn）：
  **pytest 30 passed** 后，`python3 scripts/e2e_check.py` 对真实 HTTP 服务
  输出 **`自检结果：63 通过 / 0 失败`**（原 33 项 + 改报专项 30 项），关键
  结果全部符合预期：
  - 原三组演练无回归：零转托 16 轮 completed/6 缝 dry；赶工 11 轮、
    3 次转托 completed、S2 第 4 轮 1 轮 `clamp_set`；极限赶工
    `feasible=false` 最优 11；转托后延期第 6 轮延 3 → 新到期 9、预测 15、
    `halt_round=6`、7–9 轮托架 continue、第 9 轮报干 closed、第 10 轮
    `suppressed=['S4']`；边界 422/404 照旧；
  - **成功改报（试四）**：误报报工定位为 `R0004`；改报 200 →
    `R0005(amend_delay, amends=R0004)`，`new_due_round=9`、
    `latest_claimed_round=6`、`forecast_finish_round=15`、
    `halted/halt_round=6`、`seam_states.S2=in_progress`；原 `R0004` 仍为
    `dry` 且 `superseded_by=R0005`；台账 `R0001…R0005` 齐全；事件含
    `report_amended` 与 `trigger=report_amendment` 的 `halt`；第 6 轮
    快照未变；7/8/9 轮 `S2#rack continue/due9`，第 9 轮报干后 closed；
    第 10 轮 `suppressed=['S4']`；二次改报 409
    `REPORT_ALREADY_AMENDED`（带 `amendment_report_id=R0005`）、改报
    记录再改 409 `REPORT_NOT_AMENDABLE`、未知号 404 `REPORT_NOT_FOUND`；
  - **冲突一（试五）**：409 `AMEND_CONFLICT`，冲突票
    `Ta8ec9e-r3-C`（`B#keep`，第 3 轮 clamp，due 4）；退回后原 A dry
    报工无替代标注、无改报记录、A 仍 dry；领第 4 轮后改延 1 轮 →
    409 `AMEND_DUE_TOO_EARLY`（`min_delay_rounds=2`），改延 2 轮则列出
    第 3、4 轮两张 B 票；
  - **冲突二（试六）**：409 `AMEND_CONFLICT`，冲突项
    `successor_started` 指向 `T1a3e70-r3-C`（`B#keep` 第 3 轮开工票），
    且不附带资源冲突；退回后 A#rack 仍 done/dry；
  - **并发（试七）**：10 组全新方案上两个真实 HTTP 请求并发，全部满足
    串行化不变量；本次实测次序分布 **改报先入账 4 组 / 领单先入账 6 组**，
    两种结局的响应形状、台账唯一改报、原报工标注与 seam 状态全部一致。
    仓库层另做过 40/60 组线程竞速（带随机抖动，两种次序均大量出现），
    零不变量破坏。
- `/docs`（Swagger UI）实测 200；`/openapi.json` 实测 200，注册 **9 个路径
  模板 / 10 个操作**（新增两个改报路由，归属 `amendment` 标签，含中文
  summary 与完整 docstring）；`GET /api/demo/scenarios` 返回 5 个场景与
  4 份 `amend_drills`。
- 依赖版本固定在 `requirements.txt`（fastapi 0.115.14、uvicorn 0.34.3、
  pydantic 2.14.4），与 Docker 镜像及上述测试环境一致；本机用 `pip`
  安装该固定组合后以 `uvicorn app.main:app --host 127.0.0.1 --port 8000`
  实跑全部 HTTP 自检通过。

复现实验：

```bash
# 一键（会自动建 .venv 或使用系统已装依赖的 Python）
bash scripts/selftest.sh

# 或先 docker compose up --build，再：
BASE_URL=http://localhost:8000 python3 scripts/e2e_check.py
```

---

## 7. 本次改动核对

本仓库为平台归档基线（提交 `c6c43cd`）上的功能增补：基线已有派工闭环
（建方案/逐轮领单/到期 dry·delay/重排/停派），本次在其上新增
**误报干透改报延期**闭环并补齐测试与演示。改动文件：

| 路径 | 内容 |
|------|------|
| `app/schemas.py` | 新增 `AmendDelayIn`（路径式改报 body）与 `ReportAmendmentIn`（集合式 body），复用轮次/延期上限约束 |
| `app/store.py` | 报工记录补 `report_id`/`ticket_id`；新增 `amend_report` 事务：标识解析（报工号/序号/票号/工序键/接缝 id）、末道 dry 校验、一次性校验、新到期下界、两类冲突扫描与冲突票明细、原报工替代标注、替代记录入账、接缝回在做、重排与 `_refresh_status`（支持 completed/closed 回退）；`_lock` 串行化并发 |
| `app/main.py` | 新增 `POST /api/plans/{id}/reports/{report_id}/amend-delay` 与 `POST /api/plans/{id}/report-amendments` 两个路由（`amendment` 标签，含中文说明）；demo 接口增返 `amend_drills`；应用版本 1.1.0、描述补充改报规则 |
| `app/demo.py` | 新增 `false-dry-amend` 场景与 `AMEND_DRILLS` 四份演练定义（成功/资源冲突/后继冲突/并发，含可粘贴请求与期望） |
| `tests/test_amendment.py` | **新增** 14 个改报专项 pytest 用例（HTTP + 仓库层并发） |
| `tests/test_api.py` / `tests/test_scheduler.py` / `tests/conftest.py` | 基线用例，未改动，全部继续通过（30 passed 含新增） |
| `scripts/e2e_check.py` | 新增试四–试七共 30 项 HTTP 断言与并发竞速；总计 **63 断言 / 0 失败**；原三组演练断言原样保留 |
| `README.md` | 新增「试四」/API 与错误码/算法说明/实测结果/改动核对 |
| `Dockerfile` / `docker-compose.yml` / `.dockerignore` | 沿用基线（本次无需变更；compose YAML 已重新校验） |
| `requirements.txt` / `requirements-dev.txt` | 未变更（固定版本已在本环境按同版本安装验证） |

交付前已执行的核对：

1. `python3 -m pytest tests -q` → **30 passed**；
2. `bash scripts/selftest.sh` → pytest 30 passed + 自建 uvicorn 上
   `e2e_check.py` → **63 通过 / 0 失败**，退出码 0；
3. 单独以 `uvicorn app.main:app` 实跑并核验 `/health`、`/docs`(200)、
   `/openapi.json`（9 路径模板/10 操作，两个改报路由在册）、
   `/api/demo/scenarios`（5 场景 + 4 演练）；
4. `docker-compose.yml` 通过 YAML 解析与关键字段核对；所有改动 Python 文件
   通过 `ast.parse` 语法检查；
5. 并发正确性：e2e 10 组真实 HTTP 竞速两种次序均观测到且不变量全过；
   pytest 内 24 组线程竞速 + 临时 40/60 组抖动竞速零异常。

工作区改动尚未执行 git commit（按约定仅在用户要求时提交）。

## 8. 待补事项 / 已知限制

1. **Docker 实机验收待做**：本交付沙箱仍无 Docker 守护进程/CLI 且禁用户
   命名空间（`unshare -U` 被拒），未能在此真正 `docker compose up --build`；
   已用与镜像相同的固定依赖版本直接运行 uvicorn 完成全部 HTTP 验证，
   compose/Dockerfile 仅做了 YAML/语法核对。请在有 Docker 的机器执行
   `docker compose up --build`，然后
   `BASE_URL=http://localhost:8000 python3 scripts/e2e_check.py`
   复核（脚本会等待 `/health` 并跑完全部 63 项）。
2. **改报时间锚点与时钟**：改报的延期轮数按现有 `delay` 语义从**原 dry
   报工轮**起算（`D=d+n`），并用 `D ≥ 最近已领轮` 做硬下界；若现场希望
   服务端把不足部分自动补齐到最近已领轮（而不是返回
   `AMEND_DUE_TOO_EARLY` 让工位改大 `delay_rounds`），可在
   `amend_report` 增加 `clamp_to_claimed` 选项。
3. **内存存储与单 worker**：方案保存在单进程内存；并发安全依赖进程内
   `RLock`，与 Compose 单服务单 worker 一致。多 worker/多副本或持久化
   需换 SQLite/Postgres + 跨进程锁（状态机已集中在 `Workshop`，替换仓库层
   即可；改报与领单的线性化要求相应落到数据库事务/行锁）。
4. **无鉴权与多租户**：当前为工坊内部演示 API，未加认证/权限与操作审计
   导出（`report_amended` 等事件已结构化记录，可接审计）。
5. **路线在创建时确定**：改报只重开末道工序并按现有路线重排时间与派发
   顺序，不支持把未开工缝中途从留夹改成转托（转托上限按创建方案计数）。
6. **严格逐轮屏障**：领第 `r` 轮前要求第 `r-1` 轮到期报工齐备；误报 dry
   当时会正常满足屏障（这正是误报能让后续轮次继续领单、从而产生冲突的
   原因）；若工位允许“先领下一轮、后补报”，可把屏障改为可配置模式。
7. **无图形前端**：交互入口为 `/docs` 与脚本；改报的冲突票明细已结构化，
   可直接在看板上把冲突票高亮为红牌。
8. 防御性上限：单工序轮数 ≤32、单次延期/改报 ≤64、报工轮次 ≤1000；
   改报后新到期 ≤ 1064，如需更长工艺可在 `app/schemas.py` 调整。
