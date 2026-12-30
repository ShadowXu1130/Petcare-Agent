import assert from "node:assert/strict";
import test from "node:test";

const url = process.env.PETCARE_MCP_TEST_URL || "http://127.0.0.1:8075/mcp";
const key = process.env.PETCARE_API_KEY;
const headers = {
  "Content-Type": "application/json",
  "Accept": "application/json, text/event-stream",
  "MCP-Protocol-Version": "2025-11-25",
  "X-API-Key": key,
};
const call = (id, method, params) => fetch(url, {
  method: "POST",
  headers,
  body: JSON.stringify({ jsonrpc: "2.0", id, method, params }),
});

test("Node client negotiates, lists read tools and reads the authenticated catalog", async () => {
  assert.ok(key, "PETCARE_API_KEY must identify the test household");
  for (let attempt = 0; attempt < 60; attempt += 1) {
    try {
      await fetch(url);
      break;
    } catch (error) {
      if (attempt === 59) throw error;
      await new Promise((resolve) => setTimeout(resolve, 250));
    }
  }
  const handshake = await call(1, "initialize", {
    protocolVersion: "2025-11-25", capabilities: {}, clientInfo: { name: "node-http", version: "1.0" },
  });
  assert.equal(handshake.status, 200);
  assert.equal((await handshake.json()).result.protocolVersion, "2025-11-25");
  assert.equal((await call(undefined, "notifications/initialized")).status, 202);
  const tools = (await (await call(2, "tools/list")).json()).result.tools;
  assert.ok(tools.some(({ name }) => name === "list_pets"));
  assert.ok(!tools.some(({ name }) => name === "confirm_care_event"));
  const pets = await (await call(3, "tools/call", { name: "list_pets", arguments: {} })).json();
  assert.equal(pets.id, 3);
  assert.deepEqual(pets.result.structuredContent.result, []);
});
