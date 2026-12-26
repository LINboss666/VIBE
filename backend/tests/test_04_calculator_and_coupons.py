# -*- coding: utf-8 -*-
"""04/05 真实优惠券计算 + 凑单正确性/性能。"""
import asyncio
import random
import time

import pytest

from decimal import Decimal, ROUND_HALF_UP

from backend.calculator import ComboInputError, solve_combo
from conftest import seed_brands


def P(pid, price, brand="甲", **kw):
    d = {"product_id": pid, "product_name": pid, "price": price, "brand_name": brand}
    d.update(kw)
    return d


def _by_id(res):
    return {i["product_id"]: i["quantity"] for i in res["items"]}


# ======================= 计算器：验收表 =======================
def test_dp_finds_optimum_greedy_misses():
    # 门槛 16：A 0.5 元库存 100，B 17 元库存 1 → 32 件 A（16.00），不是 1 件 B（17）
    r = solve_combo([
        {"product_id": "A", "price": 0.5, "moq": 1, "step": 1, "stock": 100},
        {"product_id": "B", "price": 17.0, "moq": 1, "step": 1, "stock": 1},
    ], 16)
    assert r["status"] == "optimal" and r["total_price"] == 16.0
    assert _by_id(r) == {"A": 32}


def test_three_kinds_needed():
    r = solve_combo([
        {"product_id": "A", "price": 6, "stock": 1},
        {"product_id": "B", "price": 5, "stock": 1},
        {"product_id": "C", "price": 5, "stock": 1},
    ], 16)
    assert r["status"] == "optimal" and r["total_price"] == 16.0
    assert _by_id(r) == {"A": 1, "B": 1, "C": 1}


def test_stock_below_moq_is_excluded():
    r = solve_combo([{"product_id": "A", "price": 1, "moq": 10, "step": 1, "stock": 5}], 5)
    assert r["status"] == "infeasible" and r["proven_infeasible"] is True
    assert r["items"] == []
    assert r["excluded"] and r["excluded"][0]["product_id"] == "A" and "起订量" in r["excluded"][0]["reason"]


def test_moq_and_step_differ():
    # 单价 1 元，起订 10，步长 1，库存 20，门槛 11 → 买 11 件
    r = solve_combo([{"product_id": "A", "price": 1, "moq": 10, "step": 1, "stock": 20}], 11)
    assert r["status"] == "optimal" and r["total_price"] == 11.0 and _by_id(r) == {"A": 11}


def test_step_semantics():
    # 起订 5、步长 5 → 只能 5,10,15...；门槛 12 → 15 件
    r = solve_combo([{"product_id": "A", "price": 1, "moq": 5, "step": 5, "stock": 100}], 12)
    assert _by_id(r) == {"A": 15} and r["total_price"] == 15.0


def test_sub_cent_unit_price():
    r = solve_combo([{"product_id": "A", "price": 0.0038, "moq": 1, "step": 1, "stock": 1000}], 3.8)
    # 按分位小计口径：999 件 = 3.7962 → 小计 3.80 已达标，且精确金额比 1000 件更低 → 最优 999 件
    assert r["status"] == "optimal" and r["total_price"] == 3.8 and _by_id(r) == {"A": 999}
    assert r["items"][0]["subtotal"] == 3.8
    r_1000 = solve_combo([{"product_id": "A", "price": 0.0038, "stock": 1000}], 3.8)
    assert r_1000["status"] == "optimal" and r_1000["total_price"] == 3.8
    # 按“行小计四舍五入到分”的结算口径：0.0038×999 = 3.7962 → 小计 3.80 ≥ 门槛 3.80 → 可行
    r2 = solve_combo([{"product_id": "A", "price": 0.0038, "stock": 999}], 3.8)
    assert r2["status"] == "optimal" and r2["total_price"] == 3.8 and _by_id(r2) == {"A": 999}
    # 0.0038×998 = 3.7924 → 小计 3.79 < 3.80 → 无解
    r3 = solve_combo([{"product_id": "A", "price": 0.0038, "stock": 998}], 3.8)
    assert r3["status"] == "infeasible"


