import fs from "node:fs";
import path from "node:path";
import { spawnSync } from "node:child_process";
import { fileURLToPath } from "node:url";
import { build } from "esbuild";

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const frontendRoot = path.resolve(__dirname, "..");
const outDir = path.join(frontendRoot, "node_modules", ".cache");
fs.mkdirSync(outDir, { recursive: true });
const outFile = path.join(outDir, "trip-tests.mjs");

await build({
  entryPoints: [path.join(__dirname, "tripResultsAndApi.test.tsx")],
  bundle: true,
  platform: "node",
  format: "esm",
  outfile: outFile,
  external: ["node:*", "react", "react-dom", "react-dom/server", "lucide-react"],
  define: {
    "import.meta.env.VITE_API_BASE_URL": '""',
  },
});

const result = spawnSync(process.execPath, ["--test", outFile], {
  cwd: frontendRoot,
  stdio: "inherit",
});

process.exit(result.status ?? 1);

