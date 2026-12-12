import { spawn } from "node:child_process";
import net from "node:net";

const PORT = 1420;

function isPortOpen(port) {
  return new Promise((resolve) => {
    const socket = net.createConnection({ host: "127.0.0.1", port });
    socket.once("connect", () => {
      socket.destroy();
      resolve(true);
    });
    socket.once("error", () => {
      socket.destroy();
      resolve(false);
    });
  });
}

const alreadyListening = await isPortOpen(PORT);
if (alreadyListening) {
  console.log(`[ManuSift] Vite dev server already listening on http://127.0.0.1:${PORT} — reusing.`);
  // Keep alive until Tauri exits so beforeDevCommand behaves identically either way.
  const keepAlive = setInterval(() => {}, 60_000);
  const stop = () => {
    clearInterval(keepAlive);
    process.exit(0);
  };
  process.on("SIGINT", stop);
  process.on("SIGTERM", stop);
} else {
  const isWin = process.platform === "win32";
  const child = spawn(isWin ? "pnpm.cmd" : "pnpm", ["dev"], {
    stdio: "inherit",
    shell: isWin,
  });
  child.on("exit", (code) => process.exit(code ?? 0));
}
