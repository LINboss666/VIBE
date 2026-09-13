import { useCallback, useEffect, useRef, useState } from "react";
import { useNavigate, useSearchParams } from "react-router-dom";
import {
  Search,
  X,
  Loader2,
  AlertTriangle,
  PackageOpen,
  RotateCcw,
  SlidersHorizontal,
  ChevronDown,
  Box,
  Database,
  Download,
} from "lucide-react";
import { exportFull, exportMarkdown, fetchSearchSuggest, searchProducts } from "@/lib/api";
import type {
  SearchResponse,
  SearchSuggestResponse,
  SearchSort,
  SearchParams,
  Product,
} from "@/types";
import Pagination from "@/components/Pagination";
import ProductImage from "@/components/ProductImage";
import ProductRow from "@/components/ProductRow";
import ProductDetailModal from "@/components/ProductDetailModal";
import { useAppStore } from "@/store/useAppStore";

const DEBOUNCE_MS = 300;
const PAGE_SIZE = 20;

const SORT_OPTIONS: { value: SearchSort; label: string }[] = [
  { value: "relevance", label: "相关性" },
  { value: "brand", label: "品牌知名度" },
  { value: "stock", label: "商品数量" },
  { value: "price", label: "起购价" },
];

/** 可区间筛选的参数组：key 与后端 search.PARAM_GROUPS 对应；short 为请求参数前缀（如 cap_min）；
 *  unit 为默认单位，units 为可选单位 */
const PARAM_FILTER_OPTIONS: { key: string; short: string; label: string; unit: string; units: string[] }[] = [
  { key: "capacitance", short: "cap", label: "容值", unit: "uF", units: ["F", "mF", "uF", "nF", "pF"] },
  { key: "voltage", short: "volt", label: "耐压/电压", unit: "V", units: ["kV", "V", "mV"] },
  { key: "resistance", short: "ohm", label: "阻值", unit: "Ω", units: ["MΩ", "kΩ", "Ω", "mΩ"] },
  { key: "frequency", short: "hz", label: "频率", unit: "kHz", units: ["MHz", "kHz", "Hz"] },
  { key: "current", short: "amp", label: "电流", unit: "A", units: ["A", "mA", "uA"] },
  { key: "power", short: "watt", label: "功率", unit: "W", units: ["W", "mW", "uW"] },
  { key: "spacing", short: "gap", label: "间距/尺寸", unit: "mm", units: ["m", "mm", "µm"] },
];

/** 单个区间（min/max 均选填；参数组场景值已含单位，如 "10F"） */
interface RangeVal {
  min?: string;
  max?: string;
}

function rangeLabel(r: RangeVal, unit = ""): string {
  const lo = r.min ? `${r.min}${unit}` : "";
  const hi = r.max ? `${r.max}${unit}` : "";
  if (lo && hi) return `${lo} ~ ${hi}`;
  if (lo) return `≥ ${lo}`;
  return `≤ ${hi}`;
}

/** 库存状态样式（与 ProductRow 口径一致，供移动端卡片复用） */
function stockStyle(p: Product) {
  const s = p.stock_status;
  const color =
    s === "in_stock" ? "text-emerald-400" : s === "low_stock" ? "text-amber-400" : "text-red-400";
  const bg =
    s === "in_stock"
      ? "bg-emerald-500/10 border-emerald-500/20"
      : s === "low_stock"
        ? "bg-amber-500/10 border-amber-500/20"
        : "bg-red-500/10 border-red-500/20";
  const label = s === "in_stock" ? "有货" : s === "low_stock" ? "少量" : "无货";
  return { color, bg, label };
}

