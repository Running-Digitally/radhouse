import assert from "node:assert/strict";
import { spawnSync } from "node:child_process";
import { mkdir, mkdtemp, readdir, readFile, realpath, rm, symlink, writeFile } from "node:fs/promises";
import { tmpdir } from "node:os";
import { join } from "node:path";
import test from "node:test";
import { fileURLToPath, pathToFileURL } from "node:url";

import { coverageReport, firstParty, sourcePath } from "../scripts/coverage-report.mjs";

const REPO_ROOT = fileURLToPath(new URL("..", import.meta.url));

test("sourcePath maps all first-party static, site, selkies, and script URLs and rejects vendor/foreign paths", () => {
  assert.equal(sourcePath("/chat.js"), join(REPO_ROOT, "src/radhouse/chat/static/chat.js"));
  assert.equal(sourcePath("/navigation.js"), join(REPO_ROOT, "src/radhouse/chat/static/navigation.js"));
  assert.equal(sourcePath("/library.js"), join(REPO_ROOT, "src/radhouse/chat/static/library.js"));
  assert.equal(sourcePath("/workspace-assets/agent-profile.js"), join(REPO_ROOT, "src/radhouse/chat/static/agent-profile.js"));
  assert.equal(sourcePath("/workspace-assets/responsibilities.js"), join(REPO_ROOT, "src/radhouse/chat/static/responsibilities.js"));
  assert.equal(sourcePath("/workspace-assets/skills.js"), join(REPO_ROOT, "src/radhouse/chat/static/skills.js"));
  assert.equal(sourcePath("/setup/setup.js"), join(REPO_ROOT, "src/radhouse/chat/static/setup.js"));
  assert.equal(sourcePath("/analytics.js"), join(REPO_ROOT, "site/public/analytics.js"));
  assert.equal(sourcePath("/journey.js"), join(REPO_ROOT, "site/public/journey.js"));
  assert.equal(
    sourcePath(pathToFileURL(join(REPO_ROOT, "site/public/analytics-policy.js")).href),
    join(REPO_ROOT, "site/public/analytics-policy.js"),
  );
  assert.equal(sourcePath("/qualification/assets/viewer.js"), join(REPO_ROOT, "runtime/selkies/web/viewer.js"));
  assert.equal(sourcePath("/chat/browser/stream/bridge.js"), join(REPO_ROOT, "runtime/selkies/web/stream-bridge.js"));
  assert.equal(sourcePath("/chat/browser/stream/transport.js"), join(REPO_ROOT, "runtime/selkies/web/transport.js"));
  assert.equal(sourcePath("/chat/browser/stream/mobile-input.js"), join(REPO_ROOT, "runtime/selkies/web/mobile-input.js"));
  const helper = new URL("../scripts/coverage-report.mjs", import.meta.url);
  assert.equal(sourcePath(helper.href), fileURLToPath(helper));

  // Strict vendor, traversal, fixture, and foreign exclusions.
  assert.equal(sourcePath("/workspace-vendor/xterm/xterm.js"), null);
  assert.equal(sourcePath("/vendor/posthog-1.436.1.js"), null);
  assert.equal(sourcePath(pathToFileURL(join(REPO_ROOT, "src/radhouse/chat/static/vendor/xterm/xterm.js")).href), null);
  assert.equal(sourcePath(pathToFileURL(join(REPO_ROOT, "site/public/vendor/posthog-1.436.1.js")).href), null);
  assert.equal(sourcePath("/workspace-assets/../vendor/xterm/xterm.js"), null);
  assert.equal(sourcePath("/fixture.js"), null);
  assert.equal(sourcePath("/unrelated.js"), null);
  assert.equal(sourcePath("file:///tmp/vendor/node_modules/library.js"), null);
  assert.equal(firstParty(join(REPO_ROOT, "src/radhouse/chat/static/vendor/xterm/xterm.js")), false);
  assert.equal(firstParty(join(REPO_ROOT, "site/public/vendor/posthog-1.436.1.js")), false);
});

test("sourcePath rejects symlinks that escape the repository boundary", async () => {
  const base = await realpath(await mkdtemp(join(tmpdir(), "radhouse-cov-symlink-")));
  try {
    const repo = join(base, "repo");
    const outside = join(base, "outside.js");
    await mkdir(join(repo, "src/radhouse/chat/static"), { recursive: true });
    await writeFile(outside, "export const leaked = true;\n");
    await symlink(outside, join(repo, "src/radhouse/chat/static/escape.js"));
    assert.equal(sourcePath("/escape.js", repo), null);
    assert.equal(sourcePath("/workspace-assets/escape.js", repo), null);
    assert.equal(firstParty(join(repo, "src/radhouse/chat/static/escape.js"), repo), false);
  } finally {
    await rm(base, { recursive: true, force: true });
  }
});

