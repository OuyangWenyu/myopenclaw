#!/usr/bin/env node
/**
 * Print or run the Feishu QR registration for a chat-only Hermes agent.
 *
 * `--print-options` writes the registerApp options as JSON and does not
 * import the SDK. `--render-page` and `--serve-check` draw a verification
 * URL as a QR code. A real scan serves that page on 127.0.0.1 and writes the
 * credential JSON to stdout. The app secret is never written to the page or
 * to stderr.
 */

import { spawn, spawnSync } from "node:child_process";
import fs from "node:fs";
import http from "node:http";
import { createRequire } from "node:module";
import { createInterface } from "node:readline";
import { randomUUID } from "node:crypto";
import { MAX_PROOF_ATTEMPTS, waitForScanOwner } from "./feishu_scan_owner.mjs";
import os from "node:os";
import path from "node:path";
import { fileURLToPath } from "node:url";

const repoRoot = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..");
const packageRoot = path.join(repoRoot, "services", "agent-bind");
const LOOPBACK_HOST = "127.0.0.1";
const BIND_PORT = 8766;

// How long to wait for the Feishu websocket before giving up.
// A pool cold start (first container on a host, profile materialisation, then the
// Feishu websocket) can take well over 90 s; timing out early fails a creation
// whose container is already healthy. Override per host when needed.
const CONNECT_TIMEOUT_MS = Number(
  process.env.AGENT_ASSISTANT_CONNECT_TIMEOUT_MS || 180_000,
);
const CONNECT_POLL_MS = 2_000;
const CONNECT_PATTERN = /connected to wss:\/\//;
// Keep the result page reachable long enough to read it.
const READY_HOLD_MS = 10 * 60 * 1000;
const FAILURE_HOLD_MS = 60 * 1000;

function runBinder(args, options = {}) {
  const python = process.env.AGENT_BIND_PYTHON;
  const command = python || "uv";
  const prefix = python ? [] : ["run", "--with", "pyyaml", "python3"];
  return spawnSync(command, [...prefix, "scripts/bind_agent.py", ...args], {
    cwd: repoRoot,
    encoding: "utf8",
    ...options,
  });
}

/**
 * Load the registerApp options from the committed defaults file.
 *
 * @returns {object} Options without the QR callback, which this process adds.
 */
function loadOptions(timeout) {
  const result = runBinder(["--print-register-options"], { timeout });
  if (result.status !== 0) {
    process.stderr.write(result.stderr || "failed to load register options\n");
    throw new Error("register_options_unavailable");
  }
  return JSON.parse(result.stdout);
}

/**
 * Refuse any bind address other than loopback.
 *
 * @param {string} host Address the page would bind.
 * @throws {Error} When `host` is not 127.0.0.1. No socket is opened.
 */
function requireLoopback(host) {
  if (host !== LOOPBACK_HOST) {
    const error = new Error("the bind page listens on 127.0.0.1 only");
    error.code = "public_bind_refused";
    throw error;
  }
}

/**
 * Escape text that is interpolated into HTML.
 *
 * @param {string} value Raw text.
 * @returns {string} Text safe to place in an HTML text node or attribute.
 */
function escapeHtml(value) {
  return String(value).replace(/[&<>"']/g, (character) => {
    switch (character) {
      case "&":
        return "&amp;";
      case "<":
        return "&lt;";
      case ">":
        return "&gt;";
      case '"':
        return "&quot;";
      default:
        return "&#39;";
    }
  });
}

/**
 * Build the one-page QR document for a verification URL.
 *
 * @param {string} url Feishu or Lark verification URL from `onQRCodeReady`.
 * @returns {Promise<string>} HTML. It contains the QR image and the URL, not
 *   an app secret.
 */
