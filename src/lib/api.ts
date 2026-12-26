import type {
  BrandsResponse,
  ProductsResponse,
  RefreshProductsSummary,
  ProductDetailRefresh,
  BrandDetail,
  RecommendedResponse,
  CalculateRequest,
  CalculateResponse,
  CouponsResponse,
  BrandTypesResponse,
  CookiesResponse,
  CookieStatus,
  CookieValidateTask,
  CookieAcquireTask,
  PickTask,
  PickBrandProducts,
  SearchParams,
  SearchResponse,
  SearchSuggestResponse,
} from "@/types";

const BASE = "/api";

async function fetchJson<T>(url: string, options?: RequestInit): Promise<T> {
  let res: Response;
  try {
    res = await fetch(url, options);
  } catch {
    // 网络层失败（后端未启动/已关闭）：给出明确提示，而不是 "Failed to fetch"
    throw new Error(
      "无法连接后端服务，请确认后端已启动（项目根目录运行 .venv\\Scripts\\python.exe -m backend.main），或将后端注册为开机自启服务"
    );
  }
  if (!res.ok) {
    // 优先提取后端返回的明确错误信息（FastAPI 的 detail 字段）
    let detail = "";
    try {
      const body = await res.json();
      detail = body?.detail || "";
    } catch {
      /* 非 JSON 响应，忽略 */
    }
    const err = new Error(detail || `请求失败(${res.status})`) as Error & { status?: number };
    err.status = res.status; // 供上层区分 429（计算繁忙可重试）/ 404 / 422 等
    throw err;
  }
  return res.json();
}

export async function fetchBrands(): Promise<BrandsResponse> {
  return fetchJson<BrandsResponse>(`${BASE}/brands`);
}

/** 商品分页查询参数 */
export interface ProductQuery {
  page?: number;
  page_size?: number;
  /** 品牌内搜索关键词 */
  q?: string;
  /** 类型过滤 */
  type?: string;
}

function buildQuery(params?: ProductQuery): string {
  if (!params) return "";
  const sp = new URLSearchParams();
  if (params.page) sp.set("page", String(params.page));
  if (params.page_size) sp.set("page_size", String(params.page_size));
  if (params.q) sp.set("q", params.q);
  if (params.type) sp.set("type", params.type);
  const s = sp.toString();
  return s ? `?${s}` : "";
}

/** 分页按需加载：仅请求当前页商品（默认每页 50 条） */
export async function fetchProducts(
  brandId: string,
  params?: ProductQuery
): Promise<ProductsResponse> {
  return fetchJson<ProductsResponse>(
    `${BASE}/brands/${brandId}/products${buildQuery(params)}`
  );
}

/**
 * 「更新商品」：重爬该品牌商品列表并与缓存对比新增/消失；已有商品不做 MOQ 增强，只有新增商品才增强 MOQ。
 * 返回首页数据 + refresh 摘要（added_count / removed_count / enhanced_count …）。
 */
export async function refreshBrandProducts(
  brandId: string,
  params?: ProductQuery
): Promise<ProductsResponse & { refresh: RefreshProductsSummary }> {
  return fetchJson<ProductsResponse & { refresh: RefreshProductsSummary }>(
    `${BASE}/brands/${brandId}/products/refresh${buildQuery(params)}`,
    { method: "POST" }
  );
}

/** 点开某个商品时单独爬这一个商品的详情页（提取真实起订量 MOQ，只发 1 次请求） */
export async function refreshProductDetail(productId: string): Promise<ProductDetailRefresh> {
  return fetchJson<ProductDetailRefresh>(`${BASE}/products/${encodeURIComponent(productId)}/detail-refresh`, {
    method: "POST",
  });
}

export async function fetchBrandDetail(
  brandId: string
): Promise<BrandDetail> {
  return fetchJson<BrandDetail>(`${BASE}/brands/${brandId}/detail`);
}

export async function fetchRecommendedBrands(): Promise<RecommendedResponse> {
  return fetchJson<RecommendedResponse>(`${BASE}/brands/recommended`);
}

