const path = require("path");

/** @type {import('tailwindcss').Config} */
module.exports = {
  content: [path.join(__dirname, "*.html"), path.join(__dirname, "*.js")],
  theme: {
    extend: {
      colors: {
        // 青芽平铺 · 柔和嫩绿主题色板
        canvas: "#f9fcf8",
        surface: "#ffffff",
        ink: {
          DEFAULT: "#1a2b1f",
          soft: "#3d5243",
          mute: "#647a6a",
          faint: "#8fa394",
        },
        line: {
          DEFAULT: "#e0ece0",
          strong: "#c9dfc8",
        },
        brand: {
          50: "#eff9ec",
          100: "#dff3da",
          200: "#bfe5b7",
          300: "#97d58d",
          400: "#78c86e",
          500: "#4da753",
          600: "#2b6d3b",
          700: "#21572e",
        },
        ok: { 50: "#e8f7ea", 100: "#d0efda", 500: "#2d9c5a", 600: "#237e47", 700: "#1b6337" },
        warn: { 50: "#fdf6e4", 100: "#f9e9c4", 500: "#c2810f", 600: "#a2690a", 700: "#855405" },
        bad: { 50: "#fdeef1", 100: "#fadce3", 500: "#d24a63", 600: "#c33a54", 700: "#a02c44" },
        conflict: { 50: "#fdf1e8", 100: "#f9e2d3", 500: "#c4611f", 600: "#b3541e", 700: "#934415" },
        violet: { 400: "#78c86e", 500: "#4da753" },
      },
      fontFamily: {
        sans: [
          "PingFang SC", "-apple-system", "BlinkMacSystemFont", "Segoe UI",
          "Microsoft YaHei", "Hiragino Sans GB", "sans-serif",
        ],
        mono: ["ui-monospace", "SFMono-Regular", "Cascadia Mono", "Consolas", "monospace"],
      },
      borderRadius: {
        xl2: "14px",
      },
      boxShadow: {
        card: "0 1px 2px rgba(26,43,31,.04)",
        lift: "0 10px 26px -20px rgba(26,43,31,.24)",
        pop: "0 24px 56px -24px rgba(20,38,25,.35)",
      },
      keyframes: {
        "fade-up": {
          from: { opacity: "0", transform: "translateY(8px)" },
          to: { opacity: "1", transform: "none" },
        },
        "sheet-in": {
          from: { opacity: "0", transform: "translateY(10px) scale(.99)" },
          to: { opacity: "1", transform: "none" },
        },
        "drawer-in": {
          from: { opacity: ".4", transform: "translateX(24px)" },
          to: { opacity: "1", transform: "none" },
        },
        "fade": { from: { opacity: "0" }, to: { opacity: "1" } },
        "pulse-soft": {
          "0%, 100%": { opacity: "1", boxShadow: "0 0 0 0 rgba(120,200,110,.45)" },
          "50%": { opacity: ".75", boxShadow: "0 0 0 4px rgba(120,200,110,0)" },
        },
        "sheen": {
          from: { transform: "translateX(-130%) skewX(-12deg)" },
          to: { transform: "translateX(130%) skewX(-12deg)" },
        },
        "spin-slow": { to: { transform: "rotate(360deg)" } },
      },
      animation: {
        "fade-up": "fade-up .38s cubic-bezier(.22,.68,.24,1) both",
        "sheet-in": "sheet-in .22s cubic-bezier(.22,.68,.24,1) both",
        "drawer-in": "drawer-in .28s cubic-bezier(.22,.68,.24,1) both",
        "fade": "fade .2s ease-out both",
        "pulse-soft": "pulse-soft 2.6s ease-in-out infinite",
      },
    },
  },
  plugins: [],
};