async function renderPage(url) {
  let parsed;
  try {
    parsed = new URL(url);
  } catch {
    const error = new Error("verification url must be http(s)");
    error.code = "bad_url";
    throw error;
  }
  if (parsed.protocol !== "https:" && parsed.protocol !== "http:") {
    const error = new Error("verification url must be http(s)");
    error.code = "bad_url";
    throw error;
  }
  const require = createRequire(path.join(packageRoot, "package.json"));
  const qrcode = require("qrcode");
  const svg = (
    await qrcode.toString(url, {
      type: "svg",
      margin: 1,
      errorCorrectionLevel: "M",
    })
  ).replace("<svg ", '<svg width="280" height="280" ');
  const safeUrl = escapeHtml(url);
  return `<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta http-equiv="refresh" content="1">
<title>绑定飞书助手</title>
<style>
  html, body { height: 100%; margin: 0; }
  body {
    display: flex;
    flex-direction: column;
    align-items: center;
    justify-content: center;
    gap: 12px;
    font: 15px/1.4 sans-serif;
  }
  svg { width: 280px; height: 280px; }
  .link { max-width: 280px; margin: 0; font-size: 12px; word-break: break-all; }
  .note { margin: 0; color: #555; }
</style>
</head>
<body>
<p class="note">用飞书扫描下面的二维码，新建一个只负责聊天的助手。</p>
${svg}
<p class="link"><a href="${safeUrl}">${safeUrl}</a></p>
<p class="note">应用密钥不会显示在这个页面上。</p>
</body>
</html>
`;
}

/**
 * Build the page shown once the Feishu websocket is up.
 *
 * @returns {string} HTML with no credential fields.
 */
function renderReadyPage() {
  return `<!DOCTYPE html>
<html lang="zh-CN">
<head><meta charset="utf-8"><title>绑定飞书助手</title></head>
<body>
<p>已连上，可以私聊</p>
<p>页面会保留 10 分钟；终端 Ctrl-C 可提前结束。</p>
<p>应用密钥不会显示在这个页面上。</p>
</body>
</html>
`;
}

/**
 * Build the page shown when the container never reached Feishu.
 *
 * @param {string} reason Short machine-generated explanation.
 * @returns {string} HTML with no credential fields.
 */
function renderFailurePage(reason) {
  return `<!DOCTYPE html>
<html lang="zh-CN">
<head><meta charset="utf-8"><title>绑定飞书助手</title></head>
<body>
<p>没连上飞书，已停掉这个容器。</p>
<p>${escapeHtml(reason)}</p>
<p>排查：<code>docker logs hermes-bind-&lt;id&gt;</code>；确认后重新扫码即可重试。</p>
<p>应用密钥不会显示在这个页面上。</p>
</body>
</html>
`;
}

/**
 * Turn a listen failure into one actionable line.
 *
 * @param {Error & {code?: string}} error
 * @param {number} port
 * @returns {string}
 */
function describeListenError(error, port) {
  if (error && error.code === "EADDRINUSE") {
    return `端口 ${port} 已被占用；查看占用进程：lsof -nP -iTCP:${port} -sTCP:LISTEN`;
  }
  return `绑定页面启动失败：${(error && error.message) || "unknown error"}`;
}

/** Sleep helper for the connection poll. */
function sleep(milliseconds) {
  return new Promise((resolve) => setTimeout(resolve, milliseconds));
}

/**
 * Read the tail of one container's logs.
 *
 * @param {string} container Container name.
 * @returns {{ok: boolean, text: string, reason: string}}
 */
function readContainerLogs(container) {
  const result = spawnSync("docker", ["logs", "--tail", "200", container], {
    encoding: "utf8",
    timeout: 5_000,
  });
  if (result.error) {
    return { ok: false, text: "", reason: result.error.message };
  }
  const text = `${result.stdout || ""}${result.stderr || ""}`;
  return {
    ok: result.status === 0,
    text,
    reason: result.status === 0 ? "" : "docker logs failed",
  };
}

/**
 * Poll until the container logs show the Feishu websocket, or time out.
 *
 * @param {string} container Container name.
 * @param {{timeoutMs?: number, intervalMs?: number}} [options]
 * @returns {Promise<{ok: boolean, reason: string, logs: string}>}
 */
async function waitForConnection(container, options = {}) {
  const timeoutMs = Number(options.timeoutMs ?? CONNECT_TIMEOUT_MS);
  const intervalMs = Number(options.intervalMs ?? CONNECT_POLL_MS);
  const deadline = Date.now() + timeoutMs;
  let reason = "no feishu websocket log within timeout";
  let logs = "";
  for (;;) {
    const read = readContainerLogs(container);
    logs = read.text;
    if (read.ok && CONNECT_PATTERN.test(read.text)) {
      return { ok: true, reason: "", logs };
    }
    if (!read.ok && read.reason) {
      reason = read.reason;
    }
    const remaining = deadline - Date.now();
    if (remaining <= 0) {
      return { ok: false, reason, logs };
    }
    await sleep(Math.min(intervalMs, remaining));
  }
}

