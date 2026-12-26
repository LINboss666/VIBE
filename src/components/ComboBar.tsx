import { useMemo, useState } from "react";
import { AlertTriangle, Calculator, Trash2 } from "lucide-react";
import { useAppStore } from "@/store/useAppStore";
import { calculateCombo } from "@/lib/api";
import ComboModal from "@/components/ComboModal";
import {
  bestPlan,
  buildCouponRequest,
  buildManualRequest,
  collectCandidateCoupons,
  comboInfoFrom,
  describeFailure,
  getCombo,
  mapWithConcurrency,
  retryOnBusy,
  type CandidatePlan,
  type ComboInfo,
} from "@/lib/combo";
import type { ComboItem } from "@/types";

export default function ComboBar() {
  const {
    selectedProducts,
    clearSelection,
    setComboResult,
    comboResult,
    comboInfo,
    clearCombo,
    brands,
  } = useAppStore();

  // 选券方式：auto=自动推荐（实付最低）；manual=手动门槛（优惠未知时只给估算）；其余为具体 coupon_id
  const [choice, setChoice] = useState<string>("auto");
  const [manualThreshold, setManualThreshold] = useState(16);
  const [manualAmount, setManualAmount] = useState("");
  const [calculating, setCalculating] = useState(false);
  const [showModal, setShowModal] = useState(false);
  const [error, setError] = useState<string | null>(null);

  // 只列出所选商品涉及品牌的券（跨品牌选择 → 按券的适用范围分别计算）
  const candidates = useMemo(
    () => collectCandidateCoupons(selectedProducts, brands),
    [selectedProducts, brands]
  );
  const effectiveChoice =
    choice === "auto" || choice === "manual" || candidates.some((c) => c.coupon_id === choice)
      ? choice
      : "auto";

  const totalSelected = selectedProducts.reduce((sum, p) => sum + p.price, 0);

  const handleCalculate = async () => {
    if (!selectedProducts.length || calculating) return;
    setCalculating(true);
    setError(null);
    try {
      let items: ComboItem[] | null = null;
      let info: ComboInfo | null = null;
      const failNotes: string[] = [];

      if (effectiveChoice === "manual") {
        const thr = Number(manualThreshold);
        if (!Number.isFinite(thr) || thr <= 0) {
          setError("门槛必须是大于 0 的数字");
          return;
        }
        const amountText = manualAmount.trim();
        const amount = amountText === "" ? undefined : Number(amountText);
        if (amount !== undefined && (!Number.isFinite(amount) || amount < 0)) {
          setError("优惠金额需为不小于 0 的数字（留空表示优惠未知，只做估算）");
          return;
        }
        const res = await retryOnBusy(() => calculateCombo(buildManualRequest(selectedProducts, thr, amount)));
        info = comboInfoFrom(res);
        if (info) items = getCombo(res)?.items ?? null;
        else setError(`未找到满足门槛的组合：${describeFailure(res)}`);
      } else if (effectiveChoice === "auto") {
        if (candidates.length === 0) {
          setError("所选商品在当前券列表里没有可用样品券（券数据未加载或该品牌无券），可改用「手动门槛」估算");
          return;
        }
        // 对每张候选券分别计算（后端按券的适用范围过滤商品），再统一比较。
        // 与后端计算槽位一致：前端并发限制为 2，并对 429（繁忙）自动重试，避免"后几张券被打成 429 被静默忽略"
        const settled = await mapWithConcurrency(candidates, 2, (c) =>
          retryOnBusy(() => calculateCombo(buildCouponRequest(selectedProducts, c.coupon_id)))
        );
        const plans: CandidatePlan[] = [];
        settled.forEach((r, i) => {
          const c = candidates[i];
          if (r.status === "fulfilled") plans.push({ coupon: c, response: r.value });
          else failNotes.push(`${c.coupon_name || c.coupon_id}：${r.reason instanceof Error ? r.reason.message : "请求失败"}`);
        });
        const best = bestPlan(plans);
        if (best) {
          info = comboInfoFrom(best.response);
          items = getCombo(best.response)?.items ?? null;
          if (info && failNotes.length > 0) {
            // 重试后仍有券没算出来：给出方案，但明确提示结果可能不是最优
            info = { ...info, notes: [`另有 ${failNotes.length} 张候选券未计算成功（${failNotes[0]}），当前结果可能不是最优，可稍后重试`] };
          }
        } else {
          const notes = plans.map((p) => `${p.coupon.coupon_name || p.coupon.coupon_id}：${describeFailure(p.response)}`).concat(failNotes);
          setError(notes.length ? `所选券都没有可用方案 — ${notes[0]}` : "没有可用的凑单方案");
        }
      } else {
        const c = candidates.find((x) => x.coupon_id === effectiveChoice);
        if (!c) {
          setError("所选优惠券已失效，请重新选择");
          return;
        }
        const res = await retryOnBusy(() => calculateCombo(buildCouponRequest(selectedProducts, c.coupon_id)));
        info = comboInfoFrom(res);
        if (info) items = getCombo(res)?.items ?? null;
        else setError(`${c.coupon_name || "所选券"} 无法凑单：${describeFailure(res)}`);
      }

      if (info && items) {
        setComboResult(items, info);
        setShowModal(true);
      }
    } catch (e) {
      setError(e instanceof Error ? e.message : "凑单计算失败，请稍后重试");
    } finally {
      setCalculating(false);
    }
  };

  const handleCloseCombo = () => {
    clearCombo();
    setShowModal(false);
  };

  return (
    <>
      <div className="sticky bottom-0 z-20 mb-0 -mx-4 xl:-mx-6 px-4 xl:px-6 py-3 bg-[rgb(var(--bg-base))]/95 backdrop-blur-xl border-t border-line/10">
        <div className="flex flex-wrap items-center gap-x-4 gap-y-2">
          <div className="flex items-center gap-3 flex-1 min-w-[260px]">
            <div className="flex items-center gap-2">
              <span className="text-xs text-ink/40">已选</span>
              <span className="text-sm font-bold text-accent">{selectedProducts.length}</span>
              <span className="text-xs text-ink/40">件</span>
            </div>
            <div className="h-5 w-px bg-surface/10" />
            <div className="flex items-center gap-2">
              <span className="text-xs text-ink/40">单价合计</span>
              <span className="text-sm font-mono text-ink/70">¥{totalSelected.toFixed(4)}</span>
            </div>
            <div className="h-5 w-px bg-surface/10" />
            <div className="flex items-center gap-2">
              <span className="text-xs text-ink/40">优惠券</span>
              <select
                aria-label="选择优惠券"
                value={effectiveChoice}
                onChange={(e) => setChoice(e.target.value)}
                className="max-w-[220px] bg-surface/5 border border-line/10 rounded-md px-2 py-1 text-xs text-ink focus:outline-none focus:border-accent/50"
              >
                <option value="auto">自动选券（推荐实付最低）</option>
                {candidates.map((c) => (
                  <option key={c.coupon_id} value={c.coupon_id}>
                    {`${c.brand_name} · ${c.coupon_name || `满${c.threshold}减${c.amount}`}${
                      c.catalog_names ? `（限${c.catalog_names}）` : c.scope === "brand+catalog" ? "（限品类）" : ""
                    }`}
                  </option>
                ))}
                <option value="manual">手动门槛（估算）</option>
              </select>
            </div>
            {effectiveChoice === "manual" && (
              <div className="flex items-center gap-2">
                <span className="text-xs text-ink/40">门槛</span>
                <input
                  type="number"
                  aria-label="手动门槛"
                  value={manualThreshold}
                  onChange={(e) => setManualThreshold(Number(e.target.value) || 0)}
                  className="w-16 bg-surface/5 border border-line/10 rounded-md px-2 py-1 text-sm text-ink text-center focus:outline-none focus:border-accent/50"
                  min={0}
                />
                <span className="text-xs text-ink/40">元 · 优惠</span>
                <input
                  type="number"
                  aria-label="手动优惠金额"
                  placeholder="留空=未知"
                  value={manualAmount}
                  onChange={(e) => setManualAmount(e.target.value)}
                  className="w-24 bg-surface/5 border border-line/10 rounded-md px-2 py-1 text-sm text-ink text-center focus:outline-none focus:border-accent/50"
                  min={0}
                />
                <span className="text-xs text-ink/40">元</span>
              </div>
            )}
          </div>

          <div className="flex items-center gap-2">
            <button
              onClick={clearSelection}
              disabled={!selectedProducts.length}
              className="flex items-center gap-1 px-3 py-1.5 rounded-lg text-sm text-ink/40 hover:text-ink/70 hover:bg-surface/5 transition-all disabled:opacity-30 disabled:cursor-not-allowed"
            >
              <Trash2 className="w-4 h-4" />
              清空
            </button>

            <button
              onClick={handleCalculate}
              disabled={!selectedProducts.length || calculating}
              className="flex items-center gap-2 px-5 py-2 rounded-lg bg-gradient-to-r from-accent to-accent/60 text-white text-sm font-medium hover:shadow-lg hover:shadow-accent/25 transition-all disabled:opacity-50 disabled:cursor-not-allowed"
            >
              <Calculator className="w-4 h-4" />
              {calculating ? "计算中..." : "一键凑单"}
            </button>
          </div>
        </div>

        {error && (
          <div role="alert" className="mt-2 flex items-start gap-2 px-3 py-2 rounded-lg bg-red-500/10 border border-red-500/25">
            <AlertTriangle className="w-4 h-4 text-red-400 shrink-0 mt-0.5" />
            <p className="text-xs text-red-400/90 flex-1">{error}</p>
          </div>
        )}
      </div>

      {showModal && comboResult && comboInfo && (
        <ComboModal items={comboResult} info={comboInfo} onClose={handleCloseCombo} />
      )}
    </>
  );
}
