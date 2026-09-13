import { create } from "zustand";
import type { BrandCoupon, BrandDetail, BrandTypeItem, Product, ComboItem } from "@/types";

interface AppState {
  brands: BrandCoupon[];
  selectedBrandId: string | null;
  products: Product[];
  selectedProducts: Product[];
  comboResult: ComboItem[] | null;
  comboTotal: number;
  comboSaved: number;
  loading: boolean;
  productsLoading: boolean;
  searchQuery: string;
  lastUpdated: string;
  error: string | null;
  productsError: string | null;
  detailProduct: Product | null;
  brandDetail: BrandDetail | null;
  // 品牌 → 类型分布（用于左侧品牌栏类型标签）
  brandTypes: Record<string, BrandTypeItem[]>;

  setBrands: (brands: BrandCoupon[], lastUpdated: string) => void;
  setSelectedBrand: (brandId: string | null) => void;
  setProducts: (products: Product[]) => void;
  setError: (msg: string | null) => void;
  setProductsError: (msg: string | null) => void;
  setLoading: (loading: boolean) => void;
  setProductsLoading: (loading: boolean) => void;
  setSearchQuery: (query: string) => void;
  toggleProduct: (product: Product) => void;
  setSelectedProducts: (products: Product[]) => void;
  setComboResult: (items: ComboItem[], total: number, saved: number) => void;
  clearCombo: () => void;
  clearSelection: () => void;
  setDetailProduct: (product: Product | null) => void;
  setBrandDetail: (detail: BrandDetail | null) => void;
  setBrandTypes: (map: Record<string, BrandTypeItem[]>) => void;
}

export const useAppStore = create<AppState>((set, get) => ({
  brands: [],
  selectedBrandId: null,
  products: [],
  selectedProducts: [],
  comboResult: null,
  comboTotal: 0,
  comboSaved: 0,
  loading: false,
  productsLoading: false,
  searchQuery: "",
  lastUpdated: "",
  error: null,
  productsError: null,
  detailProduct: null,
  brandDetail: null,
  brandTypes: {},

  setBrands: (brands, lastUpdated) =>
    set({ brands, lastUpdated }),

  setSelectedBrand: (brandId) =>
    set({ selectedBrandId: brandId, products: [], productsError: null, brandDetail: null }),

  setProducts: (products) => set({ products }),

  setError: (msg) => set({ error: msg }),

  setProductsError: (msg) => set({ productsError: msg }),

  setLoading: (loading) => set({ loading }),

  setProductsLoading: (loading) => set({ productsLoading: loading }),

  setSearchQuery: (query) => set({ searchQuery: query }),

  toggleProduct: (product) => {
    const { selectedProducts } = get();
    const exists = selectedProducts.find(
      (p) => p.product_id === product.product_id
    );
    if (exists) {
      set({
        selectedProducts: selectedProducts.filter(
          (p) => p.product_id !== product.product_id
        ),
      });
    } else {
      set({ selectedProducts: [...selectedProducts, product] });
    }
  },

  setSelectedProducts: (products) => set({ selectedProducts: products }),

  setComboResult: (items, total, saved) =>
    set({ comboResult: items, comboTotal: total, comboSaved: saved }),

  clearCombo: () =>
    set({
      comboResult: null,
      comboTotal: 0,
      comboSaved: 0,
    }),

  clearSelection: () => set({ selectedProducts: [] }),

  setDetailProduct: (product) => set({ detailProduct: product }),

  setBrandDetail: (detail) => set({ brandDetail: detail }),

  setBrandTypes: (map) => set({ brandTypes: map }),
}));
