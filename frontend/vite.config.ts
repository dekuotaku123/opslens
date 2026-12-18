import tailwindcss from "@tailwindcss/vite";
import react from "@vitejs/plugin-react";
import { defineConfig, loadEnv } from "vite";

// The backend runs natively on 127.0.0.1:8000; /api is proxied so the browser
// talks to a single origin during development.
export default defineConfig(({ mode }) => {
  const env = loadEnv(mode, ".", "");
  return {
    plugins: [react(), tailwindcss()],
    build: { chunkSizeWarningLimit: 1200 },
    server: {
      host: "127.0.0.1",
      port: 5173,
      proxy: { "/api": { target: env.OPSLENS_API_URL || "http://127.0.0.1:8000", changeOrigin: true } },
    },
    preview: {
      host: "127.0.0.1",
      port: 4173,
      proxy: { "/api": { target: env.OPSLENS_API_URL || "http://127.0.0.1:8000", changeOrigin: true } },
    },
  };
});
