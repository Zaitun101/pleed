// Sends the packed Chrome build to the Chrome Web Store and submits it for review (API v2):
//   node extension/scripts/publish-chrome.mjs <pleed-chrome-<version>.zip> <version>
// Runs in the `chrome` job of .github/workflows/release.yml. There is no stored key: GitHub signs a
// short-lived token for the job, Google exchanges it for a one-hour token of the service account
// (docs/release.md, "Chrome Web Store access"). Settings, from the environment:
//   CWS_PUBLISHER_ID, CWS_SERVICE_ACCOUNT, CWS_IDENTITY_PROVIDER   none of them set: the step is skipped
// Safe to run again: the store is asked first, and a version it already has is not sent twice.
// It never cancels a review: a version still in review makes the run fail with what to do.
import { appendFile, readFile } from "node:fs/promises";
import { pathToFileURL } from "node:url";

export const ITEM_ID = "jnpkgbafoigdbcekfmcpllmlhaiapoff"; // CHROME_STORE_EXTENSION_ID in the daemon
const STORE = "https://chromewebstore.googleapis.com";
const SCOPE = "https://www.googleapis.com/auth/chromewebstore";
const DASHBOARD = "https://chrome.google.com/webstore/devconsole";
const SETTINGS = ["CWS_PUBLISHER_ID", "CWS_SERVICE_ACCOUNT", "CWS_IDENTITY_PROVIDER"];
const RERUN = "then re-run this job (Actions > this run > Re-run failed jobs)";

/** The settings, or null when none is set (publishing is not configured). Some set is a mistake. */
export function readSettings(env) {
  const missing = SETTINGS.filter((name) => !env[name]?.trim());
  if (missing.length === SETTINGS.length) return null;
  if (missing.length) throw new Error(`Chrome Web Store access is half configured, missing: ${missing.join(", ")}`);
  const [publisher, account, provider] = SETTINGS.map((name) => env[name].trim());
  return { publisher, account, provider };
}

/** Compare two dotted versions: negative, 0 or positive. */
export function compareVersions(a, b) {
  const [x, y] = [a, b].map((v) => v.split(".").map(Number));
  for (let i = 0; i < Math.max(x.length, y.length); i++) {
    const diff = (x[i] ?? 0) - (y[i] ?? 0);
    if (diff) return diff;
  }
  return 0;
}

function revision(status) {
  if (!status) return null;
  const versions = (status.distributionChannels ?? []).map((c) => c.crxVersion).filter(Boolean);
  return { state: status.state, version: versions.sort(compareVersions).at(-1) ?? null };
}

/** What to do with `version`, given the store's fetchStatus answer: `send`, `done` or `blocked`. */
export function decide(status, version) {
  const published = revision(status.publishedItemRevisionStatus);
  const submitted = revision(status.submittedItemRevisionStatus);
  const waiting = submitted && ["PENDING_REVIEW", "STAGED"].includes(submitted.state) ? submitted : null;

  for (const [where, found] of [["published", published], ["submitted", waiting]]) {
    if (!found?.version) continue;
    const diff = compareVersions(found.version, version);
    if (diff > 0) return { action: "done", why: `the store already has a newer version, ${found.version} (${where})` };
    if (diff === 0) {
      const staged = found.state === "STAGED" ? `; it is approved and waits for Publish in ${DASHBOARD}` : "";
      return { action: "done", why: `version ${version} is already ${where} (${found.state})${staged}` };
    }
  }
  if (waiting) {
    const name = waiting.version ?? "an earlier version";
    return {
      action: "blocked",
      why:
        waiting.state === "STAGED"
          ? `${name} is approved but not published, and the store takes no new version until it is. Publish it in ${DASHBOARD}, ${RERUN}`
          : `${name} is still in review, and the store takes no new version until that ends. Wait for it (or press Cancel review in ${DASHBOARD}), ${RERUN}`,
    };
  }
  if (submitted?.state === "REJECTED" && submitted.version === version) {
    return { action: "blocked", why: `the store rejected version ${version}. See why in ${DASHBOARD}, fix it and release the next version` };
  }
  return { action: "send" };
}

class ApiError extends Error {
  constructor(what, status, body) {
    // Only Google's own error text: never the request, its headers or a whole answer.
    const text = body?.error?.message ?? body?.error_description ?? "no explanation";
    super(`${what}: HTTP ${status}, ${text}`);
    this.inReview = /NOT_UPDATE?ABLE/i.test(JSON.stringify(body ?? ""));
  }
}

