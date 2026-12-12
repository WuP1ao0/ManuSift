import { spawn } from "node:child_process";
import { existsSync } from "node:fs";
import os from "node:os";
import path from "node:path";

const cargoBin = path.join(os.homedir(), ".cargo", "bin");
const env = { ...process.env };
if (existsSync(cargoBin)) {
  const sep = process.platform === "win32" ? ";" : ":";
  const currentPath = env.PATH || env.Path || "";
  if (!currentPath.toLowerCase().includes(cargoBin.toLowerCase())) {
    const nextPath = `${cargoBin}${sep}${currentPath}`;
    env.PATH = nextPath;
    if (process.platform === "win32") {
      env.Path = nextPath;
    }
  }
}

const args = process.argv.slice(2);
const isWin = process.platform === "win32";
const child = spawn(isWin ? "pnpm.cmd" : "pnpm", ["exec", "tauri", ...args], {
  stdio: "inherit",
  env,
  shell: isWin,
});
child.on("exit", (code) => process.exit(code ?? 0));
