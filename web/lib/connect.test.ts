import assert from "node:assert/strict";
import { test } from "node:test";
import { setups } from "./connect.ts";

test("every setup carries the address and token, and the JSON ones parse", () => {
  const url = "https://api.example/mcp";
  for (const { name, code } of setups(url, "twg_abc")) {
    assert.ok(code.includes(url) && code.includes("Bearer twg_abc"), name);
    if (code.startsWith("{")) JSON.parse(code);
  }
});