/** The whole run. `fetch`, `sleep` and `log` are replaced in tests. Returns "skipped", "done" or "sent". */
export async function publishChrome({ zip, version, env, fetch = globalThis.fetch, sleep = wait, log = console.log }) {
  const settings = readSettings(env);
  if (!settings) {
    log(`::warning title=Chrome Web Store::Skipped: access is not configured, so upload the zip by hand in ${DASHBOARD}. To automate it: docs/release.md, "Chrome Web Store access".`);
    return "skipped";
  }

  // `retry` only for requests that change nothing: an upload or a submission is never sent twice blindly.
  async function call(what, url, { retry = false, timeout = 60_000, ...init } = {}) {
    for (let attempt = 1; ; attempt++) {
      let error;
      let temporary = true;
      try {
        const answer = await fetch(url, { ...init, signal: AbortSignal.timeout(timeout) });
        const body = await answer.json().catch(() => null);
        if (answer.ok && body) return body;
        error = new ApiError(what, answer.status, body);
        temporary = answer.status >= 500 || answer.status === 429;
      } catch (failure) {
        error = new Error(`${what}: no answer (${failure.name})`);
      }
      if (!retry || !temporary || attempt === 3) throw error;
      await sleep(attempt * 5_000);
    }
  }
  const json = (body, headers = {}) => ({
    method: "POST",
    headers: { "content-type": "application/json", ...headers },
    body: JSON.stringify(body),
  });

  const token = await accessToken(settings, env, call, json, log);
  const auth = { authorization: `Bearer ${token}` };
  const item = `publishers/${settings.publisher}/items/${ITEM_ID}`;
  const fetchStatus = () => call("Chrome Web Store status", `${STORE}/v2/${item}:fetchStatus`, { headers: auth, retry: true });

  const before = await fetchStatus();
  if (before.takenDown || before.warned) {
    log(`::warning title=Chrome Web Store::The store reports a policy problem with the extension, see ${DASHBOARD}`);
  }
  const decision = decide(before, version);
  if (decision.action === "blocked") throw new Error(decision.why);
  if (decision.action === "done") {
    log(`::notice title=Chrome Web Store::Nothing to send: ${decision.why}`);
    return "done";
  }

  let upload;
  try {
    upload = await call("Chrome Web Store upload", `${STORE}/upload/v2/${item}:upload`, {
      method: "POST",
      headers: { ...auth, "content-type": "application/zip" },
      body: await readFile(zip),
      timeout: 300_000,
    });
  } catch (error) {
    if (error.inReview) throw new Error(`${error.message}. The store takes no new version now: wait until the review ends, ${RERUN}`);
    throw error;
  }
  let state = upload.uploadState;
  for (let i = 0; state === "IN_PROGRESS" && i < 60; i++) {
    await sleep(10_000);
    state = (await fetchStatus()).lastAsyncUploadState;
  }
  if (state !== "SUCCEEDED") throw new Error(`the store did not accept the package (upload state ${state}), see ${DASHBOARD}`);
  if (upload.crxVersion && upload.crxVersion !== version) {
    throw new Error(`the uploaded package is version ${upload.crxVersion}, not ${version}: not submitted`);
  }

  const result = await call("Chrome Web Store submission", `${STORE}/v2/${item}:publish`, json({ publishType: "DEFAULT_PUBLISH" }, auth));
  for (const warning of result.warningInfo?.warnings ?? []) {
    log(`::warning title=Chrome Web Store::${oneLine(`${warning.reason}: ${warning.description}`)}`);
  }
  if (!["PENDING_REVIEW", "PUBLISHED", "PUBLISHED_TO_TESTERS", "STAGED"].includes(result.state)) {
    throw new Error(`the store did not take the submission (state ${result.state}), see ${DASHBOARD}`);
  }
  log(`::notice title=Chrome Web Store::Version ${version} is submitted (${result.state}). The store publishes it by itself once approved.`);
  return "sent";
}

/** GitHub's token for this job -> Google's federated token -> a token of the service account. */
async function accessToken({ account, provider }, env, call, json, log) {
  if (!env.ACTIONS_ID_TOKEN_REQUEST_URL || !env.ACTIONS_ID_TOKEN_REQUEST_TOKEN) {
    throw new Error("GitHub gave this job no identity token: it needs `permissions: id-token: write`");
  }
  const mask = (secret) => {
    log(`::add-mask::${secret}`);
    return secret;
  };
  const url = new URL(env.ACTIONS_ID_TOKEN_REQUEST_URL);
  url.searchParams.set("audience", `https://iam.googleapis.com/${provider}`);
  const github = await call("GitHub identity token", url.href, {
    headers: { authorization: `Bearer ${env.ACTIONS_ID_TOKEN_REQUEST_TOKEN}` },
    retry: true,
  });
  const federated = await call("Google sign-in", "https://sts.googleapis.com/v1/token", {
    ...json({
      grantType: "urn:ietf:params:oauth:grant-type:token-exchange",
      audience: `//iam.googleapis.com/${provider}`,
      scope: "https://www.googleapis.com/auth/cloud-platform",
      requestedTokenType: "urn:ietf:params:oauth:token-type:access_token",
      subjectTokenType: "urn:ietf:params:oauth:token-type:jwt",
      subjectToken: mask(github.value),
    }),
    retry: true,
  });
  const google = await call(
    "Google service account",
    `https://iamcredentials.googleapis.com/v1/projects/-/serviceAccounts/${encodeURIComponent(account)}:generateAccessToken`,
    { ...json({ scope: [SCOPE] }, { authorization: `Bearer ${mask(federated.access_token)}` }), retry: true },
  );
  return mask(google.accessToken);
}

function wait(ms) {
  return new Promise((done) => setTimeout(done, ms));
}

function oneLine(text) {
  return text.replace(/\s+/g, " ").trim();
}

async function main() {
  const [zip, version] = process.argv.slice(2);
  if (!zip || !version) {
    console.error("usage: node extension/scripts/publish-chrome.mjs <zip> <version>");
    process.exit(2);
  }
  const summary = async (text) => {
    if (process.env.GITHUB_STEP_SUMMARY) await appendFile(process.env.GITHUB_STEP_SUMMARY, `**Chrome Web Store:** ${text}\n`);
  };
  try {
    const outcome = await publishChrome({ zip, version, env: process.env });
    await summary({ skipped: "skipped, access is not configured", done: "already there, nothing sent", sent: `${version} submitted for review` }[outcome]);
  } catch (error) {
    const text = oneLine(error.message);
    console.log(`::error title=Chrome Web Store::${text}`);
    await summary(`not sent: ${text}`);
    process.exit(1);
  }
}

if (import.meta.url === pathToFileURL(process.argv[1] ?? "").href) await main();
