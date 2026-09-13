import { useState } from "react";
import { X, Copy, Check, ExternalLink, Sparkles } from "lucide-react";
import type { ComboItem } from "@/types";

interface Props {
  items: ComboItem[];
  total: number;
  saved: number;
  threshold: number;
  onClose: () => void;
}

export default function ComboModal({ items, total, saved, threshold, onClose }: Props) {
  const [copied, setCopied] = useState(false);

  const handleCopy = () => {
    const lines = items.map(
      (item) =>
        `${item.product_id} ${item.product_name} x${item.quantity}  ¥${item.subtotal.toFixed(2)}`
    );
    lines.push(`---`);
    lines.push(`总价: ¥${total.toFixed(2)} | 门槛: ¥${threshold} | 节省: ¥${(total - threshold).toFixed(2)}`);
    navigator.clipboard.writeText(lines.join("\n"));
    setCopied(true);
    setTimeout(() => setCopied(false), 2000);
  };

  const actualPay = total - saved;

  return (
    <div className="fixed inset-0 z-50 flex items-center justify-center p-4">
      <div className="absolute inset-0 bg-black/60 backdrop-blur-sm" onClick={onClose} />
      <div className="relative bg-[rgb(var(--bg-base))] border border-line/10 rounded-2xl shadow-2xl w-full max-w-lg max-h-[80vh] overflow-hidden flex flex-col">
        {/* Header */}
        <div className="flex items-center justify-between p-5 border-b border-line/[0.06]">
          <div className="flex items-center gap-2">
            <Sparkles className="w-5 h-5 text-orange-400" />
            <h3 className="text-lg font-bold text-ink">凑单结果</h3>
          </div>
          <button
            onClick={onClose}
            className="w-8 h-8 rounded-lg flex items-center justify-center text-ink/40 hover:text-ink hover:bg-surface/10 transition-all"
          >
            <X className="w-5 h-5" />
          </button>
        </div>

        {/* Summary */}
        <div className="px-5 py-4 grid grid-cols-3 gap-3">
          <div className="bg-surface/[0.03] border border-line/[0.06] rounded-xl p-3 text-center">
            <p className="text-xs text-ink/40 mb-1">组合总价</p>
            <p className="text-lg font-bold text-orange-400 font-mono">
              ¥{total.toFixed(2)}
            </p>
          </div>
          <div className="bg-surface/[0.03] border border-line/[0.06] rounded-xl p-3 text-center">
            <p className="text-xs text-ink/40 mb-1">门槛金额</p>
            <p className="text-lg font-bold text-ink/70 font-mono">
              ¥{threshold.toFixed(0)}
            </p>
          </div>
          <div className="bg-emerald-500/5 border border-emerald-500/10 rounded-xl p-3 text-center">
            <p className="text-xs text-ink/40 mb-1">实际支付</p>
            <p className="text-lg font-bold text-emerald-400 font-mono">
              ¥{actualPay.toFixed(2)}
            </p>
          </div>
        </div>

        {/* Items */}
        <div className="flex-1 overflow-y-auto px-5 pb-2">
          <div className="rounded-xl border border-line/[0.06] bg-surface/[0.02] overflow-hidden">
            <table className="w-full">
              <thead>
                <tr className="border-b border-line/[0.04] bg-surface/[0.03]">
                  <th className="py-2.5 px-3 text-left text-xs font-medium text-ink/30">商品编号</th>
                  <th className="py-2.5 px-3 text-left text-xs font-medium text-ink/30">名称</th>
                  <th className="py-2.5 px-3 text-center text-xs font-medium text-ink/30 w-16">数量</th>
                  <th className="py-2.5 px-3 text-right text-xs font-medium text-ink/30 w-24">小计</th>
                </tr>
              </thead>
              <tbody>
                {items.map((item, i) => (
                  <tr key={i} className="border-b border-line/[0.03] last:border-0">
                    <td className="py-2.5 px-3">
                      <a
                        href={item.product_url || `https://item.szlcsc.com/${item.product_id}.html`}
                        target="_blank"
                        rel="noopener noreferrer"
                        className="text-xs text-orange-400/80 font-mono hover:text-orange-400 inline-flex items-center gap-1"
                      >
                        {item.product_id}
                        <ExternalLink className="w-3 h-3" />
                      </a>
                    </td>
                    <td className="py-2.5 px-3">
                      <span className="text-sm text-ink/80 line-clamp-1">
                        {item.product_name}
                      </span>
                    </td>
                    <td className="py-2.5 px-3 text-center">
                      <span className="text-sm text-ink/60 font-mono">
                        x{item.quantity}
                      </span>
                    </td>
                    <td className="py-2.5 px-3 text-right">
                      <span className="text-sm text-orange-400 font-mono">
                        ¥{item.subtotal.toFixed(2)}
                      </span>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </div>

        {/* Footer */}
        <div className="p-5 border-t border-line/[0.06] flex gap-3">
          <button
            onClick={handleCopy}
            className={`flex-1 flex items-center justify-center gap-2 py-2.5 rounded-xl border text-sm font-medium transition-all
              ${
                copied
                  ? "bg-emerald-500/10 border-emerald-500/30 text-emerald-400"
                  : "border-line/10 text-ink/60 hover:bg-surface/5 hover:text-ink"
              }`}
          >
            {copied ? (
              <>
                <Check className="w-4 h-4" />
                已复制
              </>
            ) : (
              <>
                <Copy className="w-4 h-4" />
                复制清单
              </>
            )}
          </button>
          <button
            onClick={onClose}
            className="flex-1 py-2.5 rounded-xl bg-gradient-to-r from-accent to-accent/60 text-white text-sm font-medium hover:shadow-lg hover:shadow-accent/25 transition-all"
          >
            关闭
          </button>
        </div>
      </div>
    </div>
  );
}
