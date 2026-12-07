"""应急物资领域服务。

消耗与过期严格分开：
- 「开具交接回执」区分消耗交接 / 过期交接，消毒工单只凭消耗回执核销；
- 「纸件补签登记」把期限前扫码发出、纸件迟到的箱数补成有效签领；
- 「实领复核」是工单席对未核清箱数的另一次复核，复核不通过或超时不得扣减；
- 「消耗登记」只扣有实际签领证明（签领/补签/复核通过）的箱数，并按工单号幂等；
- 「过期处置」只动未证明领用的余量，期限前的有效签领不会被吞掉。
"""
from __future__ import annotations

from datetime import date
from typing import Any

from app.services.base import BaseModuleService
from app.store import store

# 箱级状态：已签收、期限前扫码发出（纸件未回）、复核通过、待复核、已核销消耗、已过期
BOX_PROVED = ("已签收", "纸件补签", "复核通过")
CONSUME_TERMINAL = ("已核销消耗", "已过期")


class EmergencySupplyService(BaseModuleService):
    MODULE = "emergency_supply"
    ENTITY = "物资档案"
    OPERATION_TERM = "入库登记"
    ACTION_HOLD = None
    LIST_FIELDS = [
        "物资名称", "物资类型", "数量", "存放地点", "保质期", "责任人",
        "登记日期", "已领箱数", "待复核箱数", "已过期箱数", "交接回执", "备注说明",
    ]
    REQUIRED_FIELDS = ["物资名称", "物资类型", "数量"]
    STATUS_ORDER = ["充足", "不足", "已调配", "已过期", "已消耗"]
    ACTION_RULES = {"入库登记": "充足", "调配登记": "不足"}
    NEGATIVE_ACTIONS = []

    # ── 动作入口 ──────────────────────────────────────────────────────

    def _run_action(
        self,
        entry_id: int,
        action: str,
        values: dict[str, Any] | None = None,
    ) -> tuple[dict[str, Any] | None, str]:
        entry = store.find(self.MODULE, entry_id)
        if entry is None:
            return None, f"{self.ENTITY} {entry_id} 不存在或已归档"
        values = values or {}
        if action == "开具交接回执":
            return self._issue_receipt(entry, values)
        if action == "纸件补签登记":
            return self._register_paper(entry, values)
        if action == "实领复核":
            return self._recheck(entry, values)
        if action == "消耗登记":
            return self._consume(entry, values)
        if action == "过期处置":
            return self._expire(entry, values)
        return super()._run_action(entry_id, action, values)

    # ── 交接回执：区分消耗与过期 ─────────────────────────────────────

    def _issue_receipt(
        self, entry: dict[str, Any], values: dict[str, Any],
    ) -> tuple[dict[str, Any] | None, str]:
        order_no = str(values.get("关联工单号") or "").strip()
        if not order_no:
            return None, "缺少关联工单号，无法开具交接回执"
        receipt_type = str(values.get("回执类型") or "消耗交接").strip()
        if receipt_type not in ("消耗交接", "过期交接"):
            return None, "回执类型只支持「消耗交接」或「过期交接」"
        # 同一工单 + 同一回执类型只保留一份回执（重复办理不重复扣减）
        for receipt in entry.get("交接回执列表", []):
            if receipt.get("关联工单号") == order_no and receipt.get("回执类型") == receipt_type:
                return entry, f"交接回执{receipt['回执编号']}已存在，无需重复开具"
        boxes = entry.get("签收明细", [])
        if receipt_type == "消耗交接":
            target_qty = len([b for b in boxes if b.get("箱状态") in BOX_PROVED])
        else:
            target_qty = len([b for b in boxes if b.get("箱状态") == "已过期"])
        receipt = {
            "回执编号": f"HZ-{entry['id']}-{order_no}-{receipt_type[:2]}",
            "回执类型": receipt_type,
            "关联工单号": order_no,
            "箱数": target_qty,
            "开具日期": str(values.get("开具日期") or date.today().isoformat()),
            "状态": "待核销" if receipt_type == "消耗交接" else "已归档",
        }
        entry.setdefault("交接回执列表", []).append(receipt)
        entry["交接回执"] = "、".join(r["回执编号"] for r in entry["交接回执列表"])
        self._log(entry, f"开具{receipt_type}回执{receipt['回执编号']}（工单{order_no}，{target_qty}箱）")
        return entry, f"{receipt_type}回执{receipt['回执编号']}已开具，箱数{target_qty}"

    # ── 纸件补签：期限前扫码发出、签回纸件迟到 ────────────────────────

    def _register_paper(
        self, entry: dict[str, Any], values: dict[str, Any],
    ) -> tuple[dict[str, Any] | None, str]:
        box_no = str(values.get("箱号") or "").strip()
        if not box_no:
            return None, "缺少箱号，无法登记纸件补签"
        box = next((b for b in entry.get("签收明细", []) if b.get("箱号") == box_no), None)
        if box is None:
            return None, f"箱号{box_no}不在本批物资中"
        if box.get("箱状态") in BOX_PROVED or box.get("箱状态") == "已核销消耗":
            return entry, f"箱号{box_no}已有有效签领（{box.get('箱状态')}），无需补签"
        if box.get("箱状态") not in ("已发出待签", "待复核", "复核超时", "已过期"):
            return None, f"箱号{box_no}当前状态「{box.get('箱状态')}」不允许纸件补签"
        scan_date = str(values.get("扫码日期") or box.get("扫码日期") or "").strip()
        shelf_life = str(entry.get("保质期") or "").strip()
        # 补签的前提是期限前已扫码发出；纸件可以在过期之后才登记
        if scan_date and shelf_life and self._is_iso_date(scan_date) and self._is_iso_date(shelf_life):
            if date.fromisoformat(scan_date) > date.fromisoformat(shelf_life):
                return None, f"箱号{box_no}扫码日期{scan_date}晚于保质期，不能按期限前签领补签"
        box["箱状态"] = "纸件补签"
        box["扫码日期"] = scan_date or box.get("扫码日期")
        box["纸件登记日期"] = str(values.get("纸件登记日期") or date.today().isoformat())
        box["签领凭据"] = str(values.get("签领凭据") or f"纸件补签-{box_no}")
        self._log(entry, f"箱号{box_no}纸件补签登记（扫码日期{box['扫码日期']}），恢复为有效签领")
        self._refresh_summary(entry)
        self._settle_status(entry)
        return entry, f"箱号{box_no}纸件补签已登记，确认为有效期前签领"

    # ── 实领复核：工单席对未核清箱数另做一次复核 ─────────────────────

    def _recheck(
        self, entry: dict[str, Any], values: dict[str, Any],
    ) -> tuple[dict[str, Any] | None, str]:
        box_no = str(values.get("箱号") or "").strip()
        result = str(values.get("复核结果") or "").strip()
        if not box_no or result not in ("复核通过", "复核不通过", "复核超时"):
            return None, "缺少箱号或复核结果（复核通过/复核不通过/复核超时）"
        box = next((b for b in entry.get("签收明细", []) if b.get("箱号") == box_no), None)
        if box is None:
            return None, f"箱号{box_no}不在本批物资中"
        if box.get("箱状态") in BOX_PROVED or box.get("箱状态") == "已核销消耗":
            return entry, f"箱号{box_no}已确认实际领用（{box.get('箱状态')}），重复复核不再扣减"
        if box.get("箱状态") == "已过期":
            return None, f"箱号{box_no}已过期处置，不能再做实领复核"
        order_no = str(values.get("关联工单号") or "").strip()
        record = {
            "箱号": box_no,
            "复核结果": result,
            "关联工单号": order_no,
            "复核日期": str(values.get("复核日期") or date.today().isoformat()),
            "凭据": str(values.get("复核凭据") or ""),
        }
        entry.setdefault("复核记录", []).append(record)
        if result == "复核通过":
            box["箱状态"] = "复核通过"
            box["复核日期"] = record["复核日期"]
            if order_no:
                box["关联工单号"] = order_no
            self._log(entry, f"箱号{box_no}实领复核通过，确认为实际领用")
        else:
            # 未证明已领：不能扣成消耗，也不吞掉期限前扫码发出的事实；
            # 复核不通过/超时单独标记，等待纸件补签或再次复核。
            box["箱状态"] = "待复核" if result == "复核不通过" else "复核超时"
            self._log(entry, f"箱号{box_no}实领复核{result}，暂不扣减消耗")
        self._refresh_summary(entry)
        self._settle_status(entry)
        if result == "复核通过":
            return entry, f"箱号{box_no}复核通过，可按实际签领核销"
        return entry, f"箱号{box_no}{result}，在取得实际领用证明前不得扣减消耗"

    # ── 消耗登记：只认指定工单与此次实领箱数，幂等不重复扣减 ─────────

    def _consume(
        self, entry: dict[str, Any], values: dict[str, Any],
    ) -> tuple[dict[str, Any] | None, str]:
        order_no = str(values.get("关联工单号") or "").strip()
        if not order_no:
            return None, "缺少关联工单号，消耗登记必须绑定消毒工单"
        if self._find_ticket(order_no) is None:
            return None, f"消毒工单{order_no}不存在，不能登记消耗"
        # 同一工单的核销结论只保留一份；已核销箱不会再次进入候选，天然不重复扣减
        existing = next(
            (done for done in entry.get("核销记录", [])
             if done.get("关联工单号") == order_no and done.get("类型") == "消耗登记"),
            None,
        )
        boxes = entry.get("签收明细", [])
        if not boxes:
            # 无箱级明细的普通物资：整件登记消耗
            entry["status"] = "已消耗"
            entry["pending"] = False
            entry.setdefault("核销记录", []).append(
                {"类型": "消耗登记", "关联工单号": order_no, "箱数": 1,
                 "日期": str(date.today().isoformat())}
            )
            self._log(entry, f"消耗登记（工单{order_no}）整件核销")
            return entry, f"{entry.get('物资名称')}已按工单{order_no}登记消耗"
        # 候选只取“已证明领用且尚未核销”的箱；已核销箱永不重复扣减。
        # 物资消耗只认此工单：已归属其他工单的箱不得被本工单扣减。
        proved_open = [b for b in boxes if b.get("箱状态") in BOX_PROVED]
        candidates = [b for b in proved_open if b.get("关联工单号") in (None, "", order_no)]
        foreign = [b for b in proved_open
                   if b.get("关联工单号") and b.get("关联工单号") != order_no]
        if not candidates:
            if existing:
                hint = f"；另有{len(foreign)}箱归属其他工单，本工单不动" if foreign else ""
                return entry, (f"工单{order_no}已核销{existing.get('箱数', 0)}箱，"
                               f"无新增实领箱数，重复办理不再次扣减{hint}")
            return None, "没有可证明实际领用的箱数（需签领/纸件补签/复核通过），不能登记消耗"
        for box in candidates:
            box["箱状态"] = "已核销消耗"
            box["核销工单号"] = order_no
            box["核销日期"] = str(date.today().isoformat())
        if existing:
            existing["箱号"] = sorted({*(existing.get("箱号") or []), *(b["箱号"] for b in candidates)})
            existing["箱数"] = len(existing["箱号"])
            existing["日期"] = str(date.today().isoformat())
        else:
            entry.setdefault("核销记录", []).append(
                {"类型": "消耗登记", "关联工单号": order_no, "箱数": len(candidates),
                 "箱号": [b["箱号"] for b in candidates], "日期": str(date.today().isoformat())}
            )
        for receipt in entry.get("交接回执列表", []):
            if receipt.get("关联工单号") == order_no and receipt.get("回执类型") == "消耗交接":
                receipt["状态"] = "已核销"
                receipt["核销日期"] = str(date.today().isoformat())
        self._log(entry, f"消耗登记（工单{order_no}）本次核销{len(candidates)}箱："
                         + "、".join(b["箱号"] for b in candidates))
        self._refresh_summary(entry)
        self._settle_status(entry)
        total_for_order = existing.get("箱数") if existing else len(candidates)
        return entry, (f"工单{order_no}消耗登记成功，本次实领{len(candidates)}箱，"
                       f"该工单累计核销{total_for_order}箱，未重复扣减")

    # ── 过期处置：只处置未证明领用的余量，有效签领不受影响 ───────────

    def _expire(
        self, entry: dict[str, Any], values: dict[str, Any],
    ) -> tuple[dict[str, Any] | None, str]:
        shelf_life = str(entry.get("保质期") or "").strip()
        today = date.today().isoformat()
        if shelf_life and self._is_iso_date(shelf_life) and today <= shelf_life:
            return None, f"物资保质期至{shelf_life}，仍在库存期限内，不能办理过期处置"
        boxes = entry.get("签收明细", [])
        if not boxes:
            entry["status"] = "已过期"
            entry["pending"] = False
            self._log(entry, "过期处置：整件标记已过期")
            return entry, f"{entry.get('物资名称')}已过期处置"
        targets = [
            b for b in boxes
            if b.get("箱状态") not in CONSUME_TERMINAL and b.get("箱状态") not in BOX_PROVED
        ]
        if not targets:
            return entry, "没有可过期处置的余量（有效签领与已核销箱数不受影响）"
        for box in targets:
            box["箱状态"] = "已过期"
            box["过期日期"] = str(values.get("过期日期") or today)
        entry.setdefault("过期记录", []).append(
            {"箱号": [b["箱号"] for b in targets], "日期": str(values.get("过期日期") or today)}
        )
        self._log(entry, "过期处置箱号：" + "、".join(b["箱号"] for b in targets)
                         + "；有效签领箱数保留")
        self._refresh_summary(entry)
        self._settle_status(entry)
        return entry, f"过期处置{len(targets)}箱，已签领箱数保留并仍可核销"

    # ── 汇总与工具 ──────────────────────────────────────────────────

    def _refresh_summary(self, entry: dict[str, Any]) -> None:
        boxes = entry.get("签收明细", [])
        if not boxes:
            return
        entry["已领箱数"] = len([b for b in boxes if b.get("箱状态") in BOX_PROVED
                                 or b.get("箱状态") == "已核销消耗"])
        entry["待复核箱数"] = len([
            b for b in boxes
            if b.get("箱状态") in ("已发出待签", "待复核", "复核超时")
        ])
        entry["已过期箱数"] = len([b for b in boxes if b.get("箱状态") == "已过期"])
        entry["已核销箱数"] = len([b for b in boxes if b.get("箱状态") == "已核销消耗"])
        entry["交接回执"] = "、".join(
            r["回执编号"] for r in entry.get("交接回执列表", [])
        )

    def _settle_status(self, entry: dict[str, Any]) -> None:
        boxes = entry.get("签收明细", [])
        if not boxes:
            return
        open_boxes = [b for b in boxes if b.get("箱状态") not in CONSUME_TERMINAL]
        if open_boxes:
            entry["status"] = "已调配"
            entry["pending"] = any(
                b.get("箱状态") in ("已发出待签", "待复核", "复核超时") for b in open_boxes
            )
            return
        if any(b.get("箱状态") == "已核销消耗" for b in boxes):
            entry["status"] = "已消耗"
        else:
            entry["status"] = "已过期"
        entry["pending"] = False

    @staticmethod
    def _log(entry: dict[str, Any], message: str) -> None:
        entry.setdefault("办理记录", []).append(
            {"日期": date.today().isoformat(), "说明": message}
        )

    @staticmethod
    def _is_iso_date(value: str) -> bool:
        try:
            date.fromisoformat(value)
            return True
        except ValueError:
            return False

    @staticmethod
    def _find_ticket(order_no: str) -> dict[str, Any] | None:
        """按工单号或记录 id 查找消毒工单。"""
        for row in store.rows("disinfect_work"):
            if row.get("工单号") == order_no or str(row.get("id")) == str(order_no):
                return row
        return None
