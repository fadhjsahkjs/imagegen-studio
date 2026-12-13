import { expect, type APIRequestContext, type Page } from "@playwright/test";
import { readFileSync } from "node:fs";
import { join } from "node:path";
import { addAsset, checkWidth, login, studio, test, userToken, type Workbench } from "./fixture";

type Slot = { slot_id: string; branch_id: string };
type Output = { id: string; asset_sha: string; width: number; height: number; review_state: string; is_final: boolean };
type Run = { id: string; revision_id: string; status: string; images: Output[] };
type Note = { id: string; text: string; adopted_from: string | null; disposition: string | null;
  rect: { x: number; y: number; w: number; h: number } | null; point: { x: number; y: number } | null;
  w3c: { target: { selector: { value: string } } } };
type SlotDetail = { final_image_id: string | null; runs: Omit<Run, "images">[]; images: Output[] };
const sample = (file: string) => join("fixtures", "seeds", "luna_veil_sample", "images", file);

function recipe(slot: Slot, model: string, prompt: string, shas: string[] = []) {
  const fields = { model, prompt, n: 1 };
  const refs = shas.map((asset_sha, index) => ({ asset_sha, role: index ? "抬手" : "脸型", instruction: index ? "只对照姿势" : "脸部保持一致" }));
  const literal = shas.length ? { endpoint: "/v1/images/edits", encoding: "multipart", parts: [
    { name: "model", value: model }, { name: "prompt", value: prompt }, { name: "n", value: "1" },
    ...shas.map((asset_sha, index) => ({ name: "image[]", asset_sha, filename: `参考-${index}.png`, mime: "image/png" })),
  ] } : { endpoint: "/v1/images/generations", encoding: "json", body: fields };
  return { branch_id: slot.branch_id, prompt, intent: "核对人物形态", change_note: model, refs, literal };
}

async function getSlot(request: APIRequestContext, bench: Workbench) {
  return studio<Slot>(request, bench, "/slots/ensure", { project: "露娜壁纸", name: "掀头纱", subject: "壁纸", direction: "抬手" });
}

