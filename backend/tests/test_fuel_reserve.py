"""燃油储备阈值校验与派用受理测试。

业务背景：燃油补给原本只能登记油品和数量，缺少按船舶和拟派行程判定
最低备用油量的规则。本文件覆盖新增的储备标准、补给准入单和派用受理：
- 按船舶×航段类型×油品维护最低备用油量，标准可更正、版本可溯；
- 只有已兑现准入单的实补数量计入储备，岸方承诺未兑现的不计；
- 一种油品的剩余量不能抵扣另一油品的缺额；
- 核准后留存核准时段与当时的油量标准，标准更正不影响已核准行程；
- 不足以完成整段时，给出当前储备可采用的航段。
"""
from __future__ import annotations

from fastapi.testclient import TestClient

from app.main import app

client = TestClient(app)


def _create(module: str, fields: dict) -> int:
    resp = client.post(f"/api/{module}", json={"values": fields})
    assert resp.status_code == 200, f"创建 {module} 失败: {resp.text}"
    data = resp.json()
    assert data["ok"], f"创建 {module}: {data.get('message')}"
    return data["entry"]["id"]


def _get(module: str, entry_id: int) -> dict:
    resp = client.get(f"/api/{module}/{entry_id}")
    assert resp.status_code == 200, f"获取 {module}/{entry_id} 失败: {resp.text}"
    return resp.json()


def _action(module: str, entry_id: int, action: str) -> dict:
    resp = client.post(f"/api/{module}/{entry_id}/actions", json={"action": action})
    assert resp.status_code == 200
    return resp.json()


def _new_vessel(name: str) -> int:
    return _create("vessel", {"船名": name, "船舶类型": "油船", "载重吨位": "6000吨"})


def _confirm_standard(vessel_id: int, leg: str, oil: str, amount, **extra) -> int:
    """登记并核定一条储备标准，返回标准 id。"""
    std_id = _create("fuel_standard", {
        "航段类型": leg, "油品标号": oil, "最低备用油量": str(amount),
        "vessel_id": vessel_id, "负责人": "调度员C", **extra,
    })
    _action("fuel_standard", std_id, "提交确认")
    result = _action("fuel_standard", std_id, "核定标准")
    assert result["ok"], f"核定标准失败: {result.get('message')}"
    return std_id


def _fulfill_admission(vessel_id: int, oil: str, actual, promised=0) -> int:
    """登记并兑现一张补给准入单，返回准入单 id。"""
    slip_id = _create("supply_admission", {
        "油品标号": oil, "实补数量": str(actual), "承诺数量": str(promised),
        "补给港口": "测试补给港", "vessel_id": vessel_id, "负责人": "轮机主管",
    })
    _action("supply_admission", slip_id, "提交确认")
    result = _action("supply_admission", slip_id, "兑现准入")
    assert result["ok"], f"兑现准入失败: {result.get('message')}"
    return slip_id


def _apply_dispatch(vessel_id: int, leg: str) -> int:
    return _create("fuel_dispatch", {
        "航段类型": leg, "申请时间": "2026-11-28 08:00",
        "vessel_id": vessel_id, "负责人": "调度员C",
    })


# ── 测试 1: 储备标准版本化与更正流程 ──────────────────────────────────

def test_standard_versioning_and_correction():
    """核定标准生效；轮机主管更正后旧版本转已更正，现行标准取新版本。"""
    vessel_id = _new_vessel("标准测试船01")

    std_v1 = _confirm_standard(vessel_id, "整段", "A油", 35)
    row_v1 = _get("fuel_standard", std_v1)
    assert row_v1["status"] == "已确认"
    assert row_v1["标准版本"] == "v1"
    assert row_v1["生效时间"]  # 核定时写入生效时间

    # 轮机主管提交更正请求：整段 A 油最低备用油量 35 → 40
    std_v2 = _create("fuel_standard", {
        "航段类型": "整段", "油品标号": "A油", "最低备用油量": "40升",
        "vessel_id": vessel_id, "supersedes_id": std_v1, "负责人": "轮机主管",
        "备注说明": "更正储备阈值请求",
    })
    row_v2 = _get("fuel_standard", std_v2)
    assert row_v2["标准版本"] == "v2"  # 同键自动递增版本
    _action("fuel_standard", std_v2, "提交确认")
    result = _action("fuel_standard", std_v2, "核定标准")
    assert result["ok"]

    assert _get("fuel_standard", std_v1)["status"] == "已更正"  # 旧版本下线但保留
    assert _get("fuel_standard", std_v2)["status"] == "已确认"

    from app.services.fuel_standard import FuelStandardService
    svc = FuelStandardService()
    assert svc.thresholds_for(vessel_id, "整段") == {"A油": 40.0}


