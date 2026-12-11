import { expect } from "@playwright/test";
import { readFileSync } from "node:fs";
import { join } from "node:path";
import { addAsset, checkWidth, login, studio, test } from "./fixture";

type Generated = { id: string; status: string; images: { id: string; asset_sha: string }[] };
const sample = join("fixtures", "seeds", "luna_veil_sample", "images");

function generation(branchId: string, model: string, prompt: string) {
  return {
    branch_id: branchId, prompt,
    literal: { endpoint: "/v1/images/generations", encoding: "json", body: { model, prompt, n: 1 } },
  };
}

test("中文收件箱核对实发请求、短轮询、切回刷新和整页预览", async ({ page, request, bench }) => {
  const slot = await studio<{ slot_id: string; branch_id: string }>(request, bench, "/slots/ensure", {
    project: "露娜壁纸", name: "掀头纱",
  });
  const anchor = readFileSync(join(sample, "locked-anchor.png"));
  const pose = readFileSync(join(sample, "hand-pose.png"));
  const shaA = await addAsset(request, bench, anchor, "image/png");
  const shaB = await addAsset(request, bench, pose, "image/png");
  const prompt = "第一张锁定脸型，第二张只参考抬手姿势。";
  const model = "m1-edits-browser";
  const edits = await studio<Generated>(request, bench, "/submissions", {
    branch_id: slot.branch_id, prompt, refs: [{ asset_sha: shaA, role: "脸型" }, { asset_sha: shaB, role: "姿势" }],
    literal: { endpoint: "/v1/images/edits", encoding: "multipart", parts: [
      { name: "model", value: model },
      { name: "image[]", asset_sha: shaA, filename: "锁脸.png", mime: "image/png" },
      { name: "prompt", value: prompt },
      { name: "image[]", asset_sha: shaB, filename: "手势.png", mime: "image/png" },
      { name: "n", value: "1" },
    ] },
  });
  const generated = await studio<Generated>(request, bench, `/runs/${edits.id}/wait?timeout=5`);
  expect(generated.status).toBe("succeeded");
  const firstImage = generated.images[0];
  const html = Buffer.from(`<!doctype html><html lang="zh"><meta charset="utf-8">
    <style>body {color: rgb(17, 34, 51); margin: 20px} article {height: 1000px}</style>
    <article><h1>整页构图交付</h1>
    <img alt="内嵌 PNG" width="120" src="data:image/png;base64,${anchor.toString("base64")}">
    <p id="rendered"></p>
    <script>document.querySelector('#rendered').textContent = '脚本已生成说明';</script>
    </article></html>`);
  const htmlSha = await addAsset(request, bench, html, "text/html; charset=utf-8");
  const question = "抬手版本是否适合当封面？";
  await studio(request, bench, "/review-sets", {
    slot_id: slot.slot_id, question, items: [
      { image_id: firstImage.id, ordinal: 0 }, { html_asset_sha: htmlSha, ordinal: 1 },
    ],
  });

  await login(page, bench);
  const card = page.getByRole("article").filter({ hasText: question });
  await expect(card.getByRole("link", { name: "审图组 · 整页 HTML", exact: true })).toBeVisible();
  await expect(page.getByRole("link", { name: "新成图", exact: true })).toBeVisible();
  await expect(card.getByText("未读", { exact: true })).toBeVisible();
  await card.getByRole("button", { name: "标为已读" }).click();
  await expect(card.getByText("已读", { exact: true })).toBeVisible();
  await page.getByRole("button", { name: "待我处理", exact: true }).click();
  await expect(card.getByText("待处理", { exact: true })).toBeVisible();
  await expect(card.getByText("已读", { exact: true })).toBeVisible();
  await expect(page.getByRole("link", { name: "新成图", exact: true })).toHaveCount(0);
  await page.getByRole("button", { name: "全部", exact: true }).click();
  await checkWidth(page);
  await page.getByRole("link", { name: "新成图", exact: true }).click();
  await expect(page.getByRole("heading", { name: "实发字面请求" })).toBeVisible();
  const wire = (await (await request.get(bench.gateway + "/__fake/requests")).json()).requests[0];
  const fields = page.locator("[data-part]");
  await expect(fields).toHaveCount(wire.parts.length);
  for (const [index, part] of wire.parts.entries()) {
    const field = fields.nth(index);
    await expect(field).toHaveAttribute("data-part", part.name);
    if ("value" in part) await expect(field.locator(".literal-value")).toHaveText(part.value);
    else {
      await expect(field.locator(".literal-value")).toHaveText(part.filename);
      await expect(field.locator(".sha")).toHaveText(part.sha256);
      await expect(field.getByRole("img")).toHaveAttribute("src", `/api/v1/assets/${part.sha256}/thumb?size=thumb`);
    }
  }
  await expect(page.getByText(model, { exact: true })).toHaveCount(2);
  await expect(page.getByText(wire.request_id, { exact: true })).toBeVisible();
  await page.getByRole("button", { name: "候选图 1" }).click();
  await expect(page.getByRole("dialog").getByRole("img")).toHaveAttribute("src",
    `/api/v1/assets/${firstImage.asset_sha}/thumb?size=medium`);
  await expect(page.getByRole("link", { name: "下载原图" })).toHaveAttribute("href",
    `/api/v1/assets/${firstImage.asset_sha}/content`);
  await page.getByRole("button", { name: "关闭", exact: true }).click();
  await checkWidth(page);

  const scenario = await request.post(bench.gateway + "/__fake/scenario", {
    data: { by_model: { "slow-browser": { kind: "slow", delay_seconds: 1.5 } } },
  });
  expect(scenario.ok()).toBeTruthy();
  await studio(request, bench, "/submissions", generation(slot.branch_id, "slow-browser", "短轮询验收"));
  await page.getByRole("link", { name: "返回收件箱", exact: true }).click();
  const activeCard = page.getByRole("article").filter({ hasText: "slow-browser" });
  await expect(activeCard.getByText(/排队中|已发出/)).toBeVisible();
  await expect(activeCard.getByText("已完成", { exact: true })).toBeVisible({ timeout: 6500 });

  let idleRequests = 0;
  const countFeed = (response: { url(): string }) => {
    if (response.url().includes("/api/v1/inbox?")) idleRequests++;
  };
  page.on("response", countFeed);
  const newQuestion = "切回工作台后的新图组";
  await studio(request, bench, "/review-sets", { question: newQuestion, items: [{ image_id: firstImage.id }] });
  await expect.poll(() => idleRequests, { timeout: 3800 }).toBe(0);
  await page.waitForTimeout(3300);
  expect(idleRequests).toBe(0);
  await expect(page.getByText(newQuestion)).toHaveCount(0);
  await page.evaluate(() => window.dispatchEvent(new Event("focus")));
  await expect(page.getByText(newQuestion)).toBeVisible();
  page.off("response", countFeed);

  await page.setViewportSize({ width: 390, height: 844 });
  await checkWidth(page);
  await card.getByRole("link", { name: "审图组 · 整页 HTML", exact: true }).click();
  await expect(page.getByRole("heading", { name: question })).toBeVisible();
  await expect(page.getByRole("img", { name: "候选图 1" })).toBeVisible();
  await page.getByRole("link", { name: "打开整页 HTML" }).click();
  const iframe = page.locator("iframe");
  await expect(iframe).toHaveAttribute("sandbox", "allow-scripts");
  await expect(iframe).toHaveAttribute("src", `/api/v1/assets/${htmlSha}/html-preview`);
  const frame = page.frameLocator("iframe");
  await expect(frame.getByText("脚本已生成说明", { exact: true })).toBeVisible();
  const inlineImage = frame.getByRole("img", { name: "内嵌 PNG" });
  await expect(inlineImage).toBeVisible();
  await expect.poll(() => inlineImage.evaluate((image: HTMLImageElement) => image.naturalWidth)).toBeGreaterThan(0);
  await expect(frame.locator("body")).toHaveCSS("color", "rgb(17, 34, 51)");
  await expect.poll(() => frame.locator("body").evaluate((body) => body.scrollHeight)).toBeGreaterThan(900);
  await checkWidth(page);
  await page.getByRole("link", { name: "返回图组", exact: true }).click();
  await expect(page.getByRole("heading", { name: question })).toBeVisible();
  await page.getByRole("link", { name: "返回收件箱", exact: true }).click();
  await expect(card).toBeVisible();
  await checkWidth(page);
});

