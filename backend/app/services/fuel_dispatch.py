"""燃油派用申请：受理时关联补给准入单，按油品分别校验已补与所缺。

规则要点：
- 储备只认已兑现准入单的实补数量，岸方承诺未兑现的部分不计入；
- 一种油品的剩余量不能抵扣另一油品的缺额，按油品分别判定；
- 核准后留存核准时间与当时的储备标准快照，标准日后更正不影响已核准行程；
- 不足以完成整段时，给出当前储备可采用的航段类型。
"""
from __future__ import annotations

from datetime import datetime
from typing import Any

from app.services.base import BaseModuleService, parse_quantity
from app.services.fuel_standard import FuelStandardService
from app.services.supply_admission import SupplyAdmissionService
from app.store import store


class FuelDispatchService(BaseModuleService):
    MODULE = "fuel_dispatch"
    ENTITY = "派用申请"
    OPERATION_TERM = "受理派用"
    LIST_FIELDS = ["航段类型", "申请时间", "核准时间", "核准标准", "校验结果", "登记编号", "负责人", "生效版本", "备注说明"]
    REQUIRED_FIELDS = ["航段类型", "申请时间"]
    STATUS_ORDER = ["草稿", "待确认", "已核准", "已驳回"]
    ACTION_RULES = {"提交确认": "待确认", "撤回申请": "已驳回"}
    NEGATIVE_ACTIONS = ["撤回申请"]

    REF_FIELDS = ["vessel_id"]

    def __init__(self) -> None:
        self._standards = FuelStandardService()
        self._admissions = SupplyAdmissionService()

    def run_action(self, entry_id: int, action: str) -> tuple[dict[str, Any] | None, str]:
        if action == "受理派用":
            return self._accept(entry_id)
        return super().run_action(entry_id, action)

    def _accept(self, entry_id: int) -> tuple[dict[str, Any] | None, str]:
        entry = store.find(self.MODULE, entry_id)
        if entry is None:
            return None, f"{self.ENTITY} {entry_id} 不存在或已归档"
        if entry.get("status") == "已核准":
            return None, f"{self.ENTITY} {entry_id} 已核准，标准快照已留存，不能重复受理"
        vessel_id = entry.get("vessel_id")
        leg = str(entry.get("航段类型") or "").strip()
        if vessel_id in (None, "") or not leg:
            return None, "派用申请缺少关联船舶或航段类型，无法受理"

        # 关联该船已兑现的补给准入单，按油品汇总实补数量
        reserve, promised, slip_ids = self._admissions.confirmed_reserve(vessel_id)
        standards = self._standards.current_standards(vessel_id, leg)
        if not standards:
            entry["status"] = "已驳回"
            entry["pending"] = False
            entry["abnormal"] = True
            entry["校验结果"] = "未通过"
            entry["校验明细"] = {}
            entry["关联准入单"] = slip_ids
            entry["可采用航段"] = self._feasible_legs(vessel_id, reserve, exclude_leg=leg)
            return entry, f"该船缺少「{leg}」的已确认储备标准，派用被驳回"

        # 按油品分别校验：只用本油品实补对冲本油品所需，不跨油品抵扣
        details: dict[str, dict[str, Any]] = {}
        shortfalls: list[str] = []
        for (_leg, oil), row in sorted(standards.items()):
            need = parse_quantity(row.get("最低备用油量"))
            have = reserve.get(oil, 0.0)
            lack = max(0.0, need - have)
            details[oil] = {
                "已补": have,
                "所需": need,
                "缺额": lack,
                "承诺未计": promised.get(oil, 0.0),
                "满足": lack <= 0,
                "标准版本": row.get("标准版本"),
            }
            if lack > 0:
                note = f"{oil}缺{lack:g}升"
                if promised.get(oil, 0.0) > 0:
                    note += f"（岸方承诺{promised[oil]:g}升未兑现，不计入储备）"
                shortfalls.append(note)

        entry["校验明细"] = details
        entry["关联准入单"] = slip_ids
        if shortfalls:
            feasible = self._feasible_legs(vessel_id, reserve, exclude_leg=leg)
            entry["status"] = "已驳回"
            entry["pending"] = False
            entry["abnormal"] = True
            entry["校验结果"] = "未通过"
            entry["可采用航段"] = feasible
            usable = f"；当前储备可采用航段：{'、'.join(feasible)}" if feasible else "；当前储备不满足任何航段"
            return entry, f"{leg}派用未通过：{'；'.join(shortfalls)}{usable}"

        # 核准：留存核准时段与当时的油量标准快照
        entry["status"] = "已核准"
        entry["pending"] = False
        entry["abnormal"] = False
        entry["校验结果"] = "通过"
        entry["核准时间"] = datetime.now().isoformat(timespec="seconds")
        entry["标准快照"] = {
            "航段类型": leg,
            "阈值": {oil: item["所需"] for oil, item in details.items()},
            "标准版本": {oil: item["标准版本"] for oil, item in details.items()},
        }
        entry["核准标准"] = "、".join(f"{oil}≥{item['所需']:g}升" for oil, item in details.items())
        entry["可采用航段"] = [leg]
        return entry, f"{leg}派用已核准：{entry['核准标准']}"

    def _feasible_legs(
        self, vessel_id: int, reserve: dict[str, float], exclude_leg: str | None = None
    ) -> list[str]:
        """按现行标准核对当前储备可采用的其他航段类型。"""
        legs: dict[str, dict[str, float]] = {}
        for (leg, oil), row in self._standards.current_standards(vessel_id).items():
            legs.setdefault(leg, {})[oil] = parse_quantity(row.get("最低备用油量"))
        return [
            leg for leg, reqs in legs.items()
            if leg != exclude_leg
            and all(reserve.get(oil, 0.0) >= need for oil, need in reqs.items())
        ]
