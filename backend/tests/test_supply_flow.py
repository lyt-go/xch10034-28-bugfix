"""应急物资消耗/过期 + 消毒工单签领核销全链路测试。

运行：WORKBENCH_DB=<临时库> python -I tests/test_supply_flow.py
"""
from __future__ import annotations

import copy
import os
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app.seed import SEED_ROWS  # noqa: E402
from app.services import service_for  # noqa: E402
from app.store import store  # noqa: E402

ORDER = "XD-20261205-04"
SUPPLY_ID = 4
SISTER_ID = 5
TICKET_ID = 4

es = service_for("emergency_supply")
dw = service_for("disinfect_work")

failures: list[str] = []


def check(cond: bool, label: str) -> None:
    print(("  ✓ " if cond else "  ✗ ") + label)
    if not cond:
        failures.append(label)


def reset_supply(supply_id: int, **overrides):
    """把指定物资恢复成种子初始形态（三箱：两签一发），可覆盖保质期等字段。"""
    fresh = copy.deepcopy(next(r for r in SEED_ROWS["emergency_supply"] if r["id"] == SUPPLY_ID))
    fresh["id"] = supply_id
    fresh.update(overrides)
    with store.edit("emergency_supply"):
        rows = store.rows("emergency_supply")
        index = next(i for i, r in enumerate(rows) if r["id"] == supply_id)
        rows[index] = fresh


def reset_ticket(ticket_id: int = TICKET_ID):
    """把消毒工单恢复成种子初始形态（含错误的已领箱数1）。"""
    fresh = copy.deepcopy(next(r for r in SEED_ROWS["disinfect_work"] if r["id"] == TICKET_ID))
    with store.edit("disinfect_work"):
        rows = store.rows("disinfect_work")
        index = next(i for i, r in enumerate(rows) if r["id"] == ticket_id)
        rows[index] = fresh


def box(supply, no: str):
    return next(b for b in supply["签收明细"] if b["箱号"] == no)


def section(title: str) -> None:
    print("\n=== " + title + " ===")


# ── 1. 种子数据与初始缺陷现场 ────────────────────────────────────────
section("1. 初始状态：三箱手套两签一发，工单已领箱数与仓库对不上")
supply = store.find("emergency_supply", SUPPLY_ID)
check(supply["status"] == "已调配", "手套物资处于已调配，可从物资列表页继续办理")
check(box(supply, "ST-04-01")["箱状态"] == "已签收", "第1箱已签收")
check(box(supply, "ST-04-02")["箱状态"] == "已签收", "第2箱已签收")
check(box(supply, "ST-04-03")["箱状态"] == "已发出待签", "第3箱期限前扫码发出、纸件未登记")
check(supply["已领箱数"] == 2 and supply["待复核箱数"] == 1, "仓库记录：已领2箱、待核1箱")
ticket = store.find("disinfect_work", TICKET_ID)
check(ticket["已领箱数"] == 1, f"工单页初始已领箱数错误(=1)，待修复（当前{ticket['已领箱数']}）")

# ── 2. 交接回执区分消耗与过期 ───────────────────────────────────────
section("2. 仓管开具区分消耗/过期的交接回执")
entry, msg = es.run_action(SUPPLY_ID, "开具交接回执",
                           {"关联工单号": ORDER, "回执类型": "消耗交接"})
check(entry is not None, "消耗交接回执开具成功：" + msg)
receipt = entry["交接回执列表"][0]
check(receipt["回执类型"] == "消耗交接" and receipt["箱数"] == 2, "回执只含已签领2箱，不含未核清的第3箱")
entry2, msg2 = es.run_action(SUPPLY_ID, "开具交接回执",
                             {"关联工单号": ORDER, "回执类型": "消耗交接"})
check(len(entry2["交接回执列表"]) == 1, "重复开具被幂等拦截，回执仍只有1份：" + msg2)
_, bad = es.run_action(SUPPLY_ID, "开具交接回执", {"回执类型": "消耗交接"})
check(bad and "工单号" in bad, "缺工单号拒绝开具：" + str(bad))

# ── 3. 工单页签领核销：前两箱直接入账，已领箱数按仓库回写 ───────────
section("3. 消毒工单按关联凭据核销前两箱")
ticket, msg = dw.run_action(TICKET_ID, "签领核销",
                            {"关联工单号": ORDER, "关联回执编号": receipt["回执编号"]})
