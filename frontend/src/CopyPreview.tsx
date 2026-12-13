import { useEffect, useRef, useState } from "react";
import { assetUrl } from "./api";
import { Icon } from "./icons";

export const previewCopyEdge = 960;

// Encode only the bitmap. Do not copy the original URL, metadata, overlays or prompt.
async function previewPng(sha: string) {
  const image = new Image();
  image.src = assetUrl(sha, "thumb?size=medium");
  await image.decode();
  const canvas = document.createElement("canvas");
  const scale = Math.min(1, previewCopyEdge / Math.max(image.naturalWidth, image.naturalHeight));
  canvas.width = Math.max(1, Math.round(image.naturalWidth * scale));
  canvas.height = Math.max(1, Math.round(image.naturalHeight * scale));
  const context = canvas.getContext("2d");
  if (!context) throw new Error("无法读取图像");
  context.imageSmoothingQuality = "high";
  context.drawImage(image, 0, 0, canvas.width, canvas.height);
  return new Promise<Blob>((resolve, reject) => canvas.toBlob((blob) =>
    blob ? resolve(blob) : reject(new Error("编码失败")), "image/png"));
}

// A same-origin image document lets Chromium on LAN HTTP put real pixel data
// on the clipboard. Prepare it before the click to retain user activation.
// Keep it alive for the preview's lifetime so Chromium can finish the copy.
function PreparedImage({ sha, side }: { sha: string; side?: string }) {
  const [state, setState] = useState<"loading" | "ready" | "busy" | "ok" | "error" | "unavailable">("loading");
  const [image, setImage] = useState<{ blob: Blob; url: string }>();
  const frame = useRef<HTMLIFrameElement>(null);
  const nativeWrite = !!navigator.clipboard?.write && typeof ClipboardItem !== "undefined";
  useEffect(() => {
    let disposed = false, url = "";
    void previewPng(sha).then((blob) => {
      if (disposed) return;
      url = URL.createObjectURL(blob);
      setImage({ blob, url });
      if (nativeWrite) setState("ready");
    }).catch(() => { if (!disposed) setState("unavailable"); });
    const timeout = window.setTimeout(() => setState((old) => old === "loading" ? "unavailable" : old), 10000);
    return () => { disposed = true; window.clearTimeout(timeout); if (url) URL.revokeObjectURL(url); };
  }, [sha, nativeWrite]);
  useEffect(() => {
    if (state !== "ok" && state !== "error") return;
    const timer = window.setTimeout(() => setState("ready"), state === "ok" ? 1800 : 4500);
    return () => window.clearTimeout(timer);
  }, [state]);

  async function copy(button: HTMLButtonElement) {
    if (!image || state === "busy") return;
    setState("busy");
    try {
      if (nativeWrite) {
        await navigator.clipboard.write([new ClipboardItem({ "image/png": image.blob })]);
      } else {
        const doc = frame.current?.contentDocument;
        if (!doc || doc.contentType !== "image/png" || !doc.images[0]?.naturalWidth) {
          throw new Error("图片没有准备好");
        }
        frame.current?.contentWindow?.focus();
        doc.getSelection()?.removeAllRanges();
        if (!doc.execCommand("copy")) throw new Error("剪贴板不可用");
      }
      setState("ok");
    } catch {
      setState("error");
    } finally {
      if (button.isConnected) button.focus({ preventScroll: true });
    }
  }
  const label = side ? `复制 ${side} 压缩图` : "复制压缩图";
  return <>
    <button type="button" className="copy-preview" aria-label={label}
      disabled={state === "loading" || state === "unavailable"} aria-busy={state === "busy"}
      title={`复制无批注预览图，长边不超过 ${previewCopyEdge} 像素，保留透明背景`} onClick={(event) => void copy(event.currentTarget)}>
      <Icon name={state === "ok" ? "check" : "copy"} />
      <span aria-live="polite">{{ loading: label, ready: label, busy: "正在复制", ok: "已复制",
        error: "复制受限，请下载", unavailable: "压缩图不可用" }[state]}</span>
    </button>
    {image && !nativeWrite && <iframe className="clipboard-image" ref={frame} src={image.url}
      tabIndex={-1} aria-hidden="true" title="图片剪贴板" onLoad={() => {
        const img = frame.current?.contentDocument?.images[0];
        if (img) void img.decode().then(() => setState("ready"), () => setState("unavailable"));
      }} />}
  </>;
}

export function CopyPreview({ sha, side }: { sha: string; side?: string }) {
  return <PreparedImage key={sha} sha={sha} side={side} />;
}
