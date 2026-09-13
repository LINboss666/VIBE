import { useState } from "react";
import { ImageOff } from "lucide-react";

interface Props {
  src?: string;
  alt: string;
  className?: string;
}

/**
 * 商品图片：懒加载 + 失败占位，避免图片加载失败影响布局
 */
export default function ProductImage({ src, alt, className = "" }: Props) {
  const [error, setError] = useState(false);

  if (!src || error) {
    return (
      <div
        className={`flex items-center justify-center bg-surface/[0.03] border border-line/[0.06] text-ink/15 ${className}`}
      >
        <ImageOff className="w-4 h-4" />
      </div>
    );
  }

  return (
    <img
      src={src}
      alt={alt}
      loading="lazy"
      referrerPolicy="no-referrer"
      onError={() => setError(true)}
      className={`object-cover ${className}`}
    />
  );
}
