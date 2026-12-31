import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";

export default defineConfig({
  plugins: [react()],
  base: "/app/",
  server: {
    host: "127.0.0.1",
    port: 5173,
    proxy: {
      "/api": {
        target: "http://127.0.0.1:8000",
        changeOrigin: true,
        rewrite: (path) => path.replace(/^\/api/, ""),
      },
      "/connect": "http://127.0.0.1:8000",
      "/oauth": "http://127.0.0.1:8000",
      "/media": "http://127.0.0.1:8000",
      "/brand": "http://127.0.0.1:8000",
      "/uploads": "http://127.0.0.1:8000",
      "/download-campaign": "http://127.0.0.1:8000",
    },
  },
  build: {
    outDir: "dist",
    emptyOutDir: true,
  },
});
