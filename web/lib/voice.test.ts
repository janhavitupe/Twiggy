import assert from "node:assert/strict";
import { test } from "node:test";
import { spoken } from "./voice.ts";

test("bills are read out naturally", () => {
  assert.equal(spoken("Here is your order from Dosa Hub 3:\n2 × Masala Dosa: ₹1,240\nTotal ₹1,240, arriving in 40 minutes."),
    "Here is your order from Dosa Hub 3: 2 Masala Dosa: 1240 rupees. Total 1240 rupees, arriving in 40 minutes.");
  assert.equal(spoken("कुल ₹409।"), "कुल 409 रुपये।");
});
