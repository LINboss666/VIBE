import { Tag, ChevronRight } from "lucide-react";
import type { BrandCoupon } from "@/types";
import BrandLogo from "@/components/BrandLogo";
import { useAppStore } from "@/store/useAppStore";

interface Props {
  brand: BrandCoupon;
  isSelected: boolean;
  onClick: () => void;
}

const MAX_TYPES = 4;

export default function BrandCard({ brand, isSelected, onClick }: Props) {
  const brandTypes = useAppStore((s) => s.brandTypes[brand.brand_id]);
  const types = brandTypes ?? [];
  return (
    <button
      onClick={onClick}
      title={brand.brand_name}
      className={`group relative w-full text-left p-3 rounded-xl border transition-all duration-300
        ${
          isSelected
            ? "bg-orange-500/10 border-orange-500/40 shadow-lg shadow-orange-500/10"
            : "bg-surface/[0.03] border-line/[0.06] hover:bg-surface/[0.06] hover:border-line/15"
        }`}
    >
      <div className="flex items-start gap-2.5">
        <BrandLogo
          brandName={brand.brand_name}
          logoUrl={brand.brand_logo}
          selected={isSelected}
        />
        <div className="flex-1 min-w-0">
          <div className="flex items-center justify-between gap-1">
            <h3 className="font-semibold text-ink text-[13px] truncate">
              {brand.brand_name}
            </h3>
            <ChevronRight
              className={`w-3.5 h-3.5 shrink-0 transition-transform duration-300
                ${isSelected ? "rotate-90 text-orange-400" : "text-ink/20"}`}
            />
          </div>
          <div className="flex items-center gap-1.5 mt-1">
            <span className="inline-flex items-center gap-1 px-1.5 py-0.5 rounded-md bg-orange-500/15 border border-orange-500/20 text-[11px] text-orange-400 font-medium">
              <Tag className="w-3 h-3" />
              满{brand.coupon_threshold}减{brand.coupon_amount}
            </span>
            {brand.product_count > 0 && (
              <span className="text-[11px] text-ink/30">
                {brand.product_count}件
              </span>
            )}
          </div>
          {/* 类型分布标签：品牌 → 商品类型层级关联 */}
          {types.length > 0 && (
            <div className="flex flex-wrap gap-1 mt-1">
              {types.slice(0, MAX_TYPES).map((t) => (
                <span
                  key={t.type}
                  title={`${t.type}：${t.count} 件`}
                  className="inline-flex items-center gap-1 px-1.5 py-0.5 rounded-md bg-accent/10 border border-accent/20 text-[10px] text-accent/90"
                >
                  {t.type}
                  <span className="text-accent/50">{t.count}</span>
                </span>
              ))}
              {types.length > MAX_TYPES && (
                <span className="inline-flex items-center px-1.5 py-0.5 rounded-md bg-surface/[0.04] border border-line/[0.08] text-[10px] text-ink/35">
                  +{types.length - MAX_TYPES}
                </span>
              )}
            </div>
          )}
        </div>
      </div>

      {isSelected && (
        <div className="absolute inset-0 rounded-xl ring-1 ring-inset ring-orange-500/20 pointer-events-none" />
      )}
    </button>
  );
}
