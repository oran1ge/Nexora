import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";

export default defineConfig({
  plugins: [react()],
  server: {
    port: 5173,
    proxy: {
      "/api": {
        target: "http://127.0.0.1:8765",
        changeOrigin: true,
      },
    },
  },
  build: {
    outDir: "dist",
  },
  // 高亮 Worker 用动态 import 按需加载语言，需要 ES 格式才能 code-splitting。
  worker: {
    format: "es",
  },
});
