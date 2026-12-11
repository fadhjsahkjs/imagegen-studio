import { useEffect, useRef, useState, type MouseEvent, type RefObject } from "react";
import { createImageAnnotator, type ImageAnnotator, type Rectangle } from "@annotorious/annotorious";
import "@annotorious/annotorious/annotorious.css";
import { assetUrl, type Annotation, type Point, type Rect, type WorkImage } from "../api";
import { authorTone } from "../ui";

export type Region = { kind: "point"; point: Point } | { kind: "rect"; rect: Rect };
export type Mode = "whole" | Region["kind"];
export type PixelViewport = { x: number; y: number; zoom: number };

type Surface = {
  image: Pick<WorkImage, "asset_sha" | "width" | "height">;
  mode: Mode; annotations?: Annotation[]; pending?: Region; highlight?: string;
  onRegion: (region: Region) => void; onHighlight?: (key: string) => void;
};

export function MediumSurface({ image, mode, annotations, highlight, pending, onRegion, onHighlight }: Surface) {
  const host = useRef<HTMLDivElement>(null);
  const imageRef = useRef<HTMLImageElement>(null);
  const annotator = useRef<ImageAnnotator>(null);
  const src = assetUrl(image.asset_sha, "thumb?size=medium");
  const ratio = image.width / image.height;
  useEffect(() => {
    const root = host.current!;
    const img = document.createElement("img");
    img.src = src;
    img.alt = "当前成图";
    img.width = image.width;
    img.height = image.height;
    img.draggable = false;
    imageRef.current = img;
    root.appendChild(img);
    const anno = createImageAnnotator(img, { drawingEnabled: false, drawingMode: "drag", autoSave: true,
      disableUndoRedoKeys: true });
    annotator.current = anno;
    anno.on("createAnnotation", (annotation) => {
      const { x, y, w, h } = (annotation.target.selector as Rectangle).geometry;
      const scaleX = image.width / img.naturalWidth, scaleY = image.height / img.naturalHeight;
      const left = Math.min(image.width - 1, Math.max(0, Math.round(x * scaleX)));
      const top = Math.min(image.height - 1, Math.max(0, Math.round(y * scaleY)));
      const right = Math.max(left + 1, Math.min(image.width, Math.round((x + w) * scaleX)));
      const bottom = Math.max(top + 1, Math.min(image.height, Math.round((y + h) * scaleY)));
      if (img.naturalWidth && img.naturalHeight) onRegion({ kind: "rect", rect: { x: left, y: top, w: right - left, h: bottom - top } });
      queueMicrotask(() => { if (annotator.current === anno) anno.clearAnnotations(); });
    });
    return () => { annotator.current = null; imageRef.current = null; anno.destroy(); img.remove(); };
  }, [src, image.width, image.height, onRegion]);

  useEffect(() => {
    annotator.current?.setDrawingEnabled(mode === "rect");
  }, [mode, src]);

  function point(event: MouseEvent<HTMLDivElement>) {
    if (mode !== "point") return;
    const box = imageRef.current?.getBoundingClientRect();
    if (!box || !box.width || !box.height) return;
    const x = Math.floor((event.clientX - box.left) * image.width / box.width);
    const y = Math.floor((event.clientY - box.top) * image.height / box.height);
    if (x >= 0 && y >= 0 && x < image.width && y < image.height) onRegion({ kind: "point", point: { x, y } });
  }

  return <div className="inspection-scroll"><div className={`annotation-stage mode-${mode}`} onClick={point}
    style={{ width: `min(100%, ${61 * ratio}dvh)` }}>
    <div className="annotation-surface" ref={host} data-testid="annotation-surface" />
    <Markers image={image} annotations={annotations} highlight={highlight} pending={pending} onHighlight={onHighlight} />
  </div></div>;
}

