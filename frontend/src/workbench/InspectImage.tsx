import { useCallback, useRef, useState, type FormEvent, type RefObject } from "react";
import { apiRoot, assetUrl, message, post, write, type Annotation, type FFTReport, type WorkImage } from "../api";
import { authorTone, Notice } from "../ui";
import { Icon } from "../icons";
import { CopyPreview, previewCopyEdge } from "../CopyPreview";
import { MediumSurface, OriginalSurface, type Mode, type PixelViewport, type Region } from "./ImageSurfaces";

const modes: Record<Mode, string> = { whole: "整图批注", rect: "框选批注", point: "钉点批注" };
const compactModes: Record<Mode, string> = { whole: "整图", rect: "框选", point: "钉点" };

export function InspectImage({ image, slotId, annotations, highlight, onHighlight, onAnnotation, onReviewRequest, onAnchor, onRoi,
  original, onOriginal, viewport }: {
  image: WorkImage; slotId: string; annotations: Annotation[]; highlight?: string; onHighlight: (key: string) => void;
  onAnnotation: () => Promise<void>; onReviewRequest: () => Promise<void>; onAnchor: () => Promise<void>;
  onRoi: () => Promise<void>;
  original: boolean; onOriginal: (original: boolean) => void; viewport: RefObject<PixelViewport | null>;
}) {
  const [mode, setMode] = useState<Mode>("whole");
  const [showMarks, setShowMarks] = useState(true);
  const [background, setBackground] = useState("charcoal");
  const [pending, setPending] = useState<Region>();
  const [text, setText] = useState("");
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const [tool, setTool] = useState<"request" | "tags" | null>(null);
  const [status, setStatus] = useState("");
  const [report, setReport] = useState<FFTReport>();
  const input = useRef<HTMLTextAreaElement>(null);
  const copyDialog = useRef<HTMLDialogElement>(null);
  const [copyOpen, setCopyOpen] = useState(false);
  const [copyFailed, setCopyFailed] = useState(false);
  function showOriginal() {
    setCopyFailed(false);
    setCopyOpen(true);
    copyDialog.current?.showModal();
  }
  const region = useCallback((value: Region) => {
    setPending(value); input.current?.focus({ preventScroll: true });
  }, []);
  const face = pending?.kind === "rect" ? pending.rect : annotations.find((item) => item.id === highlight)?.rect;

  async function act(action: () => Promise<void>) {
    setBusy(true); setError(""); setStatus("");
    try { await action(); }
    catch (reason) { setError(message(reason)); }
    finally { setBusy(false); }
  }

  function save(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (mode !== "whole" && !pending) return;
    void act(async () => {
      await post("/annotations", { image_id: image.id, text, ...(pending ?? { kind: "whole" }) });
      setPending(undefined); setText(""); await onAnnotation();
    });
  }

  return <>
    <div className="inspection-toolbar actions" aria-label="精审工具">
      <div className="work-segments" aria-label="批注模式">{Object.entries(modes).map(([key, title]) =>
        <button key={key} aria-label={title} aria-pressed={mode === key} onClick={() => { setMode(key as Mode); setPending(undefined); }}>
          <Icon name={key === "whole" ? "whole" : key === "rect" ? "frame" : "pin"} />{compactModes[key as Mode]}</button>)}</div>
      <button aria-label={original ? "返回中图" : "1:1 原像素精审"} aria-pressed={original} onClick={() => onOriginal(!original)}>
        <Icon name="pixels" />{original ? "返回中图" : "1:1 原像素"}</button>
      <button aria-pressed={showMarks} onClick={() => setShowMarks(!showMarks)}><Icon name="eye" />显示框</button>
      <CopyPreview sha={image.asset_sha} />
      <button onClick={showOriginal} title="打开无批注的原图，用浏览器右键复制"><Icon name="copy" />右键复制原图</button>
      <label className="inline-field inspection-background">底色<select value={background} onChange={(event) => setBackground(event.target.value)}>
        <option value="charcoal">暗炭</option><option value="gray">中灰</option><option value="checker">棋盘格</option>
      </select></label>
      <button className="quiet" disabled={busy || !face} onClick={() => void act(async () => {
        await write("PATCH", `/assets/${image.asset_sha}/roi`, { face_roi: face });
        await onRoi(); setStatus("脸部框已保存");
      })}><Icon name="face" />标为脸部框</button>
      <button className="quiet" aria-label="运行分辨率频谱检查（FFT）" disabled={busy} onClick={() => void act(async () => {
        setReport(await post<FFTReport>(`/images/${image.id}/fft`));
      })}><Icon name="fft" />FFT 频谱</button>
      <a className="button quiet" aria-label="导出含元数据 PNG" title="导出含元数据 PNG" href={`${apiRoot}/images/${image.id}/export.png`} download><Icon name="download" />导出 PNG</a>
    </div>
    <dialog className="viewer original-copy" ref={copyDialog} aria-label="无批注原图" onClose={() => setCopyOpen(false)}>
      <div className="viewer-bar">
        <span className="meta">原图 {image.width} × {image.height} · 压缩图长边最多 {previewCopyEdge} 像素</span>
        {copyOpen && <CopyPreview sha={image.asset_sha} />}
        <a className="button" href={assetUrl(image.asset_sha, "content")} download>下载原图</a>
        <button autoFocus onClick={() => copyDialog.current?.close()}>关闭</button>
      </div>
      {copyOpen && !copyFailed && <img src={assetUrl(image.asset_sha, "content")} alt="无批注原图" onError={() => setCopyFailed(true)} />}
      {copyFailed && <p role="alert">原图加载失败，请关闭后重试。</p>}
    </dialog>
    <div className="inspection-stack" data-surface={background} aria-label="精审" onContextMenuCapture={(event) => {
      const target = event.target;
      if (!(target instanceof Element) || target instanceof HTMLImageElement || target.closest("button, a")) return;
      if (target.closest(".original-viewport, .annotation-surface")) {
        event.preventDefault();
        event.stopPropagation();
        showOriginal();
      }
    }}>
      <MediumSurface image={image} mode={mode} pending={pending} annotations={showMarks ? annotations : []}
        highlight={highlight} onRegion={region} onHighlight={onHighlight} />
      {original && <OriginalSurface image={image} mode={mode} pending={pending} annotations={showMarks ? annotations : []}
        highlight={highlight} onRegion={region} onHighlight={onHighlight} viewport={viewport} />}
    </div>
    {highlight && annotations.find((item) => item.id === highlight) &&
      <p className="work-notice literal-value">{annotations.find((item) => item.id === highlight)?.text}</p>}
    <form className="inspection-form inspection-note" onSubmit={save}>
      <textarea ref={input} aria-label="批注文字" placeholder={mode !== "whole" && !pending ?
        (mode === "rect" ? "在图上拖拽框选区域" : "点击原图上的位置") : "批注文字"}
        rows={1} value={text} onChange={(event) => setText(event.target.value)} required />
      <button className="primary" disabled={busy || !text.trim() || (mode !== "whole" && !pending)}>保存批注</button>
    </form>
    <div className="actions inspection-tools">
      {image.is_final ? <span className="badge final-mark"><Icon name="star" size={13} />定稿</span> : null}
      <span className="meta">{image.width} × {image.height}{image.face_roi && ` · 脸部框 ${image.face_roi.w} × ${image.face_roi.h} px`}</span>
      <a className="button quiet" href={assetUrl(image.asset_sha, "content")} download><Icon name="download" />下载原图</a>
      <button className="quiet" aria-expanded={tool === "request"} onClick={() => setTool(tool === "request" ? null : "request")}>请 agent 看看</button>
      <button className="quiet" disabled={busy} onClick={() => void act(onAnchor)}><Icon name="anchor" />{image.locked_anchor ? "移除锁定锚点" : "标为锁定锚点"}</button>
      {image.locked_anchor ? <span className="badge anchor-mark">锁定锚点</span> : null}
      <button className="quiet" aria-expanded={tool === "tags"} onClick={() => setTool(tool === "tags" ? null : "tags")}><Icon name="tag" />加资产标签</button>
    </div>
    {tool === "request" && <form className="work-form inspection-form" onSubmit={(event) => {
      event.preventDefault();
      const form = new FormData(event.currentTarget);
      void act(async () => {
        await post("/requests", { type: "review", slot_id: slotId, revision_id: image.revision_id,
          selected_image_ids: [image.id], question: form.get("question"), blind: form.has("blind"),
          assigned_to: String(form.get("assigned_to") || "").trim() || null });
        setTool(null); await onReviewRequest();
      });
    }}><label>审图问题<textarea name="question" required /></label>
      <label>指定审图对象<input name="assigned_to" placeholder="可选，仅作交接提示" /></label>
      <label className="check-field"><input name="blind" type="checkbox" />盲审</label>
      <div className="actions"><button className="primary" disabled={busy}>创建审图待办</button></div>
    </form>}
    {tool === "tags" && <form className="work-form inspection-form" onSubmit={(event) => {
      event.preventDefault();
      const form = new FormData(event.currentTarget);
      void act(async () => {
        await write("PUT", `/assets/${image.asset_sha}/tags`, { tags: [form.get("tag")] });
        setStatus(`已添加标签「${form.get("tag")}」`); setTool(null);
      });
    }}><label>资产标签<input name="tag" required /></label><div className="actions"><button disabled={busy}>保存标签</button></div></form>}
    <Notice error={error} />{status && <p role="status" className="work-notice">{status}</p>}
    {report && <FFTPanel report={report} />}
  </>;
}

