"""凑单计算器 —— 以「分」为单位的位集 DP（整单阶梯价 + 小计按分四舍五入）。

结算口径（与界面展示、后端返回一致）：
- 单价保留 4 位小数（1e-4 元整数单位）；每个商品行的小计 = round_half_up(单价 × 数量, 2)（分）；
- 订单合计 = 各行小计之和（分）；达标：合计 ≥ 门槛（门槛四舍五入到分）；
- 阶梯价采用「整单阶梯价」：数量 q 落在哪一档，该行全部数量都按那一档的单价计
  （立创等分销商 "10+ ¥x" 的常见语义）。例：1~9 件 2.0 元/件、≥10 件 0.8 元/件，
  买 11 件 = 11 × 0.8 = 8.80 元（不是分段累进的 9×2 + 2×0.8 = 19.60）。
  注意：整单阶梯价下"买得多反而可能更便宜"，行小计对数量不是单调递增的，
  所以这里把每个商品所有可行数量的“分位小计”显式枚举成集合 V，再做可达性 DP。
- 可买数量：q = moq + k*step（k ≥ 0）；库存已知时 q ≤ stock（stock < moq 直接排除）；
  库存未知（stock=None）不设上限并标注 estimated（结果按估算展示）。

算法：状态 = 可选商品的“分位小计”可达和（Python 大整数位集，bit s 表示合计 s 分可达，
状态上界 2T，T = 门槛分）。逐商品把 V 压成连续段，对每段用二进制拆分的位移-或并入位集
（O(log 段长) 次大整数运算），复杂度与门槛分额线性、与商品数近似线性。
目标：在合计 ≥ T 的可达方案里取合计最小者（= 超出最少）。
"""
from __future__ import annotations

import logging
import time
from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP

logger = logging.getLogger(__name__)

CENT = Decimal("0.01")
UNIT = Decimal("0.0001")  # 单价最小单位：0.0001 元

# 门槛上限（分）：5,000,000 分 = 50,000 元
MAX_THRESHOLD_CENTS = 5_000_000
# 位集快照内存上限（字节）：峰值 ≈ 商品数 × 2T 位 / 8
MAX_SNAPSHOT_BYTES = 200_000_000
# 单次计算默认时间预算（秒）
DEFAULT_BUDGET_S = 3.0
# 允许传入的最大商品条目数
MAX_PRODUCTS = 500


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


def _price_to_units(name: str, v) -> int:
    """单价 → 1e-4 元整数单位（先按 0.0001 元四舍五入）。"""
    d = _to_decimal(v, name)
    if d <= 0:
        raise ComboInputError(f"{name} 必须大于 0（当前 {d}）")
    q = d.quantize(UNIT, rounding=ROUND_HALF_UP)
    units = int((q / UNIT).to_integral_value(rounding=ROUND_HALF_UP))
    if units <= 0:
        raise ComboInputError(f"{name} 过小（最小 0.0001 元）")
    return units


def _round_cent(raw_units: int) -> int:
    """1e-4 元整数单位 → 分（HALF_UP）：(raw + 50) // 100。"""
    return (raw_units + 50) // 100


def _normalize_tiers(raw) -> list[tuple[int, int]]:
    """阶梯价 → [(start, price_units)] 按 start 升序；同 start 取最后出现的价格。"""
    by_start: dict[int, int] = {}
    for t in raw or []:
        try:
            if not isinstance(t, dict):
                continue
            st = int(t.get("start"))
            pu = _price_to_units("阶梯价", t.get("price"))
        except (TypeError, ValueError, ComboInputError):
            continue
        if st >= 1:
            by_start[st] = pu
    return sorted(by_start.items())