/** 全站商品搜索：关键词 + 分类建议 + 排序 + 品牌/规格筛选（基于挑货缓存） */
export default function SearchPage() {
  const [searchParams] = useSearchParams();
  const navigate = useNavigate();
  const { setDetailProduct } = useAppStore();

  // 输入框内容（即时）与防抖后的生效值
  const [input, setInput] = useState(searchParams.get("q") ?? "");
  const [debouncedInput, setDebouncedInput] = useState(input);
  // 生效搜索条件
  const [q, setQ] = useState(input);
  const [group, setGroup] = useState("");
  const [category, setCategory] = useState("");
  const [brand, setBrand] = useState("");
  const [spec, setSpec] = useState("");
  const [specInput, setSpecInput] = useState("");
  const [sort, setSort] = useState<SearchSort>("relevance");
  const [page, setPage] = useState(1);

  // 价格区间：输入态（两框）与生效态
  const [priceMinInput, setPriceMinInput] = useState("");
  const [priceMaxInput, setPriceMaxInput] = useState("");
  const [priceRange, setPriceRange] = useState<RangeVal>({});
  // 参数区间：当前选择组 + 单位（随组切换重置默认）+ 下限/上限输入（纯数字）；生效态按参数组 key 存放（支持多组并存）
  const [paramKey, setParamKey] = useState("capacitance");
  const [paramUnit, setParamUnit] = useState("uF");
  const [paramMinInput, setParamMinInput] = useState("");
  const [paramMaxInput, setParamMaxInput] = useState("");
  const [paramRanges, setParamRanges] = useState<Record<string, RangeVal>>({});

  const [data, setData] = useState<SearchResponse | null>(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);

  // .md 导出：进行中标记 + 结果提示
  const [exporting, setExporting] = useState(false);
  const [exportMsg, setExportMsg] = useState("");

  // 搜索建议（分类 + 品牌）
  const [suggest, setSuggest] = useState<SearchSuggestResponse | null>(null);
  const [showSuggest, setShowSuggest] = useState(false);
  // 移动端筛选区展开
  const [filtersOpen, setFiltersOpen] = useState(false);

  // 请求竞态防护 + 建议请求存活标记
  const reqSeq = useRef(0);
  const suggestSeq = useRef(0);

  // 1) 输入防抖：300ms 无变化后驱动搜索与建议
  useEffect(() => {
    const t = setTimeout(() => setDebouncedInput(input), DEBOUNCE_MS);
    return () => clearTimeout(t);
  }, [input]);

  // 2) 防抖关键词生效（回到第 1 页）并同步 URL
  useEffect(() => {
    const kw = debouncedInput.trim();
    setQ(kw);
    setPage(1);
    if (kw !== searchParams.get("q")) {
      const sp = new URLSearchParams(searchParams);
      if (kw) sp.set("q", kw);
      else sp.delete("q");
      navigate(`/search?${sp.toString()}`, { replace: true });
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [debouncedInput]);

  // 3) 建议请求（同样防抖，仅输入非空时）
  useEffect(() => {
    const kw = debouncedInput.trim();
    if (!kw) {
      suggestSeq.current += 1;
      setSuggest(null);
      return;
    }
    const seq = ++suggestSeq.current;
    const t = setTimeout(async () => {
      try {
        const r = await fetchSearchSuggest(kw);
        if (seq === suggestSeq.current) setSuggest(r);
      } catch {
        if (seq === suggestSeq.current) setSuggest(null);
      }
    }, DEBOUNCE_MS);
    return () => clearTimeout(t);
  }, [debouncedInput]);

  /** 汇总当前筛选条件 → 请求参数（价格/参数区间合并为后端区间参数键名） */
  const buildSearchParams = useCallback((): SearchParams => {
    const rangeQuery: Record<string, string> = {};
    if (priceRange.min) rangeQuery.price_min = priceRange.min;
    if (priceRange.max) rangeQuery.price_max = priceRange.max;
    for (const [key, r] of Object.entries(paramRanges)) {
      const short = PARAM_FILTER_OPTIONS.find((o) => o.key === key)?.short;
      if (!short) continue;
      if (r.min) rangeQuery[`${short}_min`] = r.min;
      if (r.max) rangeQuery[`${short}_max`] = r.max;
    }
    return { q, group, category, brand, spec, sort, ...rangeQuery };
  }, [q, group, category, brand, spec, sort, priceRange, paramRanges]);

  // 4) 搜索请求：条件或页码变化时重新加载
  useEffect(() => {
    const seq = ++reqSeq.current;
    setLoading(true);
    setError(null);
    searchProducts({ ...buildSearchParams(), page, page_size: PAGE_SIZE })
      .then((r) => {
        if (seq !== reqSeq.current) return;
        setData(r);
      })
      .catch((e) => {
        if (seq !== reqSeq.current) return;
        setData(null);
        setError(e instanceof Error ? e.message : "搜索失败");
      })
      .finally(() => {
        if (seq === reqSeq.current) setLoading(false);
      });
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [q, group, category, brand, spec, sort, page, priceRange, paramRanges]);

  /** 导出当前筛选结果为 .md 文件（供 GPT 等工具辅助选型） */
  const handleExport = async () => {
    if (exporting) return;
    setExporting(true);
    setExportMsg("");
    try {
      const r = await exportMarkdown(buildSearchParams());
      setExportMsg(
        `已生成 ${r.count} 件商品的 .md 文件（${(r.size / 1024 / 1024).toFixed(1)} MB），下载已开始`
      );
      window.open(r.download_url, "_blank");
    } catch (e) {
      setExportMsg(e instanceof Error ? `导出失败：${e.message}` : "导出失败，请稍后重试");
    } finally {
      setExporting(false);
    }
  };

  /** 全站数据导出（品牌/优惠券/品牌分析/全量商品库） */
  const handleExportFull = async () => {
    if (exporting) return;
    setExporting(true);
    setExportMsg("");
    try {
      const r = await exportFull();
      setExportMsg(
        `已生成全站数据 .md 文件（${r.brand_count} 品牌 · ${r.product_count} 件商品，${(r.size / 1024 / 1024).toFixed(1)} MB），下载已开始`
      );
      window.open(r.download_url, "_blank");
    } catch (e) {
      setExportMsg(e instanceof Error ? `全站导出失败：${e.message}` : "全站导出失败，请稍后重试");
    } finally {
      setExporting(false);
    }
  };

  /** 应用筛选（清空页码并收起移动端筛选区） */
  const applyFilter = useCallback((patch: Partial<Record<string, string>>) => {
    if (patch.group !== undefined) setGroup(patch.group ?? "");
    if (patch.category !== undefined) setCategory(patch.category ?? "");
    if (patch.brand !== undefined) setBrand(patch.brand ?? "");
    setPage(1);
  }, []);

  /** 多选切换：在 comma-separated 字符串中添加/移除单个值 */
  const toggleMultiSelect = useCallback((field: "group" | "category", value: string) => {
    const current = field === "group" ? group : category;
    const set = new Set(current ? current.split(",") : []);
    if (set.has(value)) {
      set.delete(value);
    } else {
      set.add(value);
    }
    const result = Array.from(set).join(",");
    if (field === "group") setGroup(result);
    else setCategory(result);
    setPage(1);
  }, [group, category]);

  const resetAll = () => {
    setGroup("");
    setCategory("");
    setBrand("");
    setSpec("");
    setSpecInput("");
    setPriceRange({});
    setPriceMinInput("");
    setPriceMaxInput("");
    setParamRanges({});
    setParamMinInput("");
    setParamMaxInput("");
    setParamUnit(PARAM_FILTER_OPTIONS[0]?.unit ?? "");
    setInput("");
    setQ("");
    setPage(1);
  };

  /** 应用价格区间（任一输入非空即生效；全空则清除） */
  const applyPriceRange = () => {
    const min = priceMinInput.trim();
    const max = priceMaxInput.trim();
    setPriceRange(min || max ? { min: min || undefined, max: max || undefined } : {});
    setPage(1);
  };

  const clearPriceRange = () => {
    setPriceRange({});
    setPriceMinInput("");
    setPriceMaxInput("");
    setPage(1);
  };

  /** 切换参数组：重置单位为该组默认 */
  const handleParamKeyChange = (key: string) => {
    setParamKey(key);
    const opt = PARAM_FILTER_OPTIONS.find((o) => o.key === key);
    setParamUnit(opt?.unit ?? "");
  };

  /** 应用参数区间（输入纯数字 + 所选单位拼成带单位值；若输入已含单位字符则原样使用；全空则清除该组） */
  const applyParamRange = () => {
    const min = paramMinInput.trim();
    const max = paramMaxInput.trim();
    const u = paramUnit;
    // 已含单位字符（字母/µ/Ω 等）视为用户自带单位，不再拼接
    const withUnit = (v: string) => (/[a-zA-ZµΩω]/.test(v) ? v : `${v}${u}`);
    const r: RangeVal = {
      min: min ? withUnit(min) : undefined,
      max: max ? withUnit(max) : undefined,
    };
    setParamRanges((prev) => {
      const next = { ...prev };
      if (r.min || r.max) next[paramKey] = r;
      else delete next[paramKey];
      return next;
    });
    setPage(1);
  };

  const removeParamRange = (key: string) => {
    setParamRanges((prev) => {
      const next = { ...prev };
      delete next[key];
      return next;
    });
    setPage(1);
  };

  const handleSort = (s: SearchSort) => {
    setSort(s);
    setPage(1);
  };

  const handleSpecSearch = () => {
    setSpec(specInput.trim());
    setPage(1);
  };

  // 点击分类建议：直接按该分类搜索（同时写入关键词与分类过滤，二者天然一致）
  const pickCategorySuggestion = (name: string, g: string) => {
    setInput(name);
    setGroup(g);
    setCategory(name);
    setPage(1);
    setShowSuggest(false);
  };

  const pickBrandSuggestion = (name: string) => {
    setInput("");
    setBrand(name);
    setPage(1);
    setShowSuggest(false);
  };

  const hasFilter = Boolean(
    q || group || category || brand || spec ||
    priceRange.min || priceRange.max || Object.keys(paramRanges).length > 0
  );
  const noCache = data !== null && data.total === 0 && Object.keys(data.groups || {}).length === 0;

  return (
    <div className="min-h-screen bg-[rgb(var(--bg-base))]">
      {/* 顶部搜索区 */}
      <div className="sticky top-0 z-30 border-b border-line/[0.06] bg-[rgb(var(--bg-base))]/90 backdrop-blur-xl">
        <div className="max-w-5xl mx-auto px-4 sm:px-6 py-4">
          <div className="flex items-center gap-3 mb-3">
            <button
              onClick={() => navigate("/")}
              className="flex items-center gap-1.5 px-3 py-1.5 rounded-lg bg-surface/[0.04] border border-line/10 text-ink/60 hover:text-ink hover:border-line/25 text-sm transition-all"
            >
              <ChevronDown className="w-3.5 h-3.5 rotate-90" /> 返回
            </button>
            <h1 className="text-sm font-semibold text-ink/50 uppercase tracking-wider">
              全站商品搜索
            </h1>
          </div>

          {/* 搜索框 + 建议下拉 */}
          <div className="relative">
            <Search className="absolute left-3.5 top-1/2 -translate-y-1/2 w-4 h-4 text-ink/30 pointer-events-none" />
            <input
              type="text"
              value={input}
              autoFocus
              onChange={(e) => setInput(e.target.value)}
              onFocus={() => setShowSuggest(true)}
              onBlur={() => setTimeout(() => setShowSuggest(false), 150)}
              onKeyDown={(e) => {
                if (e.key === "Enter") {
                  setDebouncedInput(input);
                  setShowSuggest(false);
                }
              }}
              placeholder="搜索商品分类或型号，如：电容 / 超级电容 / LDO / 贴片电容(MLCC)"
              className="w-full bg-surface/[0.04] border border-line/10 rounded-xl pl-10 pr-20 py-3 text-sm text-ink placeholder-ink/30 focus:outline-none focus:border-accent/50 focus:bg-surface/[0.06] transition-all"
            />
            <div className="absolute right-2 top-1/2 -translate-y-1/2 flex items-center gap-1">
              {input && (
                <button
                  onClick={() => {
                    setInput("");
                    setDebouncedInput("");
                  }}
                  className="p-1.5 rounded-lg text-ink/30 hover:text-ink hover:bg-surface/10 transition-colors"
                  aria-label="清空"
                >
                  <X className="w-4 h-4" />
                </button>
              )}
              <button
                onClick={() => {
                  setDebouncedInput(input);
                  setShowSuggest(false);
                }}
                className="inline-flex items-center gap-1 px-3 py-1.5 rounded-lg bg-gradient-to-r from-accent to-accent/70 text-white text-xs font-medium shadow-lg shadow-accent/20"
              >
                <Search className="w-3.5 h-3.5" /> 搜索
              </button>
            </div>

            {/* 搜索建议下拉（分类 + 品牌） */}
            {showSuggest && suggest && (suggest.categories.length > 0 || suggest.brands.length > 0) && (
              <div className="absolute left-0 right-0 top-full mt-2 rounded-xl border border-line/10 bg-[rgb(var(--bg-base))] shadow-2xl shadow-black/30 z-50 overflow-hidden">
                {suggest.categories.length > 0 && (
                  <div className="px-3 pt-2.5 pb-1">
                    <p className="text-[10px] text-ink/30 font-medium uppercase tracking-wider mb-1.5">分类</p>
                    {suggest.categories.map((c) => (
                      <button
                        key={c.name}
                        onMouseDown={(e) => e.preventDefault()}
                        onClick={() => pickCategorySuggestion(c.name, c.group)}
                        className="w-full flex items-center gap-2 px-2 py-2 rounded-lg text-left hover:bg-surface/[0.06] transition-colors"
                      >
                        <Box className="w-3.5 h-3.5 text-ink/25 shrink-0" />
                        <span className="flex-1 min-w-0">
                          <span className="block text-sm text-ink truncate">{c.name}</span>
                          <span className="block text-[11px] text-ink/30 truncate">
                            {c.group} · {c.count} 件 · {c.brand_count} 个品牌
                          </span>
                        </span>
                        <span className="text-[11px] text-accent shrink-0">搜索</span>
                      </button>
                    ))}
                  </div>
                )}
                {suggest.brands.length > 0 && (
                  <div className="px-3 pb-2.5 pt-1 border-t border-line/[0.06]">
                    <p className="text-[10px] text-ink/30 font-medium uppercase tracking-wider mb-1.5">品牌</p>
                    {suggest.brands.map((b) => (
                      <button
                        key={b.brand_id}
                        onMouseDown={(e) => e.preventDefault()}
                        onClick={() => pickBrandSuggestion(b.brand_name)}
                        className="w-full flex items-center gap-2 px-2 py-1.5 rounded-lg text-left hover:bg-surface/[0.06] transition-colors"
                      >
                        <span className="flex-1 min-w-0">
                          <span className="block text-sm text-ink truncate">{b.brand_name}</span>
                          <span className="block text-[11px] text-ink/30">{b.product_count} 件商品</span>
                        </span>
                        <span className="text-[11px] text-accent shrink-0">搜索</span>
                      </button>
                    ))}
                  </div>
                )}
              </div>
            )}
          </div>
        </div>
      </div>

      <main className="max-w-5xl mx-auto px-4 sm:px-6 py-5 pb-24">
        {/* 统计 + 排序 */}
        <div className="flex flex-wrap items-center justify-between gap-2 mb-1">
          <p className="text-sm text-ink/50">
            {loading ? "搜索中..." : data ? (
              hasFilter ? `找到 ${data.total} 件匹配商品` : `共缓存 ${data.total} 件商品`
            ) : "—"}
          </p>
          <div className="flex items-center gap-2">
            <button
              onClick={handleExportFull}
              disabled={exporting}
              title="导出全站数据（品牌列表 + 优惠券 + 品牌分析 + 全量商品库）"
              className={`inline-flex items-center gap-1.5 px-3 py-1.5 rounded-lg text-xs border transition-all disabled:opacity-40 disabled:cursor-not-allowed ${
                exportMsg.startsWith("已生成全站")
                  ? "bg-emerald-500/10 border-emerald-500/30 text-emerald-400"
                  : "bg-surface/[0.04] border-line/10 text-ink/60 hover:text-ink hover:border-line/25"
              }`}
            >
              {exporting ? (
                <Loader2 className="w-3.5 h-3.5 animate-spin" />
              ) : (
                <Download className="w-3.5 h-3.5" />
              )}
              全站导出
            </button>
            <button
              onClick={handleExport}
              disabled={exporting || !data || data.total === 0}
              title="将当前筛选结果导出为 .md 文件（供 GPT 等工具辅助选型）；未筛选时导出全量商品库"
              className={`inline-flex items-center gap-1.5 px-3 py-1.5 rounded-lg text-xs border transition-all disabled:opacity-40 disabled:cursor-not-allowed ${
                exportMsg.startsWith("已生成") && !exportMsg.startsWith("已生成全站")
                  ? "bg-emerald-500/10 border-emerald-500/30 text-emerald-400"
                  : "bg-surface/[0.04] border-line/10 text-ink/60 hover:text-ink hover:border-line/25"
              }`}
            >
              {exporting ? (
                <Loader2 className="w-3.5 h-3.5 animate-spin" />
              ) : (
                <Download className="w-3.5 h-3.5" />
              )}
              导出 .md
            </button>
            <button
              onClick={() => setFiltersOpen((v) => !v)}
              className={`inline-flex items-center gap-1.5 px-3 py-1.5 rounded-lg text-xs border transition-all md:hidden ${
                filtersOpen || hasFilter
                  ? "bg-accent/10 border-accent/30 text-accent"
                  : "bg-surface/[0.04] border-line/10 text-ink/50"
              }`}
            >
              <SlidersHorizontal className="w-3.5 h-3.5" /> 筛选
            </button>
            <div className="relative">
              <select
                value={sort}
                onChange={(e) => handleSort(e.target.value as SearchSort)}
                className="appearance-none bg-surface/[0.04] border border-line/10 rounded-lg pl-3 pr-8 py-1.5 text-xs text-ink/70 focus:outline-none focus:border-accent/50 cursor-pointer"
              >
                {SORT_OPTIONS.map((o) => (
                  <option key={o.value} value={o.value}>
                    排序：{o.label}
                  </option>
                ))}
              </select>
              <ChevronDown className="w-3.5 h-3.5 absolute right-2.5 top-1/2 -translate-y-1/2 text-ink/30 pointer-events-none" />
            </div>
          </div>
        </div>
        {exportMsg && (
          <p className="text-xs mb-2 text-ink/40">{exportMsg}</p>
        )}

        {/* 筛选区（移动端折叠） */}
        <div className={`${filtersOpen ? "block" : "hidden md:block"} space-y-3 mb-4`}>
          {/* 粗分类 */}
          {data && Object.keys(data.groups || {}).length > 1 && (
            <FilterRow title="分类">
              <FilterChip active={!group} onClick={() => { setGroup(""); setPage(1); }} label="全部" />
              {Object.entries(data.groups)
                .sort((a, b) => b[1] - a[1])
                .slice(0, 12)
                .map(([g, n]) => (
                  <FilterChip
                    key={g}
                    active={group.split(",").includes(g)}
                    onClick={() => toggleMultiSelect("group", g)}
                    label={`${g} (${n})`}
                  />
                ))}
            </FilterRow>
          )}
          {/* 品牌 */}
          {data && (data.brand_counts || []).length > 1 && (
            <FilterRow title="品牌">
              <FilterChip active={!brand} onClick={() => applyFilter({ brand: "" })} label="全部" />
              {data.brand_counts.slice(0, 12).map(([b, n]) => (
                <FilterChip
                  key={b}
                  active={brand === b}
                  onClick={() => applyFilter({ brand: brand === b ? "" : b })}
                  label={`${b} (${n})`}
                />
              ))}
            </FilterRow>
          )}
          {/* 细分类 */}
          {data && (data.type_counts || []).length > 1 && (
            <FilterRow title="类型">
              <FilterChip active={!category} onClick={() => { setCategory(""); setPage(1); }} label="全部" />
              {data.type_counts.slice(0, 10).map(([t, n]) => (
                <FilterChip
                  key={t}
                  active={category.split(",").includes(t)}
                  onClick={() => toggleMultiSelect("category", t)}
                  label={`${t} (${n})`}
                />
              ))}
            </FilterRow>
          )}
          {/* 规格 */}
          <FilterRow title="规格">
            <div className="flex items-center gap-2">
              <input
                type="text"
                value={specInput}
                onChange={(e) => setSpecInput(e.target.value)}
                onKeyDown={(e) => e.key === "Enter" && handleSpecSearch()}
                placeholder="如：2.54mm / 10uF / ±10%"
                className="w-56 max-w-full bg-surface/[0.04] border border-line/10 rounded-lg px-3 py-1.5 text-xs text-ink placeholder-ink/30 focus:outline-none focus:border-accent/50 transition-all"
              />
              <button
                onClick={handleSpecSearch}
                className="px-3 py-1.5 rounded-lg bg-surface/[0.04] border border-line/10 text-xs text-ink/60 hover:text-ink hover:border-line/25 transition-all"
              >
                应用
              </button>
              {spec && (
                <button
                  onClick={() => {
                    setSpec("");
                    setSpecInput("");
                  }}
                  className="px-2.5 py-1.5 rounded-lg text-xs text-red-400/80 hover:text-red-400 transition-colors"
                >
                  清除规格
                </button>
              )}
            </div>
          </FilterRow>
          {/* 价格区间 */}
          <FilterRow title="价格">
            <div className="flex flex-wrap items-center gap-2">
              <input
                type="text"
                inputMode="decimal"
                value={priceMinInput}
                onChange={(e) => setPriceMinInput(e.target.value)}
                onKeyDown={(e) => e.key === "Enter" && applyPriceRange()}
                placeholder="最低价(元)"
                className="w-28 max-w-full bg-surface/[0.04] border border-line/10 rounded-lg px-3 py-1.5 text-xs text-ink placeholder-ink/30 focus:outline-none focus:border-accent/50 transition-all"
              />
              <span className="text-ink/30 text-xs">~</span>
              <input
                type="text"
                inputMode="decimal"
                value={priceMaxInput}
                onChange={(e) => setPriceMaxInput(e.target.value)}
                onKeyDown={(e) => e.key === "Enter" && applyPriceRange()}
                placeholder="最高价(元)"
                className="w-28 max-w-full bg-surface/[0.04] border border-line/10 rounded-lg px-3 py-1.5 text-xs text-ink placeholder-ink/30 focus:outline-none focus:border-accent/50 transition-all"
              />
              <button
                onClick={applyPriceRange}
                className="px-3 py-1.5 rounded-lg bg-surface/[0.04] border border-line/10 text-xs text-ink/60 hover:text-ink hover:border-line/25 transition-all"
              >
                应用
              </button>
              {(priceRange.min || priceRange.max) && (
                <button
                  onClick={clearPriceRange}
                  className="px-2.5 py-1.5 rounded-lg text-xs text-red-400/80 hover:text-red-400 transition-colors"
                >
                  清除
                </button>
              )}
            </div>
          </FilterRow>
          {/* 参数区间（容值/耐压/阻值/频率/电流/功率/间距，支持多组并存） */}
          <FilterRow title="参数">
            <div className="flex flex-col gap-2 w-full">
              <div className="flex flex-wrap items-center gap-2">
                <select
                  value={paramKey}
                  onChange={(e) => handleParamKeyChange(e.target.value)}
                  className="appearance-none bg-surface/[0.04] border border-line/10 rounded-lg pl-3 pr-8 py-1.5 text-xs text-ink/70 focus:outline-none focus:border-accent/50 cursor-pointer"
                >
                  {PARAM_FILTER_OPTIONS.map((o) => (
                    <option key={o.key} value={o.key}>
                      {o.label}
                    </option>
                  ))}
                </select>
                <input
                  type="text"
                  inputMode="decimal"
                  value={paramMinInput}
                  onChange={(e) => setParamMinInput(e.target.value)}
                  onKeyDown={(e) => e.key === "Enter" && applyParamRange()}
                  placeholder="下限 如 10"
                  className="w-28 max-w-full bg-surface/[0.04] border border-line/10 rounded-lg px-3 py-1.5 text-xs text-ink placeholder-ink/30 focus:outline-none focus:border-accent/50 transition-all"
                />
                <span className="text-ink/30 text-xs">~</span>
                <input
                  type="text"
                  inputMode="decimal"
                  value={paramMaxInput}
                  onChange={(e) => setParamMaxInput(e.target.value)}
                  onKeyDown={(e) => e.key === "Enter" && applyParamRange()}
                  placeholder="上限 如 100"
                  className="w-28 max-w-full bg-surface/[0.04] border border-line/10 rounded-lg px-3 py-1.5 text-xs text-ink placeholder-ink/30 focus:outline-none focus:border-accent/50 transition-all"
                />
                <select
                  value={paramUnit}
                  onChange={(e) => setParamUnit(e.target.value)}
                  className="appearance-none bg-surface/[0.04] border border-line/10 rounded-lg pl-3 pr-7 py-1.5 text-xs text-ink/70 focus:outline-none focus:border-accent/50 cursor-pointer"
                >
                  {PARAM_FILTER_OPTIONS.find((o) => o.key === paramKey)?.units.map((u) => (
                    <option key={u} value={u}>
                      {u}
                    </option>
                  ))}
                </select>
                <button
                  onClick={applyParamRange}
                  className="px-3 py-1.5 rounded-lg bg-surface/[0.04] border border-line/10 text-xs text-ink/60 hover:text-ink hover:border-line/25 transition-all"
                >
                  应用
                </button>
                <span className="text-[11px] text-ink/30">输数字自动加所选单位；也可直接输带单位值（如 10F）</span>
              </div>
              {/* 已应用参数区间（支持多组） */}
              {Object.entries(paramRanges).length > 0 && (
                <div className="flex flex-wrap items-center gap-1.5">
                  <span className="text-[11px] text-ink/30">已应用：</span>
                  {Object.entries(paramRanges).map(([key, r]) => {
                    const opt = PARAM_FILTER_OPTIONS.find((o) => o.key === key);
                    return (
                      <ActiveTag
                        key={key}
                        label={`${opt?.label ?? key}: ${rangeLabel(r)}`}
                        onClear={() => removeParamRange(key)}
                      />
                    );
                  })}
                </div>
              )}
            </div>
          </FilterRow>
        </div>

        {/* 已应用筛选标签 */}
        {hasFilter && (
          <div className="flex flex-wrap items-center gap-1.5 mb-4">
            {q && <ActiveTag label={`关键词: ${q}`} onClear={() => { setInput(""); setDebouncedInput(""); }} />}
            {group && group.split(",").map(g => (
              <ActiveTag key={g} label={g} onClear={() => toggleMultiSelect("group", g)} />
            ))}
            {category && category.split(",").map(c => (
              <ActiveTag key={c} label={c} onClear={() => toggleMultiSelect("category", c)} />
            ))}
            {brand && <ActiveTag label={brand} onClear={() => setBrand("")} />}
            {spec && <ActiveTag label={`规格: ${spec}`} onClear={() => { setSpec(""); setSpecInput(""); }} />}
            {(priceRange.min || priceRange.max) && (
              <ActiveTag label={`价格: ${rangeLabel(priceRange, "元")}`} onClear={clearPriceRange} />
            )}
            {Object.entries(paramRanges).map(([key, r]) => {
              const opt = PARAM_FILTER_OPTIONS.find((o) => o.key === key);
              return (
                <ActiveTag
                  key={key}
                  label={`${opt?.label ?? key}: ${rangeLabel(r)}`}
                  onClear={() => removeParamRange(key)}
                />
              );
            })}
            <button
              onClick={resetAll}
              className="text-xs text-ink/40 hover:text-ink transition-colors"
            >
              清空全部
            </button>
          </div>
        )}

        {/* 加载中 */}
        {loading && (
          <div className="flex items-center justify-center py-24">
            <Loader2 className="w-7 h-7 text-accent animate-spin" />
            <span className="ml-3 text-sm text-ink/40">搜索中...</span>
          </div>
        )}

        {/* 错误 */}
        {!loading && error && (
          <div className="flex flex-col items-center justify-center py-20">
            <div className="flex items-center justify-center w-14 h-14 rounded-2xl bg-red-500/10 border border-red-500/20 mb-4">
              <AlertTriangle className="w-7 h-7 text-red-400" />
            </div>
            <p className="text-sm text-red-400 font-medium">{error}</p>
            <button
              onClick={() => setPage((p) => p)}
              className="mt-4 inline-flex items-center gap-1.5 px-4 py-2 rounded-xl bg-surface/[0.05] border border-line/10 text-ink/70 hover:text-ink hover:border-line/25 text-sm transition-all"
            >
              <RotateCcw className="w-3.5 h-3.5" /> 重试
            </button>
          </div>
        )}

        {/* 空状态：无缓存 */}
        {!loading && !error && noCache && (
          <div className="flex flex-col items-center justify-center py-24 text-center">
            <PackageOpen className="w-14 h-14 mb-4 text-ink/15" />
            <p className="text-sm text-ink/50 font-medium">暂无商品缓存数据</p>
            <p className="text-xs text-ink/30 mt-1 mb-5">搜索基于挑货缓存，请先在首页启动挑货预取商品</p>
            <button
              onClick={() => navigate("/")}
              className="inline-flex items-center gap-1.5 px-4 py-2 rounded-xl bg-gradient-to-r from-accent to-accent/70 text-white text-sm font-medium shadow-lg shadow-accent/20 transition-all hover:opacity-90"
            >
              <Database className="w-4 h-4" /> 去挑货
            </button>
          </div>
        )}

        {/* 空状态：无匹配 */}
        {!loading && !error && data && data.total === 0 && !noCache && (
          <div className="flex flex-col items-center justify-center py-24 text-center">
            <Search className="w-12 h-12 mb-4 text-ink/15" />
            <p className="text-sm text-ink/50">未找到匹配商品</p>
            <p className="text-xs text-ink/30 mt-1">请尝试其他关键词或清除筛选条件</p>
            {hasFilter && (
              <button
                onClick={resetAll}
                className="mt-5 inline-flex items-center gap-1.5 px-4 py-2 rounded-xl bg-surface/[0.05] border border-line/10 text-ink/70 hover:text-ink hover:border-line/25 text-sm transition-all"
              >
                <RotateCcw className="w-3.5 h-3.5" /> 清空筛选
              </button>
            )}
          </div>
        )}

        {/* 结果列表 */}
        {!loading && !error && data && data.total > 0 && (
          <>
            {/* 桌面端表格（与品牌商品列表同款详细行：参数/库存状态/MOQ/数据手册） */}
            <div className="hidden md:block overflow-x-auto rounded-xl border border-line/[0.06] bg-surface/[0.02]">
              <table className="w-full">
                <thead>
                  <tr className="border-b border-line/[0.06] bg-surface/[0.03]">
                    <th className="w-14 py-3 px-2 text-left text-xs font-medium text-ink/30">图片</th>
                    <th className="py-3 px-2 text-left text-xs font-medium text-ink/30">编号</th>
                    <th className="py-3 px-2 text-left text-xs font-medium text-ink/30">商品名称</th>
                    <th className="py-3 px-2 text-left text-xs font-medium text-ink/30">品牌</th>
                    <th className="py-3 px-2 text-left text-xs font-medium text-ink/30">分类路径</th>
                    <th className="w-24 py-3 px-2 text-right text-xs font-medium text-ink/30">单价</th>
                    <th className="w-24 py-3 px-2 text-right text-xs font-medium text-ink/30">起购价</th>
                    <th className="w-24 py-3 px-2 text-center text-xs font-medium text-ink/30">库存</th>
                    <th className="w-20 py-3 px-2 text-center text-xs font-medium text-ink/30">MOQ</th>
                    <th className="w-20 py-3 px-2 text-center text-xs font-medium text-ink/30">操作</th>
                  </tr>
                </thead>
                <tbody>
                  {data.products.map((p) => (
                    <ProductRow
                      key={p.product_id}
                      product={p}
                      onOpenDetail={setDetailProduct}
                      showBrand
                      showCategoryPath
                    />
                  ))}
                </tbody>
              </table>
            </div>

            {/* 移动端卡片（含关键参数/规格/库存状态/MOQ 详情） */}
            <div className="md:hidden space-y-2.5">
              {data.products.map((p) => {
                const st = stockStyle(p);
                return (
                  <div
                    key={p.product_id}
                    onClick={() => setDetailProduct(p)}
                    className="p-3 rounded-xl border border-line/[0.06] bg-surface/[0.02] cursor-pointer hover:bg-surface/[0.04] transition-colors"
                  >
                    <div className="flex gap-3">
                      <ProductImage src={p.image_url} alt={p.product_name} className="w-16 h-16 rounded-lg shrink-0" />
                      <div className="flex-1 min-w-0">
                        <p className="text-sm font-medium text-ink truncate">{p.product_name}</p>
                        <p className="text-[11px] text-ink/30 font-mono mt-0.5">{p.product_id}</p>
                        <div className="flex flex-wrap items-center gap-1.5 mt-1.5 text-[11px]">
                          <span className="px-1.5 py-0.5 rounded bg-ink/[0.06] text-ink/40">{p.group || "其他"}</span>
                          <span className="text-ink/15">/</span>
                          <span className="px-1.5 py-0.5 rounded bg-sky-500/10 border border-sky-500/20 text-sky-400">
                            {p.product_type || "其他"}
                          </span>
                        </div>
                        <div className="flex items-center justify-between mt-2">
                          <span className="text-[11px] text-ink/40">{p.brand_name}</span>
                          <div className="text-right">
                            <span className="text-sm font-semibold text-accent">¥{p.price?.toFixed(4)}</span>
                            <span className="text-[11px] text-ink/35 ml-2">
                              起购 ¥{(p.price * (p.moq || 1)).toFixed(4)}
                            </span>
                          </div>
                        </div>
                      </div>
                    </div>
                    {/* 关键参数 / 结构化参数 / 规格（与桌面端一致的信息密度） */}
                    {p.param_text && (
                      <p className="mt-2 inline-flex items-center rounded-md bg-cyan-500/10 border border-cyan-500/20 px-2 py-0.5 text-xs font-medium text-cyan-300">
                        {p.param_text}
                      </p>
                    )}
                    {p.param_map && Object.keys(p.param_map).length > 0 && (
                      <div className="mt-1.5 flex flex-wrap gap-1">
                        {Object.entries(p.param_map)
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
                    {p.specs && (
                      <p className="text-xs text-ink/30 mt-1.5 line-clamp-2">{p.specs}</p>
                    )}
                    <div className="mt-2 flex flex-wrap items-center gap-x-3 gap-y-1 text-[11px]">
                      <span className={`inline-flex items-center px-2 py-0.5 rounded-md text-xs border ${st.bg} ${st.color}`}>
                        {st.label}
                        {p.stock > 0 && <span className="ml-1 opacity-60">{p.stock >= 1000 ? `${(p.stock / 1000).toFixed(0)}k` : p.stock}</span>}
                      </span>
                      <span className="text-ink/50 font-mono">MOQ {p.moq || 1}</span>
                      {p.min_buy_number && p.min_buy_number > (p.moq || 1) && (
                        <span className="text-orange-400/60">起订 {p.min_buy_number}</span>
                      )}
                      {p.encapsulation_number && (
                        <span className="text-ink/30">整盘 {p.encapsulation_number}{p.encapsulation_unit || ""}</span>
                      )}
                    </div>
                  </div>
                );
              })}
            </div>

            <Pagination
              page={data.page}
              totalPages={data.total_pages}
              total={data.total}
              onChange={(p) => setPage(p)}
              searchMode={hasFilter}
            />
          </>
        )}
      </main>

      <ProductDetailModal />
    </div>
  );
}

/** 筛选行（标题 + 横向滚动 chips） */
function FilterRow({ title, children }: { title: string; children: React.ReactNode }) {
  return (
    <div className="flex items-start gap-3">
      <span className="shrink-0 text-xs text-ink/30 leading-7 pt-0.5 w-10">{title}</span>
      <div className="flex-1 flex flex-wrap items-center gap-1.5">{children}</div>
    </div>
  );
}

function FilterChip({
  active,
  onClick,
  label,
}: {
  active: boolean;
  onClick: () => void;
  label: string;
}) {
  return (
    <button
      onClick={onClick}
      className={`px-2.5 py-1 rounded-lg text-xs border transition-all whitespace-nowrap ${
        active
          ? "bg-accent/15 border-accent/30 text-accent"
          : "bg-surface/[0.03] border-line/[0.08] text-ink/40 hover:text-ink/70"
      }`}
    >
      {label}
    </button>
  );
}

function ActiveTag({ label, onClear }: { label: string; onClear: () => void }) {
  return (
    <span className="inline-flex items-center gap-1.5 px-2.5 py-1 rounded-lg bg-accent/10 border border-accent/25 text-xs text-accent">
      {label}
      <button onClick={onClear} aria-label={`清除 ${label}`} className="hover:opacity-70">
        <X className="w-3 h-3" />
      </button>
    </span>
  );
}
