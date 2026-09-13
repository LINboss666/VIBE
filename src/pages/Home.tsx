import { useEffect, useState } from "react";
import { AlertTriangle, RotateCcw, PanelLeftClose, PanelLeftOpen } from "lucide-react";
import { useAppStore } from "@/store/useAppStore";
import { fetchBrands, fetchBrandTypes } from "@/lib/api";
import type { BrandTypeItem } from "@/types";
import Header from "@/components/Header";
import CouponCategories from "@/components/CouponCategories";
import CouponStats from "@/components/CouponStats";
import PickPanel from "@/components/PickPanel";
import ProductList from "@/components/ProductList";
import ProductDetailModal from "@/components/ProductDetailModal";
import ComboBar from "@/components/ComboBar";

export default function Home() {
  const { setBrands, setLoading, setError, error, selectedProducts, setBrandTypes } = useAppStore();
  const [reloadKey, setReloadKey] = useState(0);
  const [sidebarOpen, setSidebarOpen] = useState(true);

  const loadBrands = () => {
    setLoading(true);
    fetchBrands()
      .then((data) => {
        setBrands(data.brands, data.last_updated);
        setError(null);
      })
      .catch((err: Error) => {
        setError(err.message || "品牌数据加载失败");
      })
      .finally(() => setLoading(false));
  };

  // 加载品牌 → 类型分布（供左侧品牌栏类型标签使用；后台采样未就绪时轮询等待）
  const loadBrandTypes = (attempt = 0) => {
    fetchBrandTypes()
      .then((data) => {
        // 增量数据：先渲染已完成品牌的类型标签，未就绪则继续轮询
        if (data.brands?.length) {
          const map: Record<string, BrandTypeItem[]> = {};
          data.brands.forEach((b) => {
            map[b.brand_id] = b.types;
          });
          setBrandTypes(map);
        }
        if (!data.ready && attempt < 120) {
          setTimeout(() => loadBrandTypes(attempt + 1), 5000);
        }
      })
      .catch(() => {
        if (attempt < 120) setTimeout(() => loadBrandTypes(attempt + 1), 5000);
      });
  };

  useEffect(() => {
    loadBrandTypes();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [reloadKey]);

  useEffect(() => {
    loadBrands();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [reloadKey, setBrands, setLoading, setError]);

  return (
    <div className="min-h-screen bg-[rgb(var(--bg-base))]">
      <Header />

      {error && (
        <div className="mx-6 mt-4 flex items-center gap-3 px-4 py-3 rounded-xl bg-red-500/10 border border-red-500/25">
          <AlertTriangle className="w-5 h-5 text-red-400 shrink-0" />
          <p className="text-sm text-red-400 flex-1">{error}</p>
          <button
            onClick={() => setReloadKey((k) => k + 1)}
            className="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-lg bg-surface/5 border border-line/10 text-ink/70 hover:text-ink hover:border-line/25 text-sm transition-all"
          >
            <RotateCcw className="w-3.5 h-3.5" /> 重试
          </button>
        </div>
      )}

      <main className="flex gap-0 h-[calc(100vh-4rem)]">
        {/* Left: Brand Sidebar (collapsible) */}
        <aside
          className={`shrink-0 overflow-y-auto border-r border-line/[0.06] transition-all duration-300 ease-in-out ${
            sidebarOpen ? "w-[340px] xl:w-[400px] p-4 xl:p-5" : "w-0 overflow-hidden p-0 border-r-0"
          }`}
        >
          <div className="flex items-center justify-between mb-3">
            <h2 className="text-xs font-semibold text-ink/40 uppercase tracking-wider">
              品牌优惠券
            </h2>
            <button
              onClick={() => setSidebarOpen(false)}
              className="p-1 rounded-md text-ink/25 hover:text-ink/50 hover:bg-surface/[0.04] transition-colors"
              title="收起侧栏"
            >
              <PanelLeftClose className="w-4 h-4" />
            </button>
          </div>
          <PickPanel />
          <CouponStats />
          <CouponCategories />
        </aside>

        {/* Sidebar toggle when collapsed */}
        {!sidebarOpen && (
          <button
            onClick={() => setSidebarOpen(true)}
            className="shrink-0 w-10 flex items-start justify-center pt-4 border-r border-line/[0.06] text-ink/25 hover:text-ink/50 hover:bg-surface/[0.02] transition-colors"
            title="展开侧栏"
          >
            <PanelLeftOpen className="w-4 h-4" />
          </button>
        )}

        {/* Right: Product List */}
        <section className="flex-1 overflow-y-auto">
          <div className="p-4 xl:p-6">
            <ProductList />
          </div>

          {/* ComboBar embedded in the product section */}
          {selectedProducts.length > 0 && <ComboBar />}
        </section>
      </main>

      {/* Product Detail Modal */}
      <ProductDetailModal />
    </div>
  );
}
