import { expect } from "@playwright/test";
import { readFileSync } from "node:fs";
import { join } from "node:path";
import { addAsset, checkWidth, login, studio, test, userToken } from "./fixture";

type Output = { id: string; asset_sha: string };
type Run = { id: string; status: string; images: Output[] };
type Resolved = { id: string; url: string; kind: string; slot_id?: string };

test("暗房与美术馆主题、参考图联动、候选交互和双视口", async ({ page, request, bench }) => {
  const { slot_id, branch_id } = await studio<{ slot_id: string; branch_id: string }>(request, bench, "/slots/ensure",
    { project: "露娜壁纸", subject: "月夜", direction: "人像", name: "掀头纱" });
  const [anchor, pose, first, second] = await Promise.all(["locked-anchor.png", "hand-pose.png", "c2.png", "c3.png"].map((name) =>
    addAsset(request, bench, readFileSync(join("fixtures", "seeds", "luna_veil_sample", "images", name)), "image/png")));
  const prompt = "按参考图1保留眼神，按参考图 2抬手。第一张只锁定脸型，参考图3用于光照。";
  const refs = [{ asset_sha: anchor, role: "脸型", instruction: "保留眼神" }, { asset_sha: pose, role: "姿势", instruction: "参考手腕" }];
  expect((await request.post(`${bench.gateway}/__fake/scenario`, {
    data: { queue: ["disconnect_after_receive"] },
  })).ok()).toBeTruthy();
  const run = await studio<Run>(request, bench, "/submissions", {
    branch_id, prompt, refs, intent: "核对头纱和手部", change_note: "减薄头纱",
    literal: { endpoint: "/v1/images/edits", encoding: "multipart", parts: [
      { name: "model", value: "月夜渠道" }, { name: "prompt", value: prompt },
      { name: "n", value: "2" }, { name: "size", value: "2048x1152" },
      ...refs.map((item, index) => ({ name: "image[]", asset_sha: item.asset_sha, mime: "image/png", filename: `ref-${index}.png` })),
    ] },
  });
  expect((await studio<Run>(request, bench, `/runs/${run.id}/wait?timeout=5`)).status).toBe("unknown");
  await studio<Run>(request, bench, `/runs/${run.id}/reconcile`, { asset_sha: first, ordinal: 0 });
  const completed = await studio<Run>(request, bench, `/runs/${run.id}/reconcile`, { asset_sha: second, ordinal: 1, mark_complete: true });
  expect(completed.status).toBe("succeeded");
  await Promise.all(completed.images.map((image, index) => studio(request, bench, "/annotations", {
    image_id: image.id, kind: "rect", rect: { x: 32, y: 32, w: 64, h: 64 }, text: `位置 ${index + 1}`,
  }, userToken)));
  const review = await studio<{ id: string }>(request, bench, "/review-sets", {
    slot_id, question: "哪一张更适合定稿？", items: completed.images.map((image) => ({ image_id: image.id })),
  });

  await login(page, bench);
  const theme = page.locator("html");
  const toggle = page.getByRole("button", { name: "切换明暗主题" });
  await expect(theme).toHaveAttribute("data-theme", "dark");
  await expect(theme).toHaveCSS("background-color", "rgb(17, 19, 23)");
  await toggle.click();
  await expect(theme).toHaveCSS("background-color", "rgb(244, 243, 239)");
  await page.reload();
  await expect(page.getByRole("heading", { name: "收件箱", exact: true })).toBeVisible();
  await expect(theme).toHaveAttribute("data-theme", "light");
  await expect(page.getByRole("article").filter({ hasText: "哪一张更适合定稿？" }).locator(".cover img")).toHaveCount(2);
  await checkWidth(page);
  await toggle.click();

  const jump = page.getByPlaceholder("#短ID 跳转");
  await jump.fill("abcdef");
  await jump.press("?");
  await expect(page.getByRole("dialog", { name: "快捷键" })).toBeHidden();
  await jump.blur();
  await page.keyboard.press("?");
  const help = page.getByRole("dialog", { name: "快捷键" });
  await expect(help.getByText("入围 / 淘汰 / 定稿")).toBeVisible();
  await page.keyboard.press("Escape");
  await expect(help).toBeHidden();

  await jump.fill(` # ${slot_id.slice(0, 8).toUpperCase()} `);
  await jump.press("Enter");
  await expect(page).toHaveURL(`${bench.studio}/slots/${slot_id}`);
  const canvas = page.getByTestId("work-canvas");
  const drawer = page.getByRole("complementary", { name: "配方与批注抽屉" });
  await expect(canvas.getByRole("heading", { name: "#1 候选图" })).toBeVisible();
  await expect(drawer).toBeHidden();
  expect((await canvas.boundingBox())!.width).toBeGreaterThanOrEqual(1366 * .7);
  const picked = canvas.locator(".work-card.chosen");
  const other = canvas.locator(".work-card:not(.chosen)");
  await expect(other.locator(".work-card-actions")).toBeHidden();
  const filmImages = canvas.locator(".film-images img");
  await filmImages.nth(1).click();
  await expect(picked.locator(".work-thumb img")).toHaveAttribute("src", new RegExp(second));
  await filmImages.first().click();
  await expect(picked.locator(".work-thumb img")).toHaveAttribute("src", new RegExp(first));
  await other.hover();
  await expect(other.getByRole("button", { name: "精审", exact: true })).toBeVisible();
  await page.mouse.move(2, 2);
  await expect(picked.getByTitle("请求尺寸与实际成图尺寸不一致")).toBeVisible();
  await expect(picked.getByText("1 条批注", { exact: true })).toBeVisible();
  const meta = (await picked.locator(".work-card-meta").boundingBox())!;
  const actions = (await picked.locator(".work-card-actions").boundingBox())!;
  expect(meta.height).toBeGreaterThan(29);
  expect(actions.y + actions.height).toBeLessThanOrEqual(meta.y + 1);
  const reviewAction = picked.getByRole("button", { name: "入围(P)", exact: true });
  await expect(reviewAction).toHaveCSS("background-color", "rgba(0, 0, 0, 0)");
  await page.keyboard.press("p");
  const shortlisted = picked.getByText("入围", { exact: true });
  await expect(shortlisted).toHaveCSS("color", "rgb(94, 194, 130)");
  await page.keyboard.press("f");
  const final = picked.getByText("定稿", { exact: true });
  await expect(final).toHaveCSS("background-color", "rgb(47, 37, 18)");
  await expect(final).toHaveCSS("color", "rgb(229, 181, 79)");
  await expect(canvas.locator(".film-final")).toHaveCSS("border-top-color", "rgb(229, 181, 79)");
  await checkWidth(page);

  await page.keyboard.press("]");
  await expect(drawer).toBeVisible();
  const one = drawer.locator("mark[data-reference='1']");
  const two = drawer.locator("mark[data-reference='2']");
  const refTwo = drawer.locator(".recipe-refs [data-reference='2']");
  await expect(one).toHaveCount(2);
  await expect(one.first()).toHaveCSS("background-color", "rgb(45, 36, 64)");
  await expect(two).toHaveCSS("background-color", "rgb(27, 45, 72)");
  await expect(drawer.getByTitle("缺少参考图 3")).toHaveCSS("color", "rgb(224, 108, 101)");
  await two.hover();
  await expect(refTwo).toHaveAttribute("data-linked", "true");
  await expect(refTwo).toHaveCSS("border-top-color", "rgb(147, 191, 255)");
  await drawer.locator(".recipe-refs [data-reference='1']").hover();
  await expect(one.first()).toHaveAttribute("data-linked", "true");
  await expect(refTwo).toHaveAttribute("data-linked", "false");
  await checkWidth(page);

  await page.keyboard.press("]");
  await page.keyboard.press("Enter");
  const current = canvas.getByRole("img", { name: "当前成图" });
  const picker = canvas.getByRole("combobox", { name: "当前图片" });
  await picker.selectOption(completed.images[1].id);
  await expect(current).toHaveAttribute("src", new RegExp(second));
  await picker.selectOption(completed.images[0].id);
  await expect(current).toHaveAttribute("src", new RegExp(first));
  await current.evaluate((img) => img.addEventListener("contextmenu", (event) => {
    img.setAttribute("data-native-menu", String(!event.defaultPrevented));
  }));
  await current.click({ button: "right" });
  await expect(current).toHaveAttribute("data-native-menu", "true");
  await canvas.getByRole("button", { name: "右键复制原图" }).click();
  const dialog = page.getByRole("dialog", { name: "无批注原图" });
  await expect(dialog.getByRole("img")).toHaveAttribute("src", new RegExp(first + "/content$"));
  await expect.poll(() => dialog.getByRole("img").evaluate((img: HTMLImageElement) => img.naturalWidth)).toBeGreaterThan(0);
  await dialog.getByRole("button", { name: "关闭" }).click();
  await canvas.getByRole("button", { name: "1:1 原像素精审" }).click();
  const marker = canvas.locator(".original-markers").getByTestId("annotation-rect");
  await expect(marker.getByRole("button", { name: /位置 1/ })).toBeVisible();
  await canvas.locator(".original-viewer").click({ button: "right" });
  await expect(dialog).toBeVisible();
  await page.keyboard.press("Escape");
  await expect(dialog).toBeHidden();
  const zoomedWidth = 64 * 1.4;
  await canvas.getByRole("button", { name: "放大原图" }).click();
  await expect.poll(async () => (await marker.boundingBox())!.width).toBeCloseTo(zoomedWidth, 0);
  await page.keyboard.press("ArrowRight");
  await expect(marker.getByRole("button", { name: /位置 2/ })).toBeVisible();
  await expect.poll(async () => (await marker.boundingBox())!.width).toBeCloseTo(zoomedWidth, 0);
  await page.getByRole("button", { name: "网格", exact: true }).click();
  await page.keyboard.press("]");

  await page.setViewportSize({ width: 390, height: 844 });
  await checkWidth(page);
  await expect(other.getByRole("button", { name: "精审", exact: true })).toBeVisible();
  await toggle.click();
  await expect(canvas.locator(".work-card .final-mark")).toHaveCSS("color", "rgb(133, 85, 9)");
  await checkWidth(page);
  await jump.fill(completed.images[1].id.slice(0, 8));
  await jump.press("Enter");
  await expect(page).toHaveURL(`${bench.studio}/slots/${slot_id}?image=${completed.images[1].id}`);
  await expect(canvas.getByRole("img", { name: "当前成图" })).toBeVisible();
  await checkWidth(page);

  await jump.fill(review.id);
  await jump.press("Enter");
  await expect(page).toHaveURL(`${bench.studio}/review-sets/${review.id}`);
  await checkWidth(page);
  await page.getByRole("link", { name: "并排对比这两张" }).click();
  await expect(canvas.getByRole("img", { name: "对比 A" })).toHaveAttribute("src", new RegExp(first));
  await expect(canvas.getByRole("img", { name: "对比 B" })).toHaveAttribute("src", new RegExp(second));
  await canvas.getByRole("button", { name: "同尺度锚点对齐" }).click();
  await expect(canvas.getByText(/未匹配尺度/)).toBeVisible();
  await page.goBack();
  await page.getByRole("link", { name: "精审第 2 张" }).click();
  await expect(current).toHaveAttribute("src", new RegExp(second));
  const uuid = run.id.replace(/^(.{8})(.{4})(.{4})(.{4})/, "$1-$2-$3-$4-");
  const result = await studio<Resolved>(request, bench, `/resolve?q=${uuid}`, undefined, userToken);
  expect(result).toMatchObject({ id: run.id, kind: "run", slot_id, url: `/runs/${run.id}` });

  await page.getByRole("link", { name: "队列", exact: true }).click();
  await expect(page.getByText("费用 由 CPA 记账 · 预留扩展位")).toBeVisible();
  await expect(page.getByRole("link", { name: /月夜渠道.*images\/edits/ })).toBeVisible();
  await checkWidth(page);
  await page.getByRole("link", { name: "版位", exact: true }).click();
  await page.getByRole("button", { name: "露娜壁纸", exact: true }).click();
  await page.getByText("小项目审批 · 已关闭", { exact: true }).click();
  await page.getByRole("checkbox", { name: "开启审批" }).check();
  await page.getByLabel("单批审批阈值").fill("3");
  await page.getByRole("button", { name: "保存小项目审批" }).click();
  await expect(page.getByText("小项目审批 · 已开启 · 单批阈值 3 张", { exact: true })).toBeVisible();
  await checkWidth(page);
});

