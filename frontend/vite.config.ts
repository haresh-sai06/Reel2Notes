import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";
import tailwindcss from "@tailwindcss/vite";

export default defineConfig({
  plugins: [react(), tailwindcss()],
  build: {
    outDir: "../web",
    emptyOutDir: false,
  },
  server: {
    proxy: {
      "/upload": "http://127.0.0.1:8000",
      "/upload-url": "http://127.0.0.1:8000",
      "/jobs": "http://127.0.0.1:8000",
      "/notes": "http://127.0.0.1:8000",
      "/search": "http://127.0.0.1:8000",
      "/run": "http://127.0.0.1:8000",
      "/health": "http://127.0.0.1:8000",
      "/api": "http://127.0.0.1:8000",
    },
  },
});