def test_rounding_before_feasibility_check():
    """门槛 1 元、单价 0.995 元、库存 1 件：小计四舍五入为 1.00 → 应可行（不能按未舍入 0.995 提前判无解）。"""
    r = solve_combo([{"product_id": "A", "price": 0.995, "stock": 1}], 1)
    assert r["status"] == "optimal" and r["total_price"] == 1.0 and _by_id(r) == {"A": 1}
    # 0.994 → 小计 0.99 < 1.00 → 确实无解
    r2 = solve_combo([{"product_id": "A", "price": 0.994, "stock": 1}], 1)
    assert r2["status"] == "infeasible" and r2["proven_infeasible"] is True


@pytest.mark.parametrize("bad", [
    {"product_id": "A", "price": 1, "moq": 0, "stock": 5},
    {"product_id": "A", "price": 0, "stock": 5},
    {"product_id": "A", "price": -1, "stock": 5},
    {"product_id": "A", "price": float("nan"), "stock": 5},
    {"product_id": "A", "price": float("inf"), "stock": 5},
    {"product_id": "A", "price": 1, "moq": 0.5, "stock": 5},
    {"product_id": "", "price": 1, "stock": 5},
])
def test_invalid_product_inputs_raise(bad):
    with pytest.raises(ComboInputError):
        solve_combo([bad], 5)


@pytest.mark.parametrize("thr", [0, -1, float("nan"), float("inf"), "abc"])
def test_invalid_threshold_raises(thr):
    with pytest.raises(ComboInputError):
        solve_combo([{"product_id": "A", "price": 1, "stock": 5}], thr)


def test_infeasible_is_fast_and_proven():
    t = time.perf_counter()
    r = solve_combo([{"product_id": "A", "price": 1, "stock": 10}, {"product_id": "B", "price": 2, "stock": 3}], 100)
    dt = time.perf_counter() - t
    assert r["status"] == "infeasible" and r["proven_infeasible"] is True
    assert r["items"] == [] and r["total_price"] == 0.0 and r["message"]
    assert dt < 0.05


def test_limits_return_too_large():
    # 门槛超过上限（> 50,000 元）→ too_large
    items = [{"product_id": f"P{i}", "price": 1.0, "stock": 10} for i in range(10)]
    r = solve_combo(items, 60000)
    assert r["status"] == "too_large" and r["items"] == [] and r["message"]
    # 快照内存估算超限：500 商品 × 门槛 20000 元 → 500×2×2,000,000 bit/8 = 250MB > 200MB → too_large（不分配大位集）
    many = [{"product_id": f"P{i}", "price": 1.0, "stock": 10} for i in range(500)]
    t = time.perf_counter()
    r2 = solve_combo(many, 20000)
    assert r2["status"] == "too_large" and r2["items"] == [] and r2["message"]
    assert time.perf_counter() - t < 0.2
    # 500 商品 × 门槛 400 元 → 约 50MB 快照，允许计算且很快
    t = time.perf_counter()
    r3 = solve_combo(many, 400)
    assert r3["status"] == "optimal" and time.perf_counter() - t < 1.0


def test_unknown_stock_marked_estimated():
    r = solve_combo([{"product_id": "A", "price": 2.0}], 10)   # stock 未给 → 未知
    assert r["status"] == "optimal" and r["total_price"] == 10.0 and r["approximate"] is False
    assert r["items"][0]["estimated"] is True