function FFTPanel({ report }: { report: FFTReport }) {
  const dbs = report.bands.flatMap((band) => band.db === null ? [] : [band.db]);
  const min = Math.min(-60, ...dbs), max = Math.max(10, ...dbs);
  const baseline = 100 * -min / (max - min);
  return <section className="panel fft-panel" aria-label="分辨率频谱报告">
    <h3>分辨率频谱报告</h3>
    <p className="meta">原图 {report.original_width} × {report.original_height} px · 中心取样 {report.crop_size} × {report.crop_size} px</p>
    {report.message && <p role="status" className="work-notice">{report.message}</p>}
    {report.high_frequency_mean_db !== null && <p>50–100% 高频平均 <strong data-testid="fft-high-db">
      {report.high_frequency_mean_db.toFixed(2)}</strong> dB</p>}
    <ol className="fft-bands">{report.bands.map((band) => {
      const end = band.db === null ? baseline : 100 * (band.db - min) / (max - min);
      return <li key={band.label} data-testid="fft-band">
        <span>{band.label}</span>
        <div className="fft-track" aria-hidden="true" style={{ backgroundSize: `${baseline}% 100%` }}>
          <i style={{ left: `${Math.min(baseline, end)}%`, width: `${Math.abs(end - baseline)}%` }} />
        </div>
        <span>{band.db === null ? "—" : `${band.db.toFixed(2)} dB`}</span>
      </li>;
    })}</ol>
  </section>;
}