function Markers({ image, annotations = [], highlight, pending, onHighlight }: Pick<Surface,
  "image" | "annotations" | "highlight" | "pending" | "onHighlight">) {
  function position(area: Point) {
    return { left: `${100 * area.x / image.width}%`, top: `${100 * area.y / image.height}%` };
  }
  function size(area: Rect) {
    return { width: `${100 * area.w / image.width}%`, height: `${100 * area.h / image.height}%` };
  }

  return <>
    {annotations.map((item) => {
      const area = item.rect || item.point;
      if (!area) return null;
      return <div key={item.id} className={`annotation-marker marker-${item.kind} ${highlight === item.id ? "highlight" : ""}`}
        data-testid={`annotation-${item.kind}`} data-annotation-id={item.id}
        data-author={authorTone(item.author, item.actor_kind)} data-actor={item.actor_kind}
        style={{ ...position(area), ...(item.rect ? size(item.rect) : {}) }}>
        <button aria-label={`批注 ${item.number} ${item.text}`} title={item.text} onClick={(event) => {
          event.stopPropagation(); onHighlight?.(item.id);
        }}>{item.number}</button>
      </div>;
    })}
    {pending && <div className={`annotation-marker marker-${pending.kind} pending`}
      style={pending.kind === "rect" ? { ...position(pending.rect), ...size(pending.rect) } : position(pending.point)} />}
  </>;
}