/**
 * Read the pool gateway's runtime status (``gateway_state.json``).
 *
 * A multiplex gateway publishes ``served_profiles`` there (gateway/status.py
 * writes gateway_state.json; run_adapters._record_served_profiles fills the
 * list), so this is the authoritative "is my profile being served" signal.
 * Per-profile state files no longer exist in a pool.
 *
 * @param {string} container Pool container name.
 * @returns {{ok: boolean, state?: object, reason?: string}}
 */
function readPoolState(container) {
  const result = spawnSync(
    "docker",
    ["exec", container, "cat", "/opt/data/gateway_state.json"],
    { encoding: "utf8", timeout: 10000 },
  );
  if (result.status !== 0) {
    return { ok: false, reason: "gateway_state.json unreadable" };
  }
  try {
    return { ok: true, state: JSON.parse(result.stdout) };
  } catch {
    return { ok: false, reason: "gateway_state.json malformed" };
  }
}

/**
 * Ask the host gateway to start serving one profile right away.
 *
 * Without this the host picks the profile up on its next 30 s rescan. A
 * non-zero exit is not fatal — the rescan still gets there, just slower.
 *
 * @param {string} container Pool container name.
 * @param {string} profileId 8-hex profile name.
 * @param {number} [timeout]
 * @returns {{ok: boolean, text: string}}
 */
function registerProfile(container, profileId, timeout) {
  const result = spawnSync(
    "docker",
    ["exec", container, "hermes", "-p", profileId, "gateway", "start"],
    { encoding: "utf8", timeout: timeout || 30000 },
  );
  return {
    ok: result.status === 0,
    text: `${result.stdout || ""}${result.stderr || ""}`,
  };
}

/**
 * Wait until the host gateway serves this profile and its Feishu link is up.
 *
 * The multiplex gateway publishes ``served_profiles`` plus one entry per
 * profile and platform, e.g. ``"aaaa1111:feishu": {"state": "connected"}``
 * (observed on a live pool). ``state`` is ``connected`` / ``retrying`` / ...,
 * so this is exact per-profile evidence — a container-wide log grep cannot tell
 * one assistant's websocket from another's.
 *
 * @param {string} container Pool container name.
 * @param {string} profileId 8-hex profile name.
 * @param {{timeoutMs?: number, intervalMs?: number}} [options]
 * @returns {Promise<{ok: boolean, reason: string, served: boolean, platform: string}>}
 */
async function waitForPoolProfile(container, profileId, options = {}) {
  const timeoutMs = Number(options.timeoutMs ?? CONNECT_TIMEOUT_MS);
  const intervalMs = Number(options.intervalMs ?? CONNECT_POLL_MS);
  const deadline = Date.now() + timeoutMs;
  const platformKey = profileId === "default" ? "feishu" : `${profileId}:feishu`;
  let reason = "profile is not served by the pool gateway within timeout";
  let served = false;
  let platform = "absent";
  for (;;) {
    const state = readPoolState(container);
    served = Boolean(
      state.ok &&
        Array.isArray(state.state?.served_profiles) &&
        state.state.served_profiles.includes(profileId),
    );
    platform = (state.ok && state.state?.platforms?.[platformKey]?.state) || "absent";
    if (served && platform === "connected") {
      return { ok: true, reason: "", served, platform };
    }
    if (served) {
      reason = `served but ${platformKey} is ${platform}`;
    } else if (state.reason) {
      reason = state.reason;
    }
    const remaining = deadline - Date.now();
    if (remaining <= 0) {
      return { ok: false, reason, served, platform };
    }
    await sleep(Math.min(intervalMs, remaining));
  }
}

/**
 * Stop the one container this bind started.
 *
 * @param {{container_name: string, compose_file: string}} record
 * @returns {{ok: boolean, text: string}}
 */
function stopContainer(record, timeout) {
  const result = spawnSync(
    "docker",
    [
      "compose",
      "-f",
      record.compose_file,
      "-p",
      record.compose_project || "hermes-bind",
      "stop",
      record.container_name,
    ],
    { encoding: "utf8", timeout },
  );
  return {
    ok: result.status === 0,
    text: `${result.stdout || ""}${result.stderr || ""}`,
  };
}

/**
 * Ask bind_agent.py to stop folding this profile and record why it failed.
 *
 * @param {{home: string, profile: string}} record
 * @param {string} reason
 * @returns {boolean} Whether the profile state was updated.
 */
function markFailed(record, reason, timeout) {
  const result = runBinder(
    [
      "--mark-profile-failed",
      "--root",
      record.home,
      "--profile-id",
      record.profile,
      "--reason",
      reason,
    ],
    { timeout },
  );
  if (result.status !== 0) {
    process.stderr.write(result.stderr || "failed to mark the profile\n");
    return false;
  }
  return true;
}

