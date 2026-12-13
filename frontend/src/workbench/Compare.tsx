import { createElement, useEffect, useState } from "react";
import { diffWords } from "diff";
import "img-comparison-slider";
import "img-comparison-slider/dist/styles.css";
import { assetUrl, useResource, type Asset, type Rect, type Reference, type Revision, type Run,
  type RunSummary, type Slot, type WorkImage } from "../api";
import { keyAvailable, Link, Notice } from "../ui";
import { Icon } from "../icons";
import { CopyPreview } from "../CopyPreview";

type RevisionDiff = { revision_a: Revision; revision_b: Revision; prompt_changed: boolean; intent_changed: boolean;
  change_note_changed: boolean; refs_changes: { ordinal: number; change: string }[] };
type RunDiff = { run_a: Run; run_b: Run; same_revision: boolean; endpoint_changed: boolean; prompt_changed: boolean;
  model_changed: boolean; field_changes: { ordinal?: number; field: string; change: string; before: unknown; after: unknown }[] };
const words = new Intl.Segmenter("zh", { granularity: "word" });

function Refs({ side, refs }: { side: string; refs: Reference[] }) {
  return <div><h3>{side} 参考图</h3>{refs.length ? <ol className="ordered-refs">{refs.map((ref, index) => <li key={index}>
    <img src={assetUrl(ref.asset_sha, "thumb")} alt={`参考图 ${index + 1}`} />
    <div><strong>{ref.role || "参考图"}</strong><p>{ref.instruction}</p></div>
  </li>)}</ol> : <p className="meta">无参考图</p>}</div>;
}

function RevisionComparison({ left, right }: { left?: string | null; right?: string | null }) {
  const result = useResource<RevisionDiff>(left && right ? `/diff?revision_a=${left}&revision_b=${right}` : "");
  const [raw, setRaw] = useState(false);
  const data = result.data;
  return <section className="panel section compare-explain">
    <div className="canvas-heading"><h2>修订差异</h2>{data && <button aria-pressed={raw} onClick={() => setRaw(!raw)}>
      {raw ? "查看词级差异" : "查看原文"}</button>}</div>
    <Notice error={result.error} />
    {data ? <>
      <div className="badges"><span className="badge">A · #{data.revision_a.seq}</span><span className="badge">B · #{data.revision_b.seq}</span>
        <span className="badge">{data.prompt_changed ? "提示词有改动" : "提示词无改动"}</span></div>
      {raw ? <div className="compare-pair"><p className="literal-value">{data.revision_a.prompt}</p><p className="literal-value">{data.revision_b.prompt}</p></div> :
        <p className="word-diff literal-value" aria-label="中文词级提示词差异">{
          diffWords(data.revision_a.prompt, data.revision_b.prompt, { intlSegmenter: words }).map((word, index) =>
            word.added ? <ins key={index}>{word.value}</ins> : word.removed ? <del key={index}>{word.value}</del> : <span key={index}>{word.value}</span>)}</p>}
      {data.intent_changed && <p>意图　{data.revision_a.intent || "—"} → {data.revision_b.intent || "—"}</p>}
      {data.change_note_changed && <p>改动说明　{data.revision_a.change_note || "—"} → {data.revision_b.change_note || "—"}</p>}
      <div className="compare-pair compare-refs"><Refs side="A" refs={data.revision_a.refs} /><Refs side="B" refs={data.revision_b.refs} /></div>
    </> : <p className="meta">选择两张带修订来源的成图</p>}
  </section>;
}

function RunComparison({ runs, defaultA, defaultB }: { runs: RunSummary[]; defaultA?: string | null; defaultB?: string | null }) {
  const [pickA, setPickA] = useState("");
  const [pickB, setPickB] = useState("");
  const a = pickA || defaultA || runs[1]?.id || runs[0]?.id;
  const b = pickB || defaultB || runs[0]?.id;
  const result = useResource<RunDiff>(a && b ? `/diff?run_a=${a}&run_b=${b}` : "");
  const data = result.data;
  return <section className="panel section compare-explain"><h2>运行差异</h2>
    <div className="compare-pair">{[["运行 A", a, setPickA], ["运行 B", b, setPickB]].map(([label, value, setValue]) =>
      <label className="work-form" key={String(label)}>{String(label)}<select value={String(value ?? "")}
        onChange={(event) => (setValue as (value: string) => void)(event.target.value)}>
        {!runs.length && <option value="">无运行</option>}{runs.map((run) =>
          <option key={run.id} value={run.id}>{run.model_key} · {run.id.slice(0, 8)}</option>)}</select></label>)}</div>
    <Notice error={result.error} />
    {data && <>
      <div className="badges"><span className="badge">{data.same_revision ? "同一修订" : "不同修订"}</span>
        <span className={`badge${data.prompt_changed ? "" : " shortlist"}`}>{data.prompt_changed ? "提示词有改动" : "提示词无改动"}</span></div>
      <table className="run-diff-fields"><tbody>
        <tr><td colSpan={3}>模型　{data.run_a.model_key}{data.model_changed && ` → ${data.run_b.model_key}`}</td></tr>
        <tr><td colSpan={3}>端点　{data.run_a.endpoint}{data.endpoint_changed && ` → ${data.run_b.endpoint}`}</td></tr>
        {data.field_changes.map((field, index) => <tr key={index}>
          <th scope="row">{field.field}{field.ordinal === undefined ? "" : ` · ${field.ordinal + 1}`}</th>
          <td><code>{field.change === "added" ? "—" : JSON.stringify(field.before)}</code></td>
          <td><code>{field.change === "removed" ? "—" : JSON.stringify(field.after)}</code></td>
        </tr>)}
      </tbody></table>
    </>}
  </section>;
}

