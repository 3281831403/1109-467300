// Generate authentic V8 serialization bytes for the GSB1109-PERSONAL-59346
// sparse-inventory scenario using the real Node.js V8 serializer.
//
// Usage: node generate_node_fixtures.mjs [outputDir]
// Default output directory is this script's own directory.
import v8 from "node:v8";
import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";

const here = path.dirname(fileURLToPath(import.meta.url));
const outDir = process.argv[2] ? path.resolve(process.argv[2]) : here;
fs.mkdirSync(outDir, { recursive: true });

// Original snapshot: length 6, values only on shelves (zero-based indexes)
// 1, 4, 5. Indexes 0, 2, 3 are genuine holes.
const original = [];
original.length = 6;
original[1] = "item-A1";
original[4] = "item-B4";
original[5] = "item-C5";

// One atomic terminal increment:
//   shelf 1 is a hole inside length 6  -> this write did not touch shelf 1
//   shelf 4 = null                     -> inspected, no stock
//   shelf 5 = undefined                 -> explicit revocation
//   property "01" is a non-canonical string key (leading zero) -> a normal
//   array property attached to the object, NOT shelf index 1.
const increment = [];
increment.length = 6;
increment[4] = null;
increment[5] = undefined;
increment["01"] = "named-property-01";

const originalPath = path.join(outDir, "original.node.v8.bin");
const incrementPath = path.join(outDir, "increment-store-01.node.v8.bin");
fs.writeFileSync(originalPath, v8.serialize(original));
fs.writeFileSync(incrementPath, v8.serialize(increment));

console.log(
  JSON.stringify({
    original: originalPath,
    increment: incrementPath,
    originalBytes: fs.statSync(originalPath).size,
    incrementBytes: fs.statSync(incrementPath).size,
    node: process.version,
    v8: process.versions.v8,
  }),
);