export function AnnotationList({ image, items, highlight, onHighlight, onChanged }: {
  image?: WorkImage; items: Annotation[]; highlight?: string; onHighlight: (id: string) => void;
  onChanged: () => Promise<void>;
}) {
  const [reply, setReply] = useState<string>();
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  async function act(action: () => Promise<unknown>) {
    setError(""); setBusy(true);
    try { await action(); await onChanged(); }
    catch (reason) { setError(message(reason)); }
    finally { setBusy(false); }
  }
  if (!image) return <p className="empty">请选择成图查看批注</p>;
  return <div className="drawer-body">
    <Notice error={error} />
    {(["user", "agent"] as const).map((actor) => <section className="annotation-group" key={actor}>
      <h3>{actor === "user" ? "用户决定" : "模型建议与代记"}</h3>
      {!items.some((item) => item.actor_kind === actor) && <p className="meta">暂无批注</p>}
      {items.filter((item) => item.actor_kind === actor).map((item) => <article className={highlight === item.id ? "highlight" : ""}
        data-author={authorTone(item.author, actor)} data-actor={actor}
        data-annotation-id={item.id} data-adopted-from={item.adopted_from ?? undefined} key={item.id}>
        <button className="annotation-link" onClick={() => onHighlight(item.id)}>#{item.number} · {[item.author, item.agent_model, modes[item.kind]].filter(Boolean).join(" · ")}</button>
        {actor === "agent" && item.note_source === "user_feedback" && <span className="badge">代记用户反馈</span>}
        {actor === "agent" && item.note_source === "user_decision" && <span className="badge">代记用户决定</span>}
        <p className="literal-value">{item.text}</p>
        <div className="badges">
          <span className="badge">{item.resolved_at ? "已解决" : "未解决"}</span>
          {item.disposition && <span className="badge">{item.disposition === "adopted" ? "已采纳" : "已忽略"}</span>}
          {item.adopted_from && <span className="badge">采纳自 #{items.find((source) => source.id === item.adopted_from)?.number}</span>}
          {item.reply_to && <span className="badge">回复 #{items.find((source) => source.id === item.reply_to)?.number}</span>}
        </div>
        <div className="actions">
          <button onClick={() => setReply(reply === item.id ? undefined : item.id)}>回复</button>
          <button disabled={busy} onClick={() => void act(() => post(`/annotations/${item.id}/${item.resolved_at ? "reopen" : "resolve"}`))}>
            {item.resolved_at ? "重开" : "解决"}</button>
          {actor === "agent" && <>
            <button disabled={busy || item.disposition === "adopted"} onClick={() => void act(() => post(`/annotations/${item.id}/adopt`))}>采纳</button>
            <button disabled={busy || Boolean(item.disposition)} onClick={() => void act(() => post(`/annotations/${item.id}/ignore`))}>忽略</button>
          </>}
        </div>
        {reply === item.id && <form className="work-form" onSubmit={(event) => {
          event.preventDefault();
          const text = new FormData(event.currentTarget).get("text");
          void act(async () => {
            await post("/annotations", { image_id: image.id, kind: "whole", text, reply_to: item.id }); setReply(undefined);
          });
        }}><label>回复内容<textarea name="text" required autoFocus /></label><button disabled={busy}>发送回复</button></form>}
      </article>)}
    </section>)}
  </div>;
}