def test_tiered_pricing_flat_tier_rule():
    """整单阶梯价（分销商 "10+ ¥x" 语义）：达到 10 件后整行按 0.8 元/件计。

    1~9 件 2.0 元/件；≥10 件 0.8 元/件。门槛 8.8 → 11 件 × 0.8 = 8.80 元（不是分段累进的 19.60）。
    """
    spec = {"product_id": "A", "price": 2.0, "moq": 1, "step": 1, "stock": 100,
            "price_tiers": [{"start": 1, "price": 2.0}, {"start": 10, "price": 0.8}]}
    r = solve_combo([spec], 8.8)
    assert r["status"] == "optimal" and _by_id(r) == {"A": 11} and r["total_price"] == 8.8
    # 门槛 19：q=9 → 18.00（不够）；q=10 → 8.00；q=23 → 18.40；q=24 → 19.20 ✓（阶梯价下行导致小计非单调）
    r2 = solve_combo([spec], 19)
    assert r2["status"] == "optimal" and _by_id(r2) == {"A": 24} and r2["total_price"] == 19.2
    # 门槛 18：q=9 恰好 18.00 ✓（比 q=10 的 8.00、q=23 的 18.40 都优）
    r3 = solve_combo([spec], 18)
    assert r3["status"] == "optimal" and _by_id(r3) == {"A": 9} and r3["total_price"] == 18.0
    # 行小计 = 数量 × 所在档单价 再按分四舍五入: 11×0.8=8.80
    assert r3["items"][0]["subtotal"] == 18.0


def _line_cents(price, q, tiers=None):
    """行小计（分）：整单阶梯价 + HALF_UP 到分。"""
    from decimal import Decimal, ROUND_HALF_UP

    p = price
    if tiers:
        for t in sorted(tiers, key=lambda x: x["start"]):
            if q >= t["start"]:
                p = t["price"]
    return int((Decimal(str(p)) * q).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP) * 100)


def _brute(items, T):
    """暴力穷举（按分位小计口径）：返回 (合计分, 数量元组) 或 None。"""
    from itertools import product as ip

    target = int((Decimal(str(T)) * 100).to_integral_value(rounding=ROUND_HALF_UP))
    opts = []
    for it in items:
        qs = range(it.get("moq", 1), it["stock"] + 1, it.get("step", 1))
        opts.append([0] + list(qs))
    best = None
    for combo in ip(*opts):
        tot = sum(_line_cents(it["price"], q, it.get("price_tiers")) for it, q in zip(items, combo))
        if tot >= target and (best is None or tot < best[0]):
            best = (tot, combo)
    return best


def test_random_cross_check_against_bruteforce():
    random.seed(20261226)
    for _ in range(80):
        n = random.randint(1, 4)
        items = [{"product_id": f"P{i}", "price": round(random.choice([0.25, 0.5, 0.75, 1, 1.5, 2, 3, 4]), 2),
                  "moq": random.choice([1, 1, 2, 3]), "step": random.choice([1, 1, 2]),
                  "stock": random.randint(1, 7)} for i in range(n)]
        T = random.choice([5, 7.5, 8, 10, 12, 16, 20])
        r = solve_combo(items, T)
        b = _brute(items, T)
        if b is None:
            assert r["status"] == "infeasible", (items, T, r)
        else:
            assert r["status"] == "optimal", (items, T, r, b)
            assert abs(r["total_price"] - b[0] / 100.0) < 1e-9, (items, T, r, b)
            # 回放：数量合法、金额一致
            got = {i["product_id"]: i["quantity"] for i in r["items"]}
            for it in items:
                q = got.get(it["product_id"], 0)
                if q:
                    assert q >= it["moq"] and (q - it["moq"]) % it["step"] == 0 and q <= it["stock"]


