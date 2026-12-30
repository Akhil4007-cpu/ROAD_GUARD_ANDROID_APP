import { cp, mkdir, readFile, rm, writeFile } from "node:fs/promises";
import { resolve } from "node:path";
import { fileURLToPath } from "node:url";

const root = fileURLToPath(new URL("..", import.meta.url));
const src = resolve(root, "frontend");
const dest = resolve(root, "www");

await rm(dest, { recursive: true, force: true });
await mkdir(dest, { recursive: true });
await cp(src, dest, {
  recursive: true,
  filter: (p) => !p.endsWith("preview-server.mjs"),
});

// Use the phone driving view as the Android app entry page.
const phoneHtml = await readFile(resolve(src, "app.html"), "utf8");
await writeFile(resolve(dest, "index.html"), phoneHtml, "utf8");
console.log("Prepared www/ for Android APK build (entry: app.html -> index.html)");
