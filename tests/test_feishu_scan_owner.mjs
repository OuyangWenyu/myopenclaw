import assert from "node:assert/strict";
import { createHash } from "node:crypto";
import { test } from "node:test";
import { matchesScanOwner, waitForScanOwner } from "../scripts/feishu_scan_owner.mjs";

const owner = {
  appId: "cli_test_bot", tenantKey: "tenant_test", unionId: "union_test",
  scannerOpenId: "open_test", challenge: "verify-test-only",
};
const event = {
  app_id: owner.appId, tenant_key: owner.tenantKey, event_type: "im.message.receive_v1",
  sender: {
    tenant_key: owner.tenantKey, sender_type: "user",
    sender_id: { open_id: owner.scannerOpenId, union_id: owner.unionId },
  },
  message: {
    chat_type: "p2p", message_type: "text", content: JSON.stringify({ text: owner.challenge }),
  },
};

test("requires the registered app, scanner, same platform identity and challenge in a DM", () => {
  assert.equal(matchesScanOwner(event, owner), true);
  for (const [name, value] of Object.entries(owner)) {
    assert.equal(matchesScanOwner(event, { ...owner, [name]: `${value}-wrong` }), false, name);
    assert.equal(matchesScanOwner(event, { ...owner, [name]: "" }), false, name);
  }
  for (const change of [{ chat_type: "group" }, { content: "not-json" }]) {
    assert.equal(matchesScanOwner({ ...event, message: { ...event.message, ...change } }, owner), false);
  }
});

test("hands back the connection after successful proof or timeout", async () => {
  let closed = 0;
  let incoming = event;
  class WSClient {
    async start({ eventDispatcher }) {
      if (incoming) await eventDispatcher["im.message.receive_v1"](incoming);
    }
    close() { closed += 1; }
  }
  class EventDispatcher {
    register(events) { return events; }
  }
  const sdk = { WSClient, EventDispatcher };
  const credential = { client_id: owner.appId, client_secret: "synthetic-only" };
  assert.equal(await waitForScanOwner(sdk, credential, owner, 100), true);
  incoming = null;
  assert.equal(await waitForScanOwner(sdk, credential, owner, 20), false);
  assert.equal(closed, 2);
});

test("accepts the same owner using the login session digest", () => {
  const { tenantKey, unionId, ...scan } = owner;
  const ownerDigest = createHash("sha256").update(JSON.stringify([tenantKey, unionId])).digest("hex");
  assert.equal(matchesScanOwner(event, { ...scan, ownerDigest }), true);
  assert.equal(matchesScanOwner(event, { ...scan, ownerDigest: "0".repeat(64) }), false);
});

test("accepts a bare verification code for the prefixed challenge", () => {
  const code = "a1".repeat(16);
  const challenge = `绑定验证 ${code}`;
  const proof = (text) => ({ ...event, message: { ...event.message, content: JSON.stringify({ text }) } });
  assert.equal(matchesScanOwner(proof(code), { ...owner, challenge }), true);
  assert.equal(matchesScanOwner(proof(challenge), { ...owner, challenge }), true);
  assert.equal(matchesScanOwner(proof("b2".repeat(16)), { ...owner, challenge }), false);
  assert.equal(matchesScanOwner(proof("verify-test-only"), { ...owner, challenge: "绑定验证 verify-test-only" }), false);
});
