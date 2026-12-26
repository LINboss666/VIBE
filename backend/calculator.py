"""凑单计算器 —— 有界动态规划（位集 DP）+ Decimal 定点金额。

约束模型（每个商品）：
- 单价 price（元，最多 4 位小数）
- 最小起订量 moq（>=1）
- 购买步长 step（>=1）：可买数量 q 满足 q >= moq 且 q 是 step 的整数倍
- 库存 stock（可为 None=未知）：库存不足起订量时该商品直接排除
- 阶梯价 price_tiers：[{start: 起始数量, price: 该档单价}]，按实际购买数量分段计价

目标：选出各商品的购买数量，使总价 >= 门槛 且 总价最小（即"刚好过门槛、代价最小"）。
算法：把金额换算为 1e-4 元的整数单位，用 Python 大整数位集做可达性 DP
（bit s 为 1 表示总价 s 可达，状态只保留到 2*T，T=门槛），逐商品做"有界算术序列"
的位移-或（二进制拆分），复杂度与商品数近似线性、与门槛额度相关；超出计算预算时
返回近似解并明确标注。
"""
from __future__ import annotations

import logging
import time
from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation, ROUND_CEILING, ROUND_HALF_UP

logger = logging.getLogger(__name__)

CENT = Decimal("0.01")
UNIT = Decimal("0.0001")  # 内部计算最小单位：0.0001 元

# 门槛换算成 1e-4 元单位后的状态上限（4,000,000 = 400 元）；再大则拒绝并提示
MAX_THRESHOLD_UNITS = 4_000_000
# 单次计算默认时间预算（秒）
DEFAULT_BUDGET_S = 3.0
# 允许传入的最大商品条目数
MAX_PRODUCTS = 500
# 位集回溯快照的内存上限（字节）：峰值内存 ≈ 商品数 × 2T/8；超出则直接返回 too_large 提示
MAX_SNAPSHOT_BYTES = 200_000_000


class ComboInputError(ValueError):
    """输入校验失败（由 API 层转成 422）。"""


def _to_decimal(v, name: str) -> Decimal:
    if isinstance(v, Decimal):
        d = v
    elif isinstance(v, bool) or v is None:
        raise ComboInputError(f"{name} 缺失或类型非法")
    else:
        try:
            d = Decimal(str(v))
        except (InvalidOperation, ValueError):
            raise ComboInputError(f"{name} 不是合法数字: {v!r}") from None
    if not d.is_finite():
        raise ComboInputError(f"{name} 必须是有限数值")
    return d


def _to_int(v, name: str, minimum: int) -> int:
    if isinstance(v, bool):
        raise ComboInputError(f"{name} 必须是整数")
    try:
        if isinstance(v, float):
            if not v.is_integer():
                raise ValueError
            i = int(v)
        elif isinstance(v, str):
            i = int(v.strip())
        else:
            i = int(v)
    except (TypeError, ValueError):
        raise ComboInputError(f"{name} 必须是整数") from None
    if i < minimum:
        raise ComboInputError(f"{name} 必须 >= {minimum}")
    return i


def quantize_money(d: Decimal) -> Decimal:
    """按分四舍五入（展示/结算口径）。"""
    return d.quantize(CENT, rounding=ROUND_HALF_UP)


@dataclass
class ProductSpec:
    index: int
    product_id: str
    product_name: str
    product_url: str
    price: Decimal
    moq: int
    step: int
    stock: int | None  # None = 未知库存
    tiers: list[tuple[int, Decimal]] = field(default_factory=list)
    q0: int = 1  # 最小可买数量（>= moq 且为 step 的整数倍）
    qmax: int | None = None  # 库存允许的最大可买数量（None = 未知/不限）
    estimated: bool = False  # 库存未知 → 结果按估算标注

    def cost(self, q: int) -> Decimal:
        """购买 q 件的原始金额（未舍入）。"""
        if q <= 0:
            return Decimal(0)
        if not self.tiers:
            return self.price * q
        total = Decimal(0)
        for lo, hi, p in _segments(self.tiers):
            if q < lo:
                break
            cnt = (q if hi is None else min(q, hi)) - lo + 1
            if cnt > 0:
                total += p * cnt
        return total

    def cost_units(self, q: int) -> int:
        return _units(self.cost(q))


