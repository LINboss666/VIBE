import { useEffect, useState } from "react";
import { Palette, Check } from "lucide-react";

const THEMES = [
  { id: "orange", label: "活力橙", swatch: "bg-orange-500" },
  { id: "blue", label: "科技蓝", swatch: "bg-blue-500" },
  { id: "emerald", label: "翡翠绿", swatch: "bg-emerald-500" },
  { id: "purple", label: "梦幻紫", swatch: "bg-purple-500" },
  { id: "light", label: "清新白", swatch: "bg-white border border-line/40" },
];

const STORAGE_KEY = "lcsc-theme";

export default function ThemeSwitcher() {
  const [theme, setTheme] = useState<string>(() => {
    const saved = localStorage.getItem(STORAGE_KEY);
    return saved || "light";
  });
  const [open, setOpen] = useState(false);

  useEffect(() => {
    // 所有主题（含默认清新白）都显式设置 data-theme；:root 默认即清新白，防闪脚本也会预先设置
    document.documentElement.dataset.theme = theme;
    localStorage.setItem(STORAGE_KEY, theme);
  }, [theme]);

  return (
    <div className="relative">
      <button
        onClick={() => setOpen((v) => !v)}
        title="切换配色方案"
        className="p-2 rounded-lg bg-surface/5 border border-line/10 text-ink/70 hover:bg-surface/10 hover:text-ink hover:border-line/20 transition-all"
      >
        <Palette className="w-4 h-4" />
      </button>

      {open && (
        <>
          <div className="fixed inset-0 z-40" onClick={() => setOpen(false)} />
          <div className="absolute right-0 top-full mt-2 z-50 p-2 rounded-xl border border-line/10 bg-[rgb(var(--bg-base))/95] backdrop-blur-xl shadow-2xl shadow-black/40">
            <p className="px-2 pt-1 pb-1.5 text-[10px] text-ink/30 font-medium">
              配色方案
            </p>
            {THEMES.map((t) => (
              <button
                key={t.id}
                onClick={() => {
                  setTheme(t.id);
                  setOpen(false);
                }}
                className="w-full flex items-center gap-2.5 px-2 py-1.5 rounded-lg hover:bg-surface/[0.06] transition-colors text-left"
              >
                <span className={`w-4 h-4 rounded-full ring-1 ring-line/20 ${t.swatch}`} />
                <span className="flex-1 text-xs text-ink/80">{t.label}</span>
                {theme === t.id && <Check className="w-3.5 h-3.5 text-accent" />}
              </button>
            ))}
          </div>
        </>
      )}
    </div>
  );
}
