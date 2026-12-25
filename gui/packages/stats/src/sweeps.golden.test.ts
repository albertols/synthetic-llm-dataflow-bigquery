/**
 * The seed-sweep comparison against the local loop itself: every case in golden/sweeps.json (written by
 * scripts/gui/export_golden_fixtures.py from `scripts/local/sweeps.py`) must come out of sweeps.ts with the same
 * per-reading statistics, the same margin and the same verdict, and every critical value of Student's t the same.
 */
import { describe, expect, it } from "vitest";

import golden from "@contracts/generated/golden/sweeps.json";

import { compareSweeps, MIN_SEEDS, summarise, SWEEP_LEVEL, tCritical, MOVED, UNKNOWN, WITHIN } from "./sweeps";

interface GoldenStats {
  n: number;
  mean: number;
  sd: number | null;
  min: number;
  max: number;
}

const num = (value: number | string | null): number | null => (value === "+inf" ? Infinity : (value as number | null));
/** 10 significant digits for what passed through exp / log / lgamma; 1e-12 for the correctly rounded rest. */
const near = (a: number | null, b: number | string | null, rel = 1e-9) => {
  const expected = num(b);
  if (a === null || expected === null) return a === expected;
  if (!Number.isFinite(expected)) return a === expected;
  return Math.abs(a - expected) <= rel * Math.max(1e-12, Math.abs(expected)) + 1e-12;
};

describe("sweeps.ts matches scripts/local/sweeps.py (golden/sweeps.json)", () => {
  it("shares the module's constants and verdict words", () => {
    expect(golden.generated_by).toBe("scripts/gui/export_golden_fixtures.py");
    expect([golden.level, golden.min_seeds]).toEqual([SWEEP_LEVEL, MIN_SEEDS]);
    expect(golden.verdicts).toEqual([MOVED, WITHIN, UNKNOWN]);
    expect(golden.cases.length).toBeGreaterThanOrEqual(10);
  });

  it("gives Student's t critical values to 10 significant digits", () => {
    for (const c of golden.critical) expect(near(tCritical(c.df, c.alpha), c.value), `df ${c.df}`).toBe(true);
  });

  for (const c of golden.cases) {
    it(`${c.id}: ${c.note}`, () => {
      const a = summarise(c.a);
      const b = summarise(c.b);
      for (const [mine, theirs] of [
        [a, c.python.summary_a],
        [b, c.python.summary_b],
      ] as const) {
        expect(Object.keys(mine)).toEqual(Object.keys(theirs));
        for (const [name, s] of Object.entries(theirs as unknown as Record<string, GoldenStats>)) {
          const got = mine[name]!;
          expect([got.n, got.min, got.max], name).toEqual([s.n, s.min, s.max]);
          expect(near(got.mean, s.mean, 0), name).toBe(true);
          expect(near(got.sd, s.sd, 0), name).toBe(true);
        }
      }
      const rows = compareSweeps(a, b);
      expect(rows.map((r) => [r.reading, r.verdict])).toEqual(c.python.rows.map((r) => [r.reading, r.verdict]));
      rows.forEach((row, i) => {
        const theirs = c.python.rows[i]!;
        expect(
          near(row.a, theirs.a, 0) && near(row.b, theirs.b, 0) && near(row.delta, theirs.delta, 0),
          row.reading,
        ).toBe(true);
        expect(near(row.margin, theirs.margin), `${row.reading} margin ${row.margin} vs ${theirs.margin}`).toBe(true);
      });
    });
  }
});
