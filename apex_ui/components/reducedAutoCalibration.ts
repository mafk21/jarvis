// A single visible FPS sample when reduced motion skips the avatar intro.
const WARMUP_MS = 650;
const SAMPLE_MS = 2200;
const DEADLINE_MS = 4200;
export const AUTO_FALLBACK_FPS = 26;

export type ReducedAutoCalibration = {
  beganAt: number | null;
  sampleAt: number | null;
  frames: number;
  done: boolean;
};

export function pauseReducedAutoCalibration(sample: ReducedAutoCalibration): void {
  // A HUD that starts hidden can still calibrate on first open. A sample that
  // was interrupted should not include hidden time or restart indefinitely.
  if (sample.beganAt !== null) sample.done = true;
}

export function reducedAutoFrame(sample: ReducedAutoCalibration, now: number): "pending" | "low" | "done" {
  if (sample.done) return "done";
  sample.beganAt ??= now;
  if (now - sample.beganAt >= DEADLINE_MS) {
    sample.done = true;
    return "done";
  }
  if (now - sample.beganAt < WARMUP_MS) return "pending";
  if (sample.sampleAt === null) {
    sample.sampleAt = now;
    return "pending";
  }
  sample.frames++;
  const elapsed = now - sample.sampleAt;
  if (elapsed < SAMPLE_MS) return "pending";
  sample.done = true;
  return sample.frames * 1000 / elapsed < AUTO_FALLBACK_FPS ? "low" : "done";
}