test("coverageReport merges browser and node V8 coverage, normalizes SF paths, and rejects modified source", async () => {
  const root = await realpath(await mkdtemp(join(tmpdir(), "radhouse-coverage-")));
  try {
    const directory = join(root, "coverage");
    const staticFile = join(root, "src/radhouse/chat/static/widget.js");
    const siteFile = join(root, "site/public/policy.js");
    const vendorFile = join(root, "src/radhouse/chat/static/vendor/lib.js");
    const staticSource = "function used() { return 1; }\nfunction unused() { return 2; }\nused();\n";
    const siteSource = "export function ok() { return true; }\nok();\n";
    await mkdir(join(root, "src/radhouse/chat/static/vendor"), { recursive: true });
    await mkdir(join(root, "site/public"), { recursive: true });
    await mkdir(join(directory, "browser"), { recursive: true });
    await mkdir(join(directory, "node"), { recursive: true });
    await writeFile(staticFile, staticSource);
    await writeFile(siteFile, siteSource);
    await writeFile(vendorFile, "function vendorFn() { return 0; }\nvendorFn();\n");

    const staticRun = spawnSync(process.execPath, [staticFile], {
      env: { ...process.env, NODE_V8_COVERAGE: join(directory, "node") },
      encoding: "utf8",
    });
    assert.equal(staticRun.status, 0, staticRun.stderr);
    const siteRun = spawnSync(process.execPath, ["--input-type=module", "-e", `import "${pathToFileURL(siteFile).href}";`], {
      env: { ...process.env, NODE_V8_COVERAGE: join(directory, "node") },
      encoding: "utf8",
    });
    assert.equal(siteRun.status, 0, siteRun.stderr);
    const vendorRun = spawnSync(process.execPath, [vendorFile], {
      env: { ...process.env, NODE_V8_COVERAGE: join(directory, "node") },
      encoding: "utf8",
    });
    assert.equal(vendorRun.status, 0, vendorRun.stderr);

    const nodeFiles = await readdir(join(directory, "node"));
    let measuredStatic;
    for (const file of nodeFiles) {
      const data = JSON.parse(await readFile(join(directory, "node", file), "utf8"));
      measuredStatic = data.result.find(entry => entry.url === pathToFileURL(staticFile).href || entry.url === staticFile);
      if (measuredStatic) break;
    }
    assert.ok(measuredStatic);
    await writeFile(
      join(directory, "browser/entry.json"),
      JSON.stringify({ result: [{ ...measuredStatic, url: "/workspace-assets/widget.js", source: staticSource }] }),
    );

    await coverageReport(directory, root);
    const lcov = await readFile(join(directory, "lcov.info"), "utf8");
    assert.match(lcov, /SF:src\/radhouse\/chat\/static\/widget\.js/);
    assert.match(lcov, /SF:site\/public\/policy\.js/);
    assert.doesNotMatch(lcov, /vendor/);
    assert.match(lcov, /DA:2,0/);
    assert.match(lcov, /DA:3,[1-9]/);

    await writeFile(staticFile, staticSource + "// altered source\n");
    await assert.rejects(coverageReport(directory, root), /source differs/);
  } finally {
    await rm(root, { recursive: true, force: true });
  }
});

test("coverageReport rejects missing browser or node coverage directories", async () => {
  const root = await realpath(await mkdtemp(join(tmpdir(), "radhouse-cov-missing-")));
  try {
    const directory = join(root, "coverage");
    await mkdir(join(directory, "browser"), { recursive: true });
    await mkdir(join(directory, "node"), { recursive: true });
    await assert.rejects(coverageReport(directory, root), /Missing browser coverage/);
    await writeFile(join(directory, "browser/empty.json"), JSON.stringify({ result: [] }));
    await assert.rejects(coverageReport(directory, root), /Missing node coverage/);
    await writeFile(join(directory, "node/empty.json"), JSON.stringify({ result: [] }));
    await assert.rejects(coverageReport(directory, root), /No first-party JavaScript coverage collected/);
  } finally {
    await rm(root, { recursive: true, force: true });
  }
});