type Candidate = { id: string; asset_sha: string; width: number; height: number; revision_id?: string | null;
  run_id?: string | null; source_revision_ids?: string[]; face_roi: Rect | null; locked_anchor?: boolean; is_final?: boolean };

function preview(image: Candidate, side: string, zoom: number, slot?: string, face?: { rect: Rect; width: string }) {
  const x = face ? 100 * (face.rect.x + face.rect.w / 2) / image.width : 50;
  const y = face ? 100 * (face.rect.y + face.rect.h / 2) / image.height : 50;
  return <div className={`compare-frame${face ? " aligned" : ""}`} slot={slot}>
    <img alt={`对比 ${side}`} src={assetUrl(image.asset_sha, "thumb?size=medium")}
      style={face ? { width: `calc(${image.width / face.rect.w} * ${face.width})`,
        aspectRatio: `${image.width} / ${image.height}`, transform: `translate(-${x}%, -${y}%)` } :
        { transform: `scale(${zoom})` }} />
    {face && <span className="face-guide" aria-hidden="true" style={{ width: face.width,
      height: `calc(${face.rect.h / face.rect.w} * ${face.width})` }} />}
  </div>;
}

export function Compare({ slot, image, revision, initialLeft, anchorVersion, onInspect }: { slot: Slot; image?: WorkImage;
  revision?: Revision; initialLeft?: string; anchorVersion: number; onInspect: (image: WorkImage) => void }) {
  const [mode, setMode] = useState<"side" | "slider">("side");
  const [left, setLeft] = useState(initialLeft ?? "");
  const [right, setRight] = useState("");
  useEffect(() => { setRight(""); }, [image?.id, revision?.id]);
  const [zoom, setZoom] = useState(1);
  const [align, setAlign] = useState(false);
  const anchors = useResource<{ items: Asset[] }>("/anchors");
  useEffect(() => { if (anchorVersion) void anchors.refresh(); }, [anchorVersion, anchors.refresh]);
  const locked: Candidate[] = anchors.data?.items.flatMap((asset) => asset.width && asset.height ?
    [slot.images.find((item) => item.asset_sha === asset.sha256 && item.locked_anchor) ??
      { id: `anchor-${asset.sha256}`, asset_sha: asset.sha256, width: asset.width, height: asset.height,
        face_roi: asset.face_roi, locked_anchor: true }] : []) ?? [];
  const candidates = [...slot.images, ...locked.filter((item) => item.id.startsWith("anchor-"))];
  const earlier = slot.images.filter((item) => item.revision_id && item.revision_id === revision?.parent_id).reverse();
  const best = earlier.find((item) => item.is_final) ?? earlier.find((item) => item.review_state === "shortlisted") ??
    earlier.find((item) => item.review_state !== "rejected");
  const b = candidates.find((item) => item.id === right) ?? image ?? candidates.at(-1);
  const a = candidates.find((item) => item.id === left) ?? best ?? candidates.find((item) => item.id !== b?.id) ?? b;
  const rectA = a?.face_roi, rectB = b?.face_roi;
  const aligned = Boolean(align && rectA && rectB);
  // A common displayed face width fits both complete images at 1× zoom.
  const faceWidth = aligned && a && b && rectA && rectB ? `min(${100 * zoom * rectA.w / a.width}cqw,
    ${100 * zoom * rectA.w / a.height}cqh, ${100 * zoom * rectB.w / b.width}cqw, ${100 * zoom * rectB.w / b.height}cqh)` : "";
  const factor = rectA && rectB ? (b?.locked_anchor && !a?.locked_anchor ? rectA.w / rectB.w : rectB.w / rectA.w) : 1;
  const lockedId = locked[0]?.id;
  const bestId = best?.id;
  useEffect(() => {
    function shortcut(event: KeyboardEvent) {
      if (event.repeat || !keyAvailable(event)) return;
      const key = event.key.toLowerCase();
      if (key === "w") { event.preventDefault(); setMode((value) => value === "side" ? "slider" : "side"); }
      if (key === "v" && bestId) { event.preventDefault(); setLeft(bestId); }
      if (key === "a" && lockedId) { event.preventDefault(); setLeft(lockedId); setAlign(true); }
    }
    window.addEventListener("keydown", shortcut);
    return () => window.removeEventListener("keydown", shortcut);
  }, [bestId, lockedId]);
  function facePreview(candidate: Candidate, side: string, rect: Rect | null | undefined, position?: string) {
    return preview(candidate, side, zoom, position, faceWidth && rect ? { rect, width: faceWidth } : undefined);
  }
  function markFace(candidate: Candidate | undefined, side: string) {
    if (!candidate) return null;
    const workImage = slot.images.find((item) => item.id === candidate.id);
    return workImage ? <button onClick={() => onInspect(workImage)}>精审标脸 {side}</button> :
      <Link className="button" to={`/assets/${candidate.asset_sha}?roi=1`}>精审标脸 {side}</Link>;
  }
  const labels = new Map(slot.branches.flatMap((branch) => branch.revisions.map((entry) =>
    [entry.id, `${branch.name} #${entry.seq}${branch.archived_at ? "（归档）" : ""}`] as const)));
  function select(side: string, candidate: Candidate | undefined, setValue: (value: string) => void) {
    return <div className="compare-title"><label className="inline-field">候选 {side}<select value={candidate?.id ?? ""} onChange={(event) => setValue(event.target.value)}>
      {!candidates.length && <option value="">无候选图</option>}{candidates.map((item, index) =>
        <option value={item.id} key={item.id}>{item.locked_anchor ? "锁定锚点" : labels.get(candidateRevision(item) ?? "") ?? `成图 ${index + 1}`} · #{item.id.replace(/^anchor-/, "").slice(0, 8)}</option>)}</select></label>
      {candidate && <CopyPreview sha={candidate.asset_sha} side={side} />}
      {candidate?.is_final ? <span className="badge final-mark"><Icon name="star" size={13} />定稿</span> : null}</div>;
  }
  return <div className="comparison">
    <div className="actions compare-tools">
      <div className="work-segments" aria-label="对比方式">
        <button aria-pressed={mode === "side"} onClick={() => setMode("side")}><Icon name="compare" />并排对比</button>
        <button aria-pressed={mode === "slider"} onClick={() => setMode("slider")}><Icon name="wipe" />卷帘滑块</button>
      </div>
      <button disabled={!bestId} onClick={() => bestId && setLeft(bestId)}>上一版最佳</button>
      <button disabled={!lockedId} onClick={() => lockedId && setLeft(lockedId)}><Icon name="anchor" />选锁定锚点</button>
      <button aria-pressed={align} disabled={!a || !b} onClick={() => setAlign(!align)}><Icon name="face" />同尺度锚点对齐</button>
      <label className="inline-field">同步缩放<input aria-label="同步缩放" type="range" min="1" max="4" step="0.1" value={zoom}
        onChange={(event) => setZoom(Number(event.target.value))} /><output>{Math.round(zoom * 100)}%</output></label>
    </div>
    {align && (aligned && rectA && rectB ? <p className="work-notice" role="status">
      已对齐 · {a?.locked_anchor || b?.locked_anchor ? "锚点倍率" : "A 换算倍率"} {Number(factor.toPrecision(5))}× ·
      A 脸宽 {rectA.w} px · B 脸宽 {rectB.w} px</p> : <div className="work-notice actions" role="status">
      未匹配尺度 · 缺少{!rectA && !rectB ? " A、B " : !rectA ? " A " : " B "}脸部框
      {!rectA && markFace(a, "A")}{!rectB && markFace(b, "B")}</div>)}
    {a && b && (mode === "side" ? <div className="compare-pair compare-images" data-testid="side-by-side">
      <div className="compare-panel">{select("A", a, setLeft)}{facePreview(a, "A", rectA)}</div>
      <div className="compare-panel">{select("B", b, setRight)}{facePreview(b, "B", rectB)}</div>
    </div> : <div className="compare-panel">
      <div className="compare-pair">{select("A", a, setLeft)}{select("B", b, setRight)}</div>
      {createElement("img-comparison-slider", { "aria-label": "图像卷帘", "data-testid": "comparison-slider", tabIndex: 0 },
        facePreview(a, "A", rectA, "first"), facePreview(b, "B", rectB, "second"))}</div>)}
    <div className="compare-diffs">
      <RevisionComparison left={candidateRevision(a)} right={candidateRevision(b)} />
      <RunComparison runs={slot.runs} defaultA={a?.run_id} defaultB={b?.run_id} />
    </div>
  </div>;
}

function candidateRevision(image?: Candidate) {
  return image?.revision_id ?? image?.source_revision_ids?.[0];
}