/**
 * Keep the page reachable until the operator stops the process or the hold
 * window ends.
 *
 * @param {{server: import("node:http").Server} | undefined} page
 * @param {number} milliseconds
 * @returns {Promise<void>}
 */
function holdPage(page, milliseconds) {
  if (!page) {
    return Promise.resolve();
  }
  return new Promise((resolve) => {
    let done = false;
    let timer;
    const finish = () => {
      if (done) {
        return;
      }
      done = true;
      clearTimeout(timer);
      process.off("SIGINT", finish);
      process.off("SIGTERM", finish);
      resolve();
    };
    timer = setTimeout(finish, milliseconds);
    process.once("SIGINT", finish);
    process.once("SIGTERM", finish);
  });
}

/** Close the page server if it is still listening. */
async function closePage(page) {
  if (!page || !page.server || !page.server.listening) {
    return;
  }
  await new Promise((resolve) => page.server.close(() => resolve()));
}

/**
 * Serve one HTML document on loopback. ``setHtml`` replaces later responses.
 *
 * @param {string} html Initial document.
 * @param {string} host Must be 127.0.0.1.
 * @param {number} port TCP port. Zero asks the OS for a free port.
 * @returns {Promise<{server: import("node:http").Server, pageUrl: string, setHtml: (next: string) => void}>}
 */
function createPageServer(html, host, port) {
  requireLoopback(host);
  let body = html;
  const server = http.createServer((request, response) => {
    const payload = Buffer.from(body);
    response.writeHead(200, {
      "Content-Type": "text/html; charset=utf-8",
      "Content-Length": String(payload.length),
      "Cache-Control": "no-store",
    });
    response.end(payload);
  });
  return new Promise((resolve, reject) => {
    server.once("error", reject);
    server.listen(port, host, () => {
      const address = server.address();
      resolve({
        server,
        pageUrl: `http://${host}:${address.port}/`,
        setHtml(next) {
          body = next;
        },
      });
    });
  });
}

/**
 * Serve the QR page on loopback.
 *
 * @param {string} url Verification URL drawn as a QR code.
 * @param {string} host Must be 127.0.0.1.
 * @param {number} port TCP port. Zero asks the OS for a free port.
 * @returns {Promise<{server: import("node:http").Server, pageUrl: string}>}
 *   The open server and the URL an operator opens in a browser.
 */
function listen(url, host, port) {
  return renderPage(url).then((html) => createPageServer(html, host, port));
}

/**
 * Write the agent home and, unless this is a dry run, start its container.
 *
 * The credential travels on the child's stdin. The returned record and both
 * stdio streams must not contain the app secret.
 *
 * @param {{root: string, envFile: string, dryRun: boolean, credential: object}} request
 * @returns {object} Public launch record from ``bind_agent.py``.
 */
function launchFailure(reason, result) {
  const diagnostic = new Error(reason);
  diagnostic.code = reason;
  diagnostic.exit = Number.isInteger(result.status) ? result.status : undefined;
  const stderr = String(result.stderr || "");
  const hints = [
    ["app_already_bound", /app already belongs to an assistant/i],
    ["assistant_path_conflict", /assistant directory (?:already exists|is being prepared)/i],
    ["binder_missing_key", /DEEPSEEK_API_KEY is required/i],
    ["binder_input_invalid", /must not contain the app secret|contains a newline|invalid creation ID/i],
    ["binder_dependency_missing", /ModuleNotFoundError|voice capability module is missing/i],
    ["compose_network_missing", /network .*not found|declared as external.*could not be found/i],
    ["compose_image_missing", /no such image|image .*not found|pull access denied/i],
    ["compose_invalid", /unknown flag|unknown command|invalid compose|services must be a mapping/i],
    ["compose_name_conflict", /already in use|name conflict/i],
    ["compose_mount_failed", /invalid mount|mounts denied|OCI runtime|failed to create shim/i],
    ["compose_socket_failed", /cannot connect to the Docker daemon|error during connect/i],
    ["disk_full", /no space left on device/i],
    ["permission_denied", /permission denied|operation not permitted/i],
    ["file_missing", /No such file or directory|FileNotFoundError/i],
  ];
  const osError = result.error?.code;
  diagnostic.hint = ["ENOENT", "EACCES", "EPERM", "ETIMEDOUT", "EINVAL", "EBADF", "ENOBUFS"]
    .includes(osError) ? osError : hints.find(([, pattern]) => pattern.test(stderr))?.[0];
  return diagnostic;
}