test("多模型改稿冲突后，保留草稿和来源在原分支继续", async ({ page, request, bench }) => {
  const slot = await getSlot(request, bench);
  const original = await submit(request, bench, recipe(slot, "同渠道", "原稿"));
  await openWorkbench(page, bench);
  await page.getByRole("button", { name: "配方与批注", exact: true }).click();
  const drawer = page.getByRole("complementary", { name: "配方与批注抽屉" });
  await drawer.getByRole("button", { name: "编辑配方" }).click();
  const prompt = drawer.getByRole("textbox", { name: "提示词", exact: true });
  await prompt.fill("保留暖色");
  const other = await submit(request, bench, recipe(slot, "同渠道", "另一个会话提交"));
  const send = drawer.getByRole("button", { name: "直接发" });
  await send.click();
  await expect(send).toBeDisabled();
  await drawer.getByText(/查看新修订 #2/).click();
  await expect(drawer.getByText("另一个会话提交")).toBeVisible();
  await drawer.getByRole("button", { name: "保留草稿并继续当前分支" }).click();
  await expect(prompt).toHaveValue("保留暖色");
  const readSlot = () => studio<{ runs: Run[]; branches: { id: string; revisions:
    { prompt: string; id: string; parent_id: string }[] }[] }>(request, bench, "/slots/" + slot.slot_id);
  expect((await readSlot()).runs).toHaveLength(2);
  await send.click();
  await expect(page.getByRole("heading", { name: "#3 候选图" })).toBeVisible();
  const result = await readSlot();
  expect(result.runs).toHaveLength(3);
  expect(result.branches).toHaveLength(1);
  expect(result.branches[0].id).toBe(slot.branch_id);
  expect(result.branches[0].revisions[0]).toMatchObject({ prompt: "保留暖色", parent_id: original.revision_id });
  expect(result.branches[0].revisions[1].id).toBe(other.revision_id);
});

test("分支改名和归档可恢复，历史图片可精审", async ({ page, request, bench }) => {
  const slot = await getSlot(request, bench);
  const bid = (await studio<{ id: string }>(request, bench, `/slots/${slot.slot_id}/branches/ensure`, { name: "探索" })).id;
  const run = await submit(request, bench, recipe({ ...slot, branch_id: bid }, "测试", "月色"));
  const loose = await addAsset(request, bench, readFileSync(sample("a2.png")), "image/png");
  await studio(request, bench, "/operations/import", { slot_id: slot.slot_id, output_asset_sha: loose,
    kind: "独立导入", inputs: [] });
  await login(page, bench);
  const url = `${bench.studio}/slots/${slot.slot_id}?image=${run.images[0].id}`;
  await page.goto(url);
  const select = page.getByRole("combobox", { name: "分支", exact: true });
  await expect(select).toHaveValue(bid);
  await expect(page.getByRole("combobox", { name: "当前图片" })).toHaveCount(0);
  await page.getByRole("button", { name: /版位独立图/ }).click();
  await expect(page.getByAltText("当前成图")).toHaveAttribute("src", new RegExp(loose));
  await page.getByRole("button", { name: "返回分支" }).click();
  await expect(page.locator(".work-thumb img")).toHaveCount(1);
  await expect(page.locator(".work-thumb img")).toHaveAttribute("src", new RegExp(run.images[0].asset_sha));
  const manage = page.getByRole("button", { name: "管理分支" });
  await manage.click();
  await expect(page.getByLabel("分支名 main")).toBeDisabled();
  await page.getByLabel("分支名 探索").fill("claude");
  await page.getByRole("button", { name: "改名", exact: true }).click();
  await expect(page.getByLabel("分支名 claude")).toBeVisible();
  await page.getByRole("button", { name: "归档", exact: true }).click();
  await expect(select).toHaveValue(slot.branch_id);
  await expect(select.locator("option")).toHaveCount(1);
  await page.reload();
  await expect(page.getByText(/正在查看已归档分支/)).toBeVisible();
  await expect(page.getByRole("img", { name: "当前成图" })).toBeVisible();
  await manage.click();
  await page.setViewportSize({ width: 390, height: 844 });
  await checkWidth(page);
  await page.getByRole("button", { name: "恢复", exact: true }).click();
  await expect(page.getByText(/已恢复「claude」/)).toBeVisible();
  await expect(select).toHaveValue(bid);
  await expect(select.locator("option")).toHaveCount(2);
});

async function submit(request: APIRequestContext, bench: Workbench, data: unknown, revisionId?: string) {
  const run = await studio<Run>(request, bench, revisionId ? "/runs" : "/submissions",
    revisionId ? { revision_id: revisionId, literal: data } : data);
  return studio<Run>(request, bench, `/runs/${run.id}/wait?timeout=5`);
}

async function openWorkbench(page: Page, bench: Workbench) {
  await login(page, bench);
  await page.getByRole("link", { name: "版位", exact: true }).click();
  await expect(page.getByRole("link", { name: /掀头纱.*次运行/ })).toBeVisible();
  await page.getByRole("link", { name: /掀头纱.*次运行/ }).click();
}

test("工作台空间、胶片带、P/X/F 和原像素区域批注持久化", async ({ page, request, bench }) => {
  const slot = await getSlot(request, bench);
  const first = await submit(request, bench, recipe(slot, "第一轮", "头纱贴近肩部。"));
  expect(first.status).toBe("succeeded");
  const scenario = await request.post(bench.gateway + "/__fake/scenario", { data: { queue: ["disconnect_after_receive"] } });
  expect(scenario.ok(), await scenario.text()).toBeTruthy();
  const second = await submit(request, bench, recipe(slot, "第二轮", "头纱抬高，眼神保持。"));
  expect(second.status).toBe("unknown");
  const sha = await addAsset(request, bench, readFileSync(sample("a2.png")), "image/png");
  const recovered = await studio<Run>(request, bench, `/runs/${second.id}/reconcile`, { asset_sha: sha, mark_complete: true });
  expect(recovered.status).toBe("succeeded");
  const imageId = recovered.images[0].id;
  const image = await studio<Output>(request, bench, `/images/${imageId}`);
  expect(image.width).toBeGreaterThan(20);

  await openWorkbench(page, bench);
  const drawer = page.getByRole("complementary", { name: "配方与批注抽屉" });
  const canvas = page.getByTestId("work-canvas");
  await expect(drawer).toBeHidden();
  expect((await canvas.boundingBox())!.width / page.viewportSize()!.width).toBeGreaterThanOrEqual(0.7);
  const filmstrip = page.getByLabel("修订胶片带");
  await filmstrip.getByRole("button", { name: /#1/ }).click();
  await expect(canvas.getByRole("heading", { name: "#1 候选图" })).toBeVisible();
  await filmstrip.getByRole("button", { name: /#2/ }).click();
  await expect(canvas.getByRole("heading", { name: "#2 候选图" })).toBeVisible();
  await canvas.getByRole("button", { name: "候选图 1", exact: true }).click();
  await page.getByRole("button", { name: "配方与批注", exact: true }).click();
  await expect(drawer).toBeVisible();
  await drawer.getByRole("button", { name: "收起抽屉" }).click();
  await expect(canvas.getByRole("button", { name: "候选图 1", exact: true })).toHaveAttribute("aria-pressed", "true");
  await page.getByRole("button", { name: "审批设置" }).click();
  const threshold = page.getByLabel("单批审批阈值");
  await threshold.focus();
  await page.keyboard.press("p"); await page.keyboard.press("x"); await page.keyboard.press("f");
  const untouched = await studio<SlotDetail>(request, bench, `/slots/${slot.slot_id}`);
  expect(untouched.final_image_id).toBeNull();
  expect(untouched.images.find((item) => item.id === imageId)?.review_state).toBe("unreviewed");
  await page.getByRole("button", { name: "保存审批设置" }).click();
  await expect(threshold).toBeHidden();
  await page.keyboard.press("p");
  await expect(canvas.getByText("入围", { exact: true })).toBeVisible();
  await page.keyboard.press("x");
  await expect(canvas.getByText("淘汰", { exact: true })).toBeVisible();
  await page.keyboard.press("p");
  await expect(canvas.getByText("入围", { exact: true })).toBeVisible();
  await page.keyboard.press("f");
  await expect(canvas.getByText("定稿", { exact: true })).toBeVisible();
  const detail = await studio<SlotDetail>(request, bench, `/slots/${slot.slot_id}`);
  expect(detail.final_image_id).toBe(imageId);
  expect(detail.images.find((item) => item.id === imageId)?.review_state).toBe("shortlisted");
  await canvas.getByRole("button", { name: "精审", exact: true }).click();
  const rendered = page.getByRole("img", { name: "当前成图", exact: true });
  await expect.poll(() => rendered.evaluate((element: HTMLImageElement) => element.naturalWidth)).toBe(image.width);
  await rendered.scrollIntoViewIfNeeded();
  let box = (await rendered.boundingBox())!;
  const observedNotes = () => studio<{ items: Note[] }>(request, bench, `/annotations?image_id=${imageId}`);
  await page.getByRole("button", { name: "框选批注", exact: true }).click();
  box = (await rendered.boundingBox())!;
  await page.mouse.move(box.x + box.width * .25, box.y + box.height * .2);
  await page.mouse.down();
  await page.mouse.move(box.x + box.width * .56, box.y + box.height * .48, { steps: 12 });
  await page.mouse.up();
  await page.getByRole("textbox", { name: "批注文字" }).fill("这里检查脸部轮廓");
  await page.getByRole("button", { name: "保存批注" }).click();
  await expect(page.getByTestId("annotation-rect")).toBeVisible();
  const rectangle = (await observedNotes()).items[0];
  expect(Math.abs(rectangle.rect!.x - image.width * .25)).toBeLessThanOrEqual(2);
  expect(Math.abs(rectangle.rect!.y - image.height * .2)).toBeLessThanOrEqual(2);
  expect(Math.abs(rectangle.rect!.w - image.width * .31)).toBeLessThanOrEqual(2);

  await page.getByRole("button", { name: "钉点批注" }).click();
  await rendered.scrollIntoViewIfNeeded();
  box = (await rendered.boundingBox())!;
  await page.mouse.click(box.x + box.width * .66, box.y + box.height * .58);
  await page.getByRole("textbox", { name: "批注文字" }).fill("这个位置检查发丝");
  await page.getByRole("button", { name: "保存批注" }).click();
  await expect(page.getByTestId("annotation-point")).toBeVisible();
  const point = (await observedNotes()).items[1];
  expect(Math.abs(point.point!.x - image.width * .66)).toBeLessThanOrEqual(2);
  expect(point.w3c.target.selector.value).toBe(`xywh=pixel:${point.point!.x},${point.point!.y},1,1`);
  const rectStyle = await page.getByTestId("annotation-rect").getAttribute("style");
  const pointStyle = await page.getByTestId("annotation-point").getAttribute("style");
  await page.reload();
  await expect(page.getByTestId("annotation-rect")).toHaveAttribute("style", rectStyle!);
  await expect(page.getByTestId("annotation-point")).toHaveAttribute("style", pointStyle!);
  await expect(page.getByRole("button", { name: /批注 1 这里检查脸部轮廓/ })).toBeVisible();
  await expect(page.getByRole("button", { name: /批注 2 这个位置检查发丝/ })).toBeVisible();
  expect((await observedNotes()).items).toEqual([rectangle, point]);

  const [adopted, ignored] = await Promise.all(["建议保留眼神", "建议减弱背景纹理"].map((text) =>
    studio<Note>(request, bench, "/annotations", { image_id: imageId, text, kind: "whole" })));
  await page.reload();
  await page.getByRole("button", { name: /批注 1 这里检查脸部轮廓/ }).click();
  await expect(page.getByTestId("annotation-rect")).toHaveClass(/highlight/);
  await drawer.locator(`article[data-annotation-id="${adopted.id}"]`).getByRole("button", { name: "采纳" }).click();
  await expect(drawer.locator(`article[data-adopted-from="${adopted.id}"]`)).toContainText("建议保留眼神");
  await drawer.locator(`article[data-annotation-id="${ignored.id}"]`).getByRole("button", { name: "忽略" }).click();
  await expect(drawer.locator(`article[data-annotation-id="${ignored.id}"]`)).toContainText("已忽略");
  await page.reload();
  await page.getByRole("button", { name: "配方与批注", exact: true }).click();
  await drawer.getByRole("tab", { name: "批注", exact: true }).click();
  await expect(drawer.locator(`article[data-annotation-id="${adopted.id}"]`)).toContainText("已采纳");
  await expect(drawer.locator(`article[data-adopted-from="${adopted.id}"]`)).toBeVisible();
  await expect(drawer.locator(`article[data-annotation-id="${ignored.id}"]`)).toContainText("已忽略");
  await checkWidth(page);
  await page.setViewportSize({ width: 390, height: 844 });
  await checkWidth(page);
  await drawer.getByRole("button", { name: "收起抽屉" }).click();
  await checkWidth(page);
});

test("中文配方直发与委托、渠道对比、拖入修图定稿和锁定锚点", async ({ page, request, bench }) => {
  const slot = await getSlot(request, bench);
  const shas = await Promise.all(["locked-anchor.png", "hand-pose.png"].map((name) =>
    addAsset(request, bench, readFileSync(sample(name)), "image/png")));
  const originalPrompt = "保留温柔微笑，背景使用暖光。";
  const revisedPrompt = "保留温柔微笑，背景使用冷光。";
  const first = await submit(request, bench, recipe(slot, "原渠道", originalPrompt, shas));
  const other = await submit(request, bench, recipe(slot, "对照渠道", originalPrompt, shas).literal, first.revision_id);
  expect(first.status).toBe("succeeded");
  expect(other.status).toBe("succeeded");
  await openWorkbench(page, bench);
  const drawer = page.getByRole("complementary", { name: "配方与批注抽屉" });
  const canvas = page.getByTestId("work-canvas");
  await page.getByRole("button", { name: "配方与批注", exact: true }).click();
  await drawer.getByLabel("配方运行").selectOption(first.id);
  await drawer.getByText("实发请求原文", { exact: true }).click();
  await expect(drawer.locator('[data-part="model"]')).toContainText("原渠道");
  await drawer.getByRole("button", { name: "编辑配方" }).click();
  await drawer.getByRole("textbox", { name: "提示词", exact: true }).fill(revisedPrompt);
  await drawer.getByLabel("改动说明", { exact: true }).fill("调整背景光");
  await expect(drawer.getByRole("button", { name: "直接发" })).toBeEnabled();
  await drawer.getByRole("button", { name: "直接发" }).click();
  await expect(page.getByRole("status").filter({ hasText: "修订已保存，运行已排队" })).toBeVisible();
  await expect(canvas.getByRole("heading", { name: "#2 候选图" })).toBeVisible();
  await expect(canvas.getByRole("button", { name: "候选图 1", exact: true })).toBeVisible();

  await drawer.getByRole("button", { name: "编辑配方" }).click();
  await drawer.getByRole("button", { name: "上移" }).nth(1).click();
  await expect(drawer.getByRole("button", { name: "直接发" })).toBeDisabled();
  await expect(drawer.getByText("参考图的内容、顺位或分工有改动，请交给 agent。", { exact: true })).toBeVisible();
  await drawer.getByLabel("给 agent 的问题").fill("将抬手参考提前");
  await drawer.getByRole("button", { name: "交给 agent" }).click();
  await expect(drawer.getByText("发图委托", { exact: true })).toBeVisible();
  const prior = await studio<SlotDetail>(request, bench, `/slots/${slot.slot_id}`);
  expect(prior.runs).toHaveLength(3);
  const second = prior.runs.find((run) => run.id !== first.id && run.id !== other.id)!;
  const secondRun = await studio<Run>(request, bench, `/runs/${second.id}`);

  await drawer.getByRole("button", { name: "收起抽屉" }).click();
  await page.getByLabel("修订胶片带").getByRole("button", { name: /#2/ }).click();
  await page.getByRole("button", { name: "对比", exact: true }).click();
  await expect(page.getByTestId("side-by-side")).toBeVisible();
  await expect(page.getByLabel("中文词级提示词差异").locator("del")).toContainText("暖光");
  await expect(page.getByLabel("中文词级提示词差异").locator("ins")).toContainText("冷光");
  await page.getByRole("button", { name: "查看原文", exact: true }).click();
  await expect(canvas.getByText(revisedPrompt, { exact: true })).toBeVisible();
  await page.getByRole("button", { name: "卷帘滑块" }).click();
  const slider = page.getByTestId("comparison-slider");
  await expect(slider).toBeVisible();
  await slider.focus();
  await page.keyboard.down("ArrowRight");
  try {
    await expect.poll(() => slider.evaluate((element) => Number((element as HTMLElement & { value: number }).value)))
      .toBeGreaterThan(50);
  } finally { await page.keyboard.up("ArrowRight"); }
  await page.getByRole("combobox", { name: "运行 A", exact: true }).selectOption(first.id);
  await page.getByRole("combobox", { name: "运行 B", exact: true }).selectOption(other.id);
  await expect(page.getByText("模型　原渠道 → 对照渠道", { exact: true })).toBeVisible();
  await expect(page.getByText("提示词无改动", { exact: true })).toBeVisible();
  await checkWidth(page);

  await page.getByRole("button", { name: "精审", exact: true }).click();
  await page.getByRole("button", { name: "配方与批注", exact: true }).click();
  await drawer.getByRole("tab", { name: "衍生谱系" }).click();
  const final = drawer.getByRole("checkbox", { name: "同时设为版位定稿" });
  await expect(final).not.toBeChecked();
  const file = readFileSync(sample("c1.png"));
  const transfer = await page.evaluateHandle((bytes) => {
    const data = new DataTransfer();
    data.items.add(new File([new Uint8Array(bytes)], "修图.png", { type: "image/png" }));
    return data;
  }, [...file]);
  await drawer.getByText("拖入修图或选择文件", { exact: true }).dispatchEvent("drop", { dataTransfer: transfer });
  await transfer.dispose();
  await expect(drawer.getByText("已选择 修图.png", { exact: true })).toBeVisible();
  await drawer.getByLabel("工具", { exact: true }).fill("Upscayl");
  await drawer.getByLabel("模型", { exact: true }).fill("digital-art-4x");
  await final.check();
  await drawer.getByRole("button", { name: "上传并登记" }).click();
  await expect(drawer.getByText("Upscayl · digital-art-4x", { exact: true })).toBeVisible();
  await expect(drawer.getByRole("region", { name: "原始配方" }).getByText(revisedPrompt, { exact: true })).toBeVisible();
  await expect(canvas.getByText("定稿", { exact: true })).toBeVisible();
  const now = await studio<SlotDetail>(request, bench, `/slots/${slot.slot_id}`);
  expect(now.final_image_id).not.toBe(secondRun.images[0].id);
  const lineage = await studio<{ inputs: { lineage: { run: Run } }[] }>(request, bench, `/images/${now.final_image_id}/lineage`);
  expect(lineage.inputs[0].lineage.run.id).toBe(second.id);
  expect(now.images.some((item) => item.id === now.final_image_id && item.is_final)).toBe(true);
  await canvas.getByRole("button", { name: "标为锁定锚点" }).click();
  await expect(canvas.getByText("锁定锚点", { exact: true })).toBeVisible();
  const sha = now.images.find((item) => item.id === now.final_image_id)!.asset_sha;
  const metadata = await studio<{ tags: string[] }>(request, bench, `/assets/${sha}`, undefined, userToken);
  expect(metadata.tags).toContain("锁定锚点");
  await canvas.getByRole("button", { name: "请 agent 看看" }).click();
  await canvas.getByRole("textbox", { name: "审图问题" }).fill("请核对超分后的手部细节");
  await canvas.getByRole("checkbox", { name: "盲审" }).check();
  await canvas.getByRole("button", { name: "创建审图待办" }).click();
  await expect(page.getByRole("status").filter({ hasText: "审图待办已创建" })).toBeVisible();
  const tasks = await studio<{ items: { type: string; blind: boolean; selected_image_ids: string[] }[] }>(request, bench,
    `/requests?slot_id=${slot.slot_id}&status=open`);
  expect(tasks.items.find((item) => item.type === "review")).toMatchObject({ blind: true, selected_image_ids: [now.final_image_id] });
  await page.setViewportSize({ width: 390, height: 844 });
  await checkWidth(page);
  await drawer.getByRole("button", { name: "收起抽屉" }).click();
  await checkWidth(page);
});