check(ticket is not None, "签领核销成功：" + msg)
supply = store.find("emergency_supply", SUPPLY_ID)
check(box(supply, "ST-04-01")["箱状态"] == "已核销消耗", "第1箱核销消耗（不再显示成已过期）")
check(box(supply, "ST-04-02")["箱状态"] == "已核销消耗", "第2箱核销消耗（不再显示成已过期）")
check(box(supply, "ST-04-03")["箱状态"] == "已发出待签", "第3箱无证明，未被扣成消耗")
check(supply["status"] == "已调配" and supply["pending"] is True, "整批仍处已调配，第3箱待核")
check(ticket["已领箱数"] == 2, f"工单已领箱数回写为仓库实际值2（原错误值1已修复，当前{ticket['已领箱数']}）")
check(ticket["待复核箱数"] == 1, "工单待复核箱数=1")
check(supply["已核销箱数"] == 2, "出库已扣2箱")
done = ticket["核销记录"][0]
check(done["关联工单号"] == ORDER and done["箱数"] == 2, "工单保留工单号与数量记录")
check(receipt["回执编号"] in ticket["关联凭据"], "工单关联凭据记录回执编号")

# ── 4. 重复办理不再次扣减 ───────────────────────────────────────────
section("4. 幂等：仓库与工单重复办理都不能再次扣减")
_, msg = dw.run_action(TICKET_ID, "签领核销",
                       {"关联工单号": ORDER, "关联回执编号": receipt["回执编号"]})
check("不再次扣减" in msg or "本次不扣减" in msg, "工单重复核销被拦截：" + msg)
_, msg = es.run_action(SUPPLY_ID, "消耗登记", {"关联工单号": ORDER})
check("不再次扣减" in msg, "仓库重复消耗登记被拦截：" + msg)
check(store.find("emergency_supply", SUPPLY_ID)["已核销箱数"] == 2, "出库数仍是2箱，无重复扣减")

# ── 5. 第3箱无证明时的两次超时交错，随后纸件补签再核销 ─────────────
section("5. 交错测试A：两次复核超时均不扣减 → 纸件补签 → 核销入账")
reset_supply(SUPPLY_ID)
reset_ticket()
# 另建一箱专门验证“扫码晚于保质期不能补签”，不干扰主流程
with store.edit("emergency_supply"):
    erows = store.rows("emergency_supply")
    late = copy.deepcopy(next(r for r in SEED_ROWS["emergency_supply"] if r["id"] == SUPPLY_ID))
    late["id"] = max(int(r.get("id", 0)) for r in erows) + 1
    late["物资名称"] = "医用检查手套(补签日期校验专用)"
    late["保质期"] = "2026-11-30"
    erows.append(late)
_, msg = es.run_action(late["id"], "纸件补签登记", {"箱号": "ST-04-03", "扫码日期": "2027-01-05"})
check(msg and "保质期" in msg, "超期扫码不能冒充期限前签领：" + msg)
# 主流程：两次超时
_, msg = dw.run_action(TICKET_ID, "实领复核",
                       {"关联工单号": ORDER, "箱号": "ST-04-03", "复核结果": "复核超时"})
check("不得扣减" in msg, "第1次超时：" + msg)
_, msg = dw.run_action(TICKET_ID, "实领复核",
                       {"关联工单号": ORDER, "箱号": "ST-04-03", "复核结果": "复核超时"})
check("不得扣减" in msg, "第2次超时：" + msg)
supply = store.find("emergency_supply", SUPPLY_ID)
check(box(supply, "ST-04-03")["箱状态"] == "复核超时", "两次超时后第3箱标记复核超时，未被吞成消耗/过期")
check(supply["已核销箱数"] == 0, "超时不产生任何扣减")
# 纸件迟到：期限前扫码（2026-12-20 < 保质期2026-12-31），今天才登记
entry, msg = es.run_action(SUPPLY_ID, "纸件补签登记",
                           {"箱号": "ST-04-03", "扫码日期": "2026-12-20",
                            "签领凭据": "纸件回执P-03"})
check(entry is not None, "纸件补签成功：" + msg)
check(box(entry, "ST-04-03")["箱状态"] == "纸件补签", "第3箱恢复为有效签领（超时结论被有效签领替代）")
# 开回执并由工单页核销：前两箱已签 + 第3箱补签，一次入账3箱
es.run_action(SUPPLY_ID, "开具交接回执", {"关联工单号": ORDER, "回执类型": "消耗交接"})
ticket, msg = dw.run_action(TICKET_ID, "签领核销",
                            {"关联工单号": ORDER,
                             "关联回执编号": f"HZ-{SUPPLY_ID}-{ORDER}-消耗"})