function applyCredential(request) {
  const ownerId = request.ownerId;
  const profileId = request.profileId || String(request.creationId || "").slice(0, 8);
  if (!ownerId || !/^[a-zA-Z0-9_-]{1,40}$/.test(ownerId)) {
    const error = new Error("invalid pool owner id");
    error.code = "invalid_pool_owner";
    throw error;
  }
  if (!/^[a-f0-9]{8}$/.test(profileId)) {
    const error = new Error("invalid assistant id");
    error.code = "invalid_profile_id";
    throw error;
  }
  // 一个 owner 一个池容器：home 在 <root>/<owner>，加 profile 不影响同池其他助手。
  const poolHome = path.join(request.root, ownerId);
  const result = runBinder(
    [
      "--materialize-profile",
      "--root",
      poolHome,
      "--profile-id",
      profileId,
      "--owner-id",
      ownerId,
      "--env-file",
      request.envFile,
      "--create-pool-home",
    ],
    {
      input: JSON.stringify({
        ...request.credential,
        ...(request.model ? { model: request.model } : {}),
        ...(Array.isArray(request.challengeMessageIds) && request.challengeMessageIds.length
          ? { challenge_message_ids: request.challengeMessageIds }
          : {}),
      }),
      timeout: request.timeout,
      ...(request.guardFd ? { stdio: ["pipe", "pipe", "pipe", request.guardFd] } : {}),
    },
  );
  const secret = request.credential.client_secret || "";
  const combined = `${result.stdout || ""}${result.stderr || ""}`;
  if (secret && combined.includes(secret)) {
    const error = new Error("launch record contained a secret");
    error.code = "secret_leaked";
    throw error;
  }
  if (result.status !== 0) {
    process.stderr.write(result.stderr || "materialize failed\n");
    throw launchFailure("materialize_failed", result);
  }
  let record;
  try {
    record = JSON.parse(result.stdout);
  } catch {
    throw launchFailure("malformed_binder_output", result);
  }
  if (!request.dryRun) {
    // 池容器只有一份 compose：先渲染再 up（容器已在跑时 up -d 是幂等的）。
    const composed = runBinder(
      ["--pool-compose", "--root", poolHome, "--owner-id", ownerId, "--write"],
      { timeout: request.timeout },
    );
    if (composed.status !== 0) {
      process.stderr.write(composed.stderr || "pool compose failed\n");
      const error = new Error("pool compose failed");
      error.code = "compose_failed";
      throw error;
    }
    const up = spawnSync(
      "docker",
      ["compose", "-f", path.join(poolHome, "compose.yml"), "-p", record.container_name, "up", "-d"],
      { encoding: "utf8" },
    );
    if (up.status !== 0) {
      process.stderr.write(up.stderr || "compose up failed\n");
      const error = new Error("compose up failed");
      error.code = "compose_failed";
      throw error;
    }
    // 立刻让根网关接管这个 profile（否则最多等 30s 重扫）。失败只告警：
    // 重扫仍然会把它接上，只是慢一点。
    const registered = registerProfile(record.container_name, profileId, request.timeout);
    if (!registered.ok) {
      process.stderr.write(
        "warning: profile registration returned non-zero; the pool rescans every 30s\n",
      );
    }
  }
  return record;
}

/**
 * Bind the page, request it once, and write the body to stdout.
 *
 * @param {string} url Verification URL.
 * @returns {Promise<void>} Resolves after the server has closed.
 */
async function serveCheck(url, port = 0) {
  const { server, pageUrl } = await listen(url, LOOPBACK_HOST, port);
  try {
    const response = await fetch(pageUrl);
    process.stdout.write(Buffer.from(await response.arrayBuffer()));
  } finally {
    await new Promise((resolve) => server.close(resolve));
  }
}

/**
 * Run registerApp, write the agent home, start its container, and wait until
 * the Feishu websocket is up.
 *
 * Stdout receives the public launch record. The app secret stays on the
 * stdin of the materialize process and is never written to the page or stderr.
 *
 * @returns {Promise<void>}
 */
