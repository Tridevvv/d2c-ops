import { spawnSync } from "node:child_process";
import { mkdirSync, existsSync } from "node:fs";
import { dirname, resolve } from "node:path";
import { fileURLToPath } from "node:url";

const dashboard = resolve(dirname(fileURLToPath(import.meta.url)), "..");
const project = resolve(dashboard, "../agent-city");
const output = resolve(dashboard, "public/godot/index.html");
const candidates = process.env.GODOT_BIN ? [process.env.GODOT_BIN] : ["godot", "godot4"];
const godot = candidates.find(candidate => {
  const result = spawnSync(candidate, ["--version"], { encoding: "utf8", windowsHide: true });
  if (result.status === 0 && result.stdout.startsWith("4.8.")) {
    console.log(`Godot ${result.stdout.trim()}`);
    return true;
  }
  return false;
});
if (!godot) {
  console.error("Install Godot 4.8 and its matching export templates, then set GODOT_BIN to the executable path.");
  process.exit(1);
}
mkdirSync(dirname(output), { recursive: true });

function run(args) {
  const result = spawnSync(godot, ["--headless", "--path", project, ...args], {
    stdio: "inherit", windowsHide: true,
  });
  if (result.status !== 0) process.exit(result.status ?? 1);
}

run(["--editor", "--import", "--quit"]);
run(["--export-release", "Web", output]);
run(["--script", "res://export_notices.gd", "--", resolve(dirname(output), "GODOT_LICENSES.txt")]);

for (const file of ["index.html", "index.js", "index.wasm", "index.pck", "GODOT_LICENSES.txt"]) {
  if (!existsSync(resolve(dirname(output), file))) {
    console.error(`Godot did not produce ${file}. Install the export templates for your editor version.`);
    process.exit(1);
  }
}
console.log("Godot Agent City exported to apps/dashboard/public/godot.");