test("短 ID 快跳鉴权、无匹配与前缀歧义", async ({ page, request, bench }) => {
  const shas = await Promise.all([3064, 4524].map((number) => addAsset(request, bench,
    Buffer.from(`<p>resolve fixture ${number}</p>`), "text/html")));
  const endpoint = `${bench.studio}/api/v1/resolve`;
  const headers = { Authorization: `Bearer ${userToken}` };
  expect(shas.map((sha) => sha.slice(0, 6))).toEqual(["226dd4", "226dd4"]);
  expect((await request.get(`${endpoint}?q=226dd4`)).status()).toBe(401);
  expect((await request.get(`${endpoint}?q=226dd`, { headers })).status()).toBe(422);
  const missing = "f".repeat(64);
  expect((await request.get(`${endpoint}?q=${missing}`, { headers })).status()).toBe(404);
  const conflict = await request.get(`${endpoint}?q=226dd4`, { headers });
  expect(conflict.status()).toBe(409);
  const body = await conflict.json();
  expect(body.error.details.candidates).toEqual(shas.toSorted().map((id) => ({ kind: "asset", id, url: `/assets/${id}` })));

  await login(page, bench);
  const jump = page.getByPlaceholder("#短ID 跳转");
  await jump.fill(missing);
  await jump.press("Enter");
  await expect(page.getByRole("alert")).toContainText("找不到");
  await jump.fill("226dd4");
  await jump.press("Enter");
  await expect(page.getByRole("alert")).toContainText("对应多条记录");
  await page.getByRole("button", { name: `资产 ${shas[0].slice(0, 12)}` }).click();
  await expect(page).toHaveURL(`${bench.studio}/assets/${shas[0]}`);
  await expect(page.getByRole("complementary", { name: "资产详情" })).toBeVisible();
});