def _segments(tiers: list[tuple[int, Decimal]]) -> list[tuple[int, int | None, Decimal]]:
    """把阶梯价整理成互不重叠的数量段 [(lo, hi|None, unit_price)]，覆盖 1..∞。"""
    segs: list[tuple[int, int | None, Decimal]] = []
    n = len(tiers)
    if tiers[0][0] > 1:
        segs.append((1, tiers[0][0] - 1, tiers[0][1]))
    for i, (start, price) in enumerate(tiers):
        hi = tiers[i + 1][0] - 1 if i + 1 < n else None
        if hi is not None and hi < start:
            continue
        segs.append((start, hi, price))
    return segs


def _units(d: Decimal) -> int:
    return int((d / UNIT).to_integral_value(rounding=ROUND_HALF_UP))


def _normalize_tiers(raw) -> list[tuple[int, Decimal]]:
    tiers: list[tuple[int, Decimal]] = []
    for t in raw or []:
        try:
            if isinstance(t, dict):
                st, pr = t.get("start"), t.get("price")
            else:
                continue
            st_i = int(st)
            pr_d = _to_decimal(pr, "阶梯价")
        except (TypeError, ValueError, ComboInputError):
            continue
        if st_i >= 1 and pr_d > 0:
            tiers.append((st_i, pr_d))
    # 同一起始数量取最后一次出现的价格；按 start 升序
    by_start: dict[int, Decimal] = {}
    for st, pr in tiers:
        by_start[st] = pr
    return sorted(by_start.items())


