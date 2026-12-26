import { useCallback, useEffect, useRef, useState } from "react";
import type { ReactNode } from "react";
import { createPortal } from "react-dom";
import {
  Cookie,
  X,
  Check,
  Loader2,
  LogIn,
  AlertTriangle,
  RefreshCw,
  ExternalLink,
  ShieldCheck,
} from "lucide-react";
import {
  startCookieValidate,
  fetchCookieValidate,
  startCookieAcquire,
  fetchCookieAcquire,
  openLoginPage,
} from "@/lib/api";
import type { CookieValidateTask, CookieAcquireTask } from "@/types";

/**
 * 一键获取 Cookie（立创商城登录态）— 验证与获取并行
 *
 * 流程：打开面板 → 自动并行启动【登录态验证】后台任务
 *  → 点击"获取Cookie"由后端用 Chrome 打开立创商城登录页（不走系统默认浏览器，避免登录到 QQ 浏览器等导不出登录态）
 *  → 用户完成登录并关闭该 Chrome 窗口后，回到 WEB 端点击"我已成功登录"
 *  → 系统后台清除旧 Cookie 并获取最新登录态（备份→导出→原子替换，失败自动恢复）
 *
 * 验证任务与获取任务各自独立运行（各自 task_id、各自轮询、互不干扰），
 * 面板同时展示两个任务的进行中 / 完成 / 失败状态。
 */

/** 登录态验证任务阶段 */
type ValidatePhase = "running" | "done" | "error";
/** 获取最新 Cookie 流程阶段 */
type AcquirePhase =
  | "idle" // 未开始：显示"获取Cookie"主按钮
  | "awaiting_login" // 已跳转登录页，等待用户确认登录完成
  | "running" // 后台正在清除旧 Cookie 并获取最新
  | "done" // 获取成功
  | "error"; // 获取失败（可重试）

const delay = (ms: number) => new Promise((r) => setTimeout(r, ms));

/** 验证失败原因 → 用户引导文案 */
const REASON_GUIDE: Record<string, string> = {
  no_cookie_file: "尚未获取过 Cookie，请点击下方「获取Cookie」完成首次登录",
  no_login_cookie: "Cookie 中未检测到立创登录态，请点击下方「获取Cookie」重新登录",
  session_expired: "登录 Cookie 已过期，请点击下方「获取Cookie」重新登录",
  session_invalid: "登录会话已失效，请点击下方「获取Cookie」重新登录",
};

