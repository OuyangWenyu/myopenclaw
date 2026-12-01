import { createHash } from "node:crypto";

/** Accept a one-time private message from the verified scanner of a new app. */
export function matchesScanOwner(event, expected) {
  const sender = event?.sender;
  const message = event?.message;
  const tenant = event?.tenant_key;
  const unionId = sender?.sender_id?.union_id;
  if (
    !expected.appId || !expected.scannerOpenId || !tenant || !unionId || !expected.challenge ||
    event?.event_type !== "im.message.receive_v1" ||
    event.app_id !== expected.appId || sender?.tenant_key !== tenant || sender.sender_type !== "user" ||
    sender.sender_id?.open_id !== expected.scannerOpenId ||
    message?.chat_type !== "p2p" || message.message_type !== "text" ||
    typeof message.content !== "string" || message.content.length > 1024
  ) {
    return false;
  }
  const sameOwner = expected.ownerDigest
    ? createHash("sha256").update(JSON.stringify([tenant, unionId])).digest("hex") === expected.ownerDigest
    : tenant === expected.tenantKey && unionId === expected.unionId;
  if (!sameOwner) return false;
  try {
    const text = JSON.parse(message.content)?.text;
    const bareCode = /^绑定验证 ([a-f0-9]{32})$/.exec(expected.challenge)?.[1];
    return text === expected.challenge || (bareCode !== undefined && text === bareCode);
  } catch {
    return false;
  }
}

/** Listen only on the newly registered bot's authenticated SDK connection. */
export async function waitForScanOwner(sdk, credential, expected, timeoutMs) {
  const logger = { debug() {}, info() {}, warn() {}, error() {}, trace() {} };
  const client = new sdk.WSClient({
    appId: credential.client_id,
    appSecret: credential.client_secret,
    logger,
  });
  let timer;
  try {
    return await new Promise((resolve) => {
      timer = setTimeout(() => resolve(false), timeoutMs);
      const dispatcher = new sdk.EventDispatcher({ logger }).register({
        "im.message.receive_v1": async (event) => {
          if (matchesScanOwner(event, { ...expected, appId: credential.client_id })) {
            resolve(true);
          }
        },
      });
      void client.start({ eventDispatcher: dispatcher }).catch(() => resolve(false));
    });
  } finally {
    clearTimeout(timer);
    client.close({ force: true });
  }
}
