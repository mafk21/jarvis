// Exercise the production builder, including its stable sort and exact backing allocations.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const ts = require('typescript');
const THREE = require('three');

function builder(filename) {
  const source = fs.readFileSync(filename, 'utf8');
  const code = source.slice(source.indexOf('const PORTRAIT_URL'), source.indexOf('const VERTEX_SHADER'));
  const js = ts.transpileModule(code, { compilerOptions: { target: ts.ScriptTarget.ES2020, module: ts.ModuleKind.CommonJS } }).outputText;
  return new Function('THREE', 'exports', `${js}\nreturn { buildHumanoidParticles, buildProceduralFallback };`)(THREE, {});
}

function fixture(rgb) {
  const width = 48, height = 30;
  const portrait = new Uint8ClampedArray(width * height * 4);
  const depth = new Uint8ClampedArray(width * height * 4);
  for (let y = 0; y < height; y++) {
    for (let x = 0; x < width; x++) {
      const i = (y * width + x) * 4;
      const dim = x < 15 || x > 35 ? 0.025 : 1;
      portrait.set([...rgb.map(channel => channel * dim), 255], i);
      depth.set([
        Math.round(170 + 65 * Math.exp(-(((x - width / 2) / 9) ** 2))),
        y < height * 0.66 ? 255 : 0,
        x < 4 ? 10 : y < height * 0.66 ? 178 : 102,
        255,
      ], i);
    }
  }
  return { width, height, portrait, depth };
}

const attrs = {positions: 3, colors: 3, normals: 3, traits: 4, assemblySource: 3, meta: 3, rig: 2};
const local = builder(path.join(__dirname, 'components', 'ApexMaleHumanoid.tsx'));
const stock = process.argv[2] ? builder(process.argv[2]) : null;
function verify(result, expected) {
  assert(result.count > 1000);
  for (const [key, stride] of Object.entries(attrs)) {
    const array = result[key];
    assert.equal(array.length, result.count * stride, key);
    assert.equal(array.buffer.byteLength, array.byteLength, `unused backing: ${key}`);
    assert(array.every(Number.isFinite), key);
    if (expected) assert.deepEqual(array, expected[key], `changed particle attribute: ${key}`);
  }
  const bin = z => Math.max(0, Math.min(1023, ((z + 3) * (1023 / 5.6)) | 0));
  for (let i = 1; i < result.count; i++) {
    assert(bin(result.positions[3 * i + 2]) >= bin(result.positions[3 * i - 1]));
  }
}
for (const tier of ['low', 'medium', 'high']) {
  const male = fixture([30, 180, 220]);
  const female = fixture([230, 100, 170]);
  const a = local.buildHumanoidParticles(male, tier, 'male');
  const b = local.buildHumanoidParticles(female, tier, 'female');
  verify(a, stock?.buildHumanoidParticles(male, tier, 'male'));
  verify(b, stock?.buildHumanoidParticles(female, tier, 'female'));
  assert.notDeepEqual(a.colors, b.colors, 'The two figures must retain their own colors');
  verify(local.buildProceduralFallback(tier), stock?.buildProceduralFallback(tier));
}
console.log('Both personas and the procedural fallback passed exact allocation, order and finite-value checks in all three tiers.');
if (stock) console.log('Every Float32 attribute is identical to the supplied reference.');
