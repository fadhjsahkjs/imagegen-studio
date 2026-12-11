import { expect } from "@playwright/test";
import { readFileSync } from "node:fs";
import { addAsset, checkWidth, login, studio, test, userToken } from "./fixture";

test("资产库按备注和设备搜索旧图，并打开预览与下载原图", async ({ page, request, bench }) => {
  const bytes = readFileSync("fixtures/seeds/luna_veil_sample/images/c3.png");
  const sha = await addAsset(request, bench, bytes, "image/png");
  await studio(request, bench, "/imports/apply", {
    schema_version: 1, source: "旧笔记本", legacy_items: [
      { rel_path: "旧图/月夜人像.png", sha256: sha, bytes: bytes.length, include_asset: true, note: "巡展备选" },
      { rel_path: "旧图/在原机查看.png", sha256: "0".repeat(64), bytes: 100 },
    ],
  }, userToken);
  await login(page, bench);
  await page.goto(bench.studio + "/assets");
  await page.getByRole("button", { name: "旧图目录索引" }).click();
  const index = page.getByRole("region", { name: "旧图目录索引" });
  await expect(index.getByText("仅目录记录")).toBeVisible();
  await index.getByLabel("来源设备").fill("其他设备");
  await expect(index.getByText("没有符合条件的旧图")).toBeVisible();
  await index.getByLabel("来源设备").fill("旧笔记本");
  await index.getByLabel("关键词").fill("巡展");
  const open = index.getByRole("link", { name: "打开 旧图/月夜人像.png" });
  await expect(open).toBeVisible();
  await expect(index.getByText("在原机查看.png", { exact: false })).toHaveCount(0);
  await expect.poll(() => open.locator("img").evaluate((image: HTMLImageElement) => image.naturalWidth))
    .toBeGreaterThan(0);
  const viewerPromise = page.waitForEvent("popup");
  await open.click();
  const viewer = await viewerPromise;
  await expect(viewer).toHaveURL(new RegExp(sha + "/thumb\\?size=medium"));
  await viewer.close();
  const downloadPromise = page.waitForEvent("download");
  await index.getByRole("link", { name: "下载原图" }).click();
  const download = await downloadPromise;
  expect(readFileSync((await download.path())!)).toEqual(bytes);
  await page.setViewportSize({ width: 390, height: 820 });
  await checkWidth(page);
});

test("版位有后续修订时仍可打开并核对导入定稿", async ({ page, request, bench }) => {
  const bytes = readFileSync("fixtures/seeds/luna_veil_sample/images/c3.png");
  const sha = await addAsset(request, bench, bytes, "image/png");
  const report = await studio<{ sample_lineage: { image_id: string; slot_id: string }[] }>(
    request, bench, "/imports/apply", {
      schema_version: 1, source: "desktop", items: [{
        source_key: "photo-1", rel_path: "日报/黄泉/finals/旧版.png", sha256: sha, bytes: bytes.length,
        target: { project: "日报", subject: "黄泉", direction: "定稿", slot: "头图", branch: "档案" },
        evidence: ["定稿目录"], set_as_final: true,
      }],
    }, userToken);
  const { slot_id: slotId } = report.sample_lineage[0];
  const branch = await studio<{ id: string }>(request, bench, "/nodes",
    { kind: "branch", parent_id: slotId, name: "后续草案" });
  const revision = await studio<{ id: string }>(request, bench, "/revisions",
    { branch_id: branch.id, intent: "后续提案", prompt: "试一稿", change_note: "草案" });
  await login(page, bench);
  await page.goto(`${bench.studio}/slots/${slotId}?branch=${branch.id}&revision=${revision.id}`);
  await expect(page.getByRole("heading", { name: "#1 候选图" })).toBeVisible();
  await page.getByRole("button", { name: "查看定稿" }).click();
  await expect(page.getByRole("combobox", { name: "分支", exact: true })
    .getByRole("option", { name: "档案", exact: true })).toHaveJSProperty("selected", true);
  await expect(page.getByText("来源路径：日报/黄泉/finals/旧版.png")).toBeVisible();
  const downloadPromise = page.waitForEvent("download");
  await page.getByRole("link", { name: "下载原图", exact: true }).click();
  const download = await downloadPromise;
  expect(readFileSync((await download.path())!)).toEqual(bytes);
});
