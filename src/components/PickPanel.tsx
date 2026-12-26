import { useCallback, useEffect, useRef, useState } from "react";
import {
  PackageSearch,
  Loader2,
  Play,
  Square,
  CheckCircle2,
  AlertTriangle,
  RefreshCw,
  Clock,
  Database,
  ChevronDown,
  ChevronUp,
  Trash2,
} from "lucide-react";
import {
  startPick,
  stopPick,
  clearPickCache,
  fetchPickStatus,
  savePickConfig,
} from "@/lib/api";
import type { PickTask } from "@/types";

/** 缓存有效期可配置范围（天），与后端 MIN/MAX_CACHE_DAYS 一致 */
const MIN_CACHE_DAYS = 1;
const MAX_CACHE_DAYS = 30;

/** 格式化剩余有效期：如 "约 18 小时 20 分" */
function formatRemaining(expiresAt: number | null): string {
  if (!expiresAt) return "";
  const remain = expiresAt * 1000 - Date.now();
  if (remain <= 0) return "已过期";
  const hours = Math.floor(remain / 3600000);
  const mins = Math.floor((remain % 3600000) / 60000);
  if (hours > 0) return `约 ${hours} 小时 ${mins} 分`;
  return `约 ${mins} 分钟`;
}

function formatTime(ts: number | null): string {
  if (!ts) return "--";
  return new Date(ts * 1000).toLocaleString("zh-CN", {
    hour12: false,
    month: "2-digit",
    day: "2-digit",
    hour: "2-digit",
    minute: "2-digit",
  });
}

