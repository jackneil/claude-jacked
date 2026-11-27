// Two tests with one title in one describe: jest runs both.
describe("group", () => {
  test("reads a number", () => {
    expect(Number("1")).toBe(1);
  });

  test("reads a number", () => {
    expect(Number("2")).toBe(2);
  });
});

test("passes", () => {
  expect(true).toBe(true);
});
