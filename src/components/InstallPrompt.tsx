import { useEffect, useState } from "react";
import { createPortal } from "react-dom";
import {
  MonitorDown,
  X,
  Download,
  Chrome,
  Globe,
} from "lucide-react";

// beforeinstallprompt 事件类型（非标准，手动声明）
interface BeforeInstallPromptEvent extends Event {
  prompt: () => Promise<void>;
  userChoice: Promise<{ outcome: "accepted" | "dismissed"; platform: string }>;
}

/**
 * 桌面快捷方式 / PWA 安装引导：
 * - Chrome/Edge：通过 beforeinstallprompt 触发原生安装
 * - Firefox/Safari：展示浏览器菜单手动添加指引
 */
export default function InstallPrompt() {
  const [deferred, setDeferred] = useState<BeforeInstallPromptEvent | null>(null);
  const [open, setOpen] = useState(false);
  const [installed, setInstalled] = useState(false);

  useEffect(() => {
    const onBeforeInstall = (e: Event) => {
      e.preventDefault();
      setDeferred(e as BeforeInstallPromptEvent);
    };
    const onInstalled = () => {
      setInstalled(true);
      setOpen(false);
    };
    window.addEventListener("beforeinstallprompt", onBeforeInstall);
    window.addEventListener("appinstalled", onInstalled);
    return () => {
      window.removeEventListener("beforeinstallprompt", onBeforeInstall);
      window.removeEventListener("appinstalled", onInstalled);
    };
  }, []);

  const handleInstall = async () => {
    if (deferred) {
      // Chrome / Edge：触发浏览器原生安装弹窗
      await deferred.prompt();
      const choice = await deferred.userChoice;
      if (choice.outcome === "accepted") {
        setInstalled(true);
      }
      setDeferred(null);
      setOpen(false);
    } else {
      // Firefox / Safari：展示手动指引
      setOpen(true);
    }
  };

  const canPrompt = !!deferred;

  return (
    <>
      <button
        onClick={handleInstall}
        title="创建桌面快捷方式"
        className="flex items-center gap-1.5 px-3 py-1.5 rounded-lg bg-surface/5 border border-line/10 text-ink/70 hover:bg-surface/10 hover:text-ink hover:border-line/20 transition-all text-sm"
      >
        <MonitorDown className="w-4 h-4" />
        <span className="hidden sm:inline">桌面快捷方式</span>
      </button>

      {open &&
        createPortal(
          <div
            className="fixed inset-0 z-50 flex items-center justify-center p-4 bg-black/60 backdrop-blur-sm"
            onClick={() => setOpen(false)}
          >
          <div
            className="w-full max-w-md rounded-2xl bg-[rgb(var(--bg-base))] border border-line/10 shadow-2xl"
            onClick={(e) => e.stopPropagation()}
          >
            <div className="flex items-center justify-between px-5 py-4 border-b border-line/[0.06]">
              <h3 className="flex items-center gap-2 text-sm font-semibold text-ink">
                <MonitorDown className="w-4 h-4 text-orange-400" />
                创建桌面快捷方式
              </h3>
              <button
                onClick={() => setOpen(false)}
                className="p-1.5 rounded-lg text-ink/40 hover:text-ink hover:bg-surface/[0.06] transition-all"
              >
                <X className="w-4 h-4" />
              </button>
            </div>

            <div className="p-5 space-y-4">
              {installed && (
                <div className="px-4 py-3 rounded-xl bg-emerald-500/10 border border-emerald-500/20 text-sm text-emerald-400">
                  已成功创建桌面快捷方式
                </div>
              )}

              {canPrompt ? (
                <button
                  onClick={handleInstall}
                  className="w-full flex items-center justify-center gap-2 px-4 py-2.5 rounded-lg bg-gradient-to-r from-accent to-accent/60 text-white text-sm font-medium hover:opacity-90 transition-all"
                >
                  <Download className="w-4 h-4" />
                  立即安装到桌面
                </button>
              ) : (
                <>
                  <p className="text-xs text-ink/50 leading-relaxed">
                    当前浏览器未触发自动安装。请按下面的方式手动添加到桌面：
                  </p>
                  {/* Chrome / Edge */}
                  <div className="rounded-xl bg-surface/[0.03] border border-line/[0.08] p-3">
                    <h4 className="flex items-center gap-1.5 text-xs font-medium text-ink/70 mb-2">
                      <Chrome className="w-3.5 h-3.5 text-sky-400" />
                      Chrome / Edge
                    </h4>
                    <ol className="list-decimal list-inside text-xs text-ink/45 space-y-1 leading-relaxed">
                      <li>点击浏览器右上角 <b className="text-ink/70">⋮（菜单）</b> 按钮</li>
                      <li>选择 <b className="text-ink/70">"投射、保存和分享"</b> 或 <b className="text-ink/70">"应用"</b></li>
                      <li>点击 <b className="text-ink/70">"将页面安装为应用" / "安装 立创样品券凑单助手"</b></li>
                      <li>在弹出的对话框中点击"安装"即可</li>
                    </ol>
                  </div>
                  {/* Firefox / Safari */}
                  <div className="rounded-xl bg-surface/[0.03] border border-line/[0.08] p-3">
                    <h4 className="flex items-center gap-1.5 text-xs font-medium text-ink/70 mb-2">
                      <Globe className="w-3.5 h-3.5 text-orange-400" />
                      Firefox / Safari
                    </h4>
                    <ol className="list-decimal list-inside text-xs text-ink/45 space-y-1 leading-relaxed">
                      <li>Firefox：菜单 → <b className="text-ink/70">"将此页加入书签"</b> 后，从书签库右键 → 选择 <b className="text-ink/70">"固定到任务栏"</b></li>
                      <li>Safari：菜单栏 → <b className="text-ink/70">"文件" → "添加到程序坞"</b></li>
                      <li>或在浏览器地址栏右侧点击 <b className="text-ink/70">"分享/菜单"</b>，选择 <b className="text-ink/70">"添加到主屏幕"</b></li>
                    </ol>
                  </div>
                </>
              )}
            </div>
          </div>
        </div>,
          document.body
        )}
    </>
  );
}