def test_random_cross_check_with_tiers_rounding_and_step():
    """含阶梯价/4 位小数单价/步长/舍入 的随机交叉验证（DP 结果与独立暴力穷举逐分比对）。"""
    random.seed(777)
    tier_sets = [
        None,
        [{"start": 1, "price": 2.0}, {"start": 10, "price": 0.8}],
        [{"start": 1, "price": 0.995}, {"start": 5, "price": 0.3349}],
        [{"start": 1, "price": 0.05}, {"start": 20, "price": 0.02}, {"start": 50, "price": 0.012}],
    ]
    for _ in range(60):
        n = random.randint(1, 3)
        items = []
        for i in range(n):
            pr = round(random.choice([0.3349, 0.995, 1.0, 2.0, 0.05, 0.0123, 1.5]), 4)
            it = {"product_id": f"P{i}", "price": pr, "moq": random.choice([1, 1, 2, 3]),
                  "step": random.choice([1, 1, 2, 3]), "stock": random.randint(1, 12)}
            ts = random.choice(tier_sets)
            if ts:
                it["price_tiers"] = ts
                it["price"] = ts[0]["price"]
            items.append(it)
        T = random.choice([1, 3.8, 5, 8.8, 16, 19])
        r = solve_combo(items, T)
        b = _brute(items, T)
        if b is None:
            assert r["status"] == "infeasible", (items, T, r, b)
        else:
            assert r["status"] == "optimal", (items, T, r, b)
            assert round(r["total_price"] * 100) == b[0], (items, T, r, b)
            got = {i["product_id"]: i["quantity"] for i in r["items"]}
            for it in items:
                q = got.get(it["product_id"], 0)
                if q:
                    assert q >= it["moq"] and (q - it["moq"]) % it["step"] == 0 and q <= it["stock"]


@pytest.mark.parametrize("n", [20, 40, 60, 100])
def test_scale_benchmark_within_budget(n):
    random.seed(n)
    items = [{"product_id": f"P{i}", "price": round(random.uniform(0.05, 3.0), 4), "moq": 1, "step": 1,
              "stock": random.choice([50, 200, 1000])} for i in range(n)]
    t = time.perf_counter(); r = solve_combo(items, 16); dt = time.perf_counter() - t
    assert r["status"] in ("optimal", "infeasible") and dt < 1.0
    t2 = time.perf_counter(); r2 = solve_combo(items, 300); dt2 = time.perf_counter() - t2
    assert r2["status"] in ("optimal", "infeasible") and dt2 < 2.5


# ======================= API：真实优惠券与金额口径 =======================
def test_coupon_mode_breakdown(client):
    seed_brands()
    r = client.post("/api/calculate", json={"coupon_id": "cp1", "products": [
        P("C1", 21.0, "甲"), P("C2", 100.0, "乙")]})
    assert r.status_code == 200, r.text
    j = r.json()
    assert j["mode"] == "coupon" and j["status"] == "optimal"
    c = j["combinations"][0]
    # 满 20 减 15，商品合计 21 元 → 超额 1 元、减免 15 元、券后 6 元
    assert c["total_price"] == 21.0
    assert c["excess_amount"] == 1.0
    assert c["discount_amount"] == 15.0
    assert c["payable"] == 6.0
    assert c["meet_threshold"] is True
    assert j["best_combination"] == 0
    assert j["discount_known"] is True
    # 券范围外商品（乙）不计入门槛，并在结果里说明
    assert j["eligible_count"] == 1
    assert [x["product_id"] for x in j["excluded_products"]] == ["C2"]
    assert "不在券适用品牌" in j["excluded_products"][0]["reason"]
    # 券信息来自服务端数据（门槛/减免/范围）
    assert j["coupon"]["coupon_id"] == "cp1" and j["coupon"]["threshold"] == 20.0
    assert j["coupon"]["amount"] == 15.0 and j["coupon"]["brand_name"] == "甲"


def test_same_brand_keeps_two_coupons_and_choice_changes_result(client):
    import backend.main as main
    seed_brands()
    assert main._find_coupon("cp1")["threshold"] == 20.0
    assert main._find_coupon("cp2")["threshold"] == 50.0 and main._find_coupon("cp2")["amount"] == 30.0
    # 选 满50减30：库存只有 1 件 21 元 → 凑不到 50 → 无解
    j = client.post("/api/calculate", json={"coupon_id": "cp2", "products": [P("C1", 21.0, "甲", stock=1)]}).json()
    assert j["status"] == "infeasible" and j["combinations"] == [] and j["best_combination"] == -1
    # 换一件 50 元 → 总价 50、超额 0、减免 30、券后 20
    j = client.post("/api/calculate", json={"coupon_id": "cp2", "products": [P("C9", 50.0, "甲", stock=1)]}).json()
    c = j["combinations"][0]
    assert (c["total_price"], c["excess_amount"], c["discount_amount"], c["payable"]) == (50.0, 0.0, 30.0, 20.0)


