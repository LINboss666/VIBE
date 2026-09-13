import { useState } from "react";
import { Calculator, Trash2 } from "lucide-react";
import { useAppStore } from "@/store/useAppStore";
import { calculateCombo } from "@/lib/api";
import ComboModal from "@/components/ComboModal";

export default function ComboBar() {
  const {
    selectedProducts,
    clearSelection,
    setComboResult,
    comboResult,
    comboTotal,
    comboSaved,
    clearCombo,
  } = useAppStore();

  const [threshold, setThreshold] = useState(16);
  const [calculating, setCalculating] = useState(false);
  const [showModal, setShowModal] = useState(false);

  const totalSelected = selectedProducts.reduce(
    (sum, p) => sum + p.price,
    0
  );

  const handleCalculate = async () => {
    if (!selectedProducts.length) return;
    setCalculating(true);
    try {
      const req = {
        products: selectedProducts.map((p) => ({
          product_id: p.product_id,
          price: p.price,
          moq: p.moq,
          stock: p.stock,
          product_url: p.product_url,
        })),
        threshold,
        coupon_amount: threshold > 16 ? threshold - 1 : 15,
      };
      const res = await calculateCombo(req);
      const combo = res.combinations[res.best_combination];
      if (combo) {
        setComboResult(combo.items, combo.total_price, combo.saved_amount);
        setShowModal(true);
      }
    } catch {
      // fallback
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
      <div className="sticky bottom-0 z-20 mb-0 -mx-4 xl:-mx-6 px-4 xl:px-6 py-3 bg-[rgb(var(--bg-base))]/95 backdrop-blur-xl border-t border-line/10 flex items-center gap-4">
        <div className="flex items-center gap-3 flex-1">
          <div className="flex items-center gap-2">
            <span className="text-xs text-ink/40">已选</span>
            <span className="text-sm font-bold text-accent">
              {selectedProducts.length}
            </span>
            <span className="text-xs text-ink/40">件</span>
          </div>

          <div className="h-5 w-px bg-surface/10" />

          <div className="flex items-center gap-2">
            <span className="text-xs text-ink/40">单价合计</span>
            <span className="text-sm font-mono text-ink/70">
              ¥{totalSelected.toFixed(4)}
            </span>
          </div>

          <div className="h-5 w-px bg-surface/10" />

          <div className="flex items-center gap-2">
            <span className="text-xs text-ink/40">门槛</span>
            <input
              type="number"
              value={threshold}
              onChange={(e) => setThreshold(Number(e.target.value) || 0)}
              className="w-16 bg-surface/5 border border-line/10 rounded-md px-2 py-1 text-sm text-ink text-center focus:outline-none focus:border-accent/50"
              min={0}
            />
            <span className="text-xs text-ink/40">元</span>
          </div>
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

      {showModal && comboResult && (
        <ComboModal
          items={comboResult}
          total={comboTotal}
          saved={comboSaved}
          threshold={threshold}
          onClose={handleCloseCombo}
        />
      )}
    </>
  );
}
