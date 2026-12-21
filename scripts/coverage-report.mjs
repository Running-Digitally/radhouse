import { realpathSync, statSync } from "node:fs";
import { readdir, readFile, writeFile } from "node:fs/promises";
import { createRequire } from "node:module";
import { dirname, isAbsolute, join, relative, resolve, sep } from "node:path";
import { fileURLToPath } from "node:url";

const root = resolve(dirname(fileURLToPath(import.meta.url)), "..");
const require = createRequire(join(root, "package.json"));
const v8ToIstanbul = require("v8-to-istanbul");
const { createCoverageMap } = require("istanbul-lib-coverage");
const { createContext } = require("istanbul-lib-report");
const reports = require("istanbul-reports");

const FIRST_PARTY_DIRS = [
  "src/radhouse/chat/static",
  "site/public",
  "runtime/selkies/web",
  "scripts",
];
const EXCLUDED_DIRS = [
  "src/radhouse/chat/static/vendor",
  "site/public/vendor",
];
const SAFE_JS_NAME = /^[A-Za-z0-9][A-Za-z0-9._-]*\.js$/;
const BROWSER_PREFIX_ROUTES = [
  ["/workspace-assets/", "src/radhouse/chat/static", null],
  ["/qualification/assets/", "runtime/selkies/web", null],
  ["/chat/browser/stream/", "runtime/selkies/web", new Map([["bridge.js", "stream-bridge.js"]])],
];

function canonicalRoot(sourceRoot) {
  const resolved = resolve(sourceRoot);
  try { return realpathSync(resolved); } catch { return resolved; }
}

function within(path, base) {
  const name = relative(resolve(base), resolve(path));
  return name !== "" && name !== ".." && !name.startsWith(`..${sep}`) && !isAbsolute(name);
}

export function firstParty(path, sourceRoot = root) {
  const resolvedRoot = canonicalRoot(sourceRoot);
  let realPath;
  try { realPath = realpathSync(resolve(path)); } catch { return false; }
  if (EXCLUDED_DIRS.some(dir => within(realPath, join(resolvedRoot, dir)))) return false;
  return FIRST_PARTY_DIRS.some(dir => within(realPath, join(resolvedRoot, dir)));
}

function existingFirstParty(candidate, sourceRoot) {
  const resolved = resolve(candidate);
  if (!statSync(resolved, { throwIfNoEntry: false })?.isFile()) return null;
  if (!firstParty(resolved, sourceRoot)) return null;
  return realpathSync(resolved);
}

function routePath(pathname, resolvedRoot) {
  if (pathname === "/setup/setup.js") {
    return existingFirstParty(join(resolvedRoot, "src/radhouse/chat/static/setup.js"), resolvedRoot);
  }
  for (const [prefix, dir, aliases] of BROWSER_PREFIX_ROUTES) {
    if (!pathname.startsWith(prefix)) continue;
    const rawName = pathname.slice(prefix.length);
    if (!SAFE_JS_NAME.test(rawName)) return null;
    const name = aliases?.get(rawName) ?? rawName;
    return existingFirstParty(join(resolvedRoot, dir, name), resolvedRoot);
  }
  const topName = pathname.slice(1);
  if (!SAFE_JS_NAME.test(topName)) return null;
  return (
    existingFirstParty(join(resolvedRoot, "src/radhouse/chat/static", topName), resolvedRoot)
    ?? existingFirstParty(join(resolvedRoot, "site/public", topName), resolvedRoot)
  );
}

export function sourcePath(url, sourceRoot = root) {
  if (typeof url !== "string" || !url) return null;
  const resolvedRoot = canonicalRoot(sourceRoot);
  if (url.startsWith("file:")) {
    let path;
    try { path = fileURLToPath(url); } catch { return null; }
    return existingFirstParty(path, resolvedRoot);
  }
  if (isAbsolute(url)) {
    const direct = existingFirstParty(url, resolvedRoot);
    if (direct) return direct;
  }
  if (!url.startsWith("/")) return null;
  return routePath(url.split(/[?#]/, 1)[0], resolvedRoot);
}

async function addEntry(map, entry, sourceRoot) {
  const path = sourcePath(entry.url, sourceRoot);
  if (!path) return;
  const source = await readFile(path, "utf8");
  if (entry.source !== undefined && entry.source !== source) throw new Error(`Coverage source differs: ${relative(sourceRoot, path)}`);
  const converter = v8ToIstanbul(path, 0, { source });
  try {
    await converter.load();
    converter.applyCoverage(entry.functions);
    for (const [mappedPath, coverage] of Object.entries(converter.toIstanbul())) {
      if (firstParty(mappedPath, sourceRoot)) map.merge({ [mappedPath]: coverage });
    }
  } finally { converter.destroy(); }
}

export async function coverageReport(directory, sourceRoot = root) {
  const resolvedRoot = canonicalRoot(sourceRoot);
  const map = createCoverageMap({});
  for (const name of ["browser", "node"]) {
    const folder = join(directory, name);
    const files = await readdir(folder);
    if (!files.some(file => file.endsWith(".json"))) throw new Error(`Missing ${name} coverage`);
    for (const file of files.filter(file => file.endsWith(".json")).sort()) {
      const data = JSON.parse(await readFile(join(folder, file), "utf8"));
      for (const entry of data.result) await addEntry(map, entry, resolvedRoot);
    }
  }
  if (!map.files().length) throw new Error("No first-party JavaScript coverage collected");
  const context = createContext({ dir: directory, coverageMap: map });
  reports.create("lcovonly").execute(context);
  const lcov = await readFile(join(directory, "lcov.info"), "utf8");
  const normalized = lcov.replace(/^SF:(.+)$/gm, (_, path) => {
    const absolute = resolve(path);
    if (!firstParty(absolute, resolvedRoot)) throw new Error("Coverage contains a foreign source path");
    return `SF:${relative(resolvedRoot, realpathSync(absolute)).split(sep).join("/")}`;
  });
  await writeFile(join(directory, "lcov.info"), normalized);
  await writeFile(join(directory, "javascript-summary.json"), JSON.stringify(map.getCoverageSummary().toJSON(), null, 2) + "\n");
}

if (process.argv[1] && resolve(process.argv[1]) === fileURLToPath(import.meta.url)) {
  await coverageReport(resolve(process.argv[2]));
}