check(ticket is not None, "补签后工单核销成功：" + msg)
supply = store.find("emergency_supply", SUPPLY_ID)
check(box(supply, "ST-04-03")["箱状态"] == "已核销消耗", "第3箱已核销")
check(supply["已核销箱数"] == 3 and supply["status"] == "已消耗", "三箱全部出库，整批转为已消耗（不是已过期）")
check(ticket["已领箱数"] == 3 and ticket["待复核箱数"] == 0, "工单已领箱数=3、待复核=0")

# ── 6. 交错测试B：复核不通过 → 复核通过 → 核销 ─────────────────────
section("6. 交错测试B：复核不通过不得扣减，复核通过后可核销")
reset_supply(SUPPLY_ID)
# 先核销前两箱，构造只剩第3箱未核清的现场
es.run_action(SUPPLY_ID, "开具交接回执", {"关联工单号": ORDER, "回执类型": "消耗交接"})
es.run_action(SUPPLY_ID, "消耗登记", {"关联工单号": ORDER})
_, msg = es.run_action(SUPPLY_ID, "实领复核",
                       {"关联工单号": ORDER, "箱号": "ST-04-03", "复核结果": "复核不通过"})
check("不得扣减" in msg, "复核不通过：" + msg)
check(box(store.find("emergency_supply", SUPPLY_ID), "ST-04-03")["箱状态"] == "待复核",
      "不通过后置待复核，仍不扣减")
entry, msg = es.run_action(SUPPLY_ID, "实领复核",
                           {"关联工单号": ORDER, "箱号": "ST-04-03", "复核结果": "复核通过"})
check(entry is not None and box(entry, "ST-04-03")["箱状态"] == "复核通过", "复核通过确认实领：" + msg)
# 通过后重复复核不再扣减
_, msg = es.run_action(SUPPLY_ID, "实领复核",
                       {"关联工单号": ORDER, "箱号": "ST-04-03", "复核结果": "复核通过"})
check("重复复核不再扣减" in msg, "通过后重复复核被拦截：" + msg)
# 同工单再次办理：此前只核销2箱，复核通过的第3箱作为本工单新增实领补扣（不重复扣前两箱）
entry, msg = es.run_action(SUPPLY_ID, "消耗登记", {"关联工单号": ORDER})
check(entry is not None and "本次实领1箱" in msg and box(entry, "ST-04-03")["箱状态"] == "已核销消耗",
      "复核通过箱由原工单补扣入账：" + msg)
check(entry["已核销箱数"] == 3, "累计出库3箱，前两箱未重复扣减")
# 再办一次已无新增 → 幂等
_, msg = es.run_action(SUPPLY_ID, "消耗登记", {"关联工单号": ORDER})
check("不再次扣减" in msg, "无新增箱数重复办理被拦截：" + msg)
# 另一工单的同品名物资各自独立：新工单不能挪用本工单已归属的箱
NEW_ORDER = "XD-20261206-05"
with store.edit("disinfect_work"):
    drows = store.rows("disinfect_work")
    new_id = max(int(r.get("id", 0)) for r in drows) + 1
    drows.append({"id": new_id, "status": "待消毒", "pending": True, "abnormal": False,
                  "工单号": NEW_ORDER, "消毒对象": "复核补录工单", "消毒范围": "-",
                  "消毒药剂": "-", "已领箱数": 0, "待复核箱数": 0, "关联凭据": ""})
_, msg = es.run_action(SUPPLY_ID, "消耗登记", {"关联工单号": NEW_ORDER})
check(msg and "没有可证明实际领用" in msg, "新工单不能挪用归属ORDER的箱：" + msg)
check(store.find("emergency_supply", SUPPLY_ID)["已核销箱数"] == 3, "出库数仍为3箱")

# ── 7. 过期处置只动余量，有效签领保留，过期后仍能核销实际领用 ───────
section("7. 过期处置与消耗互不吞减")
# 7a. 仍在保质期内禁止过期处置
reset_supply(SUPPLY_ID, 保质期="2026-12-31")
_, msg = es.run_action(SUPPLY_ID, "过期处置", {})
check(msg and "库存期限内" in msg, "保质期内拒绝过期处置：" + msg)
# 7b. 保质期已过：未证明领用的第3箱过期，已签收箱不动
reset_supply(SUPPLY_ID, 保质期="2026-11-30")
entry, msg = es.run_action(SUPPLY_ID, "过期处置", {})
check(entry is not None, "过期处置成功：" + msg)
check(box(entry, "ST-04-01")["箱状态"] == "已签收" and box(entry, "ST-04-02")["箱状态"] == "已签收",
      "已签收的两箱不被过期吞掉")
