import { createHash } from "node:crypto";

/** Wrong-code attempts a scanner may spend before the creation is failed. */
export const MAX_PROOF_ATTEMPTS = 5;

/**
 * Reasons that count toward {@link MAX_PROOF_ATTEMPTS}: the scanner reached this
 * bot in a DM but what arrived cannot be the code. A stranger's message, a group
 * message or another app's event does not burn the owner's attempts.
 */
const COUNTED_REASONS = new Set(["wrong_code", "not_text", "invalid_content"]);

/**
 * Classify one inbound event against the expected scanner.
 *
 * @param {object} event Feishu ``im.message.receive_v1`` payload.
 * @param {object} expected ``appId``, ``scannerOpenId``, ``challenge`` and either
 *   ``ownerDigest`` or ``tenantKey`` + ``unionId``.
 * @returns {string} ``matched`` when the event is the proof; otherwise a stable
 *   reason code so the caller can both count it and explain it.
 */
/**
 * Message id of an inbound event, or null.
 *
 * The SDK hands the handler a *flattened* object (`{event_type, message,
 * sender, ...}`); some versions nest it under `event`. Both shapes are read —
 * the first implementation only knew the nested one, so every seed was silently
 * missing and the new assistant answered the verification code.
 *
 * @param {object} event Event payload as delivered to the handler.
 * @returns {string|null}
 */
export function eventMessageId(event) {
  const messageId = event?.message?.message_id ?? event?.event?.message?.message_id;
  return typeof messageId === "string" && messageId ? messageId : null;
}


export function classifyScanOwner(event, expected) {
  const sender = event?.sender;
  const message = event?.message;
  const tenant = event?.tenant_key;
  const unionId = sender?.sender_id?.union_id;
  if (!expected.appId || !expected.scannerOpenId || !expected.challenge) {
    return "invalid_expectation";
  }
  if (event?.event_type !== "im.message.receive_v1") return "not_message";
  if (event.app_id !== expected.appId) return "other_app";
  if (!tenant || !unionId) return "identity_missing";
  if (sender?.tenant_key !== tenant) return "other_tenant";
  if (sender.sender_type !== "user") return "not_user";
  if (sender.sender_id?.open_id !== expected.scannerOpenId) return "other_sender";
  if (message?.chat_type !== "p2p") return "not_dm";
  if (message.message_type !== "text") return "not_text";
  if (typeof message.content !== "string" || message.content.length > 1024) {
    return "invalid_content";
  }
  const sameOwner = expected.ownerDigest
    ? createHash("sha256")
        .update(JSON.stringify([tenant, unionId]))
        .digest("hex") === expected.ownerDigest
    : tenant === expected.tenantKey && unionId === expected.unionId;
  if (!sameOwner) return "identity_mismatch";
  let text;
  try {
    text = JSON.parse(message.content)?.text;
  } catch {
    return "invalid_content";
  }
  if (typeof text !== "string") return "invalid_content";
  const bareCode = /^绑定验证 ([a-f0-9]{32})$/.exec(expected.challenge)?.[1];
  if (text === expected.challenge || (bareCode !== undefined && text === bareCode)) {
    return "matched";
  }
  return "wrong_code";
}

/** Accept a one-time private message from the verified scanner of a new app. */
export function matchesScanOwner(event, expected) {
  return classifyScanOwner(event, expected) === "matched";
}

/** Whether ``reason`` spends one of the owner's attempts. */
export function countsAsAttempt(reason) {
  return COUNTED_REASONS.has(reason);
}

/**
 * Listen on the newly registered bot's authenticated SDK connection.
 *
 * @param {object} sdk Feishu node SDK module.
 * @param {{client_id: string, client_secret: string}} credential New app.
 * @param {object} expected Identity expectations, see {@link classifyScanOwner}.
 * @param {number} timeoutMs How long to wait for the proof.
 * @param {{maxAttempts?: number, onMismatch?: Function}} [options]
 *   ``onMismatch`` receives ``{reason, counted, attempts, remaining}`` for every
 *   non-matching event that belongs to this bot.
 * @returns {Promise<{ok: boolean, reason: string, message_ids?: string[]}>}
 *   ``matched`` (with every proof-window message id), ``timeout`` or
 *   ``attempts_exceeded``.
 */
export async function waitForScanOwner(sdk, credential, expected, timeoutMs, options = {}) {
  const maxAttempts = options.maxAttempts ?? MAX_PROOF_ATTEMPTS;
  const onMismatch = options.onMismatch;
  const logger = { debug() {}, info() {}, warn() {}, error() {}, trace() {} };
  const client = new sdk.WSClient({
    appId: credential.client_id,
    appSecret: credential.client_secret,
    logger,
  });
  let timer;
  let attempts = 0;
  let settled = false;
  // Every message this bot received while the listener held the event stream.
  // Feishu retries those events once the gateway takes over, and the brand-new
  // assistant would answer them as chat (it even ran a shell command on the
  // verification code). The caller seeds these ids into the profile's dedup
  // store so the retries are dropped instead of answered.
  const seenMessageIds = [];
  const remember = (event) => {
    const messageId = eventMessageId(event);
    if (messageId && !seenMessageIds.includes(messageId)) {
      seenMessageIds.push(messageId);
    }
  };
  try {
    return await new Promise((resolve) => {
      const settle = (outcome) => {
        if (settled) return;
        settled = true;
        resolve(outcome);
      };
      timer = setTimeout(() => settle({ ok: false, reason: "timeout" }), timeoutMs);
      const dispatcher = new sdk.EventDispatcher({ logger }).register({
        "im.message.receive_v1": async (event) => {
          // Already settled (verified, expired or out of attempts): later events
          // must neither count nor be reported.
          if (settled) return;
          const reason = classifyScanOwner(event, {
            ...expected,
            appId: credential.client_id,
          });
          // Only events aimed at this bot will be replayed to this profile.
          if (reason !== "other_app" && reason !== "not_message") remember(event);
          if (reason === "matched") {
            settle({ ok: true, reason, message_ids: [...seenMessageIds] });
            return;
          }
          // Only events aimed at this bot describe the owner's own attempts.
          if (reason === "other_app" || reason === "not_message") return;
          const counted = countsAsAttempt(reason);
          if (counted) attempts += 1;
          const remaining = Math.max(0, maxAttempts - attempts);
          try {
            onMismatch?.({ reason, counted, attempts, remaining });
          } catch {
            // A reporting failure must never block verification.
          }
          if (counted && attempts >= maxAttempts) {
            settle({ ok: false, reason: "attempts_exceeded" });
          }
        },
      });
      void client.start({ eventDispatcher: dispatcher }).catch(() =>
        settle({ ok: false, reason: "connection_failed" }),
      );
    });
  } finally {
    clearTimeout(timer);
    client.close({ force: true });
  }
}