def _segments(tiers: list[tuple[int, int]]) -> list[tuple[int, int | None, int]]:
    """阶梯价 → 互不重叠的数量段 [(lo, hi|None, price_units)]，覆盖 1..∞。"""
    segs: list[tuple[int, int | None, int]] = []
    n = len(tiers)
    if tiers[0][0] > 1:
        segs.append((1, tiers[0][0] - 1, tiers[0][1]))
    for i, (start, pu) in enumerate(tiers):
        hi = tiers[i + 1][0] - 1 if i + 1 < n else None
        if hi is not None and hi < start:
            continue
        segs.append((start, hi, pu))
    return segs


@dataclass
class ProductSpec:
    index: int
    product_id: str
    product_name: str
    product_url: str
    price: Decimal
    price_units: int
    moq: int
    step: int
    stock: int | None  # None = 未知库存
    tiers: list[tuple[int, int]] = field(default_factory=list)
    q0: int = 1  # 最小可买数量 = moq
    qmax: int | None = None  # 库存允许的最大可买数量（None = 未知/不限）
    estimated: bool = False  # 库存未知 → 结果按估算标注

    def price_for(self, q: int) -> int:
        """整单阶梯价：数量 q 所在档位的单价（1e-4 元整数单位）。"""
        if not self.tiers:
            return self.price_units
        price = self.tiers[0][1]
        for lo, hi, pu in _segments(self.tiers):
            if q >= lo and (hi is None or q <= hi):
                return pu
            price = pu
        return price

    def subtotal_cents(self, q: int) -> int:
        """购买 q 件的行小计（分，HALF_UP）。q=0 → 0。"""
        if q <= 0:
            return 0
        return _round_cent(q * self.price_for(q))


def _parse_product(i: int, p: dict) -> tuple["ProductSpec | None", str | None]:
    """返回 (spec, None)；被排除时返回 (None, 原因)；输入非法抛 ComboInputError。"""
    if not isinstance(p, dict):
        raise ComboInputError(f"第 {i + 1} 个商品格式非法")
    pid = str(p.get("product_id") or "").strip()
    if not pid:
        raise ComboInputError(f"第 {i + 1} 个商品缺少 product_id")
    pu = _price_to_units(f"商品 {pid} 单价", p.get("price"))
    price = (Decimal(pu) * UNIT).quantize(UNIT)
    moq_raw = p.get("moq", 1)
    moq = _to_int(1 if moq_raw is None else moq_raw, f"商品 {pid} 起订量 moq", 1)
    step_raw = p.get("step", 1)
    step = _to_int(1 if step_raw in (None, 0) else step_raw, f"商品 {pid} 购买步长 step", 1)
    stock_raw = p.get("stock", None)
    if stock_raw is None:
        stock: int | None = None
    else:
        stock = _to_int(stock_raw, f"商品 {pid} 库存 stock", 0)

    tiers = _normalize_tiers(p.get("price_tiers"))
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
            price_units=pu,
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


class _BudgetExceeded(Exception):
    """内部信号：计算预算在“数量枚举”阶段耗尽（由 solve_combo 转成 timeout 结果）。"""


