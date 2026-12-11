import { expect, type APIRequestContext, type Page } from "@playwright/test";
import { spawnSync } from "node:child_process";
import { mkdirSync, readFileSync } from "node:fs";
import { join } from "node:path";
import { addAsset, agentToken, checkWidth, login, studio, test, userToken, type Workbench } from "./fixture";

type Slot = { slot_id: string; branch_id: string };
type Output = { id: string; asset_sha: string };
type Run = { id: string; revision_id: string; status: string; images: Output[] };
const prompt = "掀起浅金色头纱，保留眼神。";
const script = process.env.STUDIO_TEST_PYTHON || "python";

function python(...args: string[]) {
  const result = spawnSync(script, args, { encoding: "utf-8", windowsHide: true });
  expect(result.status, result.error?.message || result.stderr).toBe(0);
}

function fixtures(dir: string, large: boolean) {
  mkdirSync(dir, { recursive: true });
  python("-c", `
from pathlib import Path
import sys
import numpy as np
from PIL import Image, ImageDraw

out, side = Path(sys.argv[1]), int(sys.argv[2])
pixels = np.random.default_rng(75).integers(0, 256, (side, side), dtype=np.uint8)
base = Image.fromarray(pixels).convert("RGB")
base.save(out / "original.png")
if side == 1600:
    base.resize((400, 400), Image.Resampling.BICUBIC).resize(base.size, Image.Resampling.BICUBIC).save(out / "upscaled.png")
    mask = Image.new("L", (64, 64), 0)
    ImageDraw.Draw(mask).ellipse((4, 4, 59, 59), fill=255)
    mask.save(out / "mask.png")
else:
    anchor = Image.new("RGB", (600, 600), "navy")
    ImageDraw.Draw(anchor).rectangle((210, 190, 389, 413), fill="coral")
    anchor.save(out / "anchor.png")
`, dir, large ? "1600" : "400");
}

async function initialize(request: APIRequestContext, bench: Workbench) {
  return studio<Slot>(request, bench, "/slots/ensure",
    { project: "露娜壁纸", subject: "审图主题", direction: "细节", name: "掀头纱" });
}

async function recover(request: APIRequestContext, bench: Workbench, slot: Slot, sha: string, reference?: string) {
  const fake = await request.post(bench.gateway + "/__fake/scenario", { data: { queue: ["disconnect_after_receive"] } });
  expect(fake.ok()).toBe(true);
  const refs = reference ? [{ asset_sha: reference, role: "脸型", instruction: "保留额头与下颌轮廓" }] : [];
  const literal = reference ? { endpoint: "/v1/images/edits", encoding: "multipart", parts: [
    { name: "model", value: "m3-test" }, { name: "prompt", value: prompt }, { name: "n", value: "1" },
    { name: "image[]", asset_sha: reference, mime: "image/png", filename: "锚点.png" },
  ] } : { endpoint: "/v1/images/generations", encoding: "json", body: { model: "m3-test", prompt, n: 1 } };
  const run = await studio<Run>(request, bench, "/submissions", { branch_id: slot.branch_id, prompt, refs, literal });
  expect((await studio<Run>(request, bench, `/runs/${run.id}/wait?timeout=5`)).status).toBe("unknown");
  return studio<Run>(request, bench, `/runs/${run.id}/reconcile`, { asset_sha: sha, mark_complete: true });
}

async function mutation(request: APIRequestContext, bench: Workbench, method: "PUT" | "PATCH", path: string, data: unknown) {
  const response = await request.fetch(bench.studio + "/api/v1" + path, { method, data, headers: {
    Authorization: `Bearer ${agentToken}`,
  } });
  expect(response.ok(), await response.text()).toBeTruthy();
  return response.json();
}

