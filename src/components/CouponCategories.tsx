import { useMemo, useState } from "react";
import { ChevronDown, ChevronUp, Ticket } from "lucide-react";
import { useAppStore } from "@/store/useAppStore";
import BrandCard from "@/components/BrandCard";
import RecommendedBrands from "@/components/RecommendedBrands";
import type { BrandCoupon } from "@/types";

interface CategoryDef {
  id: string;
  title: string;
  subtitle: string;
  match: (b: BrandCoupon) => boolean;
  badge: string;
  titleBar: string;
}

const CATEGORIES: CategoryDef[] = [
  {
    id: "hot16",
    title: "满16减15 专区",
    subtitle: "热门样品券",
    match: (b) => b.coupon_threshold === 16 && b.coupon_amount === 15,
    badge: "bg-orange-500/15 border-orange-500/25 text-orange-400",
    titleBar: "border-l-orange-500",
  },
  {
    id: "other",
    title: "更多优惠",
    subtitle: "其他面额",
    match: (b) =>
      !(b.coupon_threshold >= 100) &&
      !(b.coupon_threshold === 16 && b.coupon_amount === 15),
    badge: "bg-emerald-500/10 border-emerald-500/25 text-emerald-400",
    titleBar: "border-l-emerald-500",
  },
  {
    id: "big",
    title: "大额优惠券专区",
    subtitle: "满100元及以上",
    match: (b) => b.coupon_threshold >= 100,
    badge: "bg-purple-500/15 border-purple-500/25 text-purple-400",
    titleBar: "border-l-purple-500",
  },
];

const COLLAPSED_LIMIT = 8;

function CategorySection({
  cat,
  brands,
  selectedBrandId,
  setSelectedBrand,
}: {
  cat: CategoryDef;
  brands: BrandCoupon[];
  selectedBrandId: string | null;
  setSelectedBrand: (id: string | null) => void;
}) {
  const [expanded, setExpanded] = useState(false);
  if (!brands.length) return null;

  const visible = expanded ? brands : brands.slice(0, COLLAPSED_LIMIT);
  const remaining = brands.length - visible.length;

  return (
    <div className="mb-6">
      <div
        className={`flex items-center justify-between mb-3 border-l-2 pl-3 ${cat.titleBar}`}
      >
        <div>
          <h3 className="text-sm font-semibold text-ink">{cat.title}</h3>
          <p className="text-xs text-ink/30 mt-0.5">
            {cat.subtitle} · {brands.length} 个品牌
          </p>
        </div>
        <span
          className={`inline-flex items-center gap-1 px-2 py-0.5 rounded-md border text-xs font-medium ${cat.badge}`}
        >
          <Ticket className="w-3 h-3" />
          {brands.length}
        </span>
      </div>

      <div className="grid grid-cols-2 gap-2 xl:gap-3">
        {visible.map((brand) => (
          <BrandCard
            key={brand.brand_id}
            brand={brand}
            isSelected={selectedBrandId === brand.brand_id}
            onClick={() =>
              setSelectedBrand(
                selectedBrandId === brand.brand_id ? null : brand.brand_id
              )
            }
          />
        ))}
      </div>

      {/* 动态跟随收起栏：sticky bottom 使按钮在未滚至底部时固定显示在可视区底部，
          滚动到内容最底部时自然停留在原位跟随内容，始终保持在用户视野范围内 */}
      {(remaining > 0 || expanded) && (
        <div
          className={`sticky bottom-0 mt-2 -mx-1 px-1 pt-3 pb-1 transition-all duration-300 ${
            expanded
              ? "bg-gradient-to-t from-[rgb(var(--bg-base))] via-[rgb(var(--bg-base)/0.92)] to-transparent backdrop-blur-sm"
              : ""
          }`}
        >
          <button
            onClick={() => setExpanded((v) => !v)}
            className="w-full flex items-center justify-center gap-1.5 py-2 rounded-lg bg-[rgb(var(--surface-rgb)/0.05)] border border-[rgb(var(--line-rgb)/0.08)] text-[rgb(var(--ink-rgb)/0.55)] hover:bg-[rgb(var(--surface-rgb)/0.09)] hover:text-[rgb(var(--ink-rgb)/0.85)] hover:border-[rgb(var(--line-rgb)/0.18)] transition-all text-xs"
          >
            {expanded ? (
              <>
                <ChevronUp className="w-3.5 h-3.5" /> 收起
              </>
            ) : (
              <>
                <ChevronDown className="w-3.5 h-3.5" /> 查看全部（{remaining} 个）
              </>
            )}
          </button>
        </div>
      )}
    </div>
  );
}

export default function CouponCategories() {
  const { brands, selectedBrandId, setSelectedBrand, searchQuery, loading } =
    useAppStore();

  const grouped = useMemo(() => {
    const filtered = searchQuery
      ? brands.filter((b: BrandCoupon) =>
          b.brand_name.toLowerCase().includes(searchQuery.toLowerCase())
        )
      : brands;
    return CATEGORIES.map((cat) => ({
      cat,
      brands: filtered.filter(cat.match),
    }));
  }, [brands, searchQuery]);

  if (loading) {
    return (
      <div className="space-y-4">
        {Array.from({ length: 3 }).map((_, i) => (
          <div key={i} className="space-y-2">
            <div className="h-5 w-40 rounded bg-surface/[0.03] animate-pulse" />
            <div className="grid grid-cols-2 gap-2 xl:gap-3">
              {Array.from({ length: 4 }).map((_, j) => (
                <div
                  key={j}
                  className="h-24 rounded-xl bg-surface/[0.03] border border-line/[0.06] animate-pulse"
                />
              ))}
            </div>
          </div>
        ))}
      </div>
    );
  }

  const total = grouped.reduce((n, g) => n + g.brands.length, 0);
  if (!total) {
    return (
      <div className="text-center py-16">
        <p className="text-ink/30 text-sm">
          {searchQuery ? "未找到匹配品牌" : "暂无品牌数据，请刷新重试"}
        </p>
      </div>
    );
  }

  return (
    <div>
      {/* 推荐品牌：置顶展示，用户优先看到优质品牌 */}
      <RecommendedBrands
        selectedBrandId={selectedBrandId}
        onSelect={(id) =>
          setSelectedBrand(selectedBrandId === id ? null : id)
        }
      />
      {grouped.map(({ cat, brands: g }) => (
        <CategorySection
          key={cat.id}
          cat={cat}
          brands={g}
          selectedBrandId={selectedBrandId}
          setSelectedBrand={setSelectedBrand}
        />
      ))}
    </div>
  );
}
