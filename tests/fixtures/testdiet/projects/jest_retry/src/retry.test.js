const fs = require("node:fs");

// It fails on the first attempt and passes on the retry. The marker file is
// in the current folder; the capture script runs jest in a new temporary
// folder, so the first attempt always fails.
jest.retryTimes(1);

test("fails then passes", () => {
  if (!fs.existsSync("first-attempt.marker")) {
    fs.writeFileSync("first-attempt.marker", "1");
    throw new Error("sample-first-attempt-failure");
  }
  expect(true).toBe(true);
});

test("passes", () => {
  expect(true).toBe(true);
});