async function scan() {
  const require = createRequire(path.join(packageRoot, "package.json"));
  const lark = require("@larksuiteoapi/node-sdk");
  const options = loadOptions();
  const controller = new AbortController();
  let page;

  const failPage = (error) => {
    process.stderr.write(`${describeListenError(error, BIND_PORT)}\n`);
    controller.abort();
    process.exit(1);
  };

  try {
    const result = await lark.registerApp({
      ...options,
      signal: controller.signal,
      onQRCodeReady(info) {
        listen(info.url, LOOPBACK_HOST, BIND_PORT)
          .then((bound) => {
            page = bound;
            process.stderr.write(`${bound.pageUrl}\n`);
            if (process.platform === "darwin") {
              spawn("open", [bound.pageUrl], { stdio: "ignore", detached: true }).unref();
            }
          })
          .catch(failPage);
      },
    });
    const user = result.user_info || {};
    const record = applyCredential({
      root: path.join(os.homedir(), ".hermes-agents"),
      envFile: path.join(repoRoot, ".env"),
      // 本地单人流程也走池：一个 owner 一个容器，profile 名随机 8 位 hex。
      ownerId: "local",
      profileId: randomUUID().replaceAll("-", "").slice(0, 8),
      dryRun: false,
      credential: {
        client_id: result.client_id,
        client_secret: result.client_secret,
        open_id: user.open_id || "",
        tenant_brand: user.tenant_brand || "feishu",
      },
    });

    const connection = await waitForPoolProfile(
      record.container_name,
      record.profile,
    );
    if (!connection.ok) {
      // 池里没有「这台助手自己的容器」可停：拉不起来就只记失败。
      const stopped = record.compose_file ? stopContainer(record) : { ok: true, text: "" };
      if (!stopped.ok) {
        process.stderr.write(stopped.text || "failed to stop the container\n");
      }
      markFailed(record, connection.reason);
      if (page) {
        page.setHtml(renderFailurePage(connection.reason));
        await holdPage(page, FAILURE_HOLD_MS);
      }
      process.exitCode = 1;
      return;
    }

    if (page) {
      page.setHtml(renderReadyPage());
    }
    process.stdout.write(
      `${JSON.stringify({
        agent_id: record.assistant_id ?? record.agent_id,
        container_name: record.container_name,
        compose_file: record.compose_file,
        created: record.created,
        connected: true,
      })}\n`,
    );
    if (page) {
      await holdPage(page, READY_HOLD_MS);
    }
  } finally {
    await closePage(page);
  }
}

