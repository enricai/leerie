// A `typescript` with the JS compiler API, for leerie's AST scripts
// (test-case-facts.cjs, symbol-references.cjs, redrive-ast-gate.cjs; DESIGN §8 *Delivery
// detection*). Their facts are syntax-only — one file parsed, no type
// checking — so the compiler's version does not matter, only that it has
// the API. The tree under test's own `typescript` (the package in the cwd's
// own node_modules) comes first; when it lacks `createSourceFile` (the TypeScript 7 native
// port exports a version string only) or does not resolve, the pinned copy
// the image ships, named by LEERIE_BUNDLED_TYPESCRIPT, is used.
// Run directly, it is the availability probe: prints `tree` or `bundled`
// and exits 0, or exits 1 when neither loads.
'use strict';

const fs = require('fs');
const path = require('path');

function hasApi(ts) {
  return !!ts && typeof ts.createSourceFile === 'function';
}

function tryLoad(load) {
  try { return load(); } catch (e) { return null; }
}

// The tree's own package, or null. Node's lookup from the cwd also walks
// every node_modules above it and the global folders (NODE_PATH,
// ~/.node_modules), so a `typescript` there would resolve as if it were the
// tree's (#525). Only a file inside the tree's own package counts; both
// sides are real paths, so a package linked into a store (pnpm) still does.
function treeOwn() {
  const own = fs.realpathSync(path.join(process.cwd(), 'node_modules',
    'typescript'));
  const file = require.resolve('typescript', { paths: [process.cwd()] });
  return file.startsWith(own + path.sep) ? require(file) : null;
}

function loadTypescript() {
  const own = tryLoad(treeOwn);
  if (hasApi(own)) return { ts: own, source: 'tree' };
  const dir = process.env.LEERIE_BUNDLED_TYPESCRIPT;
  const bundled = dir ? tryLoad(() => require(dir)) : null;
  if (hasApi(bundled)) return { ts: bundled, source: 'bundled' };
  throw new Error('no typescript with the compiler API: the tree\'s '
    + (own ? 'has none' : 'does not resolve') + ', bundled '
    + (dir ? `${dir} does not load one` : 'copy not configured'));
}

module.exports = { loadTypescript };

if (require.main === module) {
  try {
    console.log(loadTypescript().source);
  } catch (e) {
    console.error(e.message);
    process.exit(1);
  }
}
