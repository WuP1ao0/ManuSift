import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";
import tailwindcss from "@tailwindcss/vite";

// Tauri v2 expects the frontend dev server on a fixed port (see
// src-tauri/tauri.conf.json `build.devUrl` / `beforeDevCommand`).
export default defineConfig({
  plugins: [react(), tailwindcss()],
  resolve: {
    alias: {
      "@": decodeURIComponent(
        new URL("./src", import.meta.url).pathname,
      ).replace(/^\/([A-Za-z]:)/, "$1"),
    },
  },
  // Prevent Vite from clearing the terminal that Tauri / the Rust host uses.
  clearScreen: false,
  server: {
    port: 1420,
    strictPort: true,
    host: "127.0.0.1",
  },
  build: {
    target: "es2020",
    sourcemap: true,
    rollupOptions: {
      output: {
        manualChunks(id) {
          const normalized = id.replace(/\\/g, "/");
          if (
            normalized.includes("node_modules/react-dom") ||
            normalized.includes("node_modules/react/")
          ) {
            return "vendor-react";
          }
          if (
            normalized.includes("node_modules/radix-ui") ||
            normalized.includes("node_modules/@radix-ui") ||
            normalized.includes("node_modules/@floating-ui")
          ) {
            return "vendor-radix";
          }
          if (normalized.includes("node_modules/react-resizable-panels")) {
            return "vendor-panels";
          }
          return undefined;
        },
      },
    },
  },
});
