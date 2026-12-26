export interface BrandCouponItem {
  coupon_id: string;
  coupon_name: string;
  /** 券面减免金额（元） */
  amount: number;
  /** 使用门槛（元） */
  threshold: number;
  brand_name: string;
  catalog_names?: string;
  /** 适用范围：brand=仅限该品牌；brand+catalog=品牌+指定品类（品类以商城为准，具体以结算页为准） */
  scope?: "brand" | "brand+catalog" | string;
}

export interface BrandCoupon {
  brand_id: string;
  brand_name: string;
  brand_logo?: string;
  brand_intro?: string;
  /** 代表券（该品牌金额最大的一张，兼容旧字段）；完整券列表见 coupons */
  coupon_amount: number;
  coupon_threshold: number;
  coupon_count?: number;
  /** 该品牌下全部样品券（同品牌可同时存在 满16减15 / 满50减30 等多张） */
  coupons?: BrandCouponItem[];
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
  /** 立创站内数字 ID（详情页 MOQ 抓取用，可选） */
  numeric_id?: string;
  product_name: string;
  brand_name: string;
  price: number;
  stock: number;
  stock_status: "in_stock" | "low_stock" | "out_of_stock";
  moq: number;
  /** 购买步长：可买数量 = moq + k*step（商城未提供时按 1） */
  step?: number;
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
  /** 是否来自缓存（true=内存/挑货缓存；false=本次实时爬取或更新商品） */
  from_cache?: boolean;
  /** 数据来源：memory | pick | live | refresh */
  source?: string;
  /** 缓存写入时间（unix 秒） */
  cached_at?: number | null;
  /** 挑货缓存有效期（天） */
  cache_days?: number;
  count?: number;
  /** 仅「更新商品」接口返回：与旧缓存对比摘要 */
  refresh?: RefreshProductsSummary;
}

export interface RefreshProductsSummary {
  old_total: number;
  new_total: number;
  added_count: number;
  removed_count: number;
  added: string[];
  removed: string[];
  /** 仅对新增商品做详情页 MOQ 增强的修正件数 */
  enhanced_count: number;
  blocked: number;
  elapsed_ms: number;
}

/** 点开商品详情时单独爬该商品详情的结果（真实起订量） */
export interface ProductDetailRefresh {
  product_id: string;
  brand_id: string;
  brand_name: string;
  before: number;
  moq: number;
  changed: boolean;
  blocked: number;
}

export interface ComboItem {
  product_id: string;
  product_name: string;
  price: number;
  quantity: number;
  subtotal: number;
  product_url?: string;
  /** 库存未知时的估算标注 */
  estimated?: boolean;
}

export interface ComboCombination {
  items: ComboItem[];
  /** 商品总价 */
  total_price: number;
  /** 超门槛金额（= 总价 - 门槛，未达标为 0） */
  excess_amount: number;
  /** 实际减免（min(券额, 总价)）；优惠未知时为 null */
  discount_amount: number | null;
  /** 券后应付（= 总价 - 减免）；优惠未知时为 null */
  payable: number | null;
  meet_threshold: boolean;
  /** 预算耗尽时的近似解 */
  estimated?: boolean;
}

export interface CalculateCouponInfo {
  coupon_id: string;
  coupon_name: string;
  brand_name: string;
  threshold: number;
  amount: number | null;
  scope: string;
  catalog_names: string;
}

export interface ExcludedProduct {
  product_id: string;
  reason: string;
}

export interface CalculateResponse {
  mode: "coupon" | "manual";
  status: "optimal" | "infeasible" | "timeout" | "too_large";
  combinations: ComboCombination[];
  best_combination: number;
  threshold: number;
  coupon_amount: number | null;
  discount_known: boolean;
  coupon: CalculateCouponInfo | null;
  excluded_products: ExcludedProduct[];
  eligible_count: number;
  proven_infeasible: boolean;
  approximate: boolean;
  /** 结果含估算项（近似解或库存未知的商品） */
  estimated?: boolean;
  message: string;
  elapsed_ms: number | null;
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

export interface CalculateProductInput {
  product_id: string;
  product_name?: string;
  /** 商品品类（券的品类范围校验用） */
  product_type?: string;
  product_type_code?: string;
  /** 单价（元，> 0） */
  price: number;
  /** 最小起订量（>= 1） */
  moq?: number;
  /** 购买步长：可买数量 = moq + k*step（默认 1） */
  step?: number;
  /** 库存；null/省略 = 未知（结果标注估算） */
  stock?: number | null;
  price_tiers?: PriceTier[];
  product_url?: string;
  brand_name?: string;
}

export interface CalculateRequest {
  products: CalculateProductInput[];
  /** 方式一（推荐）：按真实优惠券计算 */
  coupon_id?: string;
  /** 方式二：手动门槛（兼容旧调用） */
  threshold?: number;
  /** 手动门槛下的券额；省略表示优惠未知（只给估算） */
  coupon_amount?: number;
}

export interface CookieInfo {
  name: string;
  domain?: string;
  path?: string;
  /** 过期时间（epoch 秒）；null / 负数表示会话 Cookie */
  expires?: number | null;
  secure?: boolean;
  httpOnly?: boolean;
  /** jar=登录态 cookies.json（接口只返回元信息，不返回值） */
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
  /** 验证结论：no_cookie_file / no_login_ticket / session_expired / session_invalid / probe_unknown / ok */
  reason: string;
  /** 三态结论：valid=有效；invalid=确定失效；unknown=动态探测受限，无法判断 */
  state?: "valid" | "invalid" | "unknown";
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
  /** 任务是否因登录态失效而中断（需要重新登录并获取 Cookie 后再启动，会从中断品牌继续） */
  login_required?: boolean;
  login_message?: string | null;
  interrupted_brand?: string | null;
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
  login_required?: boolean;
  login_message?: string | null;
  interrupted_brand?: string | null;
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
