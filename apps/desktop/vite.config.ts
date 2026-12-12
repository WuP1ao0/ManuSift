import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";

// Tauri v2 expects the frontend dev server on a fixed port (see
// src-tauri/tauri.conf.json `build.devUrl` / `beforeDevCommand`).
export default defineConfig({
  plugins: [react()],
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
  },
});