export async function fetchBrandTypes(): Promise<BrandTypesResponse> {
  return fetchJson<BrandTypesResponse>(`${BASE}/brands/types`);
}

export async function fetchCoupons(): Promise<CouponsResponse> {
  return fetchJson<CouponsResponse>(`${BASE}/coupons`);
}

export async function fetchCookies(): Promise<CookiesResponse> {
  return fetchJson<CookiesResponse>(`${BASE}/cookies`);
}

export async function fetchCookieStatus(): Promise<CookieStatus> {
  return fetchJson<CookieStatus>(`${BASE}/cookies/status`);
}

/** 后端显式用 Chrome（其次 Edge）打开立创登录页的结果；fallback=true 表示退回系统默认浏览器 */
export interface OpenLoginResult {
  opened: boolean;
  browser: string;
  browser_label: string;
  exe?: string;
  fallback?: boolean;
}

/**
 * 用 Chrome（其次 Edge）打开立创登录页 —— 后端直接启动 chrome.exe，不走 window.open()。
 * 登录态从 Chrome 配置目录导出；若走系统默认浏览器（如 QQ 浏览器）登录，Chrome 的 Cookie 不会更新。
 */
export async function openLoginPage(): Promise<OpenLoginResult> {
  return fetchJson<OpenLoginResult>(`${BASE}/cookies/open-login`, {
    method: "POST",
  });
}

/** 启动后台并行验证：静态有效期 + 动态探测立创商城会话 */
export async function startCookieValidate(): Promise<{ task_id: string }> {
  return fetchJson<{ task_id: string }>(`${BASE}/cookies/validate`, {
    method: "POST",
  });
}

export async function fetchCookieValidate(taskId: string): Promise<CookieValidateTask> {
  return fetchJson<CookieValidateTask>(`${BASE}/cookies/validate/${taskId}`);
}

/** 清除旧 Cookie 并获取最新登录态（备份→导出→原子替换，失败自动恢复） */
export async function startCookieAcquire(): Promise<{ task_id: string }> {
  return fetchJson<{ task_id: string }>(`${BASE}/cookies/acquire`, {
    method: "POST",
  });
}

export async function fetchCookieAcquire(taskId: string): Promise<CookieAcquireTask> {
  return fetchJson<CookieAcquireTask>(`${BASE}/cookies/acquire/${taskId}`);
}

// ===== 挑货（全品牌商品预取 + 可配置缓存） =====

/** 启动挑货：后台批量爬取全部优惠品牌商品写入缓存；force=true 忽略缓存强制重爬（用于重新获取 Cookie 后重跑 MOQ 增强） */
export async function startPick(force = false): Promise<{ task_id: string; status: string }> {
  return fetchJson<{ task_id: string; status: string }>(`${BASE}/pick/start`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ force }),
  });
}

/** 请求停止挑货（已缓存品牌保留，下次启动自动续爬） */
export async function stopPick(): Promise<{ status: string }> {
  return fetchJson<{ status: string }>(`${BASE}/pick/stop`, {
    method: "POST",
  });
}

/** 清除全部挑货缓存（磁盘文件 + 内存缓存），下次挑货全量重爬 */
export async function clearPickCache(): Promise<{ cleared_brands: number }> {
  return fetchJson<{ cleared_brands: number }>(`${BASE}/pick/clear`, {
    method: "POST",
  });
}

/** 挑货任务状态 + 缓存概况 */
export async function fetchPickStatus(): Promise<PickTask> {
  return fetchJson<PickTask>(`${BASE}/pick/status`);
}

/** 读取挑货缓存有效期配置（天） */
export async function fetchPickConfig(): Promise<{ cache_days: number }> {
  return fetchJson<{ cache_days: number }>(`${BASE}/pick/config`);
}

