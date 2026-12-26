// 前端纯逻辑回归测试（04/06）：用 esbuild 打包 src/lib/combo.ts 后在 Node 里断言。
// 运行：npm run test:logic
import assert from "node:assert/strict";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import { pathToFileURL } from "node:url";
import { build } from "esbuild";

const root = path.resolve(import.meta.dirname, "..");
const outfile = path.join(os.tmpdir(), `vibe-combo-test-${process.pid}-${Date.now()}.mjs`);
await build({
  entryPoints: [path.join(root, "src/lib/combo.ts")],
  bundle: true, format: "esm", platform: "node", outfile, logLevel: "silent",
});
const m = await import(pathToFileURL(outfile).href);
fs.rmSync(outfile, { force: true });

let passed = 0;
const test = (name, fn) => { fn(); passed += 1; console.log("  ok -", name); };

const product = (over = {}) => ({
  product_id: "C1", product_name: "P1", brand_name: "甲", price: 21, stock: 100, stock_status: "in_stock",
  moq: 1, product_url: "https://item.szlcsc.com/1.html", ...over,
});

// ---------- collectCandidateCoupons ----------
test("候选券只取所选商品涉及品牌，且按 coupon_id 去重", () => {
  const brands = [
    { brand_id: "lcsc_1", brand_name: "甲", coupon_amount: 30, coupon_threshold: 50, product_count: 1,
      coupons: [
        { coupon_id: "cp1", coupon_name: "满20减15", amount: 15, threshold: 20, brand_name: "甲", scope: "brand" },
        { coupon_id: "cp2", coupon_name: "满50减30", amount: 30, threshold: 50, brand_name: "甲", scope: "brand" },
      ] },
    { brand_id: "lcsc_2", brand_name: "乙", coupon_amount: 5, coupon_threshold: 10, product_count: 1,
      coupons: [{ coupon_id: "cp3", coupon_name: "满10减5", amount: 5, threshold: 10, brand_name: "乙" }] },
  ];
  const got = m.collectCandidateCoupons([product(), product({ product_id: "C2" })], brands);
  assert.deepEqual(got.map((c) => c.coupon_id), ["cp1", "cp2"]);
  // 跨品牌选择 → 两品牌券都进入候选
  const both = m.collectCandidateCoupons([product(), product({ product_id: "C2", brand_name: "乙" })], brands);
  assert.deepEqual(both.map((c) => c.coupon_id).sort(), ["cp1", "cp2", "cp3"]);
  // 重复选择同一品牌多件商品 → 不重复列出券
  assert.equal(both.filter((c) => c.coupon_id === "cp3").length, 1);
});

// ---------- bestPlan ----------
const response = (over = {}) => ({
  mode: "coupon", status: "optimal", best_combination: 0,
  combinations: [{ items: [], total_price: 21, excess_amount: 1, discount_amount: 15, payable: 6, meet_threshold: true }],
  threshold: 20, coupon_amount: 15, discount_known: true,
  coupon: { coupon_id: "cp1", coupon_name: "满20减15", brand_name: "甲", threshold: 20, amount: 15, scope: "brand", catalog_names: "" },
  excluded_products: [], eligible_count: 1, proven_infeasible: false, approximate: false, message: "", elapsed_ms: 1,
  ...over,
});

test("自动推荐：实付最低者胜出", () => {
  const cp1 = { coupon_id: "cp1", coupon_name: "满20减15", amount: 15, threshold: 20, brand_name: "甲" };
  const cp2 = { coupon_id: "cp2", coupon_name: "满50减30", amount: 30, threshold: 50, brand_name: "甲" };
  const combo = (over) => ({ items: [], total_price: 21, excess_amount: 1, discount_amount: 15, payable: 6, meet_threshold: true, ...over });
  const planA = { coupon: cp1, response: response() };                                                       // 券后 6
  const planB = { coupon: cp2, response: response({ combinations: [combo({ total_price: 60, excess_amount: 10, discount_amount: 30, payable: 30 })] }) }; // 券后 30
  const planB2 = { coupon: cp2, response: response({ combinations: [combo({ total_price: 51, excess_amount: 1, discount_amount: 30, payable: 21 })] }) };  // 券后 21
  const planA3 = { coupon: cp1, response: response({ combinations: [combo({ total_price: 40, excess_amount: 20, discount_amount: 15, payable: 25 })] }) };                                     // 券后 25
  assert.equal(m.bestPlan([planA, planB]).coupon.coupon_id, "cp1");   // 6 < 30
  assert.equal(m.bestPlan([planA, planB2]).coupon.coupon_id, "cp1");  // 6 < 21
  assert.equal(m.bestPlan([planA3, planB2]).coupon.coupon_id, "cp2"); // 21 < 25 → 选满50减30
});

