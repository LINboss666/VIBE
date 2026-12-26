import { useEffect, useState } from "react";
import { X, ExternalLink, FileText, Tag, Box, Truck, Loader2 } from "lucide-react";
import type { Product } from "@/types";
import ProductImage from "@/components/ProductImage";
import { useAppStore } from "@/store/useAppStore";
import { refreshProductDetail } from "@/lib/api";

export default function ProductDetailModal() {
  const { detailProduct, setDetailProduct } = useAppStore();
  // 点开商品 → 单独爬这一个商品的详情页（真实起订量 MOQ，只发 1 次请求；失败不影响展示缓存值）
  const [detail, setDetail] = useState<{ loading: boolean; moq?: number; changed?: boolean; error?: string } | null>(null);

  useEffect(() => {
    if (!detailProduct) {
      setDetail(null);
      return;
    }
    let alive = true;
    setDetail({ loading: true });
    refreshProductDetail(detailProduct.product_id)
      .then((r) => {
        if (alive) setDetail({ loading: false, moq: r.moq, changed: r.changed });
      })
      .catch((e) => {
        if (alive) setDetail({ loading: false, error: e instanceof Error ? e.message : "详情页抓取失败" });
      });
    return () => {
      alive = false;
    };
  }, [detailProduct]);

  if (!detailProduct) return null;

  const p = detailProduct;
  const moq = detail?.moq ?? p.moq;
  const images = p.image_urls && p.image_urls.length ? p.image_urls : p.image_url ? [p.image_url] : [];

  return (
    <div
      className="fixed inset-0 z-50 flex items-center justify-center p-4 bg-black/60 backdrop-blur-sm"
      onClick={() => setDetailProduct(null)}
    >
      <div
        className="w-full max-w-2xl max-h-[85vh] overflow-y-auto rounded-2xl bg-[rgb(var(--bg-base))] border border-line/10 shadow-2xl"
        onClick={(e) => e.stopPropagation()}
      >
        {/* 头部 */}
        <div className="flex items-center justify-between px-5 py-4 border-b border-line/[0.06]">
          <div className="flex items-center gap-2 min-w-0">
            <span className="text-xs text-orange-400/80 font-mono shrink-0">{p.product_id}</span>
            {p.product_type && (
              <span className="inline-flex items-center px-2 py-0.5 rounded-md bg-sky-500/10 border border-sky-500/20 text-[11px] text-sky-400">
                {p.product_type}
              </span>
            )}
          </div>
          <button
            onClick={() => setDetailProduct(null)}
            className="p-1.5 rounded-lg text-ink/40 hover:text-ink hover:bg-surface/[0.06] transition-all"
          >
            <X className="w-4 h-4" />
          </button>
        </div>

        <div className="p-5">
          <div className="flex gap-5">
            {/* 商品图集 */}
            <div className="shrink-0">
              {images.length > 0 ? (
                <div className="space-y-2">
                  <ProductImage
                    src={images[0]}
                    alt={p.product_name}
                    className="w-44 h-44 rounded-xl bg-surface/[0.02]"
                  />
                  {images.length > 1 && (
                    <div className="flex gap-1.5">
                      {images.slice(1, 4).map((url, i) => (
                        <ProductImage
                          key={i}
                          src={url}
                          alt={`${p.product_name} 图${i + 2}`}
                          className="w-12 h-12 rounded-lg bg-surface/[0.02]"
                        />
                      ))}
                    </div>
                  )}
                </div>
              ) : (
                <div className="w-44 h-44 rounded-xl bg-surface/[0.02] border border-line/[0.06]" />
              )}
            </div>

            {/* 基本信息 */}
            <div className="flex-1 min-w-0">
              <h3 className="text-lg font-semibold text-ink leading-snug">
                {p.product_name}
              </h3>
              {p.param_text && (
                <p className="mt-1 inline-flex items-center rounded-md bg-cyan-500/10 border border-cyan-500/20 px-2 py-0.5 text-sm font-medium text-cyan-300">
                  {p.param_text}
                </p>
              )}
              <p className="text-xs text-ink/30 mt-1">品牌：{p.brand_name || "-"}</p>
              {p.specs && <p className="text-xs text-ink/30 mt-0.5">封装：{p.specs}</p>}

              <div className="mt-4 flex items-baseline gap-2">
                <span className="text-2xl font-bold text-orange-400 font-mono">
                  ¥{p.price.toFixed(4)}
                </span>
                <span className="text-xs text-ink/30">单价</span>
              </div>
              <div className="mt-1.5 flex items-baseline gap-2">
                <span className="text-base font-semibold text-ink/60 font-mono">
                  ¥{(p.price * moq).toFixed(4)}
                </span>
                <span className="text-xs text-ink/30">
                  起购价（单价 × MOQ {moq}）
                </span>
              </div>
              <div className="mt-1.5 text-[11px] text-ink/40 flex items-center gap-1">
                {detail?.loading && (
                  <>
                    <Loader2 className="w-3 h-3 animate-spin text-orange-400" />
                    正在单独抓取该商品详情页（真实起订量）...
                  </>
                )}
                {detail && !detail.loading && !detail.error && (
                  detail.changed ? (
                    <span className="text-emerald-400/80">已从详情页更新起订量：MOQ {detail.moq}</span>
                  ) : (
                    <span>详情页起订量：MOQ {detail.moq}（与缓存一致）</span>
                  )
                )}
                {detail && !detail.loading && detail.error && (
                  <span className="text-amber-400/70">详情页未取到（{detail.error}），展示的是缓存值</span>
                )}
              </div>

              <div className="mt-3 flex flex-wrap gap-2">
                <span className="inline-flex items-center gap-1 px-2 py-1 rounded-md bg-surface/[0.04] border border-line/[0.08] text-xs text-ink/60">
                  <Box className="w-3 h-3 text-ink/30" /> MOQ {moq}
                </span>
                <span
                  className={`inline-flex items-center gap-1 px-2 py-1 rounded-md border text-xs ${
                    p.stock_status === "in_stock"
                      ? "bg-emerald-500/10 border-emerald-500/20 text-emerald-400"
                      : p.stock_status === "low_stock"
                        ? "bg-amber-500/10 border-amber-500/20 text-amber-400"
                        : "bg-red-500/10 border-red-500/20 text-red-400"
                  }`}
                >
                  <Truck className="w-3 h-3" />
                  {p.stock_status === "in_stock"
                    ? "有货"
                    : p.stock_status === "low_stock"
                      ? "少量"
                      : "无货"}
                  {p.stock > 0 && <span>({p.stock})</span>}
                </span>
              </div>

              {/* 操作按钮 */}
              <div className="mt-4 flex gap-2">
                {p.datasheet_url && (
                  <a
                    href={p.datasheet_url}
                    target="_blank"
                    rel="noopener noreferrer"
                    className="inline-flex items-center gap-1.5 px-3 py-2 rounded-lg bg-sky-500/15 border border-sky-500/30 text-sky-400 hover:bg-sky-500/25 text-sm transition-all"
                  >
                    <FileText className="w-4 h-4" />
                    查看数据手册
                  </a>
                )}
                <a
                  href={p.product_url}
                  target="_blank"
                  rel="noopener noreferrer"
                  className="inline-flex items-center gap-1.5 px-3 py-2 rounded-lg bg-surface/[0.05] border border-line/10 text-ink/70 hover:text-ink hover:border-line/25 text-sm transition-all"
                >
                  <ExternalLink className="w-4 h-4" />
                  商城原页
                </a>
              </div>
            </div>
          </div>

          {/* 阶梯价 */}
          {p.price_tiers && p.price_tiers.length > 1 && (
            <div className="mt-5">
              <h4 className="flex items-center gap-1.5 text-xs font-medium text-ink/40 mb-2">
                <Tag className="w-3.5 h-3.5" /> 阶梯价
              </h4>
              <div className="flex flex-wrap gap-2">
                {p.price_tiers.map((t, i) => (
                  <div
                    key={i}
                    className="px-3 py-1.5 rounded-lg bg-surface/[0.03] border border-line/[0.08]"
                  >
                    <span className="text-xs text-ink/40">{t.start}个起</span>
                    <span className="ml-2 text-sm text-orange-400 font-mono font-medium">
                      ¥{t.price.toFixed(4)}
                    </span>
                  </div>
                ))}
              </div>
            </div>
          )}

          {/* 简介 */}
          {p.description && (
            <div className="mt-5">
              <h4 className="flex items-center gap-1.5 text-xs font-medium text-ink/40 mb-2">
                <Tag className="w-3.5 h-3.5" /> 产品简介
              </h4>
              <div className="rounded-xl bg-surface/[0.03] border border-line/[0.08] p-3 text-sm text-ink/70 leading-relaxed">
                {p.description}
              </div>
            </div>
          )}
        </div>
      </div>
    </div>
  );
}
