import type {
  BrandCoupon,
  BrandCouponItem,
  CalculateRequest,
  CalculateProductInput,
  CalculateResponse,
  ComboCombination,
  ComboItem,
  Product,
} from "@/types";

/**
 * 凑单金额口径（04）：一次计算后的统一展示数据。
 * - totalPrice   商品总价
 * - excessAmount 超门槛金额（总价 - 门槛，未达标为 0）
 * - discountAmount 实际减免（优惠未知时为 null → 界面显示"待确认"，绝不猜）
 * - payable      券后应付（优惠未知时为 null）
 */
export interface ComboInfo {
  mode: "coupon" | "manual";
  couponId: string | null;
  couponName: string | null;
  brandName: string | null;
  threshold: number;
  totalPrice: number;
  excessAmount: number;
  discountAmount: number | null;
  payable: number | null;
  /** 近似解 / 库存未知等估算标注 */
  estimated: boolean;
  /** 未达标/无解时为 false */
  meetThreshold: boolean;
  /** 附加提示（如：另有 N 张候选券未计算成功，结果可能不是最优） */
  notes: string[];
}

export interface CandidatePlan {
  coupon: BrandCouponItem;
  response: CalculateResponse;
}

/**
 * 商品 → 计算接口入参（05 贯通）：
 * - 品牌 + 品类（product_type / product_type_code）：供后端复核券的适用范围（品牌 + 品类）；
 * - moq / step（购买步长；商品数据未给时为 1）：可买数量 = moq + k*step；
 * - stock：仅当为有限数字时传；否则省略 → 后端按“库存未知”处理并在结果中标注估算；
 * - price_tiers：整单阶梯价（按实际购买数量取所在档单价）。
 */
export function buildProductInput(p: Product): CalculateProductInput {
  const input: CalculateProductInput = {
    product_id: p.product_id,
    product_name: p.product_name,
    price: p.price,
    moq: p.moq,
    brand_name: p.brand_name,
    product_url: p.product_url,
  };
  const step = Number(p.step);
  input.step = Number.isFinite(step) && step >= 1 ? Math.round(step) : 1;
  if (p.product_type) input.product_type = p.product_type;
  if (p.product_type_code) input.product_type_code = p.product_type_code;
  if (typeof p.stock === "number" && Number.isFinite(p.stock)) input.stock = p.stock;
  if (Array.isArray(p.price_tiers) && p.price_tiers.length > 0) {
    input.price_tiers = p.price_tiers.map((t) => ({ start: t.start, price: t.price }));
  }
  return input;
}

/** 按真实优惠券计算（推荐）：门槛与减免由服务端券数据决定 */
export function buildCouponRequest(products: Product[], couponId: string): CalculateRequest {
  return { coupon_id: couponId, products: products.map(buildProductInput) };
}

/** 手动门槛（优惠未知时 couponAmount 省略 → 后端返回 discount_amount=null，只显示估算） */
export function buildManualRequest(
  products: Product[],
  threshold: number,
  couponAmount?: number
): CalculateRequest {
  const req: CalculateRequest = { threshold, products: products.map(buildProductInput) };
  if (typeof couponAmount === "number" && Number.isFinite(couponAmount)) req.coupon_amount = couponAmount;
  return req;
}

/**
 * 从"已选商品"收集候选券：只取所选商品涉及品牌下的券（跨品牌选择按券适用范围分组）。
 * 同一 coupon_id 只保留一次。
 */
export function collectCandidateCoupons(products: Product[], brands: BrandCoupon[]): BrandCouponItem[] {
  const wanted = new Set(
    products.map((p) => (p.brand_name || "").trim()).filter((x) => x.length > 0)
  );
  const out: BrandCouponItem[] = [];
  const seen = new Set<string>();
  for (const b of brands || []) {
    const bname = (b.brand_name || "").trim();
    if (!wanted.has(bname)) continue;
    for (const c of b.coupons || []) {
      const id = String(c.coupon_id || "");
      if (!id || seen.has(id)) continue;
      seen.add(id);
      out.push({ ...c, brand_name: (c.brand_name || bname).trim() });
    }
  }
  return out;
}

export function getCombo(res: CalculateResponse): ComboCombination | null {
  if (!res || res.best_combination < 0) return null;
  return res.combinations[res.best_combination] ?? null;
}

/**
 * 默认推荐"实付最低"的可用方案：
 * 优先比较券后应付（payable，未知优惠时退化为总价），其次比较商品总价；无可行方案返回 null。
 */
export function bestPlan(plans: CandidatePlan[]): CandidatePlan | null {
  let best: CandidatePlan | null = null;
  let bestPay = Infinity;
  let bestTotal = Infinity;
  for (const plan of plans) {
    const combo = getCombo(plan.response);
    if (!combo || !combo.meet_threshold) continue;
    const pay = combo.payable ?? combo.total_price;
    if (pay < bestPay - 1e-9 || (Math.abs(pay - bestPay) < 1e-9 && combo.total_price < bestTotal - 1e-9)) {
      best = plan;
      bestPay = pay;
      bestTotal = combo.total_price;
    }
  }
  return best;
}