test("按需加载 WebP 与原画布、同尺度对齐、资产库反查", async ({ page, request, bench }, testInfo) => {
  const dir = testInfo.outputPath("pictures");
  fixtures(dir, false);
  const [sha, anchor] = await Promise.all(["original", "anchor"].map((name) =>
    addAsset(request, bench, readFileSync(join(dir, name + ".png")), "image/png")));
  const slot = await initialize(request, bench);
  const run = await recover(request, bench, slot, sha, anchor);
  const image = run.images[0];
  const rect = { x: 145, y: 143, w: 90, h: 116 };
  await studio(request, bench, "/annotations", { image_id: image.id, kind: "rect", rect, text: "核对脸部位置" }, userToken);
  await mutation(request, bench, "PUT", `/assets/${anchor}/tags`, { tags: ["锁定锚点", "露娜"] });
  await mutation(request, bench, "PATCH", `/assets/${anchor}/roi`, { face_roi: { x: 210, y: 190, w: 180, h: 224 } });

  await login(page, bench);
  const network: string[] = [];
  page.on("request", (item) => {
    const url = new URL(item.url());
    if (url.pathname.startsWith("/api/v1/assets/")) network.push(url.pathname + url.search);
  });
  let release!: () => void;
  const originalWaiting = new Promise<void>((resolve) => { release = resolve; });
  await page.route(`**/api/v1/assets/${sha}/content`, async (route) => {
    await originalWaiting;
    await route.continue();
  });
  await page.goto(`${bench.studio}/slots/${slot.slot_id}`);
  const canvas = page.getByTestId("work-canvas");
  const originals = () => network.filter((url) => url.endsWith("/content"));
  await expect(canvas.getByRole("img", { name: "候选图 1" })).toBeVisible();
  await expect.poll(() => network.includes(`/api/v1/assets/${sha}/thumb?size=thumb`)).toBe(true);
  expect(network.filter((url) => url.includes("/thumb")).every((url) => url.endsWith("?size=thumb"))).toBe(true);
  expect(originals()).toHaveLength(0);

  await canvas.getByRole("button", { name: "精审", exact: true }).click();
  const preview = canvas.getByRole("img", { name: "当前成图" });
  await expect.poll(() => preview.evaluate((img: HTMLImageElement) => img.naturalWidth)).toBe(400);
  expect(network).toContain(`/api/v1/assets/${sha}/thumb?size=medium`);
  expect(originals()).toHaveLength(0);
  const requestOriginal = page.waitForRequest((item) => item.url().endsWith(`/${sha}/content`));
  await canvas.getByRole("button", { name: "1:1 原像素精审" }).click();
  try {
    await requestOriginal;
    await expect(canvas.getByText("原图加载中", { exact: true })).toBeVisible();
    await expect(preview).toBeVisible();
  } finally {
    release();
  }
  const viewer = canvas.locator(".openseadragon-container");
  await expect(viewer).toBeVisible();
  await expect(canvas.getByText("原图加载中", { exact: true })).toBeHidden();
  await expect.poll(() => viewer.locator("canvas").first().evaluate((node: HTMLCanvasElement) =>
    node.getContext("2d")?.getImageData(Math.floor(node.width / 2), Math.floor(node.height / 2), 1, 1).data[3])).toBe(255);
  expect(originals()).toEqual([`/api/v1/assets/${sha}/content`]);
  const marker = canvas.locator(".original-markers").getByTestId("annotation-rect");
  await expect(marker).toBeVisible();
  await expect.poll(async () => (await marker.boundingBox())!.width).toBeCloseTo(rect.w, 0);
  await canvas.getByRole("button", { name: "放大原图" }).click();
  await expect.poll(async () => (await marker.boundingBox())!.width).toBeGreaterThan(rect.w * 1.2);
  await viewer.scrollIntoViewIfNeeded();
  const frame = (await viewer.boundingBox())!;
  const beforePan = (await marker.boundingBox())!.x;
  await page.mouse.move(frame.x + frame.width / 2, frame.y + frame.height / 2);
  await page.mouse.down();
  await page.mouse.move(frame.x + frame.width / 2 + 45, frame.y + frame.height / 2, { steps: 8 });
  await page.mouse.up();
  await expect.poll(async () => (await marker.boundingBox())!.x).toBeGreaterThan(beforePan + 20);
  await canvas.getByRole("button", { name: "重置 1:1" }).click();
  await expect.poll(async () => (await marker.boundingBox())!.width).toBeCloseTo(rect.w, 0);
  await marker.getByRole("button").click();
  await canvas.getByRole("button", { name: "标为脸部框" }).click();
  await expect(canvas.getByText("脸部框已保存")).toBeVisible();
  expect(await studio(request, bench, `/assets/${sha}`)).toMatchObject({ face_roi: rect });
  await page.getByRole("button", { name: "收起抽屉" }).click();
  await canvas.getByRole("button", { name: "返回中图" }).click();
  await expect(preview).toBeVisible();
  await expect(viewer).toHaveCount(0);

  await page.getByRole("button", { name: "对比", exact: true }).click();
  await canvas.getByRole("button", { name: "选锁定锚点" }).click();
  await canvas.getByRole("button", { name: "同尺度锚点对齐" }).click();
  await expect(canvas.getByText(/已对齐 · 锚点倍率 0.5×/)).toBeVisible();
  const widthA = async () => (await canvas.getByRole("img", { name: "对比 A" }).boundingBox())!.width * 180 / 600;
  const widthB = async () => (await canvas.getByRole("img", { name: "对比 B" }).boundingBox())!.width * 90 / 400;
  await expect.poll(async () => Math.abs(await widthA() - await widthB())).toBeLessThan(0.5);
  expect(await widthA()).toBeGreaterThan(30);
  await canvas.getByRole("button", { name: "卷帘滑块" }).click();
  await expect(canvas.getByTestId("comparison-slider")).toBeVisible();
  await expect.poll(async () => Math.abs(await widthA() - await widthB())).toBeLessThan(0.5);

  await page.getByRole("link", { name: "资产库", exact: true }).click();
  await page.getByLabel("按标签筛选").selectOption("锁定锚点");
  await page.getByLabel("按引用角色筛选").selectOption("脸型");
  await page.getByLabel("关键词").fill("下颌轮廓");
  const library = page.getByRole("region", { name: "资产列表" });
  await expect(library.getByRole("button")).toHaveCount(1);
  await library.getByRole("button", { name: /锁定锚点/ }).click();
  const detail = page.getByRole("complementary", { name: "资产详情" });
  await expect(detail.getByText("脸部框 180 × 224 px", { exact: false })).toBeVisible();
  await expect(detail.getByText("修订 #1 · 顺位 1 · 脸型")).toBeVisible();
  await expect(detail.getByText("保留额头与下颌轮廓")).toBeVisible();
  await checkWidth(page);
  await page.setViewportSize({ width: 390, height: 844 });
  await checkWidth(page);
  await detail.getByRole("link", { name: "露娜壁纸 / 审图主题 / 细节 / 掀头纱" }).click();
  await expect(page).toHaveURL(new RegExp(`/slots/${slot.slot_id}.*revision=${run.revision_id}`));
  await expect(canvas.getByRole("heading", { name: "#1 候选图" })).toBeVisible();
  await checkWidth(page);
  await page.goto(`${bench.studio}/assets/${anchor}?roi=1`);
  await expect(page.getByRole("button", { name: "保存脸部框" })).toBeVisible();
  await checkWidth(page);
});