# ── 测试 2: 准入单实补计入储备，承诺与未确认不计 ───────────────────────

def test_admission_reserve_counts_only_confirmed_actual():
    """已兑现单的实补计入储备；承诺数量与未确认单据不计入。"""
    vessel_id = _new_vessel("准入测试船02")

    slip_a = _fulfill_admission(vessel_id, "A油", 35, promised=5)  # 岸方承诺5升未兑现
    slip_b = _fulfill_admission(vessel_id, "B油", 20)
    # 岸方另报一张 A 油 5 升的准入单，但尚未确认兑现
    pending_slip = _create("supply_admission", {
        "油品标号": "A油", "实补数量": "5", "承诺数量": "0",
        "补给港口": "测试补给港", "vessel_id": vessel_id,
    })
    _action("supply_admission", pending_slip, "提交确认")

    from app.services.supply_admission import SupplyAdmissionService
    svc = SupplyAdmissionService()
    reserve, promised, slip_ids = svc.confirmed_reserve(vessel_id)
    assert reserve == {"A油": 35.0, "B油": 20.0}  # 承诺5升、待确认5升均不计入
    assert promised["A油"] == 5.0
    assert set(slip_ids) == {slip_a, slip_b}

    # 船舶登记侧可读到该船的准入单
    from app.services.vessel import VesselService
    assert len(VesselService().get_supply_admissions(vessel_id)) == 3


# ── 测试 3: 派用受理主场景（实补A35/B20，承诺5未确认，整段A改40） ──────

def test_dispatch_acceptance_full_scenario():
    """完整剧本：先核准整段→更正整段A到40→短段核准、整段驳回并给出可采用航段。"""
    vessel_id = _new_vessel("派用测试船03")
    # 储备标准：短段 A≥30/B≥15；整段 A≥35/B≥15
    _confirm_standard(vessel_id, "短段", "A油", 30)
    _confirm_standard(vessel_id, "短段", "B油", 15)
    std_full_a = _confirm_standard(vessel_id, "整段", "A油", 35)
    _confirm_standard(vessel_id, "整段", "B油", 15)

    # 泊港只兑现部分合格燃油：实补 A 35 升、B 20 升；岸方承诺再给 5 升未确认
    slip_a = _fulfill_admission(vessel_id, "A油", 35, promised=5)
    slip_b = _fulfill_admission(vessel_id, "B油", 20)

    # ① 旧标准下办理整段：A 35≥35、B 20≥15，核准并留存快照
    dispatch_old = _apply_dispatch(vessel_id, "整段")
    result = _action("fuel_dispatch", dispatch_old, "受理派用")
    assert result["ok"], result.get("message")
    approved = _get("fuel_dispatch", dispatch_old)
    assert approved["status"] == "已核准"
    assert approved["校验结果"] == "通过"
    assert approved["核准时间"]  # 核准时段可找回
    assert approved["标准快照"]["阈值"] == {"A油": 35.0, "B油": 15.0}
    assert approved["标准快照"]["标准版本"]["A油"] == "v1"
    assert set(approved["关联准入单"]) == {slip_a, slip_b}  # 受理时关联补给准入单

    # ② 轮机主管更正储备阈值：整段 A 油最低 35 → 40（承诺的5升仍未确认）
    std_full_a_v2 = _create("fuel_standard", {
        "航段类型": "整段", "油品标号": "A油", "最低备用油量": "40",
        "vessel_id": vessel_id, "supersedes_id": std_full_a, "负责人": "轮机主管",
    })
    _action("fuel_standard", std_full_a_v2, "提交确认")
    _action("fuel_standard", std_full_a_v2, "核定标准")
    assert _get("fuel_standard", std_full_a)["status"] == "已更正"

    # ③ 新标准下办理短段：A 35≥30、B 20≥15，核准
    dispatch_short = _apply_dispatch(vessel_id, "短段")
    result = _action("fuel_dispatch", dispatch_short, "受理派用")
    assert result["ok"], result.get("message")
    assert _get("fuel_dispatch", dispatch_short)["status"] == "已核准"

    # ④ 新标准下办理整段：A 35<40 缺5（承诺5不计入），驳回；B 余5不能抵扣 A
    dispatch_full = _apply_dispatch(vessel_id, "整段")
    result = _action("fuel_dispatch", dispatch_full, "受理派用")
    rejected = _get("fuel_dispatch", dispatch_full)
    assert rejected["status"] == "已驳回"
    assert rejected["校验结果"] == "未通过"
    detail_a = rejected["校验明细"]["A油"]
    assert detail_a["已补"] == 35.0 and detail_a["所需"] == 40.0
    assert detail_a["缺额"] == 5.0 and detail_a["承诺未计"] == 5.0
    assert not detail_a["满足"]
    assert rejected["校验明细"]["B油"]["满足"]  # B 油自身达标
    assert rejected["可采用航段"] == ["短段"]  # 不足以完成整段时可采用的航段
    assert "承诺" in result["message"] and "短段" in result["message"]

    # ⑤ 已核准的整段行程不受更正影响，仍找回核准时段与当时标准
    approved_after = _get("fuel_dispatch", dispatch_old)
    assert approved_after["status"] == "已核准"
    assert approved_after["标准快照"]["阈值"]["A油"] == 35.0
    assert approved_after["核准时间"] == approved["核准时间"]