check(box(entry, "ST-04-03")["箱状态"] == "已过期", "未证明领用的第3箱转已过期")
check(entry["已过期箱数"] == 1 and entry["已领箱数"] == 2, "汇总：过期1箱、已领仍2箱")
# 7c. 过期之后纸件补签仍可救活期限前签领，并继续核销
entry, msg = es.run_action(SUPPLY_ID, "纸件补签登记",
                           {"箱号": "ST-04-03", "扫码日期": "2026-11-20"})
check(entry is not None and box(entry, "ST-04-03")["箱状态"] == "纸件补签",
      "过期后补签期限前领用成功：" + msg)
es.run_action(SUPPLY_ID, "开具交接回执", {"关联工单号": ORDER, "回执类型": "消耗交接"})
entry, msg = es.run_action(SUPPLY_ID, "消耗登记", {"关联工单号": ORDER})
check(entry is not None, "过期后仍核销这笔已发生的实际领用：" + msg)
check(all(box(entry, n)["箱状态"] == "已核销消耗" for n in ("ST-04-01", "ST-04-02", "ST-04-03")),
      "三箱均核销消耗")
check(entry["status"] == "已消耗", "存在实际消耗，整批结论为已消耗而非已过期")
# 7d. 过期交接回执与消耗交接区分，工单拒收过期回执
reset_supply(SUPPLY_ID, 保质期="2026-11-30")
reset_ticket()
es.run_action(SUPPLY_ID, "过期处置", {})
entry, msg = es.run_action(SUPPLY_ID, "开具交接回执",
                           {"关联工单号": ORDER, "回执类型": "过期交接"})
exp_receipt = next(r for r in entry["交接回执列表"] if r["回执类型"] == "过期交接")
check(exp_receipt["箱数"] == 1, "过期交接回执只统计过期箱(1箱)")
_, msg = dw.run_action(TICKET_ID, "签领核销",
                       {"关联工单号": ORDER, "关联回执编号": exp_receipt["回执编号"]})
check(msg and "只认消耗交接回执" in msg, "工单核销拒收过期交接回执：" + msg)
# 无回执时同样拒绝，提示先开消耗交接回执
_, msg = dw.run_action(TICKET_ID, "签领核销", {"关联工单号": ORDER, "关联回执编号": "不存在的回执"})
check(msg and "消耗交接" in msg, "无消耗回执拒绝核销：" + msg)

# ── 8. 其他工单的同品名物资不受影响 ─────────────────────────────────
section("8. 隔离性：其他工单同品名手套不变化")
sister = store.find("emergency_supply", SISTER_ID)
check(all(b["箱状态"] == "已签收" for b in sister["签收明细"]), "同品名他工单物资仍为已签收")
check(not sister.get("核销记录") and not sister.get("交接回执列表"), "他工单物资无核销/回执记录")

# ── 9. 无箱级明细的普通物资仍走通用流程 ─────────────────────────────
section("9. 普通物资通用动作回归")
entry, msg = es.run_action(1, "消耗登记", {"关联工单号": ORDER})
check(entry is not None and entry["status"] == "已消耗", "普通物资消耗登记→已消耗（修复误列过期）：" + msg)
with store.edit("emergency_supply"):
    erows = store.rows("emergency_supply")
    erows.append({"id": max(int(r.get("id", 0)) for r in erows) + 1,
                  "status": "已调配", "pending": False, "abnormal": False,
                  "物资名称": "过期测试物资", "物资类型": "其他", "数量": 1,
                  "保质期": "2026-01-01", "登记日期": "2026-01-01"})
expire_id = max(int(r.get("id", 0)) for r in store.rows("emergency_supply"))
entry, msg = es.run_action(expire_id, "过期处置", {})
check(entry is not None and entry["status"] == "已过期", "过期普通物资→已过期：" + msg)
entry, msg = es.run_action(2, "入库登记", {})
check(entry is not None and entry["status"] == "充足", "通用动作入库登记仍有效：" + msg)

print("\n" + ("全部通过 ✅" if not failures else f"失败 {len(failures)} 项 ❌"))
for item in failures:
    print(" - " + item)
sys.exit(1 if failures else 0)