function pngText(path: string) {
  const bytes = readFileSync(path), metadata: Record<string, string> = {};
  expect(bytes.subarray(0, 8).toString("hex")).toBe("89504e470d0a1a0a");
  for (let offset = 8; offset < bytes.length;) {
    const length = bytes.readUInt32BE(offset), kind = bytes.toString("ascii", offset + 4, offset + 8);
    if (kind === "iTXt") {
      const chunk = bytes.subarray(offset + 8, offset + 8 + length);
      const keywordEnd = chunk.indexOf(0);
      expect(chunk[keywordEnd + 1]).toBe(0);
      const languageEnd = chunk.indexOf(0, keywordEnd + 3);
      const translatedEnd = chunk.indexOf(0, languageEnd + 1);
      metadata[chunk.toString("ascii", 0, keywordEnd)] = chunk.toString("utf8", translatedEnd + 1);
    }
    offset += length + 12;
  }
  return metadata;
}

async function fft(page: Page) {
  const canvas = page.getByTestId("work-canvas");
  await canvas.getByRole("button", { name: "运行分辨率频谱检查（FFT）" }).click();
  await expect(canvas.getByTestId("fft-band")).toHaveCount(10, { timeout: 22_000 });
  await expect(canvas.getByTestId("fft-band").nth(1)).toContainText("0.00 dB");
  await expect(canvas.getByText(/中心取样 1440 × 1440 px/)).toBeVisible();
  return Number(await canvas.getByTestId("fft-high-db").textContent());
}

