"""消毒灭源领域服务。

工单席据应急物资的「消耗交接」回执办理签领核销：
- 「签领核销」必须关联消耗交接回执；有实际签领证明的箱数直接入账，
  未核清的箱数提示先做实领复核，出库数按工单号幂等、不重复扣减；
- 「实领复核」转仓库对指定箱号复核，复核通过后再核销即可入账；
- 已领箱数以仓库记录为准回写，修复工单页与仓库记录对不上的问题。

跨模块写操作先在仓库模块的独立事务里提交，再开本模块事务回写工单，
避免两个写事务相互等待（SQLite 同一时刻只允许一个写连接）。
"""
from __future__ import annotations

from datetime import date
from typing import Any

from app.services.base import BaseModuleService
from app.services.emergency_supply import BOX_PROVED
from app.store import store


class DisinfectWorkService(BaseModuleService):
    MODULE = "disinfect_work"
    ENTITY = "消毒记录"
    OPERATION_TERM = "安排消毒"
    ACTION_HOLD = None
    LIST_FIELDS = [
        "工单号", "消毒对象", "消毒范围", "消毒药剂", "消毒方式", "消毒频次",
        "操作人", "消毒日期", "已领箱数", "待复核箱数", "关联凭据", "备注说明",
    ]
    REQUIRED_FIELDS = ["消毒对象", "消毒范围", "消毒药剂"]
    STATUS_ORDER = ["待消毒", "已消毒", "需重复消毒", "已完成"]
    ACTION_RULES = {"安排消毒": "已消毒", "执行消毒": "需重复消毒", "重复消毒": "已完成", "完成消毒": "待消毒"}
    NEGATIVE_ACTIONS = []
    TICKET_ACTIONS = ("签领核销", "实领复核")

    def run_action(
        self,
        entry_id: int,
        action: str,
        values: dict[str, Any] | None = None,
    ) -> tuple[dict[str, Any] | None, str]:
        if action not in self.TICKET_ACTIONS:
            return super().run_action(entry_id, action, values)
        values = values or {}
        ticket = store.find(self.MODULE, entry_id)
        if ticket is None:
            return None, f"{self.ENTITY} {entry_id} 不存在或已归档"
        order_no = str(values.get("关联工单号") or ticket.get("工单号") or "").strip()
        if not order_no:
            return None, "缺少关联工单号，无法办理签领核销/实领复核"

        # ── 第一阶段：在仓库模块的独立事务里完成跨模块写操作 ──
        if action == "签领核销":
            supply, message = self._supply_writeoff(order_no, str(values.get("关联回执编号") or ""))
        else:
            supply, message = self._supply_recheck(order_no, values)
        if supply is None:
            return None, message

        # ── 第二阶段：开本模块事务回写工单（只读仓库，不再开启仓库写事务）──
        with store.edit(self.MODULE):
            latest = store.find(self.MODULE, entry_id)
            if action == "签领核销":
                return self._finish_writeoff(latest, supply, order_no, values)
            return self._finish_recheck(latest, supply, order_no, values)

    # ── 第一阶段：仓库侧操作 ─────────────────────────────────────────

    def _supply_writeoff(
        self, order_no: str, receipt_no: str,
    ) -> tuple[dict[str, Any] | None, str]:
        supply, receipt = self._locate_supply(order_no, receipt_no)
        if supply is None:
            return None, f"仓库中没有工单{order_no}关联的应急物资，不能核销"
        if receipt is None:
            return None, ("缺少「消耗交接」回执：请先由仓管在应急物资页面开具区分消耗与过期的"
                          "交接回执，再据此核销")
        if receipt.get("回执类型") != "消耗交接":
            return None, f"回执{receipt.get('回执编号')}是{receipt.get('回执类型')}，消耗核销只认消耗交接回执"
        boxes = supply.get("签收明细", [])
        proved = [b for b in boxes if b.get("箱状态") in BOX_PROVED]
        unresolved = [b for b in boxes if b.get("箱状态") in ("已发出待签", "待复核", "复核超时")]
        already_posted = any(
            d.get("关联工单号") == order_no for d in supply.get("核销记录", [])
        )
        if not proved and unresolved:
            if already_posted:
                # 已办过核销、只是新增箱数尚未核清：幂等返回，不报错也不扣减
                return supply, (f"工单{order_no}已办理核销，另有{len(unresolved)}箱"
                                "（" + "、".join(b["箱号"] for b in unresolved)
                                + "）未取得实际领用证明，须先做实领复核，本次不扣减")
            return None, (f"尚有{len(unresolved)}箱（{'、'.join(b['箱号'] for b in unresolved)}）"
                          "未取得实际领用证明，须先做实领复核，不能直接入账")
        if not proved and not unresolved:
            posted = sum(d.get("箱数", 0) for d in supply.get("核销记录", [])
                         if d.get("关联工单号") == order_no)
            if posted:
                return supply, (f"工单{order_no}已核销{posted}箱，没有新增实领箱数，"
                                "重复办理不再次扣减出库数")
            return None, f"工单{order_no}没有可核销的箱数（可能已全部核销或已过期处置）"
        from app.services import service_for
        updated, message = service_for("emergency_supply").run_action(
            supply["id"], "消耗登记", {"关联工单号": order_no},
        )
        if updated is None:
            return None, message
        return updated, message

    def _supply_recheck(
        self, order_no: str, values: dict[str, Any],
    ) -> tuple[dict[str, Any] | None, str]:
        box_no = str(values.get("箱号") or "").strip()
        result = str(values.get("复核结果") or "").strip()
        if not box_no or result not in ("复核通过", "复核不通过", "复核超时"):
            return None, "缺少箱号或复核结果（复核通过/复核不通过/复核超时）"
        supply, _ = self._locate_supply(order_no, "")
        if supply is None:
            return None, f"仓库中没有工单{order_no}关联的应急物资，不能复核"
        from app.services import service_for
        return service_for("emergency_supply").run_action(
            supply["id"], "实领复核",
            {"关联工单号": order_no, "箱号": box_no, "复核结果": result,
             "复核凭据": values.get("复核凭据", ""), "复核日期": values.get("复核日期", "")},
        )

    # ── 第二阶段：工单回写 ───────────────────────────────────────────

    def _finish_writeoff(
        self, ticket: dict[str, Any], supply: dict[str, Any],
        order_no: str, values: dict[str, Any],
    ) -> tuple[dict[str, Any] | None, str]:
        receipt = next(
            (r for r in supply.get("交接回执列表", [])
             if r.get("关联工单号") == order_no and r.get("回执类型") == "消耗交接"),
            None,
        )
        # 该工单在仓库侧的累计核销箱数（每箱只扣一次）
        order_record_supply = next(
            (d for d in supply.get("核销记录", []) if d.get("关联工单号") == order_no),
            None,
        )
        cumulative = order_record_supply.get("箱数", 0) if order_record_supply else 0
        existing = next(
            (d for d in ticket.get("核销记录", []) if d.get("关联工单号") == order_no),
            None,
        )
        previous = existing.get("箱数", 0) if existing else 0
        increment = cumulative - previous
        if increment <= 0:
            return ticket, (f"工单{order_no}已核销{previous}箱，无新增实领箱数，"
                            "重复办理不再次扣减出库数")
        boxes = supply.get("签收明细", [])
        unresolved = [b for b in boxes if b.get("箱状态") in ("已发出待签", "待复核", "复核超时")]
        if existing:
            # 一份工单只保留一份实际签领结论，按累计值更新，不新增重复记录
            existing["箱数"] = cumulative
            existing["日期"] = str(date.today().isoformat())
            if receipt:
                existing["关联回执编号"] = receipt["回执编号"]
        else:
            ticket.setdefault("核销记录", []).append({
                "关联工单号": order_no,
                "关联回执编号": receipt["回执编号"] if receipt else str(values.get("关联回执编号") or ""),
                "箱数": cumulative,
                "日期": str(date.today().isoformat()),
            })
        ticket["关联凭据"] = "、".join(
            sorted({d["关联回执编号"] for d in ticket["核销记录"] if d.get("关联回执编号")})
        )
        self._sync_counts(ticket, supply, order_no)
        ticket.setdefault("办理记录", []).append(
            {"日期": str(date.today().isoformat()),
             "说明": (f"凭回执{receipt['回执编号'] if receipt else ''}本次签领核销{increment}箱，"
                      f"该工单累计{cumulative}箱，出库数未重复扣减")}
        )
        tail = f"；另有{len(unresolved)}箱待实领复核，暂未扣减" if unresolved else ""
        return ticket, f"工单{order_no}签领核销本次入账{increment}箱、累计{cumulative}箱{tail}"

    def _finish_recheck(
        self, ticket: dict[str, Any], supply: dict[str, Any],
        order_no: str, values: dict[str, Any],
    ) -> tuple[dict[str, Any] | None, str]:
        box_no = str(values.get("箱号") or "").strip()
        result = str(values.get("复核结果") or "").strip()
        self._sync_counts(ticket, supply, order_no)
        ticket.setdefault("办理记录", []).append(
            {"日期": str(date.today().isoformat()), "说明": f"箱号{box_no}实领复核{result}"}
        )
        if result == "复核通过":
            return ticket, f"箱号{box_no}复核通过，可在消毒工单页按关联凭据签领核销入账"
        return ticket, f"箱号{box_no}{result}，取得实际领用证明前不得扣减消耗"

    # ── 工具 ────────────────────────────────────────────────────────

    def _locate_supply(
        self, order_no: str, receipt_no: str,
    ) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
        """按工单号/回执编号找到仓库物资与消耗交接回执。"""
        for row in store.rows("emergency_supply"):
            receipts = row.get("交接回执列表", [])
            hit_receipt = next(
                (r for r in receipts
                 if (not receipt_no or r.get("回执编号") == receipt_no)
                 and r.get("关联工单号") == order_no),
                None,
            )
            boxes = row.get("签收明细", [])
            if hit_receipt is not None or any(b.get("关联工单号") == order_no for b in boxes):
                return row, hit_receipt
        return None, None

    @staticmethod
    def _sync_counts(ticket: dict[str, Any], supply: dict[str, Any], order_no: str) -> None:
        """已领箱数以仓库记录为准回写，保证工单页与仓库对得上。"""
        boxes = supply.get("签收明细", [])
        ticket["已领箱数"] = supply.get(
            "已领箱数",
            len([b for b in boxes if b.get("箱状态") in (*BOX_PROVED, "已核销消耗")]),
        )
        ticket["待复核箱数"] = supply.get(
            "待复核箱数",
            len([b for b in boxes if b.get("箱状态") in ("已发出待签", "待复核", "复核超时")]),
        )
        ticket["关联物资"] = supply.get("物资名称", "")
        ticket.setdefault("关联工单号", order_no)
