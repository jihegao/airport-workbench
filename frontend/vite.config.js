import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";

const backend = process.env.RFA_API_BASE_URL || "http://127.0.0.1:8000";

export default defineConfig({
  plugins: [react()],
  server: {
    port: 5174,
    proxy: {
      "/api": backend,
      "/health": backend,
    },
  },
  build: {
    outDir: "../web",
    emptyOutDir: true,
    chunkSizeWarningLimit: 800,
  },
});