def _parse_product(i: int, p: dict) -> tuple[ProductSpec | None, str | None]:
    """返回 (spec, None)；排除时返回 (None, 原因)。输入非法抛 ComboInputError。"""
    if not isinstance(p, dict):
        raise ComboInputError(f"第 {i + 1} 个商品格式非法")
    pid = str(p.get("product_id") or "").strip()
    if not pid:
        raise ComboInputError(f"第 {i + 1} 个商品缺少 product_id")
    price = _to_decimal(p.get("price"), f"商品 {pid} 单价")
    if price <= 0:
        raise ComboInputError(f"商品 {pid} 单价必须大于 0（当前 {price}）")
    moq = _to_int(p.get("moq", 1) if p.get("moq") is not None else 1, f"商品 {pid} 起订量 moq", 1)
    step = _to_int(p.get("step", 1) if p.get("step") not in (None, 0) else 1, f"商品 {pid} 购买步长 step", 1)
    stock_raw = p.get("stock", None)
    stock: int | None
    if stock_raw is None:
        stock = None
    else:
        stock = _to_int(stock_raw, f"商品 {pid} 库存 stock", 0)

    tiers = _normalize_tiers(p.get("price_tiers"))
    # 可买数量：q = moq + k*step（k >= 0），即起订量之后按步长递增
    q0 = moq
    if stock is not None and stock < q0:
        return None, f"库存 {stock} 不足起订量 {q0}"
    qmax = None if stock is None else q0 + ((stock - q0) // step) * step

    return (
        ProductSpec(
            index=i,
            product_id=pid,
            product_name=str(p.get("product_name") or pid),
            product_url=str(p.get("product_url") or ""),
            price=price,
            moq=moq,
            step=step,
            stock=stock,
            tiers=tiers,
            q0=q0,
            qmax=qmax,
            estimated=stock is None,
        ),
        None,
    )


def _seqs_under_T(spec: ProductSpec, T: int) -> list[tuple[int, int, int, int, int]]:
    """该商品所有"金额 < T"的可选数量，按阶梯价分段表示成算术序列。

    每条序列为 (a_units, d_units, m, q_first, step)：
        可选金额 = a + j*d, j = 0..m；对应数量 = q_first + j*step。
    """
    out: list[tuple[int, int, int, int, int]] = []
    step = spec.step
    q0 = spec.q0
    qmax = spec.qmax
    segs = _segments(spec.tiers) if spec.tiers else [(1, None, spec.price)]
    for lo, hi, price in segs:
        lo_q = max(lo, q0)
        # 对齐到 q0 + k*step
        if lo_q > q0:
            lo_q = q0 + ((lo_q - q0 + step - 1) // step) * step
        hi_q = hi
        if qmax is not None:
            hi_q = qmax if hi_q is None else min(hi_q, qmax)
        if hi_q is not None and hi_q < lo_q:
            continue
        if spec.cost_units(lo_q) >= T:
            continue  # 该段内所有可选数量都 >= T
        if hi_q is None:
            # 段无上界：按金额上界反推最大数量
            price_u = max(_units(price * step), 1)
            k = max(0, (T - spec.cost_units(lo_q)) // price_u)
            hi_q = lo_q + k * step
        else:
            # 二分找该段内 cost < T 的最大可买数量
            k_lo, k_hi = 0, (hi_q - lo_q) // step
            while k_lo < k_hi:
                mid = (k_lo + k_hi + 1) // 2
                if spec.cost_units(lo_q + mid * step) < T:
                    k_lo = mid
                else:
                    k_hi = mid - 1
            hi_q = lo_q + k_lo * step
        a = spec.cost_units(lo_q)
        d = _units(price * step)
        m = (hi_q - lo_q) // step
        out.append((a, d, m, lo_q, step))
    return out


def _first_over_T(spec: ProductSpec, T: int) -> tuple[int, int] | None:
    """最小可行数量中金额 >= T 的那个（若库存允许）。返回 (cost_units, qty)。"""
    q0 = spec.q0
    qmax = spec.qmax

    def f(k: int) -> int:
        return spec.cost_units(q0 + k * spec.step)

    # 指数扩张找上界
    k = 0
    if f(0) >= T:
        return f(0), q0
    hi = 1
    while f(hi) < T:
        if qmax is not None and q0 + hi * spec.step > qmax:
            return None
        hi *= 2
        if hi > 10 ** 9:
            return None
    lo = hi // 2
    while lo < hi:
        mid = (lo + hi) // 2
        if f(mid) >= T:
            hi = mid
        else:
            lo = mid + 1
    qty = q0 + lo * spec.step
    if qmax is not None and qty > qmax:
        return None
    return f(lo), qty


def _greedy_fallback(specs: list[ProductSpec], T: int) -> list[int]:
    """时间预算耗尽时的近似解：按单价升序尽量用便宜货填满门槛。"""
    qty = [0] * len(specs)
    total = 0
    order = sorted(range(len(specs)), key=lambda i: (specs[i].price, specs[i].index))
    for i in order:
        s = specs[i]
        if total >= T:
            break
        # 先满足起订量
        q = s.q0
        if s.qmax is not None and q > s.qmax:
            continue
        c = s.cost_units(q)
        if total + c >= T:
            qty[i] = q
            total += c
            break
        qty[i] = q
        total += c
        if total >= T:
            break
        # 再加量
        unit = max(_units(s.price * s.step), 1)
        need = (T - total + unit - 1) // unit
        k = need
        if s.qmax is not None:
            k = min(k, (s.qmax - q) // s.step)
        if k > 0:
            qty[i] = q + k * s.step
            total += s.cost_units(qty[i]) - c
    return qty


def _build_items(specs: list[ProductSpec], qty: list[int]) -> tuple[list[dict], Decimal]:
    items: list[dict] = []
    total = Decimal(0)
    for s, q in zip(specs, qty):
        if q <= 0:
            continue
        sub = quantize_money(s.cost(q))
        items.append({
            "product_id": s.product_id,
            "product_name": s.product_name,
            "product_url": s.product_url,
            "price": float(s.price),
            "quantity": int(q),
            "subtotal": float(sub),
            "estimated": bool(s.estimated),
        })
        total += sub
    return items, total


def solve_combo(
    products: list[dict],
    threshold,
    *,
    budget_s: float = DEFAULT_BUDGET_S,
    _allow_rebalance: bool = True,
) -> dict:
    """求解"总价 >= 门槛 且总价最小"的购买方案。

    返回 dict：
        status: optimal | infeasible | timeout | too_large
        items: [{product_id, product_name, product_url, price, quantity, subtotal, estimated}]
        total_price: float（分）
        approximate: bool（预算耗尽时为 True）
        proven_infeasible: bool
        excluded: [{product_id, reason}]
        elapsed_ms: float
        message: str
    输入非法（单价<=0、moq<=0、门槛<=0、非有限数值等）抛 ComboInputError。
    """
    t0 = time.perf_counter()
    if not isinstance(products, (list, tuple)):
        raise ComboInputError("products 必须是数组")
    if len(products) > MAX_PRODUCTS:
        raise ComboInputError(f"商品数量超过上限 {MAX_PRODUCTS}")
    thr = _to_decimal(threshold, "门槛 threshold")
    if thr <= 0:
        raise ComboInputError("门槛 threshold 必须大于 0")

    specs: list[ProductSpec] = []
    excluded: list[dict] = []
    for i, p in enumerate(products):
        spec, reason = _parse_product(i, p)
        if spec is None:
            excluded.append({"product_id": str((p or {}).get("product_id") or ""), "reason": reason})
        else:
            specs.append(spec)

    def result(status: str, qty: list[int] | None, *, approximate: bool = False,
               proven: bool = False, message: str = "") -> dict:
        items, total = _build_items(specs, qty) if qty is not None else ([], Decimal(0))
        return {
            "status": status,
            "items": items,
            "total_price": float(total) if qty is not None else 0.0,
            "approximate": approximate,
            "proven_infeasible": proven,
            "excluded": excluded,
            "elapsed_ms": round((time.perf_counter() - t0) * 1000, 1),
            "message": message,
        }

    if not specs:
        return result("infeasible", None, proven=True, message="没有可购买的商品（均被排除）")

    T = _units(thr)
    if T <= 0:
        T = 1
    if T > MAX_THRESHOLD_UNITS:
        return result("too_large", None, message=f"门槛 {thr} 元过大，超出计算上限（{MAX_THRESHOLD_UNITS / 10000:.0f} 元）")
    est_snapshot_bytes = len(specs) * (2 * T) // 8
    if est_snapshot_bytes > MAX_SNAPSHOT_BYTES:
        return result("too_large", None,
                      message="商品数量与门槛组合过大（内存预算超限），请减少所选商品或降低门槛后重试")

    # 可行上界快速判定：库存已知的商品最大可买金额之和 < 门槛 → 已证明无解
    bounded = True
    max_total_units = 0
    for s in specs:
        if s.qmax is None:
            bounded = False
            break
        max_total_units += s.cost_units(s.qmax)
    if bounded and max_total_units < T:
        return result("infeasible", None, proven=True,
                      message="全部可买商品总额不足门槛，无法凑单")

    seqs = [_seqs_under_T(s, T) for s in specs]
    over = [_first_over_T(s, T) for s in specs]

    mask = (1 << (2 * T)) - 1
    cur = 1
    snapshots = [cur]
    timed_out = False
    for i in range(len(specs)):
        time.sleep(0)  # 主动让出 GIL：线程池里做 CPU 计算时，事件循环仍能及时处理其它请求
        nxt = cur
        for (a, d, m, _q, _st) in seqs[i]:
            b = (cur << a) & mask
            mm, k = m, 1
            while mm > 0:
                take = k if k <= mm else mm
                b = (b | (b << (take * d))) & mask
                mm -= take
                k <<= 1
            nxt |= b
        cur = nxt
        snapshots.append(cur)
        if time.perf_counter() - t0 > budget_s:
            timed_out = True
            break

    if timed_out:
        # 预算耗尽：先用未完成的 DP 检查是否已有解，否则给贪心近似解
        qty = None
        hi = cur >> T
        best_over = min(((o[0], i, o[1]) for i, o in enumerate(over) if o is not None), default=None)
        if hi or best_over is not None:
            qty = _reconstruct(specs, seqs, snapshots, cur, T, best_over, hi)
        if qty is None:
            qty = _greedy_fallback(specs, T)
        items, total = _build_items(specs, qty)
        ok = total >= quantize_money(thr)
        return {
            "status": "timeout",
            "items": items if ok else [],
            "total_price": float(total) if ok else 0.0,
            "approximate": True,
            "proven_infeasible": False,
            "excluded": excluded,
            "elapsed_ms": round((time.perf_counter() - t0) * 1000, 1),
            "message": "计算预算耗尽，返回近似解" if ok else "计算预算耗尽，未找到满足门槛的方案",
        }

    hi = cur >> T
    best_over = min(((o[0], i, o[1]) for i, o in enumerate(over) if o is not None), default=None)
    if not hi and best_over is None:
        return result("infeasible", None, proven=True, message="在库存与起订量约束下，不存在达到门槛的组合")

    qty = _reconstruct(specs, seqs, snapshots, cur, T, best_over, hi)
    items, total = _build_items(specs, qty)
    if total < quantize_money(thr):
        # 舍入兜底：DP 按未舍入金额判达标，但各商品小计按"分"四舍五入后合计可能低 1 分。
        # 此时把门槛抬高 1 分重算一次（最多一次），得到按"分"结算真正达标的方案；仍不行则判无解。
        if _allow_rebalance:
            return solve_combo(products, thr + Decimal("0.01"), budget_s=budget_s, _allow_rebalance=False)
        return result("infeasible", None, proven=True, message="未找到满足门槛的组合")
    return {
        "status": "optimal",
        "items": items,
        "total_price": float(total),
        # approximate 仅表示"结果非最优/未证明"（预算耗尽）；库存未知只影响 estimated 标注
        "approximate": False,
        "estimated": any(s.estimated for s, q in zip(specs, qty) if q > 0),
        "proven_infeasible": False,
        "excluded": excluded,
        "elapsed_ms": round((time.perf_counter() - t0) * 1000, 1),
        "message": "",
    }


def _reconstruct(
    specs: list[ProductSpec],
    seqs: list[list[tuple[int, int, int, int, int]]],
    snapshots: list[int],
    final_bits: int,
    T: int,
    best_over: tuple[int, int, int] | None,
    hi_bits: int,
) -> list[int]:
    """从位集快照回溯出每个商品的购买数量。"""
    n = len(specs)
    qty = [0] * n
    target: int | None = None
    if hi_bits:
        low = hi_bits & -hi_bits
        target = T + (low.bit_length() - 1)
    if best_over is not None and (target is None or best_over[0] < target):
        # 单商品直接过量方案更优
        _cost, idx, q = best_over
        qty[idx] = q
        return qty
    if target is None:
        return qty

    X = target
    for i in range(n - 1, -1, -1):
        # 不使用商品 i 也能达到 X？
        if (snapshots[i] >> X) & 1:
            continue
        found = False
        for (a, d, m, q_first, step) in seqs[i]:
            if a > X:
                continue
            rem = X - a
            if d == 0:
                if rem == 0 and (snapshots[i] >> 0) & 1:
                    qty[i] = q_first
                    X = 0
                    found = True
                    break
                continue
            jmax = min(m, rem // d)
            for j in range(jmax + 1):
                s = rem - j * d
                if (snapshots[i] >> s) & 1:
                    qty[i] = q_first + j * step
                    X = s
                    found = True
                    break
            if found:
                break
        if not found:
            # 回溯失败（不应发生）：抬升为未找到
            return [0] * n
    return qty