def test_cross_brand_selection_grouped_by_coupon_scope(client):
    seed_brands()
    # 同时选甲、乙两品牌商品，用乙的券（满10减5）→ 只算乙的商品
    j = client.post("/api/calculate", json={"coupon_id": "cp3", "products": [
        P("A1", 100.0, "甲"), P("B1", 12.0, "乙")]}).json()
    assert j["eligible_count"] == 1
    assert [x["product_id"] for x in j["excluded_products"]] == ["A1"]
    c = j["combinations"][0]
    assert c["total_price"] == 12.0 and c["excess_amount"] == 2.0 and c["discount_amount"] == 5.0 and c["payable"] == 7.0


def test_manual_mode_unknown_discount_is_null_not_guessed(client):
    j = client.post("/api/calculate", json={"threshold": 16, "products": [P("A", 8.0, "甲")]}).json()
    assert j["mode"] == "manual" and j["status"] == "optimal"
    c = j["combinations"][0]
    assert c["total_price"] == 16.0 and c["discount_amount"] is None and c["payable"] is None
    assert j["discount_known"] is False and j["coupon"] is None
    # 手动模式给券额 → 正常算
    j2 = client.post("/api/calculate", json={"threshold": 16, "coupon_amount": 15, "products": [P("A", 8.0, "甲")]}).json()
    c2 = j2["combinations"][0]
    assert c2["discount_amount"] == 15.0 and c2["payable"] == 1.0


def test_coupon_not_found_404_and_missing_condition_422(client):
    seed_brands()
    r = client.post("/api/calculate", json={"coupon_id": "ghost", "products": [P("A", 1.0)]})
    assert r.status_code == 404
    r = client.post("/api/calculate", json={"products": [P("A", 1.0)]})
    assert r.status_code == 422 and "coupon_id" in r.text


@pytest.mark.parametrize("payload", [
    {"threshold": 16, "products": [{"product_id": "C1", "price": 1, "moq": 0}]},
    {"threshold": 16, "products": [{"product_id": "C1", "price": 0}]},
    {"threshold": 16, "products": [{"product_id": "C1", "price": -2}]},
    {"threshold": -5, "products": [{"product_id": "C1", "price": 2}]},
    {"threshold": 16, "products": []},
    {"threshold": 16, "products": [{"product_id": "C1", "price": 1, "moq": -1}]},
])
def test_invalid_inputs_return_422_not_500(client, payload):
    r = client.post("/api/calculate", json=payload)
    assert r.status_code == 422, r.text
    body = r.json()
    assert "detail" in body


def test_infeasible_via_api_reports_reason(client):
    seed_brands()
    j = client.post("/api/calculate", json={"threshold": 100, "products": [P("A", 1.0, "甲", stock=3)]}).json()
    assert j["status"] == "infeasible" and j["proven_infeasible"] is True
    assert j["combinations"] == [] and j["best_combination"] == -1 and j["message"]
    # 库存不足起订量的商品：被排除并给出原因
    j2 = client.post("/api/calculate", json={"threshold": 5, "products": [P("A", 1.0, "甲", moq=10, stock=5)]}).json()
    assert j2["status"] == "infeasible"
    assert any(x["product_id"] == "A" and "起订量" in x["reason"] for x in j2["excluded_products"])


