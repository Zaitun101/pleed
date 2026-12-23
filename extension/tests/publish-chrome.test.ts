import { readFileSync, writeFileSync, mkdtempSync, rmSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { afterAll, describe, expect, it } from "vitest";
import { ITEM_ID, compareVersions, decide, publishChrome, readSettings } from "../scripts/publish-chrome.mjs";

const dir = mkdtempSync(join(tmpdir(), "pleed-publish-test-"));
const zip = join(dir, "pleed.zip");
writeFileSync(zip, "zip bytes");
afterAll(() => rmSync(dir, { recursive: true, force: true }));

const env = {
  CWS_PUBLISHER_ID: "pub",
  CWS_SERVICE_ACCOUNT: "cws@example.iam.gserviceaccount.com",
  CWS_IDENTITY_PROVIDER: "projects/1/locations/global/workloadIdentityPools/github/providers/p",
  ACTIONS_ID_TOKEN_REQUEST_URL: "https://github.test/token?api-version=2",
  ACTIONS_ID_TOKEN_REQUEST_TOKEN: "request-secret",
};
const rev = (state: string, crxVersion?: string) => ({ state, distributionChannels: crxVersion ? [{ deployPercentage: 100, crxVersion }] : [] });
const live = { publishedItemRevisionStatus: rev("PUBLISHED", "0.1.3") };
const inReview = (version: string) => ({ ...live, submittedItemRevisionStatus: rev("PENDING_REVIEW", version) });

type Answer = { status?: number; body: unknown } | Error;
type Call = { url: string; init: { method?: string; headers?: Record<string, string>; body?: unknown } };

/** A fake Google: each step answers from its list, the last answer repeats. */
function google(answers: { status?: Answer[]; upload?: Answer[]; publish?: Answer[]; sts?: Answer[] } = {}) {
  const calls: Call[] = [];
  const logs: string[] = [];
  const lists: Record<string, Answer[]> = {
    github: [{ body: { value: "github-secret" } }],
    sts: answers.sts ?? [{ body: { access_token: "federated-secret" } }],
    iam: [{ body: { accessToken: "store-secret" } }],
    status: answers.status ?? [{ body: live }],
    upload: answers.upload ?? [{ body: { uploadState: "SUCCEEDED", crxVersion: "0.1.4" } }],
    publish: answers.publish ?? [{ body: { state: "PENDING_REVIEW" } }],
  };
  const step = (url: string) =>
    url.startsWith("https://github.test/") ? "github"
    : url === "https://sts.googleapis.com/v1/token" ? "sts"
    : url.endsWith(":generateAccessToken") ? "iam"
    : url.endsWith(":fetchStatus") ? "status"
    : url.endsWith(":upload") ? "upload"
    : "publish";
  const fetch = async (url: string, init: Call["init"]) => {
    calls.push({ url, init });
    const list = lists[step(url)]!;
    const answer = list.length > 1 ? list.shift()! : list[0]!;
    if (answer instanceof Error) throw answer;
    return new Response(JSON.stringify(answer.body), { status: answer.status ?? 200 });
  };
  const run = (version = "0.1.4", environment: Record<string, string> = env) =>
    publishChrome({ zip, version, env: environment, fetch: fetch as never, sleep: async () => {}, log: (line: string) => logs.push(line) });
  return { run, calls, logs, count: (name: string) => calls.filter((call) => step(call.url) === name).length };
}

describe("publishing to the Chrome Web Store", () => {
  it("signs in without a stored key, uploads the zip and submits it", async () => {
    const store = google();
    expect(await store.run()).toBe("sent");
    const urls = store.calls.map((call) => call.url);
    const item = `publishers/pub/items/${ITEM_ID}`;
    expect(urls.slice(3)).toEqual([
      `https://chromewebstore.googleapis.com/v2/${item}:fetchStatus`,
      `https://chromewebstore.googleapis.com/upload/v2/${item}:upload`,
      `https://chromewebstore.googleapis.com/v2/${item}:publish`,
    ]);
    expect(new URL(urls[0]!).searchParams.get("audience")).toBe(`https://iam.googleapis.com/${env.CWS_IDENTITY_PROVIDER}`);
    expect(JSON.parse(String(store.calls[2]!.init.body))).toEqual({ scope: ["https://www.googleapis.com/auth/chromewebstore"] });
    expect(String(store.calls[4]!.init.body)).toBe("zip bytes");
    expect(store.calls[4]!.init.headers!.authorization).toBe("Bearer store-secret");
  });

  it("is skipped with a warning when access is not configured, and says what is missing when half is", async () => {
    const store = google();
    expect(await store.run("0.1.4", {})).toBe("skipped");
    expect(await store.run("0.1.4", { CWS_PUBLISHER_ID: "", CWS_SERVICE_ACCOUNT: "", CWS_IDENTITY_PROVIDER: "" })).toBe("skipped");
    expect(store.calls).toEqual([]);
    expect(store.logs[0]).toMatch(/^::warning .*Skipped/);
    expect(() => readSettings({ CWS_PUBLISHER_ID: "pub" })).toThrow("CWS_SERVICE_ACCOUNT, CWS_IDENTITY_PROVIDER");
  });

  it("sends nothing on a repeated run", async () => {
    for (const status of [inReview("0.1.4"), { publishedItemRevisionStatus: rev("PUBLISHED", "0.1.4") }, inReview("0.1.10")]) {
      const store = google({ status: [{ body: status }] });
      expect(await store.run()).toBe("done");
      expect(store.count("upload") + store.count("publish")).toBe(0);
    }
  });

  it("stops before the upload while an earlier version is in review, and cancels nothing", async () => {
    const store = google({ status: [{ body: inReview("0.1.3.1") }] });
    await expect(store.run()).rejects.toThrow(/0\.1\.3\.1 is still in review.*re-run/);
    expect(store.count("upload")).toBe(0);
    expect(store.calls.some((call) => call.url.includes("cancel"))).toBe(false);
  });

  it("explains an upload the store refuses because of a review", async () => {
    const store = google({ upload: [{ status: 400, body: { error: { message: "Not now", details: [{ reason: "NOT_UPDATEABLE" }] } } }] });
    await expect(store.run()).rejects.toThrow(/HTTP 400, Not now.*wait until the review ends/);
    expect(store.count("publish")).toBe(0);
  });

  it("waits for a slow upload, and does not submit a failed or a foreign one", async () => {
    const slow = google({
      upload: [{ body: { uploadState: "IN_PROGRESS" } }],
      status: [{ body: live }, { body: { ...live, lastAsyncUploadState: "IN_PROGRESS" } }, { body: { ...live, lastAsyncUploadState: "SUCCEEDED" } }],
    });
    expect(await slow.run()).toBe("sent");
    for (const body of [{ uploadState: "FAILED" }, { uploadState: "SUCCEEDED", crxVersion: "0.1.2" }]) {
      const store = google({ upload: [{ body }] });
      await expect(store.run()).rejects.toThrow();
      expect(store.count("publish")).toBe(0);
    }
  });

  it("repeats a status request after a failure, but never an upload or a submission", async () => {
    const flaky = google({ status: [{ status: 503, body: {} }, new TypeError("network"), { body: live }] });
    expect(await flaky.run()).toBe("sent");
    const upload = google({ upload: [{ status: 503, body: {} }] });
    await expect(upload.run()).rejects.toThrow("HTTP 503");
    expect(upload.count("upload")).toBe(1);
    const publish = google({ publish: [new TypeError("network")] });
    await expect(publish.run()).rejects.toThrow("no answer");
    expect(publish.count("publish")).toBe(1);
  });

  it("shows Google's refusal and no token outside the mask commands", async () => {
    const refused = google({ sts: [{ status: 401, body: { error: "unauthorized_client", error_description: "rejected by the attribute condition" } }] });
    await expect(refused.run()).rejects.toThrow("Google sign-in: HTTP 401, rejected by the attribute condition");
    const store = google({ publish: [{ body: { state: "PENDING_REVIEW", warningInfo: { warnings: [{ reason: "R", description: "two\nlines" }] } } }] });
    await store.run();
    expect(store.logs.filter((line) => line.startsWith("::add-mask::"))).toHaveLength(3);
    expect(store.logs.filter((line) => !line.startsWith("::add-mask::")).join("\n")).not.toContain("secret");
    expect(store.logs).toContain("::warning title=Chrome Web Store::R: two lines");
  });

  it("decides by the store's state", () => {
    expect(decide({}, "0.1.4").action).toBe("send");
    expect(decide({ ...live, submittedItemRevisionStatus: rev("REJECTED", "0.1.4") }, "0.1.4").action).toBe("blocked");
    expect(decide({ ...live, submittedItemRevisionStatus: rev("REJECTED", "0.1.3.1") }, "0.1.4").action).toBe("send");
    expect(decide({ ...live, submittedItemRevisionStatus: rev("CANCELLED", "0.1.4") }, "0.1.4").action).toBe("send");
    expect(decide({ ...live, submittedItemRevisionStatus: rev("STAGED", "0.1.3.1") }, "0.1.4").action).toBe("blocked");
    expect(decide({ ...live, submittedItemRevisionStatus: rev("PENDING_REVIEW") }, "0.1.4").action).toBe("blocked");
    expect(compareVersions("0.1.10", "0.1.9")).toBeGreaterThan(0);
    expect(compareVersions("1.0", "1.0.0")).toBe(0);
  });

  it("sends to the extension the daemon knows", () => {
    const daemon = readFileSync(join(__dirname, "..", "..", "daemon", "src", "pleed", "__init__.py"), "utf8");
    expect(daemon).toContain(`CHROME_STORE_EXTENSION_ID = "${ITEM_ID}"`);
  });
});