# ── 测试 4: 已核准行程与现行标准比较（pipeline） ───────────────────────

def test_approved_dispatch_snapshot_compare():
    """比较新标准和已核准的行程：核准时段、当时标准、现行标准逐项对照。"""
    vessel_id = _new_vessel("快照测试船04")
    _confirm_standard(vessel_id, "整段", "A油", 35)
    _confirm_standard(vessel_id, "整段", "B油", 15)
    _fulfill_admission(vessel_id, "A油", 35, promised=5)
    _fulfill_admission(vessel_id, "B油", 20)

    dispatch_id = _apply_dispatch(vessel_id, "整段")
    _action("fuel_dispatch", dispatch_id, "受理派用")

    # 更正整段 A 油到 40
    std_v2 = _create("fuel_standard", {
        "航段类型": "整段", "油品标号": "A油", "最低备用油量": "40",
        "vessel_id": vessel_id, "负责人": "轮机主管",
    })
    _action("fuel_standard", std_v2, "提交确认")
    _action("fuel_standard", std_v2, "核定标准")

    resp = client.get(f"/api/pipeline/dispatch/{dispatch_id}/standard-compare")
    assert resp.status_code == 200
    compare = resp.json()
    assert compare["found"]
    assert compare["核准时间"] == _get("fuel_dispatch", dispatch_id)["核准时间"]
    assert compare["当时标准"] == {"A油": 35.0, "B油": 15.0}
    assert compare["现行标准"] == {"A油": 40.0, "B油": 15.0}
    diff = {item["油品标号"]: item for item in compare["diff"]}
    assert diff["A油"]["变化"] == "提高"
    assert diff["A油"]["当时阈值"] == 35.0 and diff["A油"]["现行阈值"] == 40.0
    assert diff["B油"]["变化"] == "不变"

    # 看板：现行标准、储备（承诺未计）、派用申请齐全
    resp = client.get(f"/api/pipeline/vessel/{vessel_id}/fuel-dispatch-board")
    assert resp.status_code == 200
    board = resp.json()
    assert board["found"]
    assert board["现行标准"]["整段"]["A油"]["最低备用油量"] == 40.0
    assert board["储备"]["A油"] == {"实补": 35.0, "承诺未计": 5.0}
    assert len(board["准入单"]) == 2
    assert any(d["id"] == dispatch_id and d["标准快照"] for d in board["派用申请"])


# ── 测试 5: 受理守卫 ──────────────────────────────────────────────────

def test_dispatch_acceptance_guards():
    """缺少已确认标准直接驳回；已核准申请不能重复受理。"""
    vessel_id = _new_vessel("守卫测试船05")
    _fulfill_admission(vessel_id, "A油", 35)

    # 没有任何已确认标准 → 驳回并提示
    dispatch_id = _apply_dispatch(vessel_id, "整段")
    result = _action("fuel_dispatch", dispatch_id, "受理派用")
    assert "缺少" in result["message"]
    assert _get("fuel_dispatch", dispatch_id)["status"] == "已驳回"

    # 补齐标准后重新受理 → 核准；再次受理被拒绝
    _confirm_standard(vessel_id, "整段", "A油", 30)
    result = _action("fuel_dispatch", dispatch_id, "受理派用")
    assert result["ok"]
    assert _get("fuel_dispatch", dispatch_id)["status"] == "已核准"
    again = _action("fuel_dispatch", dispatch_id, "受理派用")
    assert not again["ok"]
    assert "已核准" in again["message"]
