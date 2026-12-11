/// <reference types="vitest/config" />
import react from "@vitejs/plugin-react";
import { defineConfig } from "vite";

// The dev server proxies /api to the local API, like nginx does in the image, so cookies stay same-origin.
export default defineConfig({
  plugins: [react()],
  server: {
    port: 5173,
    strictPort: true,
    proxy: { "/api": "http://127.0.0.1:8000" },
  },
  build: {
    sourcemap: false,
    // nginx serves /assets/ as immutable; keep every built asset under it.
    assetsDir: "assets",
  },
  test: {
    environment: "node",
  },
});