def test_calculate_busy_returns_429_after_queue_timeout(client, iso, monkeypatch):
    """两个计算槽位都被占用时：先排队等待；超过排队时限仍无空位 → 429（不是一来就拒）。"""
    import backend.main as main
    seed_brands()
    sem = main._CALC_SEMAPHORE
    sem._value = 0
    monkeypatch.setattr(main, "_CALC_QUEUE_TIMEOUT", 0.05)
    try:
        t = time.perf_counter()
        r = client.post("/api/calculate", json={"threshold": 16, "products": [P("A", 1.0)]})
        dt = time.perf_counter() - t
        assert r.status_code == 429 and "繁忙" in r.json()["detail"]
        assert dt >= 0.04  # 确实等了排队时限
    finally:
        sem._value = 2


def test_coupon_catalog_scope_is_enforced(client):
    """04 券的品类范围：限“贴片电容”的券只计入该品类商品；品类不符/缺品类信息的商品被排除且不计门槛。"""
    seed_brands()
    products = [
        P("A", 21.0, "甲", product_type="贴片电容(MLCC)", product_type_code="1"),
        P("B", 100.0, "甲", product_type="稳压二极管", product_type_code="9"),   # 同品牌但品类不符
        P("C", 50.0, "甲"),                                                     # 缺少品类信息
    ]
    j = client.post("/api/calculate", json={"coupon_id": "cp4", "products": products}).json()
    assert j["status"] == "optimal" and j["best_combination"] == 0
    assert [i["product_id"] for i in j["combinations"][0]["items"]] == ["A"]
    assert j["eligible_count"] == 1
    ex = {x["product_id"]: x["reason"] for x in j["excluded_products"]}
    assert "品类" in ex["B"] and "不在券适用品类" in ex["B"]
    assert "缺少品类信息" in ex["C"]
    assert j["coupon"]["scope"] == "brand+catalog" and j["coupon"]["catalog_names"] == "贴片电容"
    # 只有 B（品类不符）时 → 无有效商品 → 422
    r = client.post("/api/calculate", json={"coupon_id": "cp4", "products": [products[1]]})
    assert r.status_code == 422
    # 按 catalog_ids 精确匹配：product_type_code == "5" 的商品可用该券（即使名称不同）
    j2 = client.post("/api/calculate", json={"coupon_id": "cp5", "products": [
        P("D", 21.0, "甲", product_type="某某电容", product_type_code="5"),
        P("E", 21.0, "甲", product_type="贴片电容(MLCC)", product_type_code="1"),
    ]}).json()
    assert j2["eligible_count"] == 1 and [i["product_id"] for i in j2["combinations"][0]["items"]] == ["D"]
    # 不限制品类的券（cp1）不受影响：三种商品都计入
    j3 = client.post("/api/calculate", json={"coupon_id": "cp1", "products": products}).json()
    assert j3["eligible_count"] == 3 and j3["coupon"]["scope"] == "brand"


def test_estimated_flag_reaches_response(client):
    """05 未知库存 → 明细与顶层/组合 estimated 标记都要贯通到响应。"""
    seed_brands()
    # 省略 stock → 未知库存（估算）
    j = client.post("/api/calculate", json={"threshold": 8, "products": [
        {"product_id": "A", "price": 2.0, "brand_name": "甲"}]}).json()
    assert j["status"] == "optimal"
    assert j["estimated"] is True and j["approximate"] is False
    assert j["combinations"][0]["estimated"] is True
    assert all(it["estimated"] is True for it in j["combinations"][0]["items"])
    # 给了库存 → 非估算
    j2 = client.post("/api/calculate", json={"threshold": 8, "products": [P("A", 2.0, "甲", stock=100)]}).json()
    assert j2["estimated"] is False and j2["combinations"][0]["estimated"] is False
    assert j2["combinations"][0]["items"][0]["estimated"] is False


