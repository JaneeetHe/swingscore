import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";

// The backend's CORS_ORIGINS already allows http://localhost:5173, so a proxy
// is not strictly required. It is used anyway so that /outputs/<file>.mp4 —
// the overlay video served by StaticFiles — resolves under the same origin as
// the page. A <video src> pointing at another origin is a separate class of
// problem from an XHR, and this avoids meeting it later.
export default defineConfig({
  plugins: [react()],
  server: {
    port: 5173,
    proxy: {
      "/api": { target: "http://127.0.0.1:8000", changeOrigin: true },
      "/outputs": { target: "http://127.0.0.1:8000", changeOrigin: true },
      "/health": { target: "http://127.0.0.1:8000", changeOrigin: true },
    },
  },
});