test("网页 PNG 元数据、成对 FFT、上传多项输入及双视口谱系", async ({ page, request, bench }, testInfo) => {
  const dir = testInfo.outputPath("pictures");
  fixtures(dir, true);
  const file = (name: string) => join(dir, `${name}.png`);
  python("scripts/postprocess/crop.py", "--input", file("original"), "--rect", "40,30,64,64", "--output", file("crop"));
  python("-c", "from PIL import Image; import sys; im=Image.open(sys.argv[1]); im.paste('coral',(8,8,56,56)); im.save(sys.argv[2])",
    file("crop"), file("patch"));
  python("scripts/postprocess/paste_back.py", "--base", file("original"), "--patch", file("patch"), "--pos", "40,30",
    "--mask", file("mask"), "--feather", "2", "--output", file("merged"));
  const [originalSha, upscaledSha, patchSha] = await Promise.all(["original", "upscaled", "patch"].map((name) =>
    addAsset(request, bench, readFileSync(file(name)), "image/png")));
  const slot = await initialize(request, bench);
  const original = await recover(request, bench, slot, originalSha);
  const upscaled = await recover(request, bench, slot, upscaledSha);
  const base = original.images[0];
  const patch = await studio<{ image_id: string }>(request, bench, "/operations/import", {
    slot_id: slot.slot_id, kind: "crop", output_asset_sha: patchSha, params: { rect: [40, 30, 64, 64] },
    inputs: [{ asset_sha: originalSha, image_id: base.id, role: "裁切来源" }],
  });

  await login(page, bench);
  const openImage = (image: Output) => page.goto(`${bench.studio}/slots/${slot.slot_id}?image=${image.id}`);
  await openImage(upscaled.images[0]);
  const low = await fft(page);
  await openImage(base);
  const high = await fft(page);
  expect(high - low).toBeGreaterThanOrEqual(10);

  const drawer = page.getByRole("complementary", { name: "配方与批注抽屉" });
  const download = page.waitForEvent("download");
  await page.getByTestId("work-canvas").getByRole("link", { name: "导出含元数据 PNG" }).click();
  const exported = await download;
  await exported.saveAs(file("exported"));
  expect(pngText(file("exported"))).toMatchObject({
    imagegen_studio_image_id: base.id, imagegen_studio_revision_id: original.revision_id,
    imagegen_studio_prompt: prompt, imagegen_studio_source_revisions: JSON.stringify([original.revision_id]),
  });

  await drawer.getByLabel("拖入修图或选择文件").setInputFiles(file("merged"));
  await drawer.getByLabel("操作类型").selectOption("composite");
  await drawer.getByText("其他输入成图", { exact: true }).click();
  await drawer.getByRole("checkbox", { name: new RegExp(patch.image_id.slice(0, 8)) }).check();
  await drawer.getByLabel("输入角色", { exact: true }).fill("修补块");
  await drawer.getByRole("button", { name: "添加输入资产" }).click();
  const mask = drawer.getByRole("group", { name: "输入资产" });
  await mask.getByLabel("输入角色").fill("遮罩");
  await mask.getByLabel("或选择输入文件").setInputFiles(file("mask"));
  await drawer.getByLabel("同时设为版位定稿").check();
  await drawer.getByRole("button", { name: "上传并登记" }).click();
  await expect(page.getByText("衍生图已登记", { exact: true })).toBeVisible();
  await expect(page.getByTestId("work-canvas").getByText("定稿", { exact: true })).toBeVisible();
  const inputs = drawer.locator(".lineage-inputs").first().locator(":scope > li");
  await expect(inputs).toHaveCount(3);
  await expect(inputs.nth(0)).toContainText("底图");
  await expect(inputs.nth(1)).toContainText("修补块");
  await expect(inputs.nth(1)).toContainText("裁切来源");
  await expect(inputs.nth(2)).toContainText("遮罩");
  await expect(inputs.nth(0).getByRole("region", { name: "原始配方" })).toContainText(prompt);
  await expect(inputs.nth(1).getByRole("region", { name: "原始配方" })).toContainText(prompt);
  await checkWidth(page);
  await page.setViewportSize({ width: 390, height: 844 });
  await expect(drawer.getByText("遮罩", { exact: true })).toBeVisible();
  await checkWidth(page);
});