test("自动推荐：不可行方案被跳过；全部不可行 → null", () => {
  const cp1 = { coupon_id: "cp1", coupon_name: "满20减15", amount: 15, threshold: 20, brand_name: "甲" };
  const cp2 = { coupon_id: "cp2", coupon_name: "满50减30", amount: 30, threshold: 50, brand_name: "甲" };
  const infeasible = response({ status: "infeasible", best_combination: -1, combinations: [], proven_infeasible: true, message: "库存不足" });
  assert.equal(m.bestPlan([{ coupon: cp2, response: infeasible }, { coupon: cp1, response: response() }]).coupon.coupon_id, "cp1");
  assert.equal(m.bestPlan([{ coupon: cp2, response: infeasible }]), null);
  assert.equal(m.bestPlan([]), null);
});

// ---------- comboInfoFrom / breakdownLines ----------
test("金额口径：满20减15、商品 21 → 超额 1 / 减免 15 / 券后 6，且复制文本与弹窗一致", () => {
  const info = m.comboInfoFrom(response());
  assert.equal(info.totalPrice, 21);
  assert.equal(info.excessAmount, 1);
  assert.equal(info.discountAmount, 15);
  assert.equal(info.payable, 6);
  assert.equal(info.estimated, false);
  const lines = m.breakdownLines(info);
  assert.match(lines[0], /商品总价: ¥21\.00 \| 门槛: ¥20\.00 \| 超门槛: ¥1\.00/);
  assert.match(lines[1], /优惠减免: ¥15\.00 \| 券后应付: ¥6\.00/);
});
test("未知优惠：不猜券额，减免/券后为 null → 显示待确认", () => {
  const info = m.comboInfoFrom(response({
    mode: "manual", coupon: null, coupon_amount: null, discount_known: false,
    combinations: [{ items: [], total_price: 16, excess_amount: 0, discount_amount: null, payable: null, meet_threshold: true }],
  }));
  assert.equal(info.discountAmount, null);
  assert.equal(info.payable, null);
  const text = m.breakdownLines(info).join("\n");
  assert.match(text, /优惠减免: 待确认（优惠未知） \| 券后应付: 待确认/);
  assert.equal(m.formatMoney(null), "—");
});
test("估算标注：库存未知/近似解 → estimated=true", () => {
  const info = m.comboInfoFrom(response({ approximate: true }));
  assert.equal(info.estimated, true);
  const info2 = m.comboInfoFrom(response({ combinations: [{ items: [], total_price: 21, excess_amount: 1, discount_amount: 15, payable: 6, meet_threshold: true, estimated: true }] }));
  assert.equal(info2.estimated, true);
});
test("不可行响应：comboInfoFrom 为 null，describeFailure 给出原因", () => {
  const res = response({ status: "infeasible", best_combination: -1, combinations: [], proven_infeasible: true, message: "全部可买商品总额不足门槛，无法凑单" });
  assert.equal(m.comboInfoFrom(res), null);
  assert.match(m.describeFailure(res), /不足门槛/);
  assert.equal(m.getCombo(res), null);
});

// ---------- 请求体 ----------
test("券模式请求：带 coupon_id 与商品品牌/阶梯价；不伪造 coupon_amount", () => {
  const req = m.buildCouponRequest([product({ price_tiers: [{ start: 1, price: 0.5 }, { start: 10, price: 0.4 }] })], "cp1");
  assert.equal(req.coupon_id, "cp1");
  assert.equal("coupon_amount" in req, false);
  assert.equal("threshold" in req, false);
  const p = req.products[0];
  assert.equal(p.brand_name, "甲");
  assert.equal(p.moq, 1);
  assert.equal(p.stock, 100);
  assert.deepEqual(p.price_tiers, [{ start: 1, price: 0.5 }, { start: 10, price: 0.4 }]);
});
test("手动门槛请求：未给优惠金额时省略 coupon_amount（未知→估算）", () => {
  const r1 = m.buildManualRequest([product()], 16);
  assert.equal(r1.threshold, 16);
  assert.equal("coupon_amount" in r1, false);
  const r2 = m.buildManualRequest([product()], 16, 15);
  assert.equal(r2.coupon_amount, 15);
  // 库存缺失不传 stock（后端按未知处理 → 标注估算）
  const r3 = m.buildManualRequest([product({ stock: undefined })], 16);
  assert.equal("stock" in r3.products[0], false);
});

console.log(`\nfrontend logic tests: ${passed} passed`);
