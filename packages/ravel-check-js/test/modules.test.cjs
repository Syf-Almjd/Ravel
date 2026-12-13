// The package loads by its own name both ways, through its exports map: require() gets CommonJS, import gets ESM.
const assert = require("node:assert/strict");
const { test } = require("node:test");

test("require() gets the CommonJS build", () => {
  const ravel = require("ravel-security");
  assert.equal(require.resolve("ravel-security").endsWith("/dist/cjs/index.js"), true);
  assert.equal(typeof ravel.RavelClient, "function");
  assert.equal(ravel.failClosed(new Error("x")).blocked, true);
  assert.ok(new ravel.RavelAuthError("m", { code: "unauthorized", status: 401 }) instanceof ravel.RavelError);
});

test("import gets the ES module build, with the same names", async () => {
  const esm = await import("ravel-security");
  const cjs = require("ravel-security");
  assert.deepEqual(Object.keys(esm).sort(), Object.keys(cjs).filter((k) => k !== "__esModule").sort());
  assert.equal(typeof esm.RavelClient, "function");
  assert.notEqual(esm.RavelClient, cjs.RavelClient);
});

test("the package declares Node 18 and has no runtime dependencies", () => {
  const pkg = require("ravel-security/package.json");
  assert.equal(pkg.engines.node, ">=18");
  assert.equal(pkg.dependencies, undefined);
});