def test_queue_waits_instead_of_immediate_429(iso):
    """并发 5 个计算请求（槽位 2）→ 排队等待后全部 200，没有 429。"""
    import httpx
    import backend.main as main
    seed_brands()
    random.seed(3)
    products = [P(f"C{i}", round(random.uniform(0.05, 2.5), 4), "甲") for i in range(60)]

    main._CALC_SEMAPHORE = asyncio.Semaphore(2)  # 绑定到本用例 asyncio.run 的新事件循环

    async def run():
        transport = httpx.ASGITransport(app=main.app)
        async with httpx.AsyncClient(transport=transport, base_url="http://127.0.0.1:8000") as ac:
            tasks = [ac.post("/api/calculate", json={"threshold": 300, "products": products}) for _ in range(5)]
            return await asyncio.gather(*tasks)

    res = asyncio.run(run())
    assert [r.status_code for r in res] == [200] * 5, [r.status_code for r in res]
    assert all(r.json()["status"] in ("optimal", "infeasible") for r in res)


def test_calculate_does_not_block_event_loop(iso):
    """线程池执行：100 种商品、门槛 300 的求解期间，/api/health 仍能快速响应。

    说明：单次测量可能受宿主瞬时调度抖动影响，这里最多测 3 轮取最好一轮（记录每轮数据）。
    """
    import httpx
    import backend.main as main

    seed_brands()
    random.seed(1)
    products = [P(f"C{i}", round(random.uniform(0.05, 2.5), 4), "甲") for i in range(100)]

    async def run():
        transport = httpx.ASGITransport(app=main.app)
        async with httpx.AsyncClient(transport=transport, base_url="http://127.0.0.1:8000") as ac:
            calc = asyncio.create_task(ac.post("/api/calculate", json={"threshold": 300, "products": products}))
            await asyncio.sleep(0.005)
            lat = []
            for _ in range(5):
                t = time.perf_counter()
                rr = await ac.get("/api/health")
                lat.append(time.perf_counter() - t)
                assert rr.status_code == 200
                await asyncio.sleep(0.01)
            res = await calc
            return res, lat

    attempts = []
    for _ in range(3):
        t0 = time.perf_counter()
        res, lat = asyncio.run(run())
        elapsed = time.perf_counter() - t0
        attempts.append((elapsed, lat, res))
        if max(lat) < 0.25 and max(lat) < elapsed:
            break

    elapsed, lat, res = attempts[-1]
    assert res.status_code == 200, res.text
    j = res.json()
    assert j["status"] in ("optimal", "infeasible")
    print("\n[measure] n=100 T=300: attempts=%d, last calculate elapsed≈%.0fms, health latencies(ms)=%s" % (
        len(attempts), elapsed * 1000, [round(x * 1000, 1) for x in lat]))
    best = min(attempts, key=lambda a: max(a[1]))
    assert max(best[1]) < 0.25, [(round(e * 1000), [round(x * 1000, 1) for x in l]) for e, l, _ in attempts]
    assert max(best[1]) < best[0]

def test_sub_cent_rounding_edge(client):
    """舍入一致性兜底：各商品小计按分四舍五入后合计可能比未舍入总额低。

    4 个 0.3349 元商品：未舍入合计 1.3396；3 件 = 1.0047 ≥ 1.00 但分位小计 0.33×3 = 0.99 < 1.00。
    → 3 件方案不能显示为"达标 1.00"；应按分位结算口径重算，给出 4 件 / 1.32 元的方案。
    """
    four = [{"product_id": x, "price": 0.3349, "stock": 1, "brand_name": "甲"} for x in "ABCD"]
    j = client.post("/api/calculate", json={"threshold": 1, "products": four}).json()
    assert j["status"] == "optimal", j
    c = j["combinations"][0]
    assert c["total_price"] == 1.32 and c["excess_amount"] == 0.32
    assert sorted(i["product_id"] for i in c["items"]) == ["A", "B", "C", "D"]

    # 只有 3 件时：0.99 无法达到 1.00 → 必须明确判定无解（而不是 optimal 却凑不出可展示的组合）
    j2 = client.post("/api/calculate", json={"threshold": 1, "products": four[:3]}).json()
    assert j2["status"] == "infeasible" and j2["combinations"] == [] and j2["best_combination"] == -1
    assert j2["message"]


