import { expect, test as base, type APIRequestContext, type Page } from "@playwright/test";
import { spawn, spawnSync } from "node:child_process";
import { createHash } from "node:crypto";
import { once } from "node:events";
import { existsSync, mkdtempSync, rmSync } from "node:fs";
import { tmpdir } from "node:os";
import { delimiter, join } from "node:path";
import { createInterface } from "node:readline";

export type Workbench = { studio: string; gateway: string };
export const userToken = "playwright-user-token";
export const agentToken = "playwright-agent-token";

export const test = base.extend<{ bench: Workbench }>({
  bench: async ({ request }, use) => {
    if (!existsSync("frontend/dist/index.html")) {
      const build = spawnSync("node", ["node_modules/typescript/bin/tsc", "--noEmit", "-p", "frontend/tsconfig.json"],
        { stdio: "inherit" });
      if (build.status !== 0) throw new Error("TypeScript compilation failed");
      const bundle = spawnSync("node", ["node_modules/vite/bin/vite.js", "build", "frontend"], { stdio: "inherit" });
      if (bundle.status !== 0) throw new Error("Vite build failed");
    }
    const data = mkdtempSync(join(tmpdir(), "studio-e2e-"));
    const python = spawn(process.env.STUDIO_TEST_PYTHON || "python", ["tests/e2e/serve_m1.py", data], {
      env: { ...process.env, PYTHONPATH: [join(process.cwd(), "src"), process.env.PYTHONPATH].filter(Boolean).join(delimiter) },
      stdio: ["pipe", "pipe", "pipe"],
      windowsHide: true,
    });
    const output = createInterface({ input: python.stdout });
    const closed = once(python, "close").catch(() => []);
    let stderr = "";
    python.stderr.on("data", (chunk) => { stderr += chunk; });
    try {
      const [line] = await Promise.race([
        once(output, "line"),
        closed.then(() => { throw new Error(`Workbench process exited early\n${stderr}`); }),
      ]);
      const bench = JSON.parse(line) as Workbench;
      await expect.poll(async () => {
        try { return (await request.get(bench.studio + "/api/v1/health", { timeout: 500 })).status(); }
        catch { return 0; }
      }, { timeout: 5000 }).toBe(200);
      await use(bench);
    } finally {
      output.close();
      python.stdin.end();
      const kill = setTimeout(() => python.kill(), 4000);
      await closed;
      clearTimeout(kill);
      rmSync(data, { recursive: true, force: true, maxRetries: 3 });
    }
  },
});

export async function studio<T>(request: APIRequestContext, bench: Workbench, path: string, data?: unknown, token = agentToken) {
  const response = await request.fetch(bench.studio + "/api/v1" + path, {
    method: data === undefined ? "GET" : "POST", data,
    headers: { Authorization: `Bearer ${token}` },
  });
  expect(response.ok(), await response.text()).toBeTruthy();
  return await response.json() as T;
}

export async function addAsset(request: APIRequestContext, bench: Workbench, bytes: Buffer, type: string) {
  const sha = createHash("sha256").update(bytes).digest("hex");
  const response = await request.put(`${bench.studio}/api/v1/assets/${sha}/content`, {
    data: bytes, headers: { Authorization: `Bearer ${agentToken}`, "Content-Type": type },
  });
  expect(response.ok(), await response.text()).toBeTruthy();
  return sha;
}

export async function login(page: Page, bench: Workbench) {
  await page.goto(bench.studio);
  await page.getByLabel("工作台用户令牌").fill(userToken);
  await page.getByRole("button", { name: "登录", exact: true }).click();
  await expect(page.getByRole("heading", { name: "收件箱", exact: true })).toBeVisible();
  const cookie = (await page.context().cookies()).find((item) => item.name === "studio_session");
  expect(cookie).toMatchObject({ httpOnly: true, sameSite: "Lax" });
  expect(await page.evaluate(() => document.cookie)).not.toContain("studio_session");
}

export async function checkWidth(page: Page) {
  expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(
    (await page.viewportSize())!.width,
  );
}