export default function PickPanel() {
  const [task, setTask] = useState<PickTask | null>(null);
  const [loading, setLoading] = useState(false);
  const [showFailed, setShowFailed] = useState(false);
  const [showLog, setShowLog] = useState(false);
  const [expanded, setExpanded] = useState(false);
  // 缓存有效期（天）配置：从 status 接口同步，可手动调整 1-30
  const [cacheDays, setCacheDays] = useState<number>(1);
  const [savingDays, setSavingDays] = useState(false);
  const [saveMsg, setSaveMsg] = useState<{ ok: boolean; text: string } | null>(null);
  // 强制重跑：忽略有效期内缓存重新爬取（重新获取 Cookie 后用于重跑 MOQ 增强）
  const [forcePick, setForcePick] = useState(false);
  // 清除缓存操作状态
  const [clearingCache, setClearingCache] = useState(false);
  const pollTimer = useRef<number | null>(null);

  const stopPolling = useCallback(() => {
    if (pollTimer.current !== null) {
      window.clearInterval(pollTimer.current);
      pollTimer.current = null;
    }
  }, []);

  const refresh = useCallback(async () => {
    try {
      setTask(await fetchPickStatus());
    } catch {
      // 后端未就绪时静默，按钮仍可点击重试
    }
  }, []);

  useEffect(() => {
    refresh();
    return stopPolling;
  }, [refresh, stopPolling]);

  // 同步后端持久化的缓存有效期配置
  useEffect(() => {
    const days = task?.cache?.cache_days;
    if (typeof days === "number" && days >= MIN_CACHE_DAYS && days <= MAX_CACHE_DAYS) {
      setCacheDays(days);
    }
  }, [task?.cache?.cache_days]);

  // 任务运行中轮询真实进度
  useEffect(() => {
    if (task?.status === "running") {
      stopPolling();
      pollTimer.current = window.setInterval(async () => {
        try {
          const t = await fetchPickStatus();
          setTask(t);
          if (t.status !== "running") stopPolling();
        } catch {
          // 忽略瞬时网络错误，下轮重试
        }
      }, 3000);
    } else {
      stopPolling();
    }
    return stopPolling;
  }, [task?.status, stopPolling]);

  const handleStart = async () => {
    setLoading(true);
    try {
      await startPick(forcePick);
      await refresh();
    } catch (err) {
      setTask((prev) =>
        prev
          ? { ...prev, status: "error", error: err instanceof Error ? err.message : "启动挑货失败" }
          : ({
              task_id: "",
              status: "error",
              total: 0,
              done: 0,
              cached: 0,
              failed: 0,
              current: null,
              progress: 0,
              messages: [],
              errors: [],
              started_at: null,
              finished_at: null,
              cancel_requested: false,
              last_heartbeat: null,
              summary: null,
              error: err instanceof Error ? err.message : "启动挑货失败",
              cache: { brand_count: 0, fresh_count: 0, total_products: 0, built_at: null, cache_days: 1, expires_at: null, brands: {} },
            } satisfies PickTask)
      );
    } finally {
      setLoading(false);
    }
  };

  const handleStop = async () => {
    try {
      await stopPick();
    } catch {
      // 忽略
    }
  };

  const handleClearCache = async () => {
    if (task?.status === "running") {
      // 运行中禁止清理（后端也会返回 409）；先停止并等待任务退出，避免缓存被任务重新写回
      setSaveMsg({ ok: false, text: "挑货任务正在运行：请先点击「停止挑货」并等待任务退出后再清理缓存" });
      return;
    }
    if (
      !window.confirm(
        "确定清除全部挑货缓存？\n\n清除后已缓存品牌需重新挑货才能即时加载，且商品起订量（MOQ）将在下次挑货时重新从详情页获取。"
      )
    )
      return;
    setClearingCache(true);
    setSaveMsg(null);
    try {
      const res = await clearPickCache();
      await refresh();
      setSaveMsg({ ok: true, text: `已清除 ${res.cleared_brands} 个品牌缓存` });
    } catch (err) {
      setSaveMsg({ ok: false, text: err instanceof Error ? err.message : "清除缓存失败" });
    } finally {
      setClearingCache(false);
    }
  };

  const handleSaveDays = async () => {
    const d = Math.round(cacheDays);
    if (Number.isNaN(d) || d < MIN_CACHE_DAYS || d > MAX_CACHE_DAYS) {
      setSaveMsg({ ok: false, text: `请输入 ${MIN_CACHE_DAYS}-${MAX_CACHE_DAYS} 天` });
      return;
    }
    setSavingDays(true);
    setSaveMsg(null);
    try {
      const res = await savePickConfig(d);
      setCacheDays(res.cache_days);
      setSaveMsg({
        ok: res.saved,
        text: res.saved ? `已保存，有效期 ${res.cache_days} 天` : res.error || "保存失败",
      });
      // 刷新缓存概况（新鲜度/过期时间按新有效期重新计算）
      await refresh();
    } catch (err) {
      setSaveMsg({ ok: false, text: err instanceof Error ? err.message : "保存失败" });
    } finally {
      setSavingDays(false);
    }
  };

  const cache = task?.cache;
  const running = task?.status === "running";
  const progress = task?.progress ?? 0;
  const summary = task?.summary;
  // 心跳超时判定：运行中但 last_heartbeat 长时间未刷新 → 任务疑似假死停滞
  const STALE_HEARTBEAT_SECONDS = 90;
  const stale = Boolean(
    running &&
      task.last_heartbeat &&
      Date.now() / 1000 - task.last_heartbeat > STALE_HEARTBEAT_SECONDS
  );

  return (
    <div className="rounded-xl border border-line/[0.08] bg-surface/[0.03] mb-4 overflow-hidden transition-all">
      {/* 折叠栏：始终可见的摘要行 */}
      <button
        onClick={() => setExpanded((v) => !v)}
        className="w-full flex items-center gap-2.5 px-4 py-3 hover:bg-surface/[0.04] transition-colors text-left"
      >
        <div className="w-7 h-7 rounded-lg bg-gradient-to-br from-accent to-accent/60 flex items-center justify-center shrink-0">
          <PackageSearch className="w-4 h-4 text-white" />
        </div>
        <div className="flex-1 min-w-0">
          <div className="flex items-center gap-2">
            <h3 className="text-sm font-semibold text-ink">挑货</h3>
            {running && (
              <span className="inline-flex items-center gap-1 px-1.5 py-0.5 rounded-md bg-orange-500/15 border border-orange-500/25 text-[10px] text-orange-400">
                <Loader2 className="w-3 h-3 animate-spin" /> 挑货中
              </span>
            )}
            <span className="text-[11px] text-ink/35 ml-auto">
              已缓存 {cache?.fresh_count ?? 0}/{cache?.brand_count ?? 0} 品牌
              {cache && cache.total_products > 0 && ` · ${cache.total_products}件`}
            </span>
          </div>
          {!expanded && (
            <p className="text-[10px] text-ink/25 mt-0.5">
              {cache?.expires_at
                ? `有效期剩余 ${formatRemaining(cache.expires_at)}`
                : "尚未挑货"}
              {running && ` · 进度 ${progress}%`}
            </p>
          )}
        </div>
        {expanded ? (
          <ChevronUp className="w-4 h-4 text-ink/30 shrink-0" />
        ) : (
          <ChevronDown className="w-4 h-4 text-ink/30 shrink-0" />
        )}
      </button>

      {/* 展开内容 */}
      {expanded && (
        <div className="px-4 pb-4 border-t border-line/[0.06] pt-3 space-y-3">
          {/* 缓存概况 */}
          <div className="flex items-center justify-between text-xs text-ink/50">
            <span className="inline-flex items-center gap-1.5">
              <Database className="w-3.5 h-3.5 text-ink/30" />
              已缓存 {cache?.fresh_count ?? 0}/{cache?.brand_count ?? 0} 品牌
              {cache && cache.total_products > 0 && ` · ${cache.total_products} 件商品`}
            </span>
            <span className="inline-flex items-center gap-1.5">
              <Clock className="w-3.5 h-3.5 text-ink/30" />
              {cache?.expires_at
                ? `有效期剩余 ${formatRemaining(cache.expires_at)}`
                : "尚未挑货"}
            </span>
          </div>

          {/* 缓存时长配置 */}
          <div className="flex items-center gap-2">
            <span className="text-[11px] text-ink/40 shrink-0">缓存时长</span>
            <input
              type="number"
              min={MIN_CACHE_DAYS}
              max={MAX_CACHE_DAYS}
              value={cacheDays}
              onChange={(e) => setCacheDays(Number(e.target.value))}
              onKeyDown={(e) => e.key === "Enter" && handleSaveDays()}
              className="w-14 px-1.5 py-1 rounded-md bg-surface/[0.05] border border-line/10 text-ink/80 text-xs text-center focus:outline-none focus:border-accent/60 transition-colors"
              aria-label="缓存有效期（天）"
            />
            <span className="text-[11px] text-ink/40 shrink-0">
              天（{MIN_CACHE_DAYS}-{MAX_CACHE_DAYS}）
            </span>
            <button
              onClick={handleSaveDays}
              disabled={savingDays}
              className="inline-flex items-center gap-1 px-2 py-1 rounded-md bg-surface/[0.06] border border-line/10 text-ink/60 hover:text-ink hover:border-line/25 text-[11px] transition-all disabled:opacity-50 disabled:pointer-events-none"
            >
              {savingDays ? (
                <Loader2 className="w-3 h-3 animate-spin" />
              ) : (
                <CheckCircle2 className="w-3 h-3" />
              )}
              保存
            </button>
            <button
              onClick={handleClearCache}
              disabled={clearingCache || running || !(cache?.brand_count ?? 0)}
              title={running ? "挑货运行中不可清理：请先停止并等待任务退出" : "清除全部挑货缓存"}
              className="inline-flex items-center gap-1 px-2 py-1 rounded-md bg-red-500/10 border border-red-500/25 text-red-400/90 hover:bg-red-500/20 text-[11px] transition-all disabled:opacity-40 disabled:pointer-events-none ml-auto"
            >
              {clearingCache ? (
                <Loader2 className="w-3 h-3 animate-spin" />
              ) : (
                <Trash2 className="w-3 h-3" />
              )}
              清除缓存
            </button>
            {saveMsg && (
              <span
                className={`text-[11px] truncate ${
                  saveMsg.ok ? "text-emerald-400" : "text-red-400/90"
                }`}
              >
                {saveMsg.text}
              </span>
            )}
          </div>

          {/* 进度条（运行中） */}
          {running && (
            <div>
              <div className="flex items-center justify-between text-xs mb-1.5">
                <span className="text-ink/60 truncate max-w-[70%]">
                  {task?.current ? `正在爬取：${task.current}` : "准备中..."}
                </span>
                <span className="text-accent font-semibold shrink-0 ml-2">{progress}%</span>
              </div>
              <div className="h-2 rounded-full bg-surface/[0.06] overflow-hidden">
                <div
                  className="h-full rounded-full bg-gradient-to-r from-accent to-accent/60 transition-all duration-500"
                  style={{ width: `${Math.max(0, Math.min(100, progress))}%` }}
                />
              </div>
              <div className="flex items-center justify-between text-[11px] text-ink/35 mt-1.5">
                <span>
                  已完成 {task?.done ?? 0}/{task?.total ?? 0}
                  {task && task.cached > 0 && ` · 命中缓存 ${task.cached}`}
                </span>
                {task && task.failed > 0 && (
                  <span className="text-red-400/80">失败 {task.failed}</span>
                )}
              </div>
            </div>
          )}

          {/* 疑似停滞警告 */}
          {stale && (
            <div className="flex items-start gap-2 px-2.5 py-2 rounded-lg bg-amber-500/10 border border-amber-500/25">
              <AlertTriangle className="w-3.5 h-3.5 text-amber-400 shrink-0 mt-0.5" />
              <p className="text-[11px] text-amber-400/90">
                任务疑似停滞：已超过 {STALE_HEARTBEAT_SECONDS}
                秒无进度更新
              </p>
            </div>
          )}

          {/* 完成汇总 */}
          {!running && summary && (
            <div className="space-y-1.5">
              <div
                className={`flex items-center gap-1.5 text-xs ${
                  summary.cancelled ? "text-amber-400" : "text-emerald-400"
                }`}
              >
                {summary.cancelled ? (
                  <AlertTriangle className="w-3.5 h-3.5" />
                ) : (
                  <CheckCircle2 className="w-3.5 h-3.5" />
                )}
                {summary.cancelled
                  ? `已停止：完成 ${summary.done}/${summary.total} 品牌（下次启动自动续爬）`
                  : `挑货完成：${summary.done} 品牌 · ${summary.product_count} 件商品`}
              </div>
              <div className="text-[11px] text-ink/35">
                跳过（命中缓存）{summary.cached} · 失败 {summary.failed} · 排除大额券专区{" "}
                {summary.excluded} · 耗时 {summary.duration}s
              </div>
            </div>
          )}

          {/* 登录失效中断提示（02）：任务在第 N 个品牌中断，重新登录获取 Cookie 后再启动会从中断品牌继续 */}
          {!running && summary?.login_required && (
            <div className="flex items-start gap-2 px-2.5 py-2 rounded-lg bg-amber-500/10 border border-amber-500/25">
              <AlertTriangle className="w-3.5 h-3.5 text-amber-400 shrink-0 mt-0.5" />
              <p className="text-[11px] text-amber-400/90">
                因登录态失效已中断
                {summary.interrupted_brand ? `（停在「${summary.interrupted_brand}」）` : ""}：
                {summary.login_message || "请重新登录立创商城并获取 Cookie"}。
                重新获取 Cookie 后再次点击「开始挑货」会从中断的品牌继续，已完成的品牌不会重爬。
              </p>
            </div>
          )}

          {/* 失败列表 */}
          {!running && summary && summary.failed_brands.length > 0 && (
            <div>
              <button
                onClick={() => setShowFailed((v) => !v)}
                className="inline-flex items-center gap-1 text-[11px] text-red-400/90 hover:text-red-300 transition-colors"
              >
                {showFailed ? <ChevronUp className="w-3 h-3" /> : <ChevronDown className="w-3 h-3" />}
                查看失败品牌（{summary.failed_brands.length}）
              </button>
              {showFailed && (
                <div className="mt-1.5 max-h-32 overflow-y-auto rounded-lg bg-black/20 border border-line/[0.06] p-2 space-y-1">
                  {summary.failed_brands.map((f, i) => (
                    <div key={i} className="text-[11px] text-ink/45">
                      <span className="text-red-400/90">{f.brand_name}</span>
                      <span className="text-ink/25">：{f.error}</span>
                    </div>
                  ))}
                </div>
              )}
            </div>
          )}

          {/* 错误提示 */}
          {task?.status === "error" && task.error && (
            <div className="flex items-start gap-2 px-2.5 py-2 rounded-lg bg-red-500/10 border border-red-500/25">
              <AlertTriangle className="w-3.5 h-3.5 text-red-400 shrink-0 mt-0.5" />
              <p className="text-[11px] text-red-400/90">{task.error}</p>
            </div>
          )}

          {/* 日志（运行中/结束后可展开） */}
          {task && (task.messages?.length ?? 0) > 0 && task.status !== "idle" && (
            <div>
              <button
                onClick={() => setShowLog((v) => !v)}
                className="inline-flex items-center gap-1 text-[11px] text-ink/40 hover:text-ink/70 transition-colors"
              >
                {showLog ? <ChevronUp className="w-3 h-3" /> : <ChevronDown className="w-3 h-3" />}
                处理日志（{(task.messages?.length ?? 1) - 1}）
              </button>
              {showLog && (
                <div className="mt-1.5 max-h-36 overflow-y-auto rounded-lg bg-black/20 border border-line/[0.06] p-2 space-y-1 font-mono text-[10px] text-ink/40">
                  {(task.messages ?? []).slice(1).map((m, i) => (
                    <div key={i}>{m}</div>
                  ))}
                </div>
              )}
            </div>
          )}

          {/* 操作按钮 */}
          {!running && (
            <label className="flex items-center gap-1.5 cursor-pointer select-none">
              <input
                type="checkbox"
                checked={forcePick}
                onChange={(e) => setForcePick(e.target.checked)}
                className="w-3.5 h-3.5 accent-[rgb(var(--accent-rgb))]"
              />
              <span className="text-[11px] text-ink/45">
                强制重跑（忽略缓存重新爬取，用于重新获取 Cookie 后刷新真实起订量）
              </span>
            </label>
          )}
          <div className="flex gap-2">
            {running ? (
              <button
                onClick={handleStop}
                className="flex-1 inline-flex items-center justify-center gap-1.5 px-3 py-2 rounded-lg bg-surface/[0.05] border border-line/10 text-ink/70 hover:text-ink hover:border-line/25 text-xs transition-all"
              >
                <Square className="w-3.5 h-3.5" /> 停止挑货
              </button>
            ) : (
              <>
                <button
                  onClick={handleStart}
                  disabled={loading}
                  className="flex-1 inline-flex items-center justify-center gap-1.5 px-3 py-2 rounded-lg bg-gradient-to-r from-accent to-accent/60 text-white text-xs font-medium hover:opacity-90 active:scale-[0.98] transition-all shadow-lg shadow-accent/20 disabled:opacity-60 disabled:pointer-events-none"
                >
                  {loading ? (
                    <Loader2 className="w-3.5 h-3.5 animate-spin" />
                  ) : (
                    <Play className="w-3.5 h-3.5" />
                  )}
                  {summary ? "重新挑货" : "开始挑货"}
                </button>
                <button
                  onClick={refresh}
                  title="刷新缓存状态"
                  className="inline-flex items-center justify-center px-2.5 py-2 rounded-lg bg-surface/[0.04] border border-line/[0.08] text-ink/50 hover:text-ink hover:border-line/20 transition-all"
                >
                  <RefreshCw className="w-3.5 h-3.5" />
                </button>
              </>
            )}
          </div>
        </div>
      )}
    </div>
  );
}