export default function CookiePanel() {
  const [open, setOpen] = useState(false);
  // 验证任务（并行、独立）
  const [validatePhase, setValidatePhase] = useState<ValidatePhase | null>(null);
  const [validateTask, setValidateTask] = useState<CookieValidateTask | null>(null);
  // 获取任务（用户确认登录后启动，与验证任务并行）
  const [acquirePhase, setAcquirePhase] = useState<AcquirePhase>("idle");
  const [acquireTask, setAcquireTask] = useState<CookieAcquireTask | null>(null);
  // 登录页实际用哪个浏览器打开（后端显式启动 Chrome/Edge；fallback=退回系统默认浏览器）
  const [loginBrowser, setLoginBrowser] = useState<{ label: string; fallback: boolean } | null>(null);
  const [jumpError, setJumpError] = useState<string | null>(null);
  const aliveRef = useRef(true);
  const progressRef = useRef<HTMLDivElement>(null);

  // ESC 关闭
  useEffect(() => {
    if (!open) return;
    const onKey = (e: KeyboardEvent) => e.key === "Escape" && setOpen(false);
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [open]);

  // 卸载时停止轮询
  useEffect(() => {
    aliveRef.current = true;
    return () => {
      aliveRef.current = false;
    };
  }, []);

  // 进度日志自动滚动到底部
  useEffect(() => {
    if (progressRef.current) {
      progressRef.current.scrollTop = progressRef.current.scrollHeight;
    }
  }, [acquireTask?.messages, validateTask?.messages]);

  /** 并行任务 1：登录态验证（打开面板时自动启动，后台独立运行） */
  const startValidate = useCallback(async () => {
    if (!aliveRef.current) return;
    setValidatePhase("running");
    setValidateTask(null);
    try {
      const { task_id } = await startCookieValidate();
      // 后台轮询验证任务（最长 ~200s），与获取任务互不干扰
      for (let i = 0; i < 100 && aliveRef.current; i++) {
        await delay(2000);
        const t = await fetchCookieValidate(task_id);
        if (!aliveRef.current) return;
        setValidateTask(t);
        if (t.status !== "running") {
          setValidatePhase(t.status === "done" ? "done" : "error");
          return;
        }
      }
      if (aliveRef.current) {
        setValidateTask((prev) =>
          prev ?? { status: "error", messages: [], count: null, path: null, error: "验证超时", result: null }
        );
        setValidatePhase("error");
      }
    } catch (err) {
      if (!aliveRef.current) return;
      setValidateTask({
        status: "error",
        messages: [],
        count: null,
        path: null,
        error: err instanceof Error ? err.message : "验证启动失败",
        result: null,
      });
      setValidatePhase("error");
    }
  }, []);

  /** 并行任务 2：清除旧 Cookie 并获取最新（用户确认登录后启动） */
  const startAcquire = useCallback(async () => {
    if (!aliveRef.current) return;
    setAcquirePhase("running");
    setAcquireTask(null);
    try {
      const { task_id } = await startCookieAcquire();
      for (let i = 0; i < 300 && aliveRef.current; i++) {
        await delay(1500);
        const t = await fetchCookieAcquire(task_id);
        if (!aliveRef.current) return;
        setAcquireTask(t);
        if (t.status !== "running") {
          if (t.status === "done") {
            setAcquirePhase("done");
          } else {
            setAcquirePhase("error");
          }
          return;
        }
      }
      if (aliveRef.current) {
        setAcquireTask((prev) =>
          prev ?? { status: "error", messages: [], count: null, path: null, error: "获取超时", result: null }
        );
        setAcquirePhase("error");
      }
    } catch (err) {
      if (!aliveRef.current) return;
      setAcquireTask({
        status: "error",
        messages: [],
        count: null,
        path: null,
        error: err instanceof Error ? err.message : "启动获取失败",
        result: null,
      });
      setAcquirePhase("error");
    }
  }, []);

  const handleOpen = () => {
    setOpen(true);
    setValidatePhase(null);
    setValidateTask(null);
    setAcquirePhase("idle");
    setAcquireTask(null);
    setLoginBrowser(null);
    setJumpError(null);
    // 自动启动并行验证任务（登录态有效期 + 动态会话探测）
    startValidate();
  };

  /**
   * 打开立创商城登录页：由后端显式启动 Chrome（其次 Edge），不改系统默认浏览器。
   * 不能用 window.open(PASSPORT_URL)：那会走系统默认浏览器（例如 QQ 浏览器），
   * 在默认浏览器里登录不会更新 Chrome 的 Cookie，而登录态是从 Chrome 配置目录导出的。
   */
  const handleJumpLogin = async () => {
    setJumpError(null);
    try {
      const r = await openLoginPage();
      setLoginBrowser({
        label: r.browser_label || (r.browser === "default" ? "系统默认浏览器" : r.browser),
        fallback: r.fallback === true || r.browser === "default",
      });
      setAcquirePhase("awaiting_login");
    } catch (err) {
      setJumpError(err instanceof Error ? err.message : "打开登录页失败");
    }
  };

  /** 用户确认已登录 → 系统清除旧 Cookie 并获取最新 */
  const handleConfirmLogin = () => {
    startAcquire();
  };

  /** 获取失败重试：回到待确认状态重新获取 */
  const handleRetry = () => {
    setAcquirePhase("awaiting_login");
    setAcquireTask(null);
  };

  const validateResult = validateTask?.result ?? null;

  /** 主按钮（渐变强调） */
  const primaryButton = (
    <button
      onClick={handleJumpLogin}
      className="inline-flex items-center gap-2 px-6 py-3 rounded-xl bg-gradient-to-r from-accent to-accent/60 text-white text-base font-semibold hover:opacity-90 active:scale-[0.98] transition-all shadow-lg shadow-accent/25"
    >
      <ExternalLink className="w-5 h-5" />
      获取Cookie
    </button>
  );

  /** 状态徽章 */
  const badge = (color: string, bg: string, icon: ReactNode, text: string) => (
    <div
      className={`inline-flex items-center gap-2 px-4 py-2 rounded-full text-sm font-medium ${bg} border ${color}`}
    >
      {icon}
      {text}
    </div>
  );

  /** 验证任务卡片 */
  const validateCard = () => {
    if (!validatePhase) return null;
    const running = validatePhase === "running";
    const result = validateResult;
    return (
      <div className="rounded-xl border border-line/10 bg-surface/[0.03] p-4">
        <div className="flex items-center gap-2 mb-2">
          <ShieldCheck
            className={`w-4 h-4 ${running ? "text-accent animate-pulse" : "text-ink/40"}`}
          />
          <span className="text-sm font-semibold text-ink">登录态验证</span>
          {running && (
            <span className="inline-flex items-center gap-1 text-xs text-accent ml-auto">
              <Loader2 className="w-3 h-3 animate-spin" /> 验证中
            </span>
          )}
        </div>
        {running ? (
          <p className="text-xs text-ink/50">
            正在检查 Cookie 有效期并动态探测立创商城会话（与获取任务并行运行）...
          </p>
        ) : validatePhase === "error" ? (
          <div className="space-y-2">
            <p className="text-xs text-red-400/90">
              {validateTask?.error || "验证任务异常"}
            </p>
            <button
              onClick={startValidate}
              className="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-lg bg-surface/5 border border-line/10 text-ink/70 hover:text-ink text-xs transition-colors"
            >
              <RefreshCw className="w-3 h-3" /> 重新验证
            </button>
          </div>
        ) : result?.valid ? (
          <div className="space-y-2">
            {badge(
              "border-emerald-500/30",
              "bg-emerald-500/15",
              <Check className="w-4 h-4" />,
              "登录状态有效"
            )}
            <p className="text-xs text-ink/60">{result.detail}</p>
          </div>
        ) : (
          <div className="space-y-2">
            {badge(
              "border-amber-500/30",
              "bg-amber-500/15",
              <AlertTriangle className="w-4 h-4" />,
              "登录状态已失效"
            )}
            <p className="text-xs text-ink/60">
              {REASON_GUIDE[result?.reason ?? ""] || result?.detail || "需要重新登录立创商城"}
            </p>
          </div>
        )}
      </div>
    );
  };

  /** 获取任务卡片（主流程） */
  const acquireCard = () => {
    switch (acquirePhase) {
      case "idle":
        return (
          <div className="text-center py-4 space-y-3">
            {primaryButton}
            <p className="text-xs text-ink/40 leading-relaxed">
              点击后将用 Chrome 打开立创商城登录页（不改系统默认浏览器）。
              <br />
              登录态从 Chrome 导出，所以登录页固定用 Chrome 打开
            </p>
            {jumpError && <p className="text-xs text-red-400/90">打开登录页失败：{jumpError}</p>}
          </div>
        );

      case "awaiting_login":
        return (
          <div className="text-center py-4 space-y-3">
            <div className="flex items-center justify-center gap-2 text-sm text-ink/85">
              <ExternalLink className="w-4 h-4 text-accent" />
              已在 {loginBrowser?.label ?? "Chrome"} 打开立创商城登录页
            </div>
            {loginBrowser?.fallback && (
              <p className="text-xs text-amber-400/90 leading-relaxed">
                本机没找到 Chrome / Edge，已退回系统默认浏览器：在那里登录无法导出登录态（登录态是从 Chrome 配置目录读取的），请安装 Chrome 后重试
              </p>
            )}
            <p className="text-xs text-ink/45 leading-relaxed">
              请在 {loginBrowser?.label ?? "Chrome"} 窗口中完成登录（如已关闭可
              <button
                onClick={handleJumpLogin}
                className="text-accent underline decoration-dotted underline-offset-2 hover:opacity-80 px-0.5"
              >
                重新打开
              </button>
              ）<br />
              <span className="text-amber-400/80">登录成功后请先关闭这个 Chrome 窗口</span>
              （Cookie 导出要独占 Chrome 的配置目录，Chrome 开着会导出失败），<br />
              然后回到本页面点击下方按钮，系统将自动清除旧 Cookie 并获取最新登录态
            </p>
            {jumpError && <p className="text-xs text-red-400/90">打开登录页失败：{jumpError}</p>}
            <button
              onClick={handleConfirmLogin}
              className="inline-flex items-center gap-2 px-6 py-3 rounded-xl bg-gradient-to-r from-accent to-accent/60 text-white text-base font-semibold hover:opacity-90 active:scale-[0.98] transition-all shadow-lg shadow-accent/25"
            >
              <LogIn className="w-5 h-5" />
              我已成功登录，立即获取
            </button>
            <p className="text-xs text-ink/35">
              未登录时获取会失败，系统将保留原有 Cookie 并给出提示
            </p>
          </div>
        );

      case "running":
        return (
          <div className="py-2 space-y-3">
            <div className="flex items-center justify-center gap-2 text-sm text-ink/85 py-1">
              <Loader2 className="w-4 h-4 animate-spin text-accent" />
              正在清除旧 Cookie 并获取最新登录态...
            </div>
            <div
              ref={progressRef}
              className="rounded-lg bg-black/20 border border-line/10 p-3 max-h-40 overflow-y-auto text-xs font-mono text-ink/60 space-y-1"
            >
              {acquireTask?.messages.map((m, i) => (
                <div key={i}>{m}</div>
              ))}
            </div>
            <p className="text-xs text-ink/40 text-center">
              从浏览器导出登录态会自动重试并校验，失败时自动恢复备份 Cookie
            </p>
          </div>
        );

      case "done": {
        // 获取成功后自动探测详情页：登录态可能未被站点接受（反爬拦截，MOQ 无法提取）
        const probe = acquireTask?.result;
        const blocked = probe?.auth_blocked === true;
        return (
          <div className="text-center py-4 space-y-3">
            {blocked ? (
              <>
                {badge(
                  "border-amber-500/30",
                  "bg-amber-500/15",
                  <AlertTriangle className="w-4 h-4" />,
                  "登录态未被站点接受"
                )}
                <p className="text-sm text-ink/75 leading-relaxed">
                  已获取 {acquireTask?.count ?? "—"} 个 Cookie，但详情页仍被反爬拦截
                  （"请登录后继续访问"），商品起订量（MOQ）将无法从详情页提取。
                </p>
                <p className="text-xs text-ink/40 leading-relaxed">
                  {probe?.detail}
                  <br />
                  请在本机浏览器（Chrome/Edge）重新登录立创商城后，再次获取 Cookie
                </p>
                <div className="flex items-center justify-center gap-3">
                  <button
                    onClick={handleRetry}
                    className="inline-flex items-center gap-1.5 px-4 py-2 rounded-lg bg-surface/5 border border-line/10 text-ink/70 hover:bg-surface/10 hover:text-ink text-sm transition-colors"
                  >
                    <RefreshCw className="w-3.5 h-3.5" /> 重新获取
                  </button>
                  <button
                    onClick={handleJumpLogin}
                    className="inline-flex items-center gap-1.5 px-4 py-2 rounded-lg bg-surface/5 border border-line/10 text-ink/70 hover:bg-surface/10 hover:text-ink text-sm transition-colors"
                  >
                    <ExternalLink className="w-3.5 h-3.5" /> 打开登录页
                  </button>
                </div>
              </>
            ) : (
              <>
                {badge(
                  "border-emerald-500/30",
                  "bg-emerald-500/15",
                  <Check className="w-4 h-4" />,
                  "Cookie 已更新"
                )}
                <p className="text-sm text-ink/75">
                  已清除旧 Cookie 并获取最新 {acquireTask?.count ?? "—"} 个
                  {acquireTask?.path ? `（${acquireTask.path}）` : ""}
                </p>
                <p className="text-xs text-ink/40">
                  {probe?.detail || "详情页探测完成，登录态已被站点接受"}
                </p>
                <button
                  onClick={() => setOpen(false)}
                  className="inline-flex items-center px-5 py-2 rounded-lg bg-gradient-to-r from-accent to-accent/60 text-white text-sm font-medium hover:opacity-90 transition-all shadow-lg shadow-accent/20"
                >
                  完成
                </button>
              </>
            )}
          </div>
        );
      }

      case "error":
        return (
          <div className="py-2 space-y-3">
            {badge(
              "border-red-500/30",
              "bg-red-500/15",
              <AlertTriangle className="w-4 h-4" />,
              "获取失败"
            )}
            <p className="text-xs text-red-400/90 leading-relaxed">
              {acquireTask?.error || "获取 Cookie 失败"}
            </p>
            {acquireTask && acquireTask.messages.length > 1 && (
              <div
                ref={progressRef}
                className="text-left rounded-lg bg-black/20 border border-line/10 p-3 max-h-36 overflow-y-auto text-xs font-mono text-ink/60 space-y-1"
              >
                {acquireTask.messages.map((m, i) => (
                  <div key={i}>{m}</div>
                ))}
              </div>
            )}
            <div className="flex items-center justify-center gap-3">
              <button
                onClick={handleRetry}
                className="inline-flex items-center gap-1.5 px-4 py-2 rounded-lg bg-surface/5 border border-line/10 text-ink/70 hover:bg-surface/10 hover:text-ink text-sm transition-colors"
              >
                <RefreshCw className="w-3.5 h-3.5" /> 重试获取
              </button>
              <button
                onClick={handleJumpLogin}
                className="inline-flex items-center gap-1.5 px-4 py-2 rounded-lg bg-surface/5 border border-line/10 text-ink/70 hover:bg-surface/10 hover:text-ink text-sm transition-colors"
              >
                <ExternalLink className="w-3.5 h-3.5" /> 重新打开登录页
              </button>
            </div>
            <p className="text-xs text-ink/40 text-center leading-relaxed">
              已自动恢复原有 Cookie，可确认浏览器已登录后重试；若浏览器正在运行，
              Profile 方式可能失败，请关闭浏览器后重试
            </p>
          </div>
        );
    }
  };

  return (
    <>
      {/* 触发按钮：醒目渐变 + 图标，置于顶部栏，不遮挡主要内容 */}
      <button
        onClick={handleOpen}
        title="验证立创商城登录 Cookie，失效时可一键重新登录获取"
        className="flex items-center gap-1.5 px-3.5 py-2 rounded-lg bg-gradient-to-r from-accent to-accent/60 text-white text-sm font-medium hover:opacity-90 active:scale-[0.98] transition-all shadow-lg shadow-accent/20"
      >
        <Cookie className="w-4 h-4" />
        <span className="hidden sm:inline">一键获取Cookie</span>
      </button>

      {open &&
        createPortal(
          <div
            className="fixed inset-0 z-50 flex items-center justify-center bg-black/50 backdrop-blur-sm p-4"
            onClick={() => setOpen(false)}
          >
            <div
              className="w-[min(94vw,560px)] max-h-[82vh] flex flex-col rounded-2xl border border-line/10 bg-[rgb(var(--bg-base))] shadow-2xl overflow-hidden"
              onClick={(e) => e.stopPropagation()}
            >
              {/* 弹窗头部 */}
              <div className="flex items-center gap-3 px-5 py-4 border-b border-line/10">
                <div className="w-9 h-9 rounded-lg bg-gradient-to-br from-accent to-accent/60 flex items-center justify-center shrink-0">
                  <Cookie className="w-5 h-5 text-white" />
                </div>
                <div className="flex-1 min-w-0">
                  <h2 className="text-base font-bold text-ink">
                    一键获取 Cookie
                  </h2>
                  <p className="text-xs text-ink/40 mt-0.5">
                    验证与获取立创商城登录态，两个操作并行独立运行
                  </p>
                </div>
                <button
                  onClick={() => setOpen(false)}
                  className="w-8 h-8 rounded-lg flex items-center justify-center text-ink/50 hover:text-ink hover:bg-surface/10 transition-colors"
                  aria-label="关闭"
                >
                  <X className="w-4 h-4" />
                </button>
              </div>

              {/* 主体：并行任务卡片 */}
              <div className="flex-1 overflow-y-auto p-5 space-y-4">
                {validateCard()}
                <div className="rounded-xl border border-line/10 bg-surface/[0.03] p-4">
                  <div className="flex items-center gap-2 mb-2">
                    <Cookie className="w-4 h-4 text-ink/40" />
                    <span className="text-sm font-semibold text-ink">
                      获取最新 Cookie
                    </span>
                  </div>
                  {acquireCard()}
                </div>
              </div>
            </div>
          </div>,
          document.body
        )}
    </>
  );
}
