import { useCallback, useEffect, useRef, useState } from "react";
import {
  Loader2,
  PackageOpen,
  FileText,
  AlertTriangle,
  RotateCcw,
  Search,
  X,
  Database,
  RefreshCw,
} from "lucide-react";
import { useAppStore } from "@/store/useAppStore";
import { fetchProducts, refreshBrandProducts } from "@/lib/api";
import ProductRow from "@/components/ProductRow";
import Pagination from "@/components/Pagination";

// 每页固定展示商品数（与后端 DEFAULT_PAGE_SIZE 一致）
const PAGE_SIZE = 50;
// 搜索输入防抖延迟（毫秒），避免每次按键都触发后端请求
const SEARCH_DEBOUNCE_MS = 300;

export default function ProductList() {
  const {
    selectedBrandId,
    brands,
    products,
    productsLoading,
    productsError,
    setProducts,
    setProductsLoading,
    setProductsError,
    selectedProducts,
    toggleProduct,
    setDetailProduct,
  } = useAppStore();
  const [typeFilter, setTypeFilter] = useState<string | null>(null);
  const [searchQuery, setSearchQuery] = useState("");
  const [reloadKey, setReloadKey] = useState(0);
  const [fromCache, setFromCache] = useState(false);
  // 当前数据来源（memory / pick / live / refresh）与缓存时间
  const [cacheInfo, setCacheInfo] = useState<{ source?: string; cached_at?: number | null; cache_days?: number } | null>(null);
  // 「更新商品」状态
  const [refreshLoading, setRefreshLoading] = useState(false);
  const [refreshMsg, setRefreshMsg] = useState<string | null>(null);
  const [refreshErr, setRefreshErr] = useState<string | null>(null);
  // 分页状态
  const [page, setPage] = useState(1);
  const [total, setTotal] = useState(0);
  const [totalPages, setTotalPages] = useState(1);
  const [typeCounts, setTypeCounts] = useState<[string, number][]>([]);
  const [pageLoading, setPageLoading] = useState(false);

  const brand = brands.find((b) => b.brand_id === selectedBrandId);

  // 搜索防抖：连续输入 300ms 无变化后才发起请求
  const [debouncedQuery, setDebouncedQuery] = useState("");
  useEffect(() => {
    const t = setTimeout(() => setDebouncedQuery(searchQuery), SEARCH_DEBOUNCE_MS);
    return () => clearTimeout(t);
  }, [searchQuery]);

  // 请求序号：递增后旧请求的响应被丢弃，防止快速切页/切品牌时竞态
  const reqSeq = useRef(0);

  /**
   * 加载某品牌的某一页（06）。
   * 所有条件由调用方显式传入（brandId / page / q / type），不再从 ref 里读"上一次"的值——
   * 之前用 ref 会在 setState 之后立刻读到旧值，导致首次点类型筛选不生效、切品牌带旧条件。
   */
  const loadPage = useCallback(
    async (
      brandId: string | null,
      targetPage: number,
      opts: { q?: string; type?: string | null } = {},
      initial = false
    ) => {
      if (!brandId) return;
      const seq = ++reqSeq.current;
      const params = {
        page: targetPage,
        page_size: PAGE_SIZE,
        q: (opts.q ?? "").trim(),
        type: opts.type ?? null,
      };
      if (initial) setProductsLoading(true);
      else setPageLoading(true);
      try {
        // 后端 /api/brands/{id}/products 已是「缓存优先」：内存缓存 → 挑货缓存 → 都没有才单独爬这一个品牌。
        // 前端不再自己判 TTL：有缓存就先用缓存（顶部会标明缓存时间/是否过期，可点「更新商品」刷新）。
        const data = await fetchProducts(brandId, params);
        if (seq !== reqSeq.current) return;
        setProducts(data.products);
        setTotal(data.total);
        setTotalPages(data.total_pages || 1);
        setTypeCounts(data.type_counts || []);
        setFromCache(data.from_cache === true);
        setCacheInfo({ source: data.source, cached_at: data.cached_at, cache_days: data.cache_days });
      } catch (err) {
        if (seq !== reqSeq.current) return;
        setProducts([]);
        setProductsError(err instanceof Error ? err.message : "商品数据加载失败");
      } finally {
        if (seq === reqSeq.current) {
          setProductsLoading(false);
          setPageLoading(false);
        }
      }
    },
    [setProducts, setProductsLoading, setProductsError]
  );

  // 品牌切换 / 手动重试：重置筛选与分页，并以"空条件"加载第 1 页（不沿用上一个品牌的条件）
  useEffect(() => {
    reqSeq.current += 1; // 取消进行中的旧请求
    setPage(1);
    setTypeFilter(null);
    setSearchQuery("");
    setDebouncedQuery("");
    setFromCache(false);
    setCacheInfo(null);
    setRefreshMsg(null);
    setRefreshErr(null);
    setTotal(0);
    setTotalPages(1);
    setTypeCounts([]);
    loadPage(selectedBrandId, 1, { q: "", type: null }, true);
    return () => {
      reqSeq.current += 1;
    };
  }, [selectedBrandId, reloadKey, loadPage]);

  // 搜索词（防抖后）变化：以当前类型筛选 + 新关键词回到第 1 页
  useEffect(() => {
    if (!selectedBrandId) return;
    setPage(1);
    loadPage(selectedBrandId, 1, { q: debouncedQuery, type: typeFilter });
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [debouncedQuery]);

  // 类型筛选：点击立即以本次选择的类型请求（不依赖异步更新的 ref）
  const handleTypeChange = (t: string | null) => {
    setTypeFilter(t);
    setPage(1);
    loadPage(selectedBrandId, 1, { q: searchQuery, type: t });
  };

  const handlePageChange = (p: number) => {
    if (p < 1 || p > totalPages || p === page) return;
    setPage(p);
    loadPage(selectedBrandId, p, { q: debouncedQuery, type: typeFilter });
  };

  /**
   * 「更新商品」：重爬本品牌商品列表并与旧缓存对比。
   * 后端只对「新增商品」做详情页 MOQ 增强（已有商品不重复增强，保留此前修正过的 MOQ）。
   */
  const handleRefresh = async () => {
    if (!selectedBrandId || refreshLoading) return;
    setRefreshLoading(true);
    setRefreshMsg(null);
    setRefreshErr(null);
    try {
      const data = await refreshBrandProducts(selectedBrandId, { page: 1, page_size: PAGE_SIZE });
      reqSeq.current += 1; // 丢弃进行中的旧请求
      setPage(1);
      setTypeFilter(null);
      setSearchQuery("");
      setDebouncedQuery("");
      setProducts(data.products);
      setTotal(data.total);
      setTotalPages(data.total_pages || 1);
      setTypeCounts(data.type_counts || []);
      setFromCache(false);
      setCacheInfo({ source: data.source, cached_at: data.cached_at, cache_days: data.cache_days });
      const rf = data.refresh;
      let msg = `更新完成：共 ${rf.new_total} 件（原 ${rf.old_total} 件），新增 ${rf.added_count} 件、消失 ${rf.removed_count} 件`;
      if (rf.added_count > 0) msg += `，新增商品 MOQ 增强 ${rf.enhanced_count} 件`;
      msg += `，耗时 ${(rf.elapsed_ms / 1000).toFixed(1)}s`;
      setRefreshMsg(msg);
    } catch (err) {
      setRefreshErr(err instanceof Error ? err.message : "更新商品失败，请稍后重试");
    } finally {
      setRefreshLoading(false);
    }
  };

  const searching = searchQuery.trim().length > 0;
  // 缓存年龄（天）与是否超过有效期：只用于提示，不阻止先用缓存
  const cacheAgeDays =
    cacheInfo?.cached_at != null ? (Date.now() / 1000 - cacheInfo.cached_at) / 86400 : null;
  const cacheStale =
    cacheAgeDays !== null && cacheInfo?.cache_days != null && cacheAgeDays > cacheInfo.cache_days;

  if (!selectedBrandId) {
    return (
      <div className="flex flex-col items-center justify-center py-20 text-ink/20">
        <PackageOpen className="w-16 h-16 mb-4" />
        <p className="text-sm">点击左侧品牌卡片查看商品列表</p>
      </div>
    );
  }

  if (productsLoading) {
    return (
      <div className="flex items-center justify-center py-20">
        <Loader2 className="w-8 h-8 text-orange-400 animate-spin" />
        <span className="ml-3 text-ink/40 text-sm">加载商品中...</span>
      </div>
    );
  }

  if (productsError) {
    return (
      <div className="flex flex-col items-center justify-center py-20">
        <div className="flex items-center justify-center w-14 h-14 rounded-2xl bg-red-500/10 border border-red-500/20 mb-4">
          <AlertTriangle className="w-7 h-7 text-red-400" />
        </div>
        <p className="text-sm text-red-400 font-medium">{productsError}</p>
        <p className="text-xs text-ink/30 mt-1">未展示任何占位数据，请检查网络或稍后重试</p>
        <button
          onClick={() => setReloadKey((k) => k + 1)}
          className="mt-4 inline-flex items-center gap-1.5 px-4 py-2 rounded-xl bg-surface/[0.05] border border-line/10 text-ink/70 hover:text-ink hover:border-line/25 text-sm transition-all"
        >
          <RotateCcw className="w-3.5 h-3.5" /> 重试
        </button>
      </div>
    );
  }

  const selectedIds = new Set(selectedProducts.map((p) => p.product_id));

  return (
    <div>
      <div className="flex items-start justify-between gap-3 mb-4 px-1">
        <div className="min-w-0">
          <h2 className="text-base font-semibold text-ink flex items-center gap-2 flex-wrap">
            {brand?.brand_name}
            {fromCache && (
              <span className="inline-flex items-center gap-1 px-1.5 py-0.5 rounded-md bg-emerald-500/15 border border-emerald-500/25 text-[10px] text-emerald-400">
                <Database className="w-3 h-3" /> 本地缓存
              </span>
            )}
            {fromCache && cacheAgeDays !== null && (
              <span
                className={`text-[10px] font-normal ${
                  cacheStale ? "text-amber-400/80" : "text-ink/35"
                }`}
              >
                {cacheStale
                  ? `已过期 ${cacheAgeDays.toFixed(1)} 天（仍先用缓存，可点更新商品）`
                  : cacheAgeDays < 1
                    ? "今天更新过"
                    : `${cacheAgeDays.toFixed(1)} 天前更新`}
              </span>
            )}
          </h2>
          <p className="text-xs text-ink/40 mt-0.5">
            {total > 0
              ? searching
                ? `搜索到 ${total} 件匹配商品`
                : `共 ${total} 件可用商品`
              : "暂无商品数据"}
          </p>
        </div>
        <button
          onClick={handleRefresh}
          disabled={refreshLoading}
          title="重新爬取该品牌商品列表：对比新增/消失，已有商品不做 MOQ 增强，只对新增商品增强 MOQ"
          className="shrink-0 inline-flex items-center gap-1.5 px-3 py-1.5 rounded-lg bg-surface/[0.05] border border-line/10 text-ink/70 hover:text-ink hover:border-orange-500/40 hover:bg-orange-500/10 text-xs transition-all disabled:opacity-50 disabled:cursor-not-allowed"
        >
          <RefreshCw className={`w-3.5 h-3.5 ${refreshLoading ? "animate-spin text-orange-400" : ""}`} />
          {refreshLoading ? "正在更新商品..." : "更新商品"}
        </button>
      </div>

      {refreshMsg && (
        <div className="mb-3 px-3 py-2 rounded-lg bg-emerald-500/10 border border-emerald-500/20 text-xs text-emerald-300">
          {refreshMsg}
        </div>
      )}
      {refreshErr && (
        <div className="mb-3 px-3 py-2 rounded-lg bg-red-500/10 border border-red-500/25 text-xs text-red-400">
          更新商品失败：{refreshErr}
        </div>
      )}

      {/* 品牌内商品搜索：支持型号 / 关键词 / C编号，防抖后按需请求 */}
      <div className="mb-4">
        <div className="relative">
          <Search className="absolute left-3 top-1/2 -translate-y-1/2 w-4 h-4 text-ink/30 pointer-events-none" />
          <input
            type="text"
            value={searchQuery}
            onChange={(e) => setSearchQuery(e.target.value)}
            placeholder={`在 ${brand?.brand_name || "当前品牌"} 内搜索商品（型号 / 关键词 / C编号）`}
            className="w-full bg-surface/[0.04] border border-line/10 rounded-xl pl-10 pr-9 py-2.5 text-sm text-ink placeholder-ink/30 focus:outline-none focus:border-orange-500/50 focus:bg-surface/[0.06] transition-all"
          />
          {searchQuery && (
            <button
              onClick={() => setSearchQuery("")}
              className="absolute right-2.5 top-1/2 -translate-y-1/2 p-0.5 rounded-md text-ink/30 hover:text-ink hover:bg-surface/10 transition-colors"
              aria-label="清除搜索"
            >
              <X className="w-4 h-4" />
            </button>
          )}
        </div>
      </div>

      {/* 类型筛选栏（计数来自后端全量统计，不随分页变化） */}
      {typeCounts.length > 1 && (
        <div className="mb-4 px-1 flex flex-wrap items-center gap-1.5">
          <button
            onClick={() => handleTypeChange(null)}
            className={`px-2.5 py-1 rounded-lg text-xs border transition-all ${
              !typeFilter
                ? "bg-orange-500/15 border-orange-500/30 text-orange-400"
                : "bg-surface/[0.03] border-line/[0.08] text-ink/40 hover:text-ink/70"
            }`}
          >
            全部
          </button>
          {typeCounts.slice(0, 10).map(([t, n]) => (
            <button
              key={t}
              onClick={() => handleTypeChange(typeFilter === t ? null : t)}
              className={`px-2.5 py-1 rounded-lg text-xs border transition-all ${
                typeFilter === t
                  ? "bg-orange-500/15 border-orange-500/30 text-orange-400"
                  : "bg-surface/[0.03] border-line/[0.08] text-ink/40 hover:text-ink/70"
              }`}
            >
              {t} <span className="opacity-50">({n})</span>
            </button>
          ))}
        </div>
      )}

      <div className="relative overflow-x-auto rounded-xl border border-line/[0.06] bg-surface/[0.02]">
        {products.length === 0 && !pageLoading ? (
          <div className="py-16 text-center">
            <Search className="w-10 h-10 mx-auto mb-3 text-ink/20" />
            <p className="text-sm text-ink/30">
              {searching
                ? `未找到与"${searchQuery.trim()}"匹配的商品，请尝试其他型号或关键词`
                : "该品牌暂无商品数据"}
            </p>
          </div>
        ) : (
          <>
            <table className="w-full">
              <thead>
                <tr className="border-b border-line/[0.06] bg-surface/[0.03]">
                  <th className="w-12 py-3 px-3 text-left text-xs font-medium text-ink/30">选择</th>
                  <th className="w-14 py-3 px-2 text-left text-xs font-medium text-ink/30">图片</th>
                  <th className="py-3 px-2 text-left text-xs font-medium text-ink/30">编号</th>
                  <th className="py-3 px-2 text-left text-xs font-medium text-ink/30">商品名称</th>
                  <th className="py-3 px-2 text-left text-xs font-medium text-ink/30">类型</th>
                  <th className="w-28 py-3 px-2 text-right text-xs font-medium text-ink/30">单价</th>
                  <th className="w-28 py-3 px-2 text-right text-xs font-medium text-ink/30">
                    <span title="起购价 = 单价 × MOQ（最小起订量）">起购价</span>
                  </th>
                  <th className="w-28 py-3 px-2 text-center text-xs font-medium text-ink/30">库存</th>
                  <th className="w-20 py-3 px-2 text-center text-xs font-medium text-ink/30">MOQ</th>
                  <th className="w-20 py-3 px-2 text-center text-xs font-medium text-ink/30">
                    <span className="inline-flex items-center gap-1">
                      <FileText className="w-3 h-3" /> 操作
                    </span>
                  </th>
                </tr>
              </thead>
              <tbody>
                {products.map((product) => (
                  <ProductRow
                    key={product.product_id}
                    product={product}
                    isSelected={selectedIds.has(product.product_id)}
                    onToggle={() => toggleProduct(product)}
                    onOpenDetail={setDetailProduct}
                  />
                ))}
              </tbody>
            </table>
            {/* 翻页时的轻量加载遮罩（保留旧数据，避免整页闪烁） */}
            {pageLoading && (
              <div className="absolute inset-0 flex items-center justify-center bg-black/20 rounded-xl">
                <div className="inline-flex items-center gap-2 px-4 py-2 rounded-full bg-surface/[0.08] backdrop-blur-sm">
                  <Loader2 className="w-4 h-4 text-orange-400 animate-spin" />
                  <span className="text-xs text-ink/70">加载第 {page} 页...</span>
                </div>
              </div>
            )}
          </>
        )}
      </div>

      {/* 分页导航：页码按钮 + 上一页/下一页（首末页边界自动禁用） */}
      <Pagination
        page={page}
        totalPages={totalPages}
        total={total}
        onChange={handlePageChange}
        searchMode={searching}
      />
    </div>
  );
}
