import { useMemo } from "react";

interface Props {
  brandName: string;
  logoUrl?: string;
  size?: "sm" | "md";
  selected?: boolean;
}

// 品牌生成式标识的渐变色板（品牌 LOGO 页 robots 禁止，采用品牌名生成式标识）
const GRADIENTS = [
  "from-accent to-accent/60",
  "from-sky-500 to-indigo-500",
  "from-emerald-500 to-teal-500",
  "from-violet-500 to-purple-500",
  "from-amber-500 to-accent",
  "from-cyan-500 to-blue-500",
  "from-pink-500 to-fuchsia-500",
  "from-lime-500 to-green-500",
];

function hashName(name: string): number {
  let h = 0;
  for (let i = 0; i < name.length; i++) {
    h = (h * 31 + name.charCodeAt(i)) >>> 0;
  }
  return h;
}

/**
 * 品牌标识：优先使用 brand_logo 图片；无图片时用品牌名生成渐变色字母标识
 */
export default function BrandLogo({ brandName, logoUrl, size = "md", selected }: Props) {
  const gradient = useMemo(
    () => GRADIENTS[hashName(brandName || "") % GRADIENTS.length],
    [brandName]
  );
  const initial = (brandName || "?").charAt(0).toUpperCase();

  const sizeCls =
    size === "sm"
      ? "w-7 h-7 rounded-md text-xs"
      : "w-10 h-10 rounded-lg text-sm font-bold";

  if (logoUrl) {
    return (
      <img
        src={logoUrl}
        alt={brandName}
        loading="lazy"
        referrerPolicy="no-referrer"
        className={`${sizeCls} object-contain shrink-0 bg-surface/[0.06]`}
        onError={(e) => {
          (e.currentTarget as HTMLImageElement).style.display = "none";
        }}
      />
    );
  }

  return (
    <div
      className={`${sizeCls} bg-gradient-to-br ${gradient} flex items-center justify-center shrink-0 transition-colors ${
        selected ? "text-white" : "text-white/80"
      }`}
    >
      {initial}
    </div>
  );
}