export function OriginalSurface({ image, mode, annotations, highlight, pending, onRegion, onHighlight, viewport }:
  Surface & { viewport?: RefObject<PixelViewport | null> }) {
  const area = useRef<HTMLDivElement>(null);
  const layer = useRef<HTMLDivElement>(null);
  const viewer = useRef<import("openseadragon").Viewer>(null);
  const drag = useRef<Point>(null);
  const [selection, setSelection] = useState<Region>();
  const [state, setState] = useState<"loading" | "ready" | "error">("loading");

  function oneToOne(view: import("openseadragon").Viewer) {
    view.viewport.goHome(true);
    view.viewport.zoomTo(view.viewport.imageToViewportZoom(1), undefined, true);
  }

  useEffect(() => {
    let cancelled = false;
    const resume = viewport?.current;
    const src = assetUrl(image.asset_sha, "content");
    function positionMarkers() {
      const view = viewer.current;
      const tiled = view?.world.getItemAt(0);
      const overlay = layer.current;
      if (!view || !tiled || !overlay) return;
      const start = view.viewport.pixelFromPoint(tiled.imageToViewportCoordinates(0, 0), true);
      const end = view.viewport.pixelFromPoint(tiled.imageToViewportCoordinates(image.width, image.height), true);
      overlay.style.transform = `translate(${start.x}px, ${start.y}px)`;
      overlay.style.width = `${end.x - start.x}px`;
      overlay.style.height = `${end.y - start.y}px`;
      if (viewport) {
        const center = tiled.viewportToImageCoordinates(view.viewport.getCenter(false));
        viewport.current = { x: center.x / image.width, y: center.y / image.height,
          zoom: tiled.viewportToImageZoom(view.viewport.getZoom(false)) };
      }
    }
    void import("openseadragon").then(({ default: OpenSeadragon }) => {
      if (cancelled || !area.current) return;
      const view = OpenSeadragon({ element: area.current, drawer: "canvas", showNavigationControl: false,
        animationTime: 0.28, blendTime: 0, minZoomImageRatio: 0.1, maxZoomPixelRatio: 8, visibilityRatio: 0.3 });
      viewer.current = view;
      view.addHandler("viewport-change", positionMarkers);
      view.addHandler("open", () => {
        const item = view.world.getItemAt(0);
        if (resume && item) {
          view.viewport.panTo(item.imageToViewportCoordinates(resume.x * image.width, resume.y * image.height), true);
          view.viewport.zoomTo(item.imageToViewportZoom(resume.zoom), undefined, true);
          view.viewport.applyConstraints(true);
        } else oneToOne(view);
        positionMarkers();
      });
      view.addOnceHandler("tile-drawn", () => setState("ready"));
      view.addHandler("open-failed", () => setState("error"));
      view.addHandler("tile-load-failed", () => setState("error"));
      view.open({ tileSource: { type: "image", url: src, buildPyramid: false } });
    }).catch(() => { if (!cancelled) setState("error"); });
    return () => { cancelled = true; viewer.current?.destroy(); viewer.current = null; };
  }, [image.asset_sha, image.width, image.height, viewport]);

  useEffect(() => {
    const item = annotations?.find((note) => note.id === highlight);
    const view = viewer.current;
    const tiled = view?.world.getItemAt(0);
    const point = item?.rect ? { x: item.rect.x + item.rect.w / 2, y: item.rect.y + item.rect.h / 2 } : item?.point;
    if (view && tiled && point && state === "ready") {
      view.viewport.panTo(tiled.imageToViewportCoordinates(point.x, point.y));
      view.viewport.applyConstraints();
    }
  }, [highlight, annotations, state]);

  useEffect(() => { drag.current = null; setSelection(undefined); }, [mode]);

  function coordinates(event: React.PointerEvent<HTMLDivElement>) {
    const frame = layer.current!.getBoundingClientRect();
    return {
      x: Math.min(image.width, Math.max(0, Math.round((event.clientX - frame.left) * image.width / frame.width))),
      y: Math.min(image.height, Math.max(0, Math.round((event.clientY - frame.top) * image.height / frame.height))),
    };
  }

  function rectangle(start: Point, end: Point): Region | undefined {
    const w = Math.abs(start.x - end.x), h = Math.abs(start.y - end.y);
    if (w > 0 && h > 0) return { kind: "rect", rect: { x: Math.min(start.x, end.x), y: Math.min(start.y, end.y), w, h } };
  }

  function zoom(factor: number) {
    const view = viewer.current;
    if (state !== "ready" || !view) return;
    view.viewport.zoomBy(factor);
    view.viewport.applyConstraints();
  }

  return <div className="original-surface" data-state={state}>
    <div className={`original-viewport mode-${mode}`}>
      <div ref={area} className="original-viewer" aria-label="原像素精审画布" />
      <div ref={layer} className="original-markers">
        <Markers image={image} annotations={annotations} highlight={highlight} pending={selection ?? pending} onHighlight={onHighlight} />
        {state === "ready" && mode !== "whole" && <div className="original-selection" aria-label="原图标注区域"
          onPointerDown={(event) => {
            if (event.button !== 0) return;
            const p = coordinates(event);
            if (mode === "point") {
              onRegion({ kind: "point", point: { x: Math.min(p.x, image.width - 1), y: Math.min(p.y, image.height - 1) } });
            } else {
              drag.current = p;
              event.currentTarget.setPointerCapture(event.pointerId);
            }
          }}
          onPointerMove={(event) => { if (drag.current) setSelection(rectangle(drag.current, coordinates(event))); }}
          onPointerUp={(event) => {
            if (!drag.current) return;
            const next = rectangle(drag.current, coordinates(event));
            drag.current = null; setSelection(undefined);
            if (next) onRegion(next);
          }}
          onPointerCancel={() => { drag.current = null; setSelection(undefined); }} />}
      </div>
    </div>
    {state !== "ready" && <p className="original-status" role={state === "error" ? "alert" : "status"}>
      {state === "error" ? "原图加载失败，可返回中图后重试" : "原图加载中"}</p>}
    {state === "ready" && <div className="original-controls actions" aria-label="原图缩放">
      <button onClick={() => zoom(1 / 1.4)} aria-label="缩小原图">−</button>
      <button onClick={() => zoom(1.4)} aria-label="放大原图">＋</button>
      <button onClick={() => viewer.current?.viewport.goHome()}>适应画面</button>
      <button onClick={() => { if (viewer.current) oneToOne(viewer.current); }}>重置 1:1</button>
    </div>}
  </div>;
}
