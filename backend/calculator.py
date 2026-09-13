"""凑单计算器 - 贪心 + 回溯枚举最优商品组合"""
import logging
from itertools import combinations
from math import ceil

logger = logging.getLogger(__name__)


def calculate_best_combo(
    products: list[dict],
    threshold: float,
) -> list[dict]:
    """
    计算满足门槛的最优商品组合
    products: [{product_id, product_name, price, moq, stock}, ...]
    threshold: 优惠券使用门槛金额
    返回: [{product_id, product_name, price, quantity, subtotal}, ...]
    """
    logger.info("开始回溯凑单: 输入%d件商品 门槛¥%.2f", len(products), threshold)

    # 筛选有库存的商品
    available = [p for p in products if p.get("stock", 0) > 0]
    if not available:
        logger.warning("回溯凑单: 无有库存商品，凑单失败")
        return []
    logger.debug("回溯凑单: 有库存商品 %d 件", len(available))

    best_combo = None
    best_total = float("inf")

    # 尝试不同商品种类数 (1 到 min(len(available), 6))
    max_kinds = min(len(available), 6)
    combos_count = 0
    for k in range(1, max_kinds + 1):
        combos_count += len(list(combinations(range(len(available)), k)))
    logger.debug("回溯凑单: 商品种类组合空间 %d 种（1~%d 种组合）", combos_count, max_kinds)

    for k in range(1, max_kinds + 1):
        for combo in combinations(range(len(available)), k):
            items = [available[i] for i in combo]
            result = _try_fill_combo(items, threshold)
            if result and result["total_price"] < best_total:
                logger.debug("回溯凑单: 更新最优组合 %s -> 总价¥%.2f",
                             [it.get("product_id", "") for it in items], result["total_price"])
                best_total = result["total_price"]
                best_combo = result

    if best_combo:
        logger.info("回溯凑单成功: %d种商品 总价¥%.2f (门槛¥%.2f)",
                    len(best_combo["items"]), best_total, threshold)
        return best_combo["items"]
    logger.warning("回溯凑单: 未找到满足门槛的组合")
    return []


def _try_fill_combo(
    items: list[dict],
    threshold: float,
) -> dict | None:
    """尝试用给定商品种类填满门槛"""
    # 按单价排序
    sorted_items = sorted(items, key=lambda x: x["price"])
    logger.debug("尝试组合: %s (按单价排序)", [i.get("product_id", "") for i in sorted_items])

    result_items = []
    total = 0.0

    for item in sorted_items:
        price = item["price"]
        moq = item.get("moq", 1)
        stock = item.get("stock", 9999)
        remaining = threshold - total

        if remaining <= 0:
            break

        # 计算需要多少件
        qty_needed = ceil(remaining / price)
        qty = max(moq, qty_needed)
        qty = min(qty, stock)

        logger.debug("  填装 %s: 单价¥%.4f 需%d件(含MOQ%d) 受库存%d限制",
                     item.get("product_id", ""), price, qty, moq, stock)
        result_items.append({
            "product_id": item.get("product_id", ""),
            "product_name": item.get("product_name", item.get("product_id", "")),
            "price": price,
            "quantity": qty,
            "subtotal": round(price * qty, 2),
            "product_url": item.get("product_url", ""),
        })
        total += price * qty

    if total >= threshold:
        logger.debug("组合达标: 总价¥%.2f >= 门槛¥%.2f", total, threshold)
        return {"items": result_items, "total_price": round(total, 2)}
    logger.debug("组合不达标: 总价¥%.2f < 门槛¥%.2f", total, threshold)
    return None


def calculate_lowest_combo(
    products: list[dict],
    threshold: float,
) -> list[dict]:
    """
    计算最低成本凑单（穷举小额商品组合）
    """
    logger.info("开始最低成本凑单: 输入%d件商品 门槛¥%.2f", len(products), threshold)

    sorted_prods = sorted(
        [p for p in products if p.get("stock", 0) > 0],
        key=lambda x: x["price"],
    )

    if not sorted_prods:
        logger.warning("最低成本凑单: 无有库存商品，凑单失败")
        return []
    logger.debug("最低成本凑单: 有库存商品 %d 件", len(sorted_prods))

    # 小额商品枚举
    cheap = [p for p in sorted_prods if p["price"] < threshold * 2][:15]
    logger.debug("最低成本凑单: 小额候选商品 %d 件", len(cheap))
    best = None
    best_total = float("inf")

    def safe_name(p):
        return p.get("product_name", p.get("product_id", ""))

    # 尝试每种商品买 1~moq 件
    for p in cheap:
        moq = p.get("moq", 1)
        stock = p.get("stock", 9999)
        for qty in range(moq, min(stock, moq + 20) + 1, moq):
            total = p["price"] * qty
            if total >= threshold and total < best_total:
                logger.debug("最低成本凑单: 单商品候选 %s x%d = ¥%.2f",
                             p.get("product_id", ""), qty, total)
                best_total = total
                best = [{
                    "product_id": p.get("product_id", ""),
                    "product_name": safe_name(p),
                    "price": p["price"],
                    "quantity": qty,
                    "subtotal": round(total, 2),
                    "product_url": p.get("product_url", ""),
                }]

    # 两个不同商品的组合
    for i in range(len(cheap)):
        for j in range(i + 1, len(cheap)):
            pi, pj = cheap[i], cheap[j]
            moq_i = pi.get("moq", 1)
            moq_j = pj.get("moq", 1)
            for qi in range(moq_i, min(pi.get("stock", 9999), moq_i + 10) + 1, moq_i):
                for qj in range(moq_j, min(pj.get("stock", 9999), moq_j + 10) + 1, moq_j):
                    total = pi["price"] * qi + pj["price"] * qj
                    if threshold <= total < best_total:
                        logger.debug("最低成本凑单: 两商品候选 %s x%d + %s x%d = ¥%.2f",
                                     pi.get("product_id", ""), qi, pj.get("product_id", ""), qj, total)
                        best_total = total
                        best = [
                            {
                                "product_id": pi.get("product_id", ""),
                                "product_name": safe_name(pi),
                                "price": pi["price"],
                                "quantity": qi,
                                "subtotal": round(pi["price"] * qi, 2),
                                "product_url": pi.get("product_url", ""),
                            },
                            {
                                "product_id": pj.get("product_id", ""),
                                "product_name": safe_name(pj),
                                "price": pj["price"],
                                "quantity": qj,
                                "subtotal": round(pj["price"] * qj, 2),
                                "product_url": pj.get("product_url", ""),
                            },
                        ]

    if best:
        logger.info("最低成本凑单成功: %d种商品 总价¥%.2f (门槛¥%.2f)", len(best), best_total, threshold)
    else:
        logger.warning("最低成本凑单: 未找到满足门槛的组合")
    return best if best else []
