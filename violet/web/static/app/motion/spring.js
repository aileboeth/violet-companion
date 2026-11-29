/**
 * Semi-implicit symplectic Euler spring integrator (60fps rAF, prefers-reduced-motion aware).
 */

export function prefersReducedMotion() {
  return Boolean(window.matchMedia && window.matchMedia("(prefers-reduced-motion: reduce)").matches);
}

export function animateSpring({
  from,
  to,
  velocity = 0,
  stiffness = 260,
  damping = 24,
  mass = 1,
  precision = 0.0015,
  onUpdate,
  onComplete,
}) {
  if (prefersReducedMotion()) {
    if (onUpdate) onUpdate(to, 0);
    if (onComplete) onComplete();
    return () => {};
  }

  let x = from;
  let v = velocity;
  let lastTs = performance.now();
  let rafId = 0;
  let stopped = false;

  const step = (now) => {
    if (stopped) return;
    const dt = Math.min(0.032, Math.max(0.004, (now - lastTs) / 1000));
    lastTs = now;

    // Sub-step twice for numerical stability on stiff springs
    const sub = dt / 2;
    for (let i = 0; i < 2; i++) {
      const f = -stiffness * (x - to) - damping * v;
      v += (f / mass) * sub;
      x += v * sub;
    }

    const done = Math.abs(x - to) < precision && Math.abs(v) < precision * 10;
    if (done) {
      x = to;
      v = 0;
      if (onUpdate) onUpdate(to, 0);
      if (onComplete) onComplete();
      return;
    }
    if (onUpdate) onUpdate(x, v);
    rafId = requestAnimationFrame(step);
  };

  rafId = requestAnimationFrame(step);
  return () => {
    stopped = true;
    if (rafId) cancelAnimationFrame(rafId);
  };
}

/**
 * Animate multiple named numeric tracks together under one shared rAF loop.
 */
export function animateSpringGroup({
  from,
  to,
  velocities = {},
  stiffness = 260,
  damping = 26,
  mass = 1,
  precision = 0.01,
  onUpdate,
  onComplete,
}) {
  const keys = Object.keys(to);
  if (prefersReducedMotion()) {
    if (onUpdate) onUpdate({ ...to });
    if (onComplete) onComplete();
    return () => {};
  }

  const state = {};
  const vel = {};
  for (const k of keys) {
    state[k] = from[k];
    vel[k] = velocities[k] || 0;
  }

  let lastTs = performance.now();
  let rafId = 0;
  let stopped = false;

  const tick = (now) => {
    if (stopped) return;
    const dt = Math.min(0.032, Math.max(0.004, (now - lastTs) / 1000));
    lastTs = now;
    const sub = dt / 2;
    let allSettled = true;

    for (const k of keys) {
      const target = to[k];
      let x = state[k];
      let v = vel[k];
      for (let i = 0; i < 2; i++) {
        const f = -stiffness * (x - target) - damping * v;
        v += (f / mass) * sub;
        x += v * sub;
      }
      if (Math.abs(x - target) >= precision || Math.abs(v) >= precision * 8) {
        allSettled = false;
      } else {
        x = target;
        v = 0;
      }
      state[k] = x;
      vel[k] = v;
    }

    if (onUpdate) onUpdate(state);
    if (allSettled) {
      if (onComplete) onComplete();
      return;
    }
    rafId = requestAnimationFrame(tick);
  };

  rafId = requestAnimationFrame(tick);
  return () => {
    stopped = true;
    if (rafId) cancelAnimationFrame(rafId);
  };
}