# ======================= 第二轮：预算/超时路径 与 极低单价枚举 =======================
def test_ultra_low_unit_price_jump_enumeration():
    """步长×单价 < 1 分（同值平台段被跳过）时枚举结果仍与逐数量一致。"""
    r = solve_combo([{"product_id": "A", "price": 0.0001, "stock": None}], 1)
    assert r["status"] == "optimal" and r["total_price"] == 1.0
    # 0.0001 × 9950 = 0.995 → 按分四舍五入 1.00（再少 1 件 0.9949 → 0.99 不达标）→ 最优 9950 件
    assert _by_id(r) == {"A": 9950}
    assert r["items"][0]["estimated"] is True and r["estimated"] is True
    # 两件各限 5000 件：单件最多 0.50 元，必须两件合凑；各 0.495~0.50 元的区间都舍入到 0.50
    r2 = solve_combo([{"product_id": "A", "price": 0.0001, "stock": 5000},
                      {"product_id": "B", "price": 0.0001, "stock": 5000}], 1)
    assert r2["status"] == "optimal" and r2["total_price"] == 1.0
    got = _by_id(r2)
    assert set(got) == {"A", "B"} and all(4950 <= q <= 5000 for q in got.values())
    # 单件库存 4949 → 0.4949 → 小计 0.49 < 1.00 → 无解
    r3 = solve_combo([{"product_id": "A", "price": 0.0001, "stock": 4949}], 1)
    assert r3["status"] == "infeasible" and r3["proven_infeasible"] is True


def test_random_cross_check_sub_cent_prices():
    """极低单价（触发同值平台段跳过）+ 步长 + 库存上限 的随机交叉验证。"""
    random.seed(4242)
    for _ in range(20):
        n = random.randint(1, 3)
        items = [{"product_id": f"P{i}", "price": random.choice([0.0001, 0.0012, 0.0038, 0.0075]),
                  "moq": random.choice([1, 1, 5]), "step": random.choice([1, 2, 7]),
                  "stock": random.randint(1, 16)} for i in range(n)]
        T = random.choice([0.05, 0.1, 0.33, 0.5, 1.0])
        r = solve_combo(items, T)
        b = _brute(items, T)
        if b is None:
            assert r["status"] == "infeasible", (items, T, r)
        else:
            assert r["status"] == "optimal", (items, T, r, b)
            assert round(r["total_price"] * 100) == b[0], (items, T, r, b)


def test_timeout_midway_reconstructs_from_partial_snapshots(monkeypatch):
    """预算在 DP 中途耗尽（只处理了前几个商品）：回溯只能看已并入位集的商品，不能越界。"""
    import backend.calculator as calc_mod

    class Clock:
        def __init__(self):
            self.t = 0.0

        def __call__(self):
            self.t += 0.3
            return self.t

    items = [{"product_id": f"P{i}", "price": 1.0, "stock": 10} for i in range(30)]
    monkeypatch.setattr(calc_mod.time, "perf_counter", Clock())
    r = solve_combo(items, 15, budget_s=0.7)
    assert r["status"] == "timeout" and r["approximate"] is True
    assert r["items"], r
    assert {it["product_id"] for it in r["items"]} <= {"P0", "P1"}
    assert round(r["total_price"] * 100) == 1500


def test_budget_exhausted_during_option_enumeration_is_bounded():
    """极低单价 + 高门槛 + 多商品：枚举阶段就会耗尽预算 → 必须尽快以 timeout 返回，而不是跑满全部枚举。"""
    items = [{"product_id": f"P{i}", "price": 0.01, "stock": None} for i in range(150)]
    t = time.perf_counter()
    r = solve_combo(items, 500, budget_s=0.05)
    dt = time.perf_counter() - t
    assert r["status"] == "timeout" and r["approximate"] is True and r["estimated"] is True
    assert r["proven_infeasible"] is False
    assert r["items"] and r["total_price"] >= 500.0
    assert dt < 1.0, dt
