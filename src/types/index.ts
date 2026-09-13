export interface BrandCoupon {
  brand_id: string;
  brand_name: string;
  brand_logo?: string;
  brand_intro?: string;
  coupon_amount: number;
  coupon_threshold: number;
  product_count: number;
}

export interface BrandDetail {
  brand: BrandCoupon;
  intro: string;
  product_count: number;
  type_distribution: [string, number][];
  datasheet_count: number;
  price_range: number[];
  total_stock: number;
  last_updated: string;
}

export interface RecommendedBrand {
  brand_id: string;
  brand_name: string;
  brand_logo?: string;
  coupon_amount: number;
  coupon_threshold: number;
  score: number;
  rank: number;
  strengths: string[];
  metrics: {
    sample_count: number;
    total_stock: number;
    max_stock: number;
    recent_sales: number;
    type_count: number;
    datasheet_ratio: number;
    avg_price: number;
  };
}

export interface BrandTypeItem {
  type: string;
  count: number;
}

export interface BrandTypesEntry {
  brand_id: string;
  brand_name: string;
  types: BrandTypeItem[];
}

export interface BrandTypesResponse {
  brands: BrandTypesEntry[];
  ready: boolean;
}

export interface RecommendedResponse {
  recommended: RecommendedBrand[];
  total_analyzed: number;
  built_at: string;
  error?: string;
}

export interface PriceTier {
  start: number;
  price: number;
}

export interface Product {
  product_id: string;
  product_name: string;
  brand_name: string;
  price: number;
  stock: number;
  stock_status: "in_stock" | "low_stock" | "out_of_stock";
  moq: number;
  min_buy_number?: number;
  encapsulation_number?: number;
  encapsulation_unit?: string;
  price_tiers?: PriceTier[];
  image_url?: string;
  image_urls?: string[];
  product_type?: string;
  product_type_code?: string;
  description?: string;
  datasheet_url?: string;
  product_url: string;
  specs?: string;
  // 关键参数：与商品详情页顶部参数摘要一致的文本（如 "10uF ±10% 50V"）
  param_text?: string;
  // 结构化参数键值对（如 { 容值: "10uF", 精度: "±10%" }）
  param_map?: Record<string, string>;
  // 粗分类分组（仅全站搜索索引返回：如 电容器/电阻器/其他）
  group?: string;
}

export interface BrandsResponse {
  brands: BrandCoupon[];
  last_updated: string;
}

export interface ProductsResponse {
  products: Product[];
  brand_id: string;
  brand_name: string;
  last_updated: string;
  /** 分页：当前页商品总数（过滤后） */
  total: number;
  page: number;
  page_size: number;
  total_pages: number;
  /** 类型分布（基于全量商品，供筛选栏显示计数） */
  type_counts: [string, number][];
}

export interface ComboItem {
  product_id: string;
  product_name: string;
  price: number;
  quantity: number;
  subtotal: number;
  product_url?: string;
}

export interface ComboCombination {
  items: ComboItem[];
  total_price: number;
  saved_amount: number;
  meet_threshold: boolean;
}

export interface CalculateResponse {
  combinations: ComboCombination[];
  best_combination: number;
  threshold: number;
  coupon_amount: number;
}

export interface Coupon {
  coupon_id: number;
  coupon_name: string;
  coupon_amount: number | null;
  min_order_money: number | null;
  brand_name: string;
  brand_ids: string;
  catalog_names: string;
  target_url: string;
  partition: string;
  customer_max_num: number | null;
  use_coupon_limit: string | null;
  day_grant_number: number | null;
}

export interface CouponPartitionStat {
  code: string;
  name: string;
  count: number;
}

export interface CouponsResponse {
  coupons: Coupon[];
  partitions: CouponPartitionStat[];
  total_count: number;
  sample_partition: {
    code: string;
    name: string;
    count: number;
    brand_count: number;
  };
  pages_scanned: number;
  source: string;
  last_updated: string;
}

export interface CalculateRequest {
  products: {
    product_id: string;
    price: number;
    moq: number;
    stock: number;
  }[];
  threshold: number;
  coupon_amount: number;
}

export interface CookieInfo {
  name: string;
  value: string;
  domain?: string;
  path?: string;
  /** 过期时间（epoch 秒）；null / 负数表示会话 Cookie */
  expires?: number | null;
  secure?: boolean;
  httpOnly?: boolean;
  /** jar=登录态 cookies.json；current=当前站点浏览器请求携带 */
  source: "jar" | "current";
}

export interface CookiesResponse {
  cookies: CookieInfo[];
  jar_count: number;
  request_count: number;
  jar_file_exists: boolean;
}

export interface CookieStatus {
  exists: boolean;
  count: number;
  lcsc_count: number;
  login_count: number;
  domains: string[];
  last_export: number | null;
  earliest_expiry: number | null;
  valid: boolean;
  /** 验证结论：no_cookie_file / no_login_cookie / session_expired / session_invalid / ok */
  reason: string;
  /** 面向用户的验证结果说明 */
  detail: string;
}

