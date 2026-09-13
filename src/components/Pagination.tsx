import { ChevronLeft, ChevronRight } from "lucide-react";

interface PaginationProps {
  /** 当前页码（从 1 开始） */
  page: number;
  /** 总页数 */
  totalPages: number;
  /** 过滤后的商品总数（用于显示"共 X 件"） */
  total: number;
  /** 切换页码 */
  onChange: (page: number) => void;
  /** 搜索模式：统计文案显示"搜索到 N 件" */
  searchMode?: boolean;
}

/** 计算页码窗口：始终保留首尾页，中间以当前页为中心展开，超出窗口用省略号折叠 */
function getPageItems(current: number, total: number): (number | "...")[] {
  if (total <= 7) {
    return Array.from({ length: total }, (_, i) => i + 1);
  }
  const set = new Set<number>([1, total, current - 1, current, current + 1]);
  const list = Array.from(set)
    .filter((p) => p >= 1 && p <= total)
    .sort((a, b) => a - b);
  const out: (number | "...")[] = [];
  let prev = 0;
  for (const p of list) {
    if (p - prev > 1) out.push("...");
    out.push(p);
    prev = p;
  }
  return out;
}

export default function Pagination({
  page,
  totalPages,
  total,
  onChange,
  searchMode = false,
}: PaginationProps) {
  if (totalPages <= 1) return null;

  const items = getPageItems(page, totalPages);
  const prevDisabled = page <= 1;
  const nextDisabled = page >= totalPages;

  return (
    <div className="flex flex-wrap items-center justify-between gap-3 mt-3 px-1">
      <p className="text-xs text-ink/35">
        {searchMode
          ? `搜索到 ${total} 件商品 · 第 ${page}/${totalPages} 页`
          : `共 ${total} 件商品 · 第 ${page}/${totalPages} 页`}
      </p>

      <nav className="flex items-center gap-1.5">
        {/* 上一页 */}
        <button
          onClick={() => !prevDisabled && onChange(page - 1)}
          disabled={prevDisabled}
          aria-label="上一页"
          className={`inline-flex items-center gap-0.5 px-2.5 py-1.5 rounded-lg text-xs border transition-all ${
            prevDisabled
              ? "border-line/[0.04] text-ink/15 cursor-not-allowed"
              : "border-line/10 text-ink/50 hover:text-ink hover:border-line/25 bg-surface/[0.03]"
          }`}
        >
          <ChevronLeft className="w-3.5 h-3.5" /> 上一页
        </button>

        {/* 页码按钮 */}
        {items.map((p, i) =>
          p === "..." ? (
            <span key={`e${i}`} className="px-1 text-ink/25 text-xs select-none">
              …
            </span>
          ) : (
            <button
              key={p}
              onClick={() => p !== page && onChange(p)}
              aria-current={p === page ? "page" : undefined}
              className={`min-w-8 h-8 px-2 rounded-lg text-xs border transition-all ${
                p === page
                  ? "bg-gradient-to-r from-accent to-accent/60 text-white border-transparent shadow-lg shadow-accent/20 font-semibold"
                  : "border-line/[0.08] bg-surface/[0.03] text-ink/50 hover:text-ink hover:border-line/25"
              }`}
            >
              {p}
            </button>
          )
        )}

        {/* 下一页 */}
        <button
          onClick={() => !nextDisabled && onChange(page + 1)}
          disabled={nextDisabled}
          aria-label="下一页"
          className={`inline-flex items-center gap-0.5 px-2.5 py-1.5 rounded-lg text-xs border transition-all ${
            nextDisabled
              ? "border-line/[0.04] text-ink/15 cursor-not-allowed"
              : "border-line/10 text-ink/50 hover:text-ink hover:border-line/25 bg-surface/[0.03]"
          }`}
        >
          下一页 <ChevronRight className="w-3.5 h-3.5" />
        </button>
      </nav>
    </div>
  );
}
