import { useEffect, useState } from "react";
import { Ticket, Layers, Users } from "lucide-react";
import { fetchCoupons } from "@/lib/api";
import type { CouponsResponse } from "@/types";

export default function CouponStats() {
  const [data, setData] = useState<CouponsResponse | null>(null);

  useEffect(() => {
    fetchCoupons()
      .then(setData)
      .catch(() => setData(null));
  }, []);

  if (!data || data.total_count === 0) return null;

  const { total_count, sample_partition, partitions, pages_scanned } = data;

  return (
    <div className="mb-4 rounded-xl border border-line/[0.06] bg-surface/[0.02] p-3 space-y-2">
      <div className="flex items-center gap-2 flex-wrap">
        <span className="inline-flex items-center gap-1.5 px-2.5 py-1 rounded-md bg-orange-500/15 border border-orange-500/20 text-orange-400 text-xs font-medium">
          <Ticket className="w-3.5 h-3.5" />
          优惠券总数 {total_count}
        </span>
        {sample_partition && sample_partition.count > 0 && (
          <span className="inline-flex items-center gap-1.5 px-2.5 py-1 rounded-md bg-emerald-500/10 border border-emerald-500/20 text-emerald-400 text-xs font-medium">
            <Ticket className="w-3.5 h-3.5" />
            {sample_partition.name} {sample_partition.count} 张
          </span>
        )}
        {sample_partition && sample_partition.brand_count > 0 && (
          <span className="inline-flex items-center gap-1.5 px-2.5 py-1 rounded-md bg-sky-500/10 border border-sky-500/20 text-sky-400 text-xs font-medium">
            <Users className="w-3.5 h-3.5" />
            {sample_partition.brand_count} 个品牌
          </span>
        )}
        <span className="inline-flex items-center gap-1.5 px-2.5 py-1 rounded-md bg-surface/5 border border-line/10 text-ink/50 text-xs">
          <Layers className="w-3.5 h-3.5" />
          扫描 {pages_scanned} 页
        </span>
      </div>

      {partitions.length > 1 && (
        <div className="flex items-center gap-2 flex-wrap">
          <span className="text-xs text-ink/40">各分区分布：</span>
          {partitions.map((p) => (
            <span
              key={p.code}
              className="text-xs text-ink/50 bg-surface/[0.03] border border-line/[0.06] rounded px-2 py-0.5"
            >
              {p.name} <span className="text-orange-400/80 font-mono">{p.count}</span>
            </span>
          ))}
        </div>
      )}
    </div>
  );
}
