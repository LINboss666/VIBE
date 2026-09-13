import { useEffect, useRef, useState } from "react";
import { useNavigate } from "react-router-dom";
import { RefreshCw, Search, Zap, Box, Loader2 } from "lucide-react";
import { useAppStore } from "@/store/useAppStore";
import { refreshCache, fetchBrands, fetchSearchSuggest } from "@/lib/api";
import type { SearchSuggestResponse } from "@/types";
import InstallPrompt from "@/components/InstallPrompt";
import ThemeSwitcher from "@/components/ThemeSwitcher";
import CookiePanel from "@/components/CookiePanel";

const SUGGEST_DEBOUNCE_MS = 200;

export default function Header() {
  const { setBrands, setLoading, setError, searchQuery, setSearchQuery, lastUpdated } =
    useAppStore();
  const navigate = useNavigate();

  // 搜索建议（分类 + 品牌）
  const [suggest, setSuggest] = useState<SearchSuggestResponse | null>(null);
  const [showSuggest, setShowSuggest] = useState(false);
  const [suggestLoading, setSuggestLoading] = useState(false);
  const wrapRef = useRef<HTMLDivElement>(null);
  const seqRef = useRef(0);

  // 输入防抖后拉取建议；空输入直接清空
  useEffect(() => {
    const kw = searchQuery.trim();
    if (!kw) {
      seqRef.current += 1;
      setSuggest(null);
      setSuggestLoading(false);
      return;
    }
    const seq = ++seqRef.current;
    setSuggestLoading(true);
    const t = setTimeout(async () => {
      try {
        const r = await fetchSearchSuggest(kw);
        if (seq === seqRef.current) setSuggest(r);
      } catch {
        if (seq === seqRef.current) setSuggest(null);
      } finally {
        if (seq === seqRef.current) setSuggestLoading(false);
      }
    }, SUGGEST_DEBOUNCE_MS);
    return () => clearTimeout(t);
  }, [searchQuery]);

  // 点击外部关闭建议下拉
  useEffect(() => {
    const onClick = (e: MouseEvent) => {
      if (wrapRef.current && !wrapRef.current.contains(e.target as Node)) {
        setShowSuggest(false);
      }
    };
    document.addEventListener("mousedown", onClick);
    return () => document.removeEventListener("mousedown", onClick);
  }, []);

  const handleRefresh = async () => {
    setLoading(true);
    try {
      await refreshCache();
      const data = await fetchBrands();
      setBrands(data.brands, data.last_updated);
      setError(null);
    } catch (err) {
      const msg = err instanceof Error ? err.message : "品牌数据刷新失败";
      setError(msg);
    } finally {
      setLoading(false);
    }
  };

  /** 跳转全站搜索页 */
  const goSearch = (kw: string) => {
    const q = kw.trim();
    if (!q) return;
    setShowSuggest(false);
    navigate(`/search?q=${encodeURIComponent(q)}`);
  };

  const hasSuggest =
    showSuggest && suggest && (suggest.categories.length > 0 || suggest.brands.length > 0);

  return (
    <header className="h-16 border-b border-line/10 bg-[rgb(var(--bg-base))]/80 backdrop-blur-xl flex items-center px-6 gap-4 sticky top-0 z-40">
      <div className="flex items-center gap-3">
        <div className="w-9 h-9 rounded-lg bg-gradient-to-br from-accent to-accent/60 flex items-center justify-center shadow-lg shadow-accent/20">
          <Zap className="w-5 h-5 text-white" />
        </div>
        <div>
          <h1 className="text-lg font-bold text-ink tracking-tight">
            立创样品券<span className="text-accent">凑单助手</span>
          </h1>
        </div>
      </div>

      <div className="flex-1 max-w-md mx-auto">
        <div className="relative" ref={wrapRef}>
          <Search className="absolute left-3 top-1/2 -translate-y-1/2 w-4 h-4 text-ink/30" />
          <input
            type="text"
            placeholder="搜索品牌 / 商品分类..."
            value={searchQuery}
            onChange={(e) => setSearchQuery(e.target.value)}
            onFocus={() => setShowSuggest(true)}
            onKeyDown={(e) => {
              if (e.key === "Enter") goSearch(searchQuery);
            }}
            className="w-full bg-surface/5 border border-line/10 rounded-lg pl-10 pr-10 py-2 text-sm text-ink placeholder-ink/30 focus:outline-none focus:border-accent/50 focus:bg-surface/[0.07] transition-all"
          />
          {suggestLoading && (
            <Loader2 className="absolute right-3 top-1/2 -translate-y-1/2 w-3.5 h-3.5 text-ink/25 animate-spin" />
          )}

          {/* 搜索建议下拉（分类 + 品牌） */}
          {hasSuggest && (
            <div className="absolute left-0 right-0 top-full mt-2 rounded-xl border border-line/10 bg-[rgb(var(--bg-base))] shadow-2xl shadow-black/30 z-50 overflow-hidden">
              {suggest.categories.length > 0 && (
                <div className="px-3 pt-2.5 pb-1">
                  <p className="text-[10px] text-ink/30 font-medium uppercase tracking-wider mb-1.5">
                    商品分类
                  </p>
                  {suggest.categories.map((c) => (
                    <button
                      key={c.name}
                      onMouseDown={(e) => e.preventDefault()}
                      onClick={() => {
                        goSearch(c.name);
                        setSearchQuery("");
                      }}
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
                  <p className="text-[10px] text-ink/30 font-medium uppercase tracking-wider mb-1.5">
                    品牌
                  </p>
                  {suggest.brands.map((b) => (
                    <button
                      key={b.brand_id}
                      onMouseDown={(e) => e.preventDefault()}
                      onClick={() => {
                        goSearch(b.brand_name);
                        setSearchQuery("");
                      }}
                      className="w-full flex items-center gap-2 px-2 py-1.5 rounded-lg text-left hover:bg-surface/[0.06] transition-colors"
                    >
                      <span className="flex-1 min-w-0">
                        <span className="block text-sm text-ink truncate">{b.brand_name}</span>
                        <span className="block text-[11px] text-ink/30">
                          {b.product_count} 件商品
                        </span>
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

      <div className="flex items-center gap-4">
        {lastUpdated && (
          <span className="text-xs text-ink/40 hidden sm:inline">
            更新于 {new Date(lastUpdated).toLocaleTimeString("zh-CN")}
          </span>
        )}
        <InstallPrompt />
        <ThemeSwitcher />
        <CookiePanel />
        <button
          onClick={handleRefresh}
          className="flex items-center gap-1.5 px-3 py-1.5 rounded-lg bg-surface/5 border border-line/10 text-ink/70 hover:bg-surface/10 hover:text-ink hover:border-line/20 transition-all text-sm"
        >
          <RefreshCw className="w-4 h-4" />
          <span className="hidden sm:inline">刷新</span>
        </button>
      </div>
    </header>
  );
}
