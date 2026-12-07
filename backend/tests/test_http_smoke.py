"""HTTP 层冒烟：验证动作参数经 /api 路由正确透传（urllib 标准库实现）。

运行：先启动 uvicorn，再 python -I tests/test_http_smoke.py
"""
from __future__ import annotations

import json
import urllib.error
import urllib.request

BASE = "http://127.0.0.1:8011/api"
ORDER = "XD-20261205-04"


def call(method: str, path: str, payload: dict | None = None):
    data = json.dumps(payload).encode() if payload is not None else None
    req = urllib.request.Request(
        BASE + path, data=data, method=method,
        headers={"Content-Type": "application/json"},
    )
    try:
        with urllib.request.urlopen(req) as resp:
            return resp.status, json.loads(resp.read().decode())
    except urllib.error.HTTPError as exc:
        return exc.code, json.loads(exc.read().decode())


def main() -> None:
    # 列表页能看到三箱手套与已领/待复核汇总列
    _, page = call("GET", "/emergency_supply?size=200")
    gloves = next(item for item in page["items"] if item["id"] == 4)
    assert gloves["已领箱数"] == 2 and gloves["待复核箱数"] == 1, gloves
    print("✓ 物资列表页返回已领2/待复核1，状态", gloves["status"])

    # 开消耗交接回执
    ok, res = call("POST", "/emergency_supply/4/actions",
                   {"action": "开具交接回执",
                    "values": {"关联工单号": ORDER, "回执类型": "消耗交接"}})
    assert ok and res["ok"], res
    receipt_no = res["entry"]["交接回执列表"][0]["回执编号"]
    print("✓ 回执开具：", receipt_no)

    # 旧的错误动作映射已修复：消耗登记无证明箱场景先由工单核销前两箱
    ok, res = call("POST", "/disinfect_work/4/actions",
                   {"action": "签领核销",
                    "values": {"关联工单号": ORDER, "关联回执编号": receipt_no}})
    assert ok and res["ok"] and res["entry"]["已领箱数"] == 2, res
    print("✓ 工单核销2箱，已领箱数回写：", res["message"])

    # 未核清第3箱再次核销 → 无新增实领箱数，幂等不扣减（不是报错）
    ok, res = call("POST", "/disinfect_work/4/actions",
                   {"action": "签领核销",
                    "values": {"关联工单号": ORDER, "关联回执编号": receipt_no}})
    assert res["ok"] and "不再次扣减" in res["message"], res
    print("✓ 无新增实领时重复核销幂等：", res["message"])

    # 超时复核不扣减
    ok, res = call("POST", "/disinfect_work/4/actions",
                   {"action": "实领复核",
                    "values": {"关联工单号": ORDER, "箱号": "ST-04-03", "复核结果": "复核超时"}})
    assert res["ok"] and "不得扣减" in res["message"], res
    print("✓ 超时不扣减：", res["message"])

    # 纸件补签后再次核销：本次入账新增1箱，累计3箱
    ok, res = call("POST", "/emergency_supply/4/actions",
                   {"action": "纸件补签登记",
                    "values": {"箱号": "ST-04-03", "扫码日期": "2026-12-20"}})
    assert res["ok"], res
    ok, res = call("POST", "/disinfect_work/4/actions",
                   {"action": "签领核销",
                    "values": {"关联工单号": ORDER, "关联回执编号": receipt_no}})
    assert res["ok"] and res["entry"]["已领箱数"] == 3, res
    print("✓ 补签后核销本次+1、累计3箱：", res["message"])

    # 再无新增箱时重复办理不重复扣减
    ok, res = call("POST", "/disinfect_work/4/actions",
                   {"action": "签领核销",
                    "values": {"关联工单号": ORDER, "关联回执编号": receipt_no}})
    assert "不再次扣减" in res["message"], res
    _, page = call("GET", "/emergency_supply?size=200")
    assert next(i for i in page["items"] if i["id"] == 4)["已核销箱数"] == 3
    print("✓ 重复办理幂等，出库仍为3箱：", res["message"])

    # 同品名他工单物资无变化
    sister = next(i for i in page["items"] if i["id"] == 5)
    assert sister.get("已核销箱数", 0) == 0 and sister["交接回执"] == "", sister
    print("✓ 他工单同品名手套未变化")

    # 无参数动作（通用动作）路由仍兼容
    ok, res = call("POST", "/emergency_supply/2/actions", {"action": "入库登记"})
    assert res["ok"] and res["entry"]["status"] == "充足", res
    print("✓ 无参数通用动作兼容：", res["message"])

    print("\nHTTP 冒烟全部通过 ✅")


if __name__ == "__main__":
    main()
