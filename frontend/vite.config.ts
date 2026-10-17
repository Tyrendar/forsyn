import { fileURLToPath, URL } from "node:url";
import tailwindcss from "@tailwindcss/vite";
import react from "@vitejs/plugin-react";
import { defineConfig } from "vitest/config";

const apiTarget = process.env.FORSYN_API_URL ?? "http://127.0.0.1:8000";

export default defineConfig({
  plugins: [react(), tailwindcss()],
  resolve: { alias: { "@": fileURLToPath(new URL("./src", import.meta.url)) } },
  // Bind to loopback only; the API is reached through this proxy so no CORS or keys in the browser.
  server: { host: "127.0.0.1", port: 5173, proxy: { "/api": apiTarget } },
  test: { environment: "jsdom", setupFiles: ["./src/test/setup.ts"] },
});
