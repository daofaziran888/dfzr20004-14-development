"""燃油储备标准：按船舶和拟派航段（短段/整段）×油品登记最低备用油量。

规则要点：
- 同一（船舶、航段类型、油品标号）只存在一条「已确认」标准；
- 轮机主管提交更正请求后登记新版本，核定时旧版本自动转为「已更正」；
- 已核准的派用申请持有当时的标准快照，标准更正不影响已核准行程。
"""
from __future__ import annotations

from datetime import datetime
from typing import Any

from app.services.base import BaseModuleService, parse_quantity
from app.store import store


def _version_no(row: dict[str, Any]) -> int:
    text = str(row.get("标准版本") or "").strip().lstrip("vV")
    return int(text) if text.isdigit() else 0


class FuelStandardService(BaseModuleService):
    MODULE = "fuel_standard"
    ENTITY = "储备标准"
    OPERATION_TERM = "核定标准"
    LIST_FIELDS = ["航段类型", "油品标号", "最低备用油量", "标准版本", "生效时间", "登记编号", "负责人", "生效版本", "备注说明"]
    REQUIRED_FIELDS = ["航段类型", "油品标号", "最低备用油量"]
    STATUS_ORDER = ["草稿", "待确认", "已确认", "已更正"]
    ACTION_RULES = {"提交确认": "待确认", "作废标准": "已更正"}
    NEGATIVE_ACTIONS = []

    REF_FIELDS = ["vessel_id", "supersedes_id"]

    def create_entry(self, values: dict[str, Any]) -> tuple[dict[str, Any] | None, list[str]]:
        entry, missing = super().create_entry(values)
        if entry is None:
            return None, missing
        if not str(entry.get("标准版本") or "").strip():
            entry["标准版本"] = f"v{self._next_version(entry)}"
        return entry, []

    def _same_key(self, row: dict[str, Any], entry: dict[str, Any]) -> bool:
        return (
            str(row.get("vessel_id")) == str(entry.get("vessel_id"))
            and row.get("航段类型") == entry.get("航段类型")
            and row.get("油品标号") == entry.get("油品标号")
        )

    def _next_version(self, entry: dict[str, Any]) -> int:
        versions = [
            _version_no(row) for row in store.rows(self.MODULE)
            if row is not entry and self._same_key(row, entry)
        ]
        return max(versions, default=0) + 1

    def run_action(self, entry_id: int, action: str) -> tuple[dict[str, Any] | None, str]:
        if action == "核定标准":
            return self._approve(entry_id)
        return super().run_action(entry_id, action)

    def _approve(self, entry_id: int) -> tuple[dict[str, Any] | None, str]:
        entry = store.find(self.MODULE, entry_id)
        if entry is None:
            return None, f"{self.ENTITY} {entry_id} 不存在或已归档"
        if entry.get("status") == "已确认":
            return None, f"{self.ENTITY} {entry_id} 已生效，无需重复核定"
        # 同一（船舶、航段、油品）只保留一条现行标准，旧版本转为已更正
        for row in store.rows(self.MODULE):
            if row is not entry and row.get("status") == "已确认" and self._same_key(row, entry):
                row["status"] = "已更正"
                row["pending"] = False
        entry["status"] = "已确认"
        entry["pending"] = False
        entry["abnormal"] = False
        entry["生效时间"] = datetime.now().isoformat(timespec="seconds")
        return entry, (
            f"储备标准已核定：{entry.get('航段类型')}{entry.get('油品标号')}"
            f"最低备用油量{entry.get('最低备用油量')}（{entry.get('标准版本')}）"
        )

    # ── 跨模块读操作 ──

    def current_standards(
        self, vessel_id: int, leg_type: str | None = None
    ) -> dict[tuple[str, str], dict[str, Any]]:
        """现行已确认标准：{(航段类型, 油品标号): 标准行}。"""
        result: dict[tuple[str, str], dict[str, Any]] = {}
        for row in store.rows(self.MODULE):
            if row.get("status") != "已确认":
                continue
            if str(row.get("vessel_id")) != str(vessel_id):
                continue
            leg = row.get("航段类型")
            if leg_type and leg != leg_type:
                continue
            key = (leg, row.get("油品标号"))
            current = result.get(key)
            if current is None or _version_no(row) >= _version_no(current):
                result[key] = row
        return result

    def thresholds_for(self, vessel_id: int, leg_type: str) -> dict[str, float]:
        """某航段类型下各油品的最低备用油量。"""
        return {
            oil: parse_quantity(row.get("最低备用油量"))
            for (_leg, oil), row in self.current_standards(vessel_id, leg_type).items()
        }
