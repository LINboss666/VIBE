import { useEffect, useState } from "react";
import { Award, Loader2, ChevronDown, ChevronUp } from "lucide-react";
import { fetchRecommendedBrands } from "@/lib/api";
import type { RecommendedBrand } from "@/types";
import BrandLogo from "@/components/BrandLogo";

interface Props {
  selectedBrandId: string | null;
  onSelect: (brandId: string) => void;
}

const RANK_STYLES = [
  "bg-gradient-to-br from-amber-400 to-accent text-white", // 1
  "bg-gradient-to-br from-slate-300 to-slate-400 text-slate-900", // 2
  "bg-gradient-to-br from-amber-700 to-accent text-white", // 3
  "bg-surface/[0.08] text-ink/50", // 4+
];

function scoreColor(score: number) {
  if (score >= 80) return "text-amber-400";
  if (score >= 60) return "text-accent";
  return "text-ink/50";
}

function scoreBar(score: number) {
  if (score >= 80) return "bg-gradient-to-r from-amber-400 to-accent";
  if (score >= 60) return "bg-gradient-to-r from-accent to-accent/60";
  return "bg-surface/20";
}

export default function RecommendedBrands({ selectedBrandId, onSelect }: Props) {
  const [data, setData] = useState<RecommendedBrand[] | null>(null);
  const [loading, setLoading] = useState(true);
  const [expanded, setExpanded] = useState(false);

  useEffect(() => {
    let alive = true;
    fetchRecommendedBrands()
      .then((res) => {
        if (alive) setData(res.recommended ?? []);
      })
      .catch(() => {
        if (alive) setData([]);
      })
      .finally(() => {
        if (alive) setLoading(false);
      });
    return () => {
      alive = false;
    };
  }, []);

  if (loading) {
    return (
      <div className="mb-6 rounded-xl border border-line/[0.06] bg-surface/[0.02] p-4">
        <div className="flex items-center gap-2 text-sm font-semibold text-ink mb-3">
          <Award className="w-4 h-4 text-amber-400" />
          品牌推荐
        </div>
        <div className="flex items-center gap-2 text-xs text-ink/40">
          <Loader2 className="w-3.5 h-3.5 animate-spin text-orange-400" />
          正在分析品牌数据（约 1-2 分钟）...
        </div>
      </div>
    );
  }

  if (!data || !data.length) return null;

  const visible = expanded ? data : data.slice(0, 5);
  const remaining = data.length - visible.length;

  return (
    <div className="mb-6 rounded-xl border border-amber-500/15 bg-gradient-to-b from-amber-500/[0.05] to-transparent p-4">
      <div className="flex items-center justify-between mb-3">
        <h3 className="flex items-center gap-2 text-sm font-semibold text-ink">
          <Award className="w-4 h-4 text-amber-400" />
          品牌推荐
          <span className="text-[10px] text-ink/25 font-normal">
            综合评分 Top{data.length}
          </span>
        </h3>
      </div>

      <div className="grid grid-cols-2 gap-2">
        {visible.map((b, i) => (
          <button
            key={b.brand_id}
            onClick={() => onSelect(b.brand_id)}
            className={`group flex items-center gap-3 w-full p-2.5 rounded-lg border transition-all text-left
              ${
                selectedBrandId === b.brand_id
                  ? "bg-amber-500/10 border-amber-500/40"
                  : "bg-surface/[0.02] border-line/[0.05] hover:bg-surface/[0.05] hover:border-line/15"
              }`}
          >
            {/* 排名徽章 */}
            <div
              className={`w-6 h-6 rounded-md flex items-center justify-center text-[11px] font-bold shrink-0 ${
                RANK_STYLES[i] ?? RANK_STYLES[3]
              }`}
            >
              {i + 1}
            </div>
            <BrandLogo brandName={b.brand_name} logoUrl={b.brand_logo} size="sm" />
            <div className="flex-1 min-w-0">
              <div className="flex items-center justify-between gap-2">
                <span className="text-sm text-ink/90 font-medium truncate">
                  {b.brand_name}
                </span>
                <span className={`text-sm font-mono font-bold ${scoreColor(b.score)}`}>
                  {b.score}
                </span>
              </div>
              <div className="mt-1.5 h-1 rounded-full bg-surface/[0.06] overflow-hidden">
                <div
                  className={`h-full rounded-full ${scoreBar(b.score)}`}
                  style={{ width: `${Math.min(100, b.score)}%` }}
                />
              </div>
              <div className="mt-1.5 flex flex-wrap gap-1">
                {b.strengths.slice(0, 2).map((s) => (
                  <span
                    key={s}
                    className="px-1.5 py-0.5 rounded bg-amber-500/10 border border-amber-500/20 text-[10px] text-amber-400/90"
                  >
                    {s}
                  </span>
                ))}
                <span className="px-1.5 py-0.5 rounded bg-surface/[0.04] border border-line/[0.08] text-[10px] text-ink/35">
                  满{b.coupon_threshold}减{b.coupon_amount}
                </span>
              </div>
            </div>
          </button>
        ))}
      </div>

      {remaining > 0 || expanded ? (
        <button
          onClick={() => setExpanded((v) => !v)}
          className="w-full mt-2 flex items-center justify-center gap-1.5 py-1.5 rounded-lg bg-surface/[0.03] border border-line/[0.06] text-ink/40 hover:text-ink/70 hover:border-line/15 transition-all text-xs"
        >
          {expanded ? (
            <>
              <ChevronUp className="w-3.5 h-3.5" /> 收起
            </>
          ) : (
            <>
              <ChevronDown className="w-3.5 h-3.5" /> 展开更多（{remaining} 个）
            </>
          )}
        </button>
      ) : null}
    </div>
  );
}