export interface CookieExportTask {
  status: "running" | "done" | "error";
  messages: string[];
  count: number | null;
  path: string | null;
  error: string | null;
}

/** 详情页登录态探测结果（获取 Cookie 成功后自动执行，验证登录态是否被站点接受） */
export interface CookieProbeResult {
  /** true=被反爬拦截（需重新登录）；false=登录态正常；null=探测失败无法判断 */
  auth_blocked: boolean | null;
  /** 探测结束后详情页最终 URL（被拦截时指向 checkbot/登录页） */
  url: string;
  detail: string;
}

/** 登录 Cookie 后台任务：验证任务 result 携带完整验证结果（CookieStatus） */
export interface CookieValidateTask extends CookieExportTask {
  result: CookieStatus | null;
}

/** 登录 Cookie 后台任务：获取任务 result 携带详情页登录态探测结果（CookieProbeResult） */
export interface CookieAcquireTask extends CookieExportTask {
  result: CookieProbeResult | null;
}

export interface PickOverviewBrand {
  brand_name: string;
  product_count: number;
  cached_at: number | null;
  fresh: boolean;
}

export interface PickOverview {
  brand_count: number;
  fresh_count: number;
  total_products: number;
  built_at: number | null;
  /** 缓存有效期（天，用户可配置 1-30） */
  cache_days: number;
  /** 最早缓存过期时间（epoch 秒） */
  expires_at: number | null;
  brands: Record<string, PickOverviewBrand>;
}

export interface PickFailedBrand {
  brand_name: string;
  error: string;
}

export interface PickSummary {
  total: number;
  done: number;
  cached: number;
  excluded: number;
  failed: number;
  failed_brands: PickFailedBrand[];
  product_count: number;
  duration: number;
  cancelled: boolean;
}

export interface PickTask {
  task_id: string;
  status: "idle" | "running" | "done" | "error";
  total: number;
  done: number;
  cached: number;
  failed: number;
  current: string | null;
  progress: number;
  messages: string[];
  errors: PickFailedBrand[];
  started_at: number | null;
  finished_at: number | null;
  cancel_requested: boolean;
  /** 最近一次心跳时间戳（秒，worker 每 5s 刷新；长期不更新 = 任务疑似假死停滞） */
  last_heartbeat: number | null;
  summary: PickSummary | null;
  error: string | null;
  cache: PickOverview;
}

export interface PickBrandProducts {
  brand_id: string;
  brand_name: string;
  products: Product[];
  cached_at: number;
  /** 保存配置时的缓存有效期（天，供前端判断新鲜度） */
  cache_days?: number;
  count: number;
  /** 分页字段（与 ProductsResponse 一致，便于前端统一处理） */
  total: number;
  page: number;
  page_size: number;
  total_pages: number;
  type_counts: [string, number][];
  last_updated: string;
}

// ===== 全站商品搜索（基于挑货缓存） =====

/** 搜索建议：分类 */
export interface SearchCategorySuggestion {
  name: string;
  count: number;
  brand_count: number;
  /** 粗分类（分类路径的父级） */
  group: string;
}

/** 搜索建议：品牌 */
export interface SearchBrandSuggestion {
  brand_id: string;
  brand_name: string;
  product_count: number;
}

export interface SearchSuggestResponse {
  categories: SearchCategorySuggestion[];
  brands: SearchBrandSuggestion[];
}

/** 搜索结果排序方式 */
export type SearchSort = "relevance" | "brand" | "stock" | "price";

export interface SearchParams {
  q?: string;
  /** 粗分类（如 电容器/连接器） */
  group?: string;
  /** 细分类（如 贴片电容(MLCC)） */
  category?: string;
  brand?: string;
  /** 规格过滤（匹配参数文本/结构化参数值） */
  spec?: string;
  sort?: SearchSort;
  page?: number;
  page_size?: number;
  /** 价格区间（元，纯数字） */
  price_min?: string;
  price_max?: string;
  /** 参数区间（支持带单位输入，如 "100nf"/"10uf"/"6.3v"/"4.7kΩ"） */
  cap_min?: string;
  cap_max?: string;
  volt_min?: string;
  volt_max?: string;
  ohm_min?: string;
  ohm_max?: string;
  hz_min?: string;
  hz_max?: string;
  amp_min?: string;
  amp_max?: string;
  watt_min?: string;
  watt_max?: string;
  gap_min?: string;
  gap_max?: string;
}

/** 搜索商品（含分类路径：group → product_type） */
export interface SearchProduct extends Product {
  /** 粗分类 */
  group: string;
  brand_id: string;
}

export interface SearchResponse {
  products: SearchProduct[];
  total: number;
  page: number;
  page_size: number;
  total_pages: number;
  /** 结果分类分布（过滤后全量，供筛选栏计数） */
  type_counts: [string, number][];
  /** 结果品牌分布 */
  brand_counts: [string, number][];
  /** 全缓存粗分类 → 商品数（供粗分类筛选栏计数） */
  groups: Record<string, number>;
  cached_at: number | null;
}
