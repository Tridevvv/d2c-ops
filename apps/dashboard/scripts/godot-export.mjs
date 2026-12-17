import { spawnSync } from "node:child_process";
import { createHash } from "node:crypto";
import { existsSync, mkdirSync, mkdtempSync, readFileSync, readdirSync, renameSync, rmSync, writeFileSync } from "node:fs";
import { dirname, join, resolve } from "node:path";
import { fileURLToPath } from "node:url";

const dashboard = resolve(dirname(fileURLToPath(import.meta.url)), "..");
const project = resolve(dashboard, "../agent-city");
const output = resolve(dashboard, "public/godot");
const automatic = process.argv.includes("--if-stale");
const requiredFiles = ["index.html", "index.js", "index.wasm", "index.pck", "GODOT_LICENSES.txt"];
const fingerprintFile = "d2c-source.sha256";
const editorCache = resolve(project, ".godot/d2c-editor-path");

function sourceFingerprint(directory, hash = createHash("sha256"), prefix = "") {
  for (const entry of readdirSync(directory, { withFileTypes: true }).sort((a, b) => a.name.localeCompare(b.name))) {
    if (entry.name.startsWith(".")) continue;
    const path = join(directory, entry.name);
    const relative = prefix + entry.name;
    if (entry.isDirectory()) sourceFingerprint(path, hash, relative + "/");
    else if (entry.isFile()) hash.update(relative + "\0").update(readFileSync(path));
  }
  return hash;
}

function readOptional(path) {
  return existsSync(path) ? readFileSync(path, "utf8").trim() : "";
}

function fail(message) {
  console.error(message);
  if (automatic) console.warn("Dashboard startup will continue with the existing city export.");
  process.exitCode = automatic ? 0 : 1;
}

function run(godot, args) {
  const result = spawnSync(godot, ["--headless", "--path", project, ...args], {
    stdio: "inherit", windowsHide: true,
  });
  if (result.status !== 0) throw new Error("Godot export command failed.");
}

function publish(staging) {
  // Move the complete export as a unit so a failed export cannot overwrite the working city.
  const backup = join(dirname(staging), "previous");
  if (existsSync(output)) renameSync(output, backup);
  try {
    renameSync(staging, output);
  } catch (error) {
    if (existsSync(backup)) renameSync(backup, output);
    throw error;
  }
}

function main() {
  if (!existsSync(resolve(project, "project.godot"))) {
    fail("Agent City source is missing from this checkout.");
    return;
  }
  const fingerprint = sourceFingerprint(project).digest("hex");
  if (automatic && requiredFiles.every(file => existsSync(join(output, file))) &&
      readOptional(join(output, fingerprintFile)) === fingerprint) return;

  const candidates = process.env.GODOT_BIN
    ? [process.env.GODOT_BIN]
    : [readOptional(editorCache), "godot", "godot4"].filter(Boolean);
  const godot = candidates.find(candidate => {
    const result = spawnSync(candidate, ["--version"], { encoding: "utf8", windowsHide: true });
    if (result.status === 0 && result.stdout.startsWith("4.8.")) {
      console.log(`Godot ${result.stdout.trim()}`);
      return true;
    }
    return false;
  });
  if (!godot) {
    fail("Install Godot 4.8 and matching export templates, then set GODOT_BIN to the executable path.");
    return;
  }
  mkdirSync(dirname(output), { recursive: true });
  const temporary = mkdtempSync(join(dirname(output), ".godot-export-"));
  const staging = join(temporary, "export");
  mkdirSync(staging);
  try {
    run(godot, ["--editor", "--import", "--quit"]);
    run(godot, ["--export-release", "Web", join(staging, "index.html")]);
    run(godot, ["--script", "res://export_notices.gd", "--", join(staging, "GODOT_LICENSES.txt")]);
    for (const file of requiredFiles) {
      if (!existsSync(join(staging, file))) throw new Error(`Godot did not produce ${file}.`);
    }
    writeFileSync(join(staging, fingerprintFile), sourceFingerprint(project).digest("hex"));
    publish(staging);
    mkdirSync(dirname(editorCache), { recursive: true });
    writeFileSync(editorCache, godot);
    console.log("Godot Agent City exported to apps/dashboard/public/godot.");
  } catch (error) {
    fail(error instanceof Error ? error.message : String(error));
  } finally {
    if (existsSync(join(temporary, "previous")) && !existsSync(output)) {
      console.error(`Previous export preserved at ${join(temporary, "previous")}.`);
    } else {
      rmSync(temporary, { recursive: true, force: true });
    }
  }
}

main();