test("网页用户批准与补录原图", async ({ page, request, bench }) => {
  const parent = await studio<{ direction_id: string }>(request, bench, "/slots/ensure", {
    project: "审批验收", name: "第一个版位",
  });
  const regulated = await studio<{ branch_id: string }>(request, bench, "/nodes", {
    kind: "slot", name: "审批版位", parent_id: parent.direction_id, approval_required: true,
  });
  const run = await studio<Generated>(request, bench, "/submissions",
    generation(regulated.branch_id, "disconnect_after_receive", "网关收包后中断"));
  expect(run.status).toBe("pending_approval");
  await login(page, bench);
  await page.getByRole("link", { name: "待审批", exact: true }).click();
  await page.getByRole("button", { name: "批准", exact: true }).click();
  await expect(page.getByRole("heading", { name: "补录原图", exact: true })).toBeVisible({ timeout: 6500 });
  await page.getByLabel("原图文件").setInputFiles(join(sample, "a1.png"));
  await page.getByLabel("备注").fill("浏览器补录验收");
  await page.getByRole("button", { name: "上传并补录", exact: true }).click();
  await expect(page.getByRole("heading", { name: "成图", exact: true })).toBeVisible();
  const result = await studio<Generated>(request, bench, `/runs/${run.id}`);
  expect(result.status).toBe("succeeded");
  expect(result.images).toHaveLength(1);
  const receipts = (await (await request.get(bench.gateway + "/__fake/requests")).json()).requests;
  expect(receipts).toHaveLength(1);
});
