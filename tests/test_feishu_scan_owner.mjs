import assert from "node:assert/strict";
import { createHash } from "node:crypto";
import { test } from "node:test";
import {
  MAX_PROOF_ATTEMPTS,
  classifyScanOwner,
  matchesScanOwner,
  waitForScanOwner,
} from "../scripts/feishu_scan_owner.mjs";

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
const withText = (text) => ({
  ...event,
  message: { ...event.message, content: JSON.stringify({ text }) },
});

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

test("classifies every refusal so the console can explain it", () => {
  const cases = [
    [withText("wrong-code"), "wrong_code"],
    [{ ...event, message: { ...event.message, chat_type: "group" } }, "not_dm"],
    [{ ...event, message: { ...event.message, message_type: "image" } }, "not_text"],
    [{ ...event, message: { ...event.message, content: "not-json" } }, "invalid_content"],
    [{ ...event, sender: { ...event.sender, sender_id: { open_id: "open_other", union_id: owner.unionId } } }, "other_sender"],
    [{ ...event, app_id: "cli_other" }, "other_app"],
    [{ ...event, sender: { ...event.sender, sender_id: { open_id: owner.scannerOpenId } } }, "identity_missing"],
  ];
  for (const [sample, expected] of cases) {
    assert.equal(classifyScanOwner(sample, owner), expected, expected);
  }
  assert.equal(classifyScanOwner(event, owner), "matched");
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
  assert.deepEqual(await waitForScanOwner(sdk, credential, owner, 100), { ok: true, reason: "matched" });
  incoming = null;
  assert.deepEqual(await waitForScanOwner(sdk, credential, owner, 20), { ok: false, reason: "timeout" });
  assert.equal(closed, 2);
});

test("fails after MAX_PROOF_ATTEMPTS wrong codes and reports each one", async () => {
  const reports = [];
  let closed = 0;
  class WSClient {
    async start({ eventDispatcher }) {
      for (let index = 0; index < MAX_PROOF_ATTEMPTS + 2; index += 1) {
        await eventDispatcher["im.message.receive_v1"](withText(`wrong-${index}`));
      }
    }
    close() { closed += 1; }
  }
  class EventDispatcher {
    register(events) { return events; }
  }
  const sdk = { WSClient, EventDispatcher };
  const credential = { client_id: owner.appId, client_secret: "synthetic-only" };
  const outcome = await waitForScanOwner(sdk, credential, owner, 100, {
    onMismatch: (info) => reports.push(info),
  });
  assert.deepEqual(outcome, { ok: false, reason: "attempts_exceeded" });
  assert.equal(reports.length, MAX_PROOF_ATTEMPTS);
  assert.deepEqual(reports[0], { reason: "wrong_code", counted: true, attempts: 1, remaining: 4 });
  assert.deepEqual(reports.at(-1), { reason: "wrong_code", counted: true, attempts: 5, remaining: 0 });
  assert.equal(closed, 1);
});

test("does not spend attempts for other senders or group messages", async () => {
  const reports = [];
  let closed = 0;
  class WSClient {
    async start({ eventDispatcher }) {
      const stranger = {
        ...event,
        sender: { ...event.sender, sender_id: { open_id: "open_other", union_id: owner.unionId } },
      };
      const group = { ...event, message: { ...event.message, chat_type: "group" } };
      for (let index = 0; index < 3; index += 1) {
        await eventDispatcher["im.message.receive_v1"](stranger);
        await eventDispatcher["im.message.receive_v1"](group);
      }
      await eventDispatcher["im.message.receive_v1"](event);
    }
    close() { closed += 1; }
  }
  class EventDispatcher {
    register(events) { return events; }
  }
  const sdk = { WSClient, EventDispatcher };
  const credential = { client_id: owner.appId, client_secret: "synthetic-only" };
  const outcome = await waitForScanOwner(sdk, credential, owner, 100, {
    onMismatch: (info) => reports.push(info),
  });
  assert.deepEqual(outcome, { ok: true, reason: "matched" });
  assert.ok(reports.every((info) => info.counted === false && info.attempts === 0));
  assert.equal(reports.length, 6);
  assert.equal(closed, 1);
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
  assert.equal(matchesScanOwner(withText(code), { ...owner, challenge }), true);
  assert.equal(matchesScanOwner(withText(challenge), { ...owner, challenge }), true);
  assert.equal(matchesScanOwner(withText("b2".repeat(16)), { ...owner, challenge }), false);
  assert.equal(matchesScanOwner(withText("verify-test-only"), { ...owner, challenge: "绑定验证 verify-test-only" }), false);
});