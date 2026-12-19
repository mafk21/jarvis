const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const ts = require('typescript');
const js = ts.transpileModule(fs.readFileSync(path.join(__dirname, 'components', 'reducedAutoCalibration.ts'), 'utf8'), {
  compilerOptions: { target: ts.ScriptTarget.ES2020, module: ts.ModuleKind.CommonJS },
}).outputText;
const vars = {};
new Function('exports', js)(vars);
const { reducedAutoFrame, pauseReducedAutoCalibration } = vars;
const fresh = () => ({ beganAt: null, sampleAt: null, frames: 0, done: false });

for (const [fps, expected] of [[10, 'low'], [25, 'low'], [30, 'done'], [60, 'done']]) {
  const probe = fresh();
  let result = 'pending';
  let now = 0;
  while (result === 'pending' && now < 5000) {
    result = reducedAutoFrame(probe, now);
    now += 1000 / fps;
  }
  assert.equal(result, expected, `${fps}fps`);
  assert(now < 3300);
  assert.equal(reducedAutoFrame(probe, now + 9000), 'done');
}
const hidden = fresh();
pauseReducedAutoCalibration(hidden);
assert.equal(reducedAutoFrame(hidden, 1000), 'pending', 'may start after opening a hidden HUD');
pauseReducedAutoCalibration(hidden);
assert.equal(reducedAutoFrame(hidden, 1100), 'done', 'interrupted probe must never run again');
const frozen = fresh();
assert.equal(reducedAutoFrame(frozen, 1000), 'pending');
assert.equal(reducedAutoFrame(frozen, 5200), 'done', 'deadline without a valid sample');
console.log('Reduced-motion Auto: low/high thresholds, one sample, interruption and deadline passed.');