// The managed protocol uses stdin for trusted input and stdout for public job state.
async function managedScan({ isolated = false } = {}) {
  const input = createInterface({ input: process.stdin, crlfDelay: Infinity });
  const lines = input[Symbol.asyncIterator]();
  const emit = (event) => process.stdout.write(`${JSON.stringify(event)}\n`);
  let record;
  let stage = "prepare";
  try {
    const first = await lines.next();
    const job = JSON.parse(first.value || "{}");
    const guardFd = Number(process.env.AGENT_CREATION_GUARD_FD || 0);
    const remaining = () => job.expires_at_ms - Date.now();
    const launchBudgetMs = 120_000;
    if (
      !Number.isSafeInteger(job.expires_at_ms) || remaining() <= launchBudgetMs ||
      remaining() > 610_000 ||
      typeof job.owner_digest !== "string" || !/^[0-9a-f]{64}$/.test(job.owner_digest) ||
      !path.isAbsolute(job.root || "") || !path.isAbsolute(job.env_file || "") ||
      (isolated && (!/^[0-9a-f]{32}$/.test(job.creation_id || "") ||
        !Number.isSafeInteger(guardFd) || guardFd < 3))
    ) {
      throw new Error("invalid_job");
    }
    // 池名：交互式创建带企业内 user_id（可读）；队列路径可能只有 owner_digest，
    // 退回 union_id 摘要前 16 位，保证同一用户仍落到同一个池。
    const ownerId = /^[A-Za-z0-9_-]{1,64}$/.test(job.owner_id || "")
      ? job.owner_id
      : String(job.owner_digest || "").slice(0, 16);
    if (!ownerId) throw new Error("invalid_job");
    const dependencyRoot = process.env.AGENT_BIND_PACKAGE_ROOT || packageRoot;    const require = createRequire(path.join(dependencyRoot, "package.json"));
    const sdk = require("@larksuiteoapi/node-sdk");
    const qrcode = require("qrcode");
    const options = loadOptions(15_000);
    const scanBudget = remaining() - launchBudgetMs;
    if (scanBudget <= 0) throw new Error("expired");
    const challenge = `绑定验证 ${randomUUID().replaceAll("-", "")}`;
    let awaitingScan = true;
    let qrVersion = 0;
    stage = "scan";
    const result = await sdk.registerApp({
      ...options,
      createOnly: true,
      signal: AbortSignal.timeout(scanBudget),
      onQRCodeReady(info) {
        const version = ++qrVersion;
        void qrcode.toDataURL(info.url, { width: 288, margin: 3 }).then((image) => {
          if (awaitingScan && version === qrVersion) {
            emit({ event: "scan", qr_png: image.split(",", 2)[1] });
          }
        }).catch(() => {});
      },
    });
    awaitingScan = false;
    const scanner = result.user_info;
    if (!scanner?.open_id || (scanner.tenant_brand && scanner.tenant_brand !== "feishu") ||
        !/^cli_[a-zA-Z0-9]+$/.test(result.client_id)) {
      throw new Error("scanner_identity_missing");
    }
    const proofBudget = remaining() - launchBudgetMs;
    if (proofBudget <= 0) throw new Error("expired");
    stage = "proof";
    const proof = waitForScanOwner(sdk, result, {
      ownerDigest: job.owner_digest,
      scannerOpenId: scanner.open_id,
      challenge,
    }, proofBudget, {
      maxAttempts: MAX_PROOF_ATTEMPTS,
      // Publish the refusal so the console can show why the code was not accepted.
      onMismatch: ({ reason, counted, attempts, remaining }) => {
        emit({ event: "proof_mismatch", reason, counted, attempts, remaining });
      },
    });
    emit({ event: "proof", app_id: result.client_id, challenge });
    const verified = await proof;
    if (!verified.ok) {
      throw new Error(
        verified.reason === "attempts_exceeded" ? "proof_attempts_exceeded" : "owner_not_verified",
      );
    }
    emit({ event: "owner_verified" });
    const approval = await lines.next();
    if (approval.value !== "proceed" || remaining() <= 0) throw new Error("expired");
    const launchDeadline = Date.now() + launchBudgetMs;
    const launchRemaining = () => Math.min(remaining(), launchDeadline - Date.now());
    stage = "launch";
    emit({ event: "starting" });
    const profileId = isolated ? job.creation_id.slice(0, 8) : undefined;
    record = applyCredential({
      root: job.root, envFile: job.env_file, dryRun: false,
      timeout: Math.min(60_000, launchRemaining()),
      ownerId,
      profileId,
      creationId: isolated ? job.creation_id : undefined,
      guardFd: isolated ? guardFd : undefined,
      credential: {
        client_id: result.client_id, client_secret: result.client_secret,
        open_id: scanner.open_id, tenant_brand: "feishu",
      },
      model: job.model,
      // Every message the proof listener saw is seeded into the profile's
      // Feishu dedup store before the gateway starts: Feishu replays those
      // events, and without this the new assistant answers the verification
      // code as chat (verified 2026-12-09).
      challengeMessageIds: verified.message_ids,
    });
    if (!record.created || launchRemaining() <= 0) throw new Error("launch_rejected");
    // 池：一个 owner 一个容器，profile 名就是助手 id（creation_id 前 8 位）
    if (isolated && (record.profile !== profileId ||
        record.container_name !== `hermes-pool-${ownerId}`)) {
      throw new Error("isolated_launch_required");
    }
    stage = "connection";
    if (launchRemaining() <= 0) throw new Error("expired");
    const connection = await waitForPoolProfile(record.container_name, record.profile, {
      timeoutMs: Math.min(CONNECT_TIMEOUT_MS, launchRemaining()),
    });
    if (!connection.ok || launchRemaining() <= 0) throw new Error("connection_unverified");
    stage = "persist";
    // The pool binder names this field ``assistant_id`` (``profile`` is the same
    // value); layout A used ``agent_id``. Emitting neither made the host reject
    // the ready event, so the creation failed with the container already healthy.
    emit({ event: "ready", assistant_id: record.assistant_id ?? record.agent_id });
    if ((await lines.next()).value !== "commit") throw new Error("ownership_not_saved");
  } catch (error) {
    if (record?.created && !isolated) {
      stopContainer(record, 20_000);
      markFailed(record, "managed_creation_failed", 15_000);
    }
    const expired = ["expired_token", "abort"].includes(error?.code) || error?.message === "expired";
    const errorName = error?.code || error?.message;
    const reason = ["materialize_failed", "malformed_binder_output", "compose_failed", "secret_leaked",
      "launch_rejected", "isolated_launch_required", "connection_unverified", "ownership_not_saved",
      "owner_not_verified", "proof_attempts_exceeded", "scanner_identity_missing",
      "register_options_unavailable", "invalid_job",
      "expired", "expired_token", "abort"].includes(errorName) ? errorName : "unknown";
    emit({ event: expired ? "expired" : "failed", stage, reason, hint: error?.hint, exit: error?.exit });
    process.exitCode = 1;
  } finally {
    input.close();
    process.stdin.pause();
  }
}

