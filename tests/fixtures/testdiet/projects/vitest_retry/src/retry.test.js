import { existsSync, writeFileSync } from "node:fs";
import { expect, test } from "vitest";

// It fails on the first attempt and passes on the retry. The marker file is
// in the current folder; the capture script runs vitest in a new temporary
// folder, so the first attempt always fails.
test("fails then passes", { retry: 1 }, () => {
  if (!existsSync("first-attempt.marker")) {
    writeFileSync("first-attempt.marker", "1");
    throw new Error("sample-first-attempt-failure");
  }
  expect(true).toBe(true);
});

test("passes", () => {
  expect(true).toBe(true);
});