/** 保存挑货缓存有效期配置（天，范围 1-30），持久化到磁盘 */
export async function savePickConfig(
  cacheDays: number
): Promise<{ cache_days: number; saved: boolean; error?: string }> {
  return fetchJson<{ cache_days: number; saved: boolean; error?: string }>(
    `${BASE}/pick/config`,
    {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ cache_days: cacheDays }),
    }
  );
}

/** 挑货缓存即时读取（分页按需加载：已缓存品牌直接返回当前页商品；未缓存返回 404） */
export async function fetchPickBrandProducts(
  brandId: string,
  params?: ProductQuery
): Promise<PickBrandProducts> {
  return fetchJson<PickBrandProducts>(
    `${BASE}/pick/${brandId}/products${buildQuery(params)}`
  );
}

export async function calculateCombo(
  req: CalculateRequest
): Promise<CalculateResponse> {
  return fetchJson<CalculateResponse>(`${BASE}/calculate`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(req),
  });
}

// ===== 全站商品搜索（基于挑货缓存） =====

/** 搜索建议：按关键词模糊匹配相关分类与品牌 */
export async function fetchSearchSuggest(q: string): Promise<SearchSuggestResponse> {
  const sp = new URLSearchParams();
  if (q) sp.set("q", q);
  const s = sp.toString();
  return fetchJson<SearchSuggestResponse>(
    `${BASE}/search/suggest${s ? `?${s}` : ""}`
  );
}

/** 元器件库 .md 导出结果 */
export interface ExportMarkdownResult {
  filename: string;
  download_url: string;
  count: number;
  size: number;
  /** full=全量导出；filtered=按筛选条件导出全部匹配页 */
  scope: "full" | "filtered";
  filters: Record<string, string>;
}

/** 将缓存商品库导出为 .md：携带筛选参数时导出筛选结果，否则导出全量 */
export async function exportMarkdown(params: SearchParams): Promise<ExportMarkdownResult> {
  const { page: _page, page_size: _pageSize, ...filters } = params;
  return fetchJson<ExportMarkdownResult>(`${BASE}/export/markdown`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(filters),
  });
}

/** 全站数据导出结果 */
export interface ExportFullResult {
  filename: string;
  download_url: string;
  brand_count: number;
  product_count: number;
  size: number;
}

/** 全站数据导出（品牌列表 + 优惠券 + 品牌分析 + 全量商品库），生成综合 .md 文件 */
export async function exportFull(): Promise<ExportFullResult> {
  return fetchJson<ExportFullResult>(`${BASE}/export/full`, { method: "POST" });
}

function buildSearchQuery(params?: SearchParams): string {
  if (!params) return "";
  const sp = new URLSearchParams();
  if (params.q) sp.set("q", params.q);
  if (params.group) sp.set("group", params.group);
  if (params.category) sp.set("category", params.category);
  if (params.brand) sp.set("brand", params.brand);
  if (params.spec) sp.set("spec", params.spec);
  if (params.sort) sp.set("sort", params.sort);
  if (params.page) sp.set("page", String(params.page));
  if (params.page_size) sp.set("page_size", String(params.page_size));
  // 价格/参数区间（容值/电压/阻值/频率/电流/功率/间距）
  const RANGE_KEYS = [
    "price_min", "price_max",
    "cap_min", "cap_max", "volt_min", "volt_max", "ohm_min", "ohm_max",
    "hz_min", "hz_max", "amp_min", "amp_max", "watt_min", "watt_max",
    "gap_min", "gap_max",
  ] as const;
  for (const k of RANGE_KEYS) {
    const v = (params as Record<string, unknown>)[k];
    if (typeof v === "string" && v) sp.set(k, v);
  }
  const s = sp.toString();
  return s ? `?${s}` : "";
}

/** 跨品牌商品搜索（分页 + 排序 + 分类/品牌/规格过滤） */
export async function searchProducts(
  params?: SearchParams
): Promise<SearchResponse> {
  return fetchJson<SearchResponse>(
    `${BASE}/search${buildSearchQuery(params)}`
  );
}

export async function refreshCache(): Promise<void> {
  await fetch(`${BASE}/refresh`, { method: "POST" });
}
