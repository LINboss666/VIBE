/** @type {import('tailwindcss').Config} */

export default {
  darkMode: "class",
  content: ["./index.html", "./src/**/*.{js,ts,jsx,tsx}"],
  theme: {
    container: {
      center: true,
    },
    extend: {
      colors: {
        // 主强调色：跟随配色方案切换（CSS 变量 --accent-rgb 在 index.css 中定义）
        accent: "rgb(var(--accent-rgb) / <alpha-value>)",
        // 语义色：主文字 / 表面 / 边框（深色主题=白色系，浅色主题=深色系）
        ink: "rgb(var(--ink-rgb) / <alpha-value>)",
        surface: "rgb(var(--surface-rgb) / <alpha-value>)",
        line: "rgb(var(--line-rgb) / <alpha-value>)",
      },
    },
  },
  plugins: [],
};
