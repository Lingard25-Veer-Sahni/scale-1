import { useEffect, useRef, useState } from "react";

/**
 * Animates from the previously shown value to `target`.
 *
 * On first load that means 0 -> total, i.e. a count-up. If the value changes
 * afterwards — an admin edits a block, a fresh enrolment count arrives — it
 * tweens from the old number to the new one rather than restarting from zero.
 * Honours prefers-reduced-motion by jumping straight to the value.
 *
 * Lives here rather than in a page because two places now count up: the
 * community total and the per-course enrolment figure.
 */
export default function useCountUp(target, duration = 1200) {
  const [value, setValue] = useState(target);
  const fromRef = useRef(target);
  const rafRef = useRef(null);

  useEffect(() => {
    const from = fromRef.current;
    const reduce =
      typeof window !== "undefined" &&
      window.matchMedia &&
      window.matchMedia("(prefers-reduced-motion: reduce)").matches;

    if (reduce || from === target) {
      setValue(target);
      fromRef.current = target;
      return undefined;
    }

    const start = performance.now();
    const tick = (now) => {
      const t = Math.min(1, (now - start) / duration);
      const eased = 1 - Math.pow(1 - t, 3); // ease-out: fast, then settles
      setValue(Math.round(from + (target - from) * eased));
      if (t < 1) rafRef.current = requestAnimationFrame(tick);
      else fromRef.current = target;
    };
    rafRef.current = requestAnimationFrame(tick);

    return () => {
      if (rafRef.current) cancelAnimationFrame(rafRef.current);
      fromRef.current = target;
    };
  }, [target, duration]);

  return value;
}