def _options(spec: ProductSpec, T: int, deadline: float | None = None) -> dict:
    """枚举该商品所有可行数量的“分位小计”取值。

    返回 {"values": [(v_cents, qty)]（去重、按 v 升序、只含 0 < v < T）,
          "over": (v_cents, qty) | None（v ≥ T 里最小的那个）,
          "max_v": int（该商品能贡献的最大分位小计）}

    deadline（time.perf_counter 绝对时刻）非空时，枚举超时会抛 _BudgetExceeded，
    保证极低单价 + 高门槛 + 多商品的输入也不会让单次请求无限占用线程。
    """
    values: list[tuple[int, int]] = []
    seen: set[int] = set()
    over: tuple[int, int] | None = None
    step = spec.step
    q0 = spec.q0
    qmax = spec.qmax
    segs = _segments(spec.tiers) if spec.tiers else [(1, None, spec.price_units)]
    for lo, hi, pu in segs:
        # 段内允许数量：q = q0 + k*step 且 lo <= q <= hi 且 q <= qmax
        start = max(lo, q0)
        if start > q0:
            start = q0 + ((start - q0 + step - 1) // step) * step
        limit = hi
        if qmax is not None:
            limit = qmax if limit is None else min(limit, qmax)
        if limit is not None and limit < start:
            continue

        # ---- 1) 分位小计 < T 的取值（段内 q*pu 随 q 单调增）----
        # sub_cents(q) < T ⇔ q*pu + 50 < 100T ⇔ q*pu ≤ 100T - 51
        q_cap = (100 * T - 51) // pu
        if q_cap >= start:
            q_last = q_cap if limit is None else min(q_cap, limit)
            q_last = start + ((q_last - start) // step) * step
            q = start
            cnt = 0
            # 步长×单价 ≥ 1 分：每加一个步长分位值必变，逐个数量枚举即可（快路径）
            # 步长×单价 < 1 分：多个数量映射到同一分位值，按平台段整段跳过，枚举次数 ≤ 不同分位值个数
            jump = step * pu < 100
            while q <= q_last:
                v = _round_cent(q * pu)
                if v > 0 and v not in seen:
                    seen.add(v)
                    values.append((v, q))
                if not jump:
                    q += step
                else:
                    # v = (q*pu + 50)//100 ⇔ 100v-50 ≤ q*pu ≤ 100v+49 ⇒ 同值最大 q = (100v+49)//pu
                    q_same = (100 * v + 49) // pu
                    if q_same >= q_last:
                        break
                    q_next = start + ((q_same - start) // step) * step + step
                    q = q_next if q_next > q else q + step
                cnt += 1
                if (cnt & 1023) == 0 and deadline is not None and time.perf_counter() > deadline:
                    raise _BudgetExceeded

        # ---- 2) 分位小计 ≥ T 的最小取值（作为“单商品直接过量”候选）----
        # sub_cents(q) ≥ T ⇔ q*pu + 50 ≥ 100T ⇔ q ≥ ceil((100T - 50) / pu)
        q_req = (100 * T - 50 + pu - 1) // pu
        q_over = start if start >= q_req else start + ((q_req - start + step - 1) // step) * step
        if limit is None or q_over <= limit:
            cand = (_round_cent(q_over * pu), q_over)
            if over is None or cand[0] < over[0]:
                over = cand

    values.sort(key=lambda x: x[0])
    last_under = values[-1][0] if values else 0
    max_v = max(last_under, over[0] if over is not None else 0)
    return {"values": values, "over": over, "max_v": max_v}


def _greedy_fallback(specs: list[ProductSpec], T: int) -> list[int]:
    """预算耗尽时的近似解：按单价升序尽量用便宜货把分位合计填到门槛。"""
    qty = [0] * len(specs)
    total = 0
    order = sorted(range(len(specs)), key=lambda i: (specs[i].price_units, specs[i].index))
    for i in order:
        s = specs[i]
        if total >= T:
            break
        q = s.q0
        if s.qmax is not None and q > s.qmax:
            continue
        v = s.subtotal_cents(q)
        if total + v >= T:
            qty[i] = q
            total += v
            break
        qty[i] = q
        total += v
        # 粗略加量：按“每加一个步长的分位增量”估算还差多少
        step_v = max(s.subtotal_cents(q + s.step) - v, 1)
        k = (T - total + step_v - 1) // step_v
        if s.qmax is not None:
            k = min(k, (s.qmax - q) // s.step)
        if k > 0:
            q2 = q + k * s.step
            qty[i] = q2
            total += s.subtotal_cents(q2) - v
    return qty


def _build_items(specs: list[ProductSpec], qty: list[int]) -> tuple[list[dict], int]:
    """按分位小计组装明细；返回 (items, 合计分)。"""
    items: list[dict] = []
    total_cents = 0
    for s, q in zip(specs, qty):
        if q <= 0:
            continue
        v = s.subtotal_cents(q)
        items.append({
            "product_id": s.product_id,
            "product_name": s.product_name,
            "product_url": s.product_url,
            "price": float(s.price),
            "quantity": int(q),
            "subtotal": round(v / 100.0, 2),
            "estimated": bool(s.estimated),
        })
        total_cents += v
    return items, total_cents


def _bit(snap: int, pos: int) -> bool:
    return pos >= 0 and ((snap >> pos) & 1) == 1


def _reconstruct(specs, values, snapshots, T, target, over_pick) -> list[int]:
    """从位集快照回溯各商品数量。target=分位合计；over_pick=(index, qty) 表示单商品过量方案。

    snapshots[k] = 只考虑前 k 个商品时的可达位集；预算耗尽提前中断时 snapshots 只覆盖已处理的前
    n_done 个商品，这里只对已处理的商品回溯（未处理的商品数量为 0）。
    """
    n = len(specs)
    qty = [0] * n
    if over_pick is not None:
        i, q = over_pick
        qty[i] = q
        return qty
    if target is None:
        return qty
    n_done = min(len(snapshots) - 1, n)
    X = target
    for i in range(n_done - 1, -1, -1):
        snap = snapshots[i]
        if X < snap.bit_length() and _bit(snap, X):
            continue  # 不用商品 i 也能达到 X
        found = False
        for v, q in values[i]:
            if v > X:
                break
            if _bit(snap, X - v):
                qty[i] = q
                X -= v
                found = True
                break
        if not found:
            return [0] * n  # 不应发生；防御
    return qty if X == 0 else [0] * n


def solve_combo(products: list[dict], threshold, *, budget_s: float = DEFAULT_BUDGET_S) -> dict:
    """求解“按分结算合计 ≥ 门槛 且合计最小”的购买方案（整单阶梯价 + 小计四舍五入）。

    返回 dict：
        status: optimal | infeasible | timeout | too_large
        items: [{product_id, product_name, product_url, price, quantity, subtotal, estimated}]
        total_price: float（元，= 各行小计之和）
        approximate: bool（预算耗尽/近似解）
        estimated: bool（含库存未知的商品）
        proven_infeasible: bool
        excluded: [{product_id, reason}]
        elapsed_ms: float
        message: str
    输入非法（单价<=0、moq<=0、门槛<=0、非有限数值等）抛 ComboInputError。
    """
    t0 = time.perf_counter()
    deadline = t0 + budget_s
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
        items, total_cents = _build_items(specs, qty) if qty is not None else ([], 0)
        return {
            "status": status,
            "items": items,
            "total_price": round(total_cents / 100.0, 2) if qty is not None else 0.0,
            "approximate": approximate,
            "estimated": any(it["estimated"] for it in items),
            "proven_infeasible": proven,
            "excluded": excluded,
            "elapsed_ms": round((time.perf_counter() - t0) * 1000, 1),
            "message": message,
        }

    if not specs:
        return result("infeasible", None, proven=True, message="没有可购买的商品（均被排除）")

    # 门槛 → 分（HALF_UP；门槛 > 0 时至少 1 分）: 恰好整除时 T = thr*100
    T = int((thr / CENT).to_integral_value(rounding=ROUND_HALF_UP))
    if T <= 0:
        T = 1
    if T > MAX_THRESHOLD_CENTS:
        return result("too_large", None, message=f"门槛 {thr} 元过大，超出计算上限（{MAX_THRESHOLD_CENTS // 100} 元）")
    if len(specs) * (2 * T) // 8 > MAX_SNAPSHOT_BYTES:
        return result("too_large", None,
                      message="商品数量与门槛组合过大（内存预算超限），请减少所选商品或降低门槛后重试")

    def timeout_result(qty_hint: list[int] | None) -> dict:
        """预算耗尽：用已得到的（部分）可达解，不行再退回贪心近似解。"""
        qty = qty_hint
        if qty is not None:
            items, total_cents = _build_items(specs, qty)
        else:
            items, total_cents = [], 0
        if total_cents < T or total_cents <= 0:
            qty = _greedy_fallback(specs, T)
            items, total_cents = _build_items(specs, qty)
        ok = total_cents >= T and total_cents > 0
        return {
            "status": "timeout",
            "items": items if ok else [],
            "total_price": round(total_cents / 100.0, 2) if ok else 0.0,
            "approximate": True,
            "estimated": any(it["estimated"] for it in items) if ok else False,
            "proven_infeasible": False,
            "excluded": excluded,
            "elapsed_ms": round((time.perf_counter() - t0) * 1000, 1),
            "message": "计算预算耗尽，返回近似解" if ok else "计算预算耗尽，未找到满足门槛的方案",
        }

    # ---- 1) 每个商品的分位小计取值 ----
    opts = []
    try:
        for s in specs:
            opts.append(_options(s, T, deadline))
    except _BudgetExceeded:
        return timeout_result(None)
    # 可行上界快速判定（分位口径）：库存都已知且各行最大可能小计之和 < 门槛 → 已证明无解
    if all(s.qmax is not None for s in specs):
        if sum(o["max_v"] for o in opts) < T:
            return result("infeasible", None, proven=True, message="全部可买商品总额不足门槛，无法凑单")

    values = [o["values"] for o in opts]

    # ---- 2) 位集 DP：可达分位合计（上界 2T）----
    mask = (1 << (2 * T)) - 1
    cur = 1  # bit 0：不买任何东西合计 0 分可达
    snapshots = [cur]
    timed_out = False
    for i in range(len(specs)):
        if time.perf_counter() - t0 > budget_s:
            timed_out = True
            break
        vals = values[i]
        nxt = cur
        j = 0
        nvals = len(vals)
        while j < nvals:
            a = vals[j][0]
            k = j
            while k + 1 < nvals and vals[k + 1][0] == vals[k][0] + 1:
                k += 1
            m = k - j  # 连续段 [a, a+m]（d=1）
            b = (cur << a) & mask
            mm, blk = m, 1
            while mm > 0:
                take = blk if blk <= mm else mm
                b = (b | (b << take)) & mask
                mm -= take
                blk <<= 1
            nxt |= b
            j = k + 1
        cur = nxt & mask
        snapshots.append(cur)

    # ---- 3) 取最优：单商品直接过量 vs 可达组合 ----
    over_best = None  # (v, idx, qty)
    for i, o in enumerate(opts):
        if o["over"] is not None:
            v, q = o["over"]
            if over_best is None or v < over_best[0]:
                over_best = (v, i, q)

    def finish_from_cur(bits: int) -> tuple[int | None, tuple[int, int] | None]:
        hi = bits >> T
        target = None
        if hi:
            low = hi & -hi
            target = T + (low.bit_length() - 1)
        if over_best is not None and (target is None or over_best[0] < target):
            return None, (over_best[1], over_best[2])
        return target, None

    if timed_out:
        target, over_pick = finish_from_cur(cur)
        qty = None
        if target is not None or over_pick is not None:
            qty = _reconstruct(specs, values, snapshots, T, target, over_pick)
        return timeout_result(qty)

    target, over_pick = finish_from_cur(cur)
    if target is None and over_pick is None:
        return result("infeasible", None, proven=True, message="在库存与起订量约束下，不存在达到门槛的组合")

    qty = _reconstruct(specs, values, snapshots, T, target, over_pick)
    items, total_cents = _build_items(specs, qty)
    if total_cents < T or total_cents <= 0:  # 防御性兜底（不应发生）
        return result("infeasible", None, proven=True, message="未找到满足门槛的组合")
    return {
        "status": "optimal",
        "items": items,
        "total_price": round(total_cents / 100.0, 2),
        "approximate": False,
        "estimated": any(it["estimated"] for it in items),
        "proven_infeasible": False,
        "excluded": excluded,
        "elapsed_ms": round((time.perf_counter() - t0) * 1000, 1),
        "message": "",
    }