/**
 * Read one flag value from argv.
 *
 * @param {string} flag Flag including the leading dashes.
 * @returns {string | undefined} The following argument, if present.
 */
function argValue(flag) {
  const index = process.argv.indexOf(flag);
  if (index === -1 || index + 1 >= process.argv.length) {
    return undefined;
  }
  return process.argv[index + 1];
}

/**
 * Report a handled error without printing a credential.
 *
 * @param {Error & {code?: string}} error Failure from render, listen, or scan.
 */
function fail(error) {
  const code = error && error.code ? error.code : "register_failed";
  process.stderr.write(`${error.message || code}\n`);
  process.exit(1);
}

const pageUrl = argValue("--render-page") || argValue("--serve-check");
const host = argValue("--host") || LOOPBACK_HOST;

if (process.argv.includes("--managed-protocol-version")) {
  process.stdout.write("2\n");
} else if (process.argv.includes("--managed-v2")) {
  managedScan({ isolated: true });
} else if (process.argv.includes("--managed-v1")) {
  managedScan();
} else if (process.argv.includes("--print-options")) {
  process.stdout.write(`${JSON.stringify(loadOptions())}\n`);
} else if (pageUrl && host !== LOOPBACK_HOST) {
  process.stderr.write("the bind page listens on 127.0.0.1 only\n");
  process.exit(1);
} else if (process.argv.includes("--render-ready")) {
  process.stdout.write(renderReadyPage());
} else if (argValue("--render-page")) {
  renderPage(argValue("--render-page")).then(
    (html) => process.stdout.write(html),
    fail,
  );
} else if (process.argv.includes("--apply-credential")) {
  const root = argValue("--root");
  const envFile = argValue("--env-file");
  if (!root || !envFile) {
    process.stderr.write("--apply-credential requires --root and --env-file\n");
    process.exit(1);
  }
  try {
    const credential = JSON.parse(fs.readFileSync(0, "utf8"));
    const record = applyCredential({
      root,
      envFile,
      ownerId: argValue("--owner-id"),
      profileId: argValue("--profile-id"),
      dryRun: process.argv.includes("--dry-run"),
      credential,
      model: credential.model,
    });
    process.stdout.write(`${JSON.stringify(record)}\n`);
  } catch (error) {
    fail(error);
  }
} else if (argValue("--wait-connection")) {
  const container = argValue("--wait-connection");
  const timeoutMs = Number(argValue("--timeout-ms") || CONNECT_TIMEOUT_MS);
  const intervalMs = Number(argValue("--interval-ms") || CONNECT_POLL_MS);
  waitForConnection(container, { timeoutMs, intervalMs }).then(
    (result) => {
      process.stdout.write(
        `${JSON.stringify({ ok: result.ok, reason: result.reason })}\n`,
      );
      process.exit(result.ok ? 0 : 3);
    },
    fail,
  );
} else if (argValue("--pool-ready")) {
  const container = argValue("--pool-ready");
  const profileId = argValue("--profile-id");
  const timeoutMs = Number(argValue("--timeout-ms") || CONNECT_TIMEOUT_MS);
  const intervalMs = Number(argValue("--interval-ms") || CONNECT_POLL_MS);
  if (!profileId) {
    process.stderr.write("--pool-ready requires --profile-id\n");
    process.exit(1);
  }
  waitForPoolProfile(container, profileId, { timeoutMs, intervalMs }).then(
    (result) => {
      process.stdout.write(
        `${JSON.stringify({ ok: result.ok, served: result.served, platform: result.platform, reason: result.reason })}\n`,
      );
      process.exit(result.ok ? 0 : 3);
    },
    fail,
  );
} else if (argValue("--serve-check")) {
  const port = Number(argValue("--port") || 0);
  serveCheck(argValue("--serve-check"), port).catch((error) => {
    if (error && error.code === "EADDRINUSE") {
      process.stderr.write(`${describeListenError(error, port)}\n`);
      process.exit(1);
    }
    fail(error);
  });
} else {
  scan().catch(fail);
}