export function comboInfoFrom(res: CalculateResponse): ComboInfo | null {
  const combo = getCombo(res);
  if (!combo) return null;
  // 估算标记贯通：近似解 / 响应级 estimated / 任一明细行库存未知（estimated）
  const items = combo.items || [];
  const estimated =
    combo.estimated === true ||
    res.approximate === true ||
    res.estimated === true ||
    items.some((it) => it.estimated === true);
  return {
    mode: res.mode,
    couponId: res.coupon?.coupon_id ?? null,
    couponName: res.coupon?.coupon_name ?? null,
    brandName: res.coupon?.brand_name ?? null,
    threshold: res.threshold,
    totalPrice: combo.total_price,
    excessAmount: combo.excess_amount,
    discountAmount: combo.discount_amount,
    payable: combo.payable,
    estimated,
    meetThreshold: combo.meet_threshold,
    notes: [],
  };
}

/** 不可行/失败时给用户看的原因（绝不静默） */
export function describeFailure(res: CalculateResponse): string {
  if (!res) return "计算失败";
  if (res.status === "infeasible") return res.message || "在库存与起订量约束下没有满足门槛的组合";
  if (res.status === "timeout") return res.message || "计算超时，未找到满足门槛的方案";
  if (res.status === "too_large") return res.message || "门槛过大，超出计算能力";
  return res.message || "没有可用的凑单方案";
}

export function formatMoney(v: number | null | undefined): string {
  if (v === null || v === undefined || !Number.isFinite(v)) return "—";
  return `¥${v.toFixed(2)}`;
}

/** 弹窗/复制清单共用的金额说明行（保证两处口径一致） */
export function breakdownLines(info: ComboInfo): string[] {
  const lines = [`商品总价: ${formatMoney(info.totalPrice)} | 门槛: ${formatMoney(info.threshold)} | 超门槛: ${formatMoney(info.excessAmount)}`];
  if (info.discountAmount === null || info.payable === null) {
    lines.push("优惠减免: 待确认（优惠未知） | 券后应付: 待确认");
  } else {
    lines.push(`优惠减免: ${formatMoney(info.discountAmount)} | 券后应付: ${formatMoney(info.payable)}`);
  }
  if (info.estimated) lines.push("提示: 含估算项（库存未知或近似解），请以下单页为准");
  for (const n of info.notes || []) lines.push(`注意: ${n}`);
  return lines;
}

export function comboItemLine(item: ComboItem): string {
  return `${item.product_id} ${item.product_name} x${item.quantity}  ¥${item.subtotal.toFixed(2)}`;
}

// ======================= 并发 / 重试（01 自动选券） =======================

function sleep(ms: number): Promise<void> {
  return new Promise((resolve) => setTimeout(resolve, ms));
}

/** 是否为"计算繁忙"类错误（后端 429：并发槽位排队超时）。 */
export function isBusyError(e: unknown): boolean {
  if (!e) return false;
  const err = e as { status?: number; message?: string };
  if (err.status === 429) return true;
  const msg = String(err.message ?? "");
  return msg.includes("繁忙") || msg.includes("429");
}

/** 是否为可重试的瞬时错误（繁忙 / 网络层失败）。 */
export function isTransientError(e: unknown): boolean {
  if (isBusyError(e)) return true;
  const msg = String((e as { message?: string })?.message ?? "");
  return msg.includes("无法连接后端") || msg.includes("Failed to fetch") || msg.includes("NetworkError");
}

/**
 * 对可能 429 的调用做有限重试（默认最多 3 次，线性退避 150ms、300ms、450ms）。
 * 只对瞬时错误重试；其它错误（404/422 等）立即抛出。
 */
export async function retryOnBusy<T>(
  fn: () => Promise<T>,
  opts: { retries?: number; delayMs?: number } = {}
): Promise<T> {
  const retries = opts.retries ?? 3;
  const delayMs = opts.delayMs ?? 150;
  let lastErr: unknown;
  for (let attempt = 0; attempt <= retries; attempt++) {
    try {
      return await fn();
    } catch (e) {
      lastErr = e;
      if (attempt >= retries || !isTransientError(e)) throw e;
      await sleep(delayMs * (attempt + 1));
    }
  }
  throw lastErr;
}

/**
 * 限流并发 map：最多同时 limit 个任务在跑，结果按输入顺序返回（PromiseSettledResult 语义，单个失败不影响其它）。
 * 自动选券时用它把并发压到 2，与后端计算槽位数一致，避免自己的请求互相打成 429。
 */
export async function mapWithConcurrency<T, R>(
  items: T[],
  limit: number,
  fn: (item: T, index: number) => Promise<R>
): Promise<PromiseSettledResult<R>[]> {
  const results: PromiseSettledResult<R>[] = new Array(items.length);
  let next = 0;
  const width = Math.max(1, Math.min(limit, items.length || 1));
  const worker = async (): Promise<void> => {
    while (next < items.length) {
      const idx = next;
      next += 1;
      try {
        results[idx] = { status: "fulfilled", value: await fn(items[idx], idx) };
      } catch (e) {
        results[idx] = { status: "rejected", reason: e };
      }
    }
  };
  await Promise.all(Array.from({ length: width }, () => worker()));
  return results;
}
