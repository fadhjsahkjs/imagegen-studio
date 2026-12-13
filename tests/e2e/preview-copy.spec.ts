import { chromium, expect } from "@playwright/test";
import { addAsset, checkWidth, studio, test, userToken } from "./fixture";

test("局域网预览点击复制后能粘贴缩小的透明 PNG", async ({ request, bench }) => {
  // Use Chromium Headless Shell's isolated clipboard, not a user's desktop clipboard.
  const browser = await chromium.launch({ headless: true });
  try {
    const page = await browser.newPage({ viewport: { width: 420, height: 770 } });
    const bytes = await page.evaluate(() => {
      const canvas = document.createElement("canvas");
      canvas.width = 1920; canvas.height = 960;
      const ctx = canvas.getContext("2d")!;
      ctx.fillStyle = "red";
      ctx.fillRect(480, 240, 960, 480);
      return canvas.toDataURL().split(",")[1];
    });
    const sha = await addAsset(request, bench, Buffer.from(bytes, "base64"), "image/png");
    const { slot_id } = await studio<{ slot_id: string }>(request, bench, "/slots/ensure", { project: "复制", name: "图" });
    const { image_id } = await studio<{ image_id: string }>(request, bench, "/operations/import",
      { slot_id, output_asset_sha: sha, inputs: [], kind: "素材" });
    const { id } = await studio<{ id: string }>(request, bench, "/review-sets", {
      slot_id, items: [{ image_id }], author: "Gemini", agent_model: "对话模型", question: "核对透明背景",
    });
    // This synthetic HTTP origin has no Clipboard API. Requests stay on the local fixture.
    await page.route("http://studio.test/**", async (route) => {
      const url = new URL(route.request().url());
      const response = await request.get(bench.studio + url.pathname + url.search, {
        headers: { Authorization: "Bearer " + userToken },
      });
      await route.fulfill({ response });
    });
    await page.goto("http://studio.test/review-sets/" + id);
    expect(await page.evaluate(() => window.isSecureContext)).toBeFalsy();
    await expect(page.getByText("Gemini · 对话模型")).toBeVisible();
    await page.getByRole("img", { name: "候选图 1" }).click();
    const dialog = page.locator("dialog.viewer[open]");
    const button = dialog.getByRole("button", { name: "复制压缩图" });
    await button.click();
    await expect(button).toHaveText("已复制");
    await checkWidth(page);
    await dialog.evaluate((element) => {
      const target = document.createElement("div");
      target.contentEditable = "true";
      target.addEventListener("paste", async (event) => {
        event.preventDefault();
        const file = event.clipboardData?.files[0];
        if (!file) { target.textContent = "missing"; return; }
        const bitmap = await createImageBitmap(file);
        const canvas = document.createElement("canvas");
        canvas.width = bitmap.width; canvas.height = bitmap.height;
        const ctx = canvas.getContext("2d")!;
        ctx.drawImage(bitmap, 0, 0);
        target.textContent = [file.type, bitmap.width, bitmap.height,
          ctx.getImageData(0, 0, 1, 1).data[3], ctx.getImageData(bitmap.width / 2, bitmap.height / 2, 1, 1).data[3]].join(",");
        bitmap.close();
      });
      element.append(target);
      target.focus();
    });
    await page.keyboard.press("Control+v");
    await expect(dialog.locator("[contenteditable]")).toHaveText("image/png,960,480,0,255");
    await expect(dialog.getByRole("link", { name: "下载原图" })).toHaveAttribute("href", new RegExp(sha + "/content$"));
    await dialog.getByRole("button", { name: "关闭" }).click();
    await expect(page.locator(".clipboard-image")).toHaveCount(0);
  } finally {
    await browser.close();
  }
});
