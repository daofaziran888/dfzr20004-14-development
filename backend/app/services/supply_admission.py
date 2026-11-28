"""补给准入单：泊港补给按油品登记实补与承诺数量，调度凭此安排下一段。

规则要点：
- 只有「已确认」准入单的实补数量计入船舶储备；
- 岸方承诺但还没实际加到船上的量（承诺数量、未确认单据）一律不计入储备；
- 泊港只兑现部分合格燃油时，实补数量记实际兑现部分，差额留在承诺数量。
"""
from __future__ import annotations

from datetime import datetime
from typing import Any

from app.services.base import BaseModuleService, parse_quantity
from app.store import store


class SupplyAdmissionService(BaseModuleService):
    MODULE = "supply_admission"
    ENTITY = "补给准入单"
    OPERATION_TERM = "兑现准入"
    LIST_FIELDS = ["油品标号", "实补数量", "承诺数量", "补给港口", "兑现时间", "登记编号", "负责人", "生效版本", "备注说明"]
    REQUIRED_FIELDS = ["油品标号", "实补数量", "补给港口"]
    STATUS_ORDER = ["草稿", "待确认", "已确认", "已撤回"]
    ACTION_RULES = {"提交确认": "待确认", "兑现准入": "已确认", "撤回记录": "已撤回"}
    NEGATIVE_ACTIONS = []

    REF_FIELDS = ["vessel_id", "voyage_id"]

    def run_action(self, entry_id: int, action: str) -> tuple[dict[str, Any] | None, str]:
        if action == "兑现准入":
            return self._fulfill(entry_id)
        return super().run_action(entry_id, action)

    def _fulfill(self, entry_id: int) -> tuple[dict[str, Any] | None, str]:
        entry = store.find(self.MODULE, entry_id)
        if entry is None:
            return None, f"{self.ENTITY} {entry_id} 不存在或已归档"
        if entry.get("status") == "已确认":
            return None, f"{self.ENTITY} {entry_id} 已兑现，无需重复操作"
        entry["status"] = "已确认"
        entry["pending"] = False
        entry["abnormal"] = False
        entry["兑现时间"] = datetime.now().isoformat(timespec="seconds")
        return entry, f"{self.ENTITY}已兑现：{entry.get('油品标号')}实补{entry.get('实补数量')}"

    # ── 跨模块读操作 ──

    def confirmed_reserve(
        self, vessel_id: int
    ) -> tuple[dict[str, float], dict[str, float], list[int]]:
        """船舶当前可计储备：({油品: 实补合计}, {油品: 承诺未兑现合计}, 已确认准入单id列表)。

        承诺数量只用于提示，不计入实补；未确认的单据整体不计入。
        """
        reserve: dict[str, float] = {}
        promised: dict[str, float] = {}
        slip_ids: list[int] = []
        for row in store.rows(self.MODULE):
            if str(row.get("vessel_id")) != str(vessel_id) or row.get("status") != "已确认":
                continue
            oil = str(row.get("油品标号") or "").strip()
            if not oil:
                continue
            reserve[oil] = reserve.get(oil, 0.0) + parse_quantity(row.get("实补数量"))
            promised[oil] = promised.get(oil, 0.0) + parse_quantity(row.get("承诺数量"))
            slip_ids.append(int(row.get("id", 0)))
        return reserve, promised, slip_ids
