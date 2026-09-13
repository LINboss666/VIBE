import { Check, ExternalLink, FileText, Info } from "lucide-react";
import type { Product } from "@/types";
import ProductImage from "@/components/ProductImage";

interface Props {
  product: Product;
  /** 提供 onToggle 时显示选择框列（品牌列表页场景） */
  isSelected?: boolean;
  onToggle?: () => void;
  onOpenDetail: (product: Product) => void;
  /** 搜索场景：显示品牌列 */
  showBrand?: boolean;
  /** 搜索场景：类型列改为展示"粗分类 / 细分类"路径（替代单纯类型徽章） */
  showCategoryPath?: boolean;
}

export default function ProductRow({
  product,
  isSelected = false,
  onToggle,
  onOpenDetail,
  showBrand = false,
  showCategoryPath = false,
}: Props) {
  const stockColor =
    product.stock_status === "in_stock"
      ? "text-emerald-400"
      : product.stock_status === "low_stock"
        ? "text-amber-400"
        : "text-red-400";

  const stockBg =
    product.stock_status === "in_stock"
      ? "bg-emerald-500/10 border-emerald-500/20"
      : product.stock_status === "low_stock"
        ? "bg-amber-500/10 border-amber-500/20"
        : "bg-red-500/10 border-red-500/20";

  const stockLabel =
    product.stock_status === "in_stock"
      ? "有货"
      : product.stock_status === "low_stock"
        ? "少量"
        : "无货";

  return (
    <tr
      className={`group border-b border-line/[0.04] transition-colors cursor-pointer
        ${isSelected ? "bg-orange-500/[0.06]" : "hover:bg-surface/[0.02]"}`}
      onClick={() => onOpenDetail(product)}
    >
      {onToggle && (
        <td className="py-3 px-3 w-12" onClick={(e) => e.stopPropagation()}>
          <button
            onClick={onToggle}
            className={`w-5 h-5 rounded border-2 flex items-center justify-center transition-all
              ${
                isSelected
                  ? "bg-orange-500 border-orange-500"
                  : "border-line/20 group-hover:border-line/40"
              }`}
          >
            {isSelected && <Check className="w-3 h-3 text-ink" />}
          </button>
        </td>
      )}
      <td className="py-3 px-2 w-14">
        <ProductImage
          src={product.image_url}
          alt={product.product_name}
          className="w-12 h-12 rounded-lg"
        />
      </td>
      <td className="py-3 px-2">
        <span className="text-xs text-orange-400/80 font-mono">
          {product.product_id}
        </span>
      </td>
      <td className="py-3 px-2 max-w-[260px]">
        <a
          href={product.product_url}
          target="_blank"
          rel="noopener noreferrer"
          onClick={(e) => e.stopPropagation()}
          className="text-sm text-ink/90 hover:text-orange-400 transition-colors line-clamp-2 inline-flex items-center gap-1 group/link"
        >
          {product.product_name}
          <ExternalLink className="w-3 h-3 opacity-0 group-hover/link:opacity-100 transition-opacity shrink-0" />
        </a>
        {/* 关键参数：显著位置直接展示（如 "10uF ±10% 50V"），无需进入详情页 */}
        {product.param_text && (
          <p className="mt-1 inline-flex items-center rounded-md bg-cyan-500/10 border border-cyan-500/20 px-2 py-0.5 text-xs font-medium text-cyan-300">
            {product.param_text}
          </p>
        )}
        {product.param_map &&
          Object.keys(product.param_map).length > 0 && (
            <div className="mt-1 flex flex-wrap gap-1">
              {Object.entries(product.param_map)
                .slice(0, 3)
                .map(([k, v]) => (
                  <span
                    key={k}
                    className="inline-flex items-center px-1.5 py-0.5 rounded bg-surface/[0.04] border border-line/[0.08] text-[10px] text-ink/40"
                  >
                    {k} {v}
                  </span>
                ))}
            </div>
          )}
        {product.specs && (
          <p className="text-xs text-ink/30 mt-0.5">{product.specs}</p>
        )}
      </td>
      {showBrand && (
        <td className="py-3 px-2 whitespace-nowrap">
          <span className="text-xs text-ink/60">{product.brand_name}</span>
        </td>
      )}
      <td className="py-3 px-2">
        {showCategoryPath ? (
          <div className="flex items-center gap-1.5 text-[11px]">
            <span className="px-1.5 py-0.5 rounded bg-ink/[0.06] text-ink/40">
              {product.group || "其他"}
            </span>
            <span className="text-ink/20">/</span>
            <span className="px-1.5 py-0.5 rounded bg-sky-500/10 border border-sky-500/20 text-sky-400">
              {product.product_type || "其他"}
            </span>
          </div>
        ) : product.product_type ? (
          <span className="inline-flex items-center px-2 py-0.5 rounded-md bg-sky-500/10 border border-sky-500/20 text-[11px] text-sky-400 whitespace-nowrap">
            {product.product_type}
          </span>
        ) : (
          <span className="text-xs text-ink/20">-</span>
        )}
      </td>
      <td className="py-3 px-2 text-right">
        <span className="text-sm font-bold text-orange-400 font-mono">
          ¥{product.price.toFixed(4)}
        </span>
      </td>
      <td className="py-3 px-2 text-right">
        <span
          className="text-sm text-ink/55 font-mono"
          title="起购价 = 单价 × MOQ（最小起订量）"
        >
          ¥{(product.price * product.moq).toFixed(4)}
        </span>
      </td>
      <td className="py-3 px-2 text-center">
        <span
          className={`inline-flex items-center px-2 py-0.5 rounded-md text-xs border ${stockBg} ${stockColor}`}
        >
          {stockLabel}
          {product.stock > 0 && (
            <span className="ml-1 opacity-60">
              ({product.stock >= 1000 ? `${(product.stock / 1000).toFixed(0)}k` : product.stock})
            </span>
          )}
        </span>
      </td>
      <td className="py-3 px-2 text-center">
        <span className="text-sm text-ink/50 font-mono">{product.moq}</span>
        {product.min_buy_number && product.min_buy_number > product.moq ? (
          <span className="block text-[10px] text-orange-400/60 mt-0.5">
            起订 {product.min_buy_number}
          </span>
        ) : null}
        {product.encapsulation_number ? (
          <span className="block text-[10px] text-ink/25 mt-0.5">
            整盘 {product.encapsulation_number}
            {product.encapsulation_unit || ""}
          </span>
        ) : null}
        {product.price_tiers && product.price_tiers.length > 1 ? (
          <span className="block text-[10px] text-sky-400/50 mt-0.5">
            {product.price_tiers[1].start}个起 ¥
            {product.price_tiers[1].price.toFixed(2)}
          </span>
        ) : null}
      </td>
      <td
        className="py-3 px-2"
        onClick={(e) => e.stopPropagation()}
      >
        <div className="flex items-center gap-1.5 justify-center">
          {product.datasheet_url ? (
            <a
              href={product.datasheet_url}
              target="_blank"
              rel="noopener noreferrer"
              title="查看数据手册"
              className="p-1.5 rounded-md bg-surface/[0.04] border border-line/[0.08] text-ink/50 hover:text-sky-400 hover:border-sky-500/40 transition-all"
            >
              <FileText className="w-3.5 h-3.5" />
            </a>
          ) : (
            <span className="p-1.5 rounded-md text-ink/10" title="暂无数据手册">
              <FileText className="w-3.5 h-3.5" />
            </span>
          )}
          <button
            onClick={() => onOpenDetail(product)}
            title="查看详情"
            className="p-1.5 rounded-md bg-surface/[0.04] border border-line/[0.08] text-ink/50 hover:text-orange-400 hover:border-orange-500/40 transition-all"
          >
            <Info className="w-3.5 h-3.5" />
          </button>
        </div>
      </td>
    </tr>
  );
}
