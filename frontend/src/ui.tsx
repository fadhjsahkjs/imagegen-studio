import { useEffect, useState, type ReactNode, type RefObject } from "react";
import { assetUrl, type Literal, type RunSummary } from "./api";
import { Icon } from "./icons";

const statusLabels: Record<string, string> = {
  draft: "待发", pending_approval: "待批", queued: "排队中", sent: "已发出", succeeded: "已完成",
  failed: "失败", unknown: "结果未知", cancelled: "已取消", open: "待办", done: "已完成",
};

export function date(value: string) {
  return new Date(value).toLocaleString("zh-CN", { hour12: false });
}

export function keyAvailable(event: KeyboardEvent) {
  const target = event.target;
  return !event.defaultPrevented && !event.isComposing && !event.ctrlKey && !event.metaKey && !event.altKey &&
    !(target instanceof HTMLElement && (target.isContentEditable ||
      target.closest("input, textarea, select, dialog[open], [role=textbox]")));
}

export function Fee({ summary = false }: { summary?: boolean }) {
  return <span className="fee meta" title="费用由 CPA 记账，预留扩展位">费用 {summary ? "由 CPA 记账 · 预留扩展位" : "—"}</span>;
}

export function ShortId({ id }: { id: string }) {
  const short = id.slice(0, 8);
  const [result, setResult] = useState("");
  useEffect(() => {
    if (!result) return;
    const timer = window.setTimeout(() => setResult(""), 1600);
    return () => clearTimeout(timer);
  }, [result]);
  return <button type="button" className="short-id" title={id} aria-label={`复制短 ID #${short}`} onClick={async () => {
    const value = `#${short}`;
    try {
      if (!navigator.clipboard) throw new Error();
      await navigator.clipboard.writeText(value);
    } catch {
      const input = document.createElement("textarea");
      input.value = value;
      input.className = "clipboard-input";
      document.body.append(input);
      input.select();
      const copied = document.execCommand("copy");
      input.remove();
      if (!copied) { setResult("复制失败"); return; }
    }
    setResult("已复制");
  }}><Icon name="copy" size={12} /><span aria-live="polite">{result || `#${short}`}</span></button>;
}

export function ImageDimensions({ width, height, run }: { width?: number; height?: number; run?: RunSummary }) {
  if (!width || !height) return null;
  const actual = `${width} × ${height}`;
  const size = typeof run?.request_size === "string" && run.request_size.match(/^(\d+)\s*[x×]\s*(\d+)$/i);
  const mismatch = size && (Number(size[1]) !== width || Number(size[2]) !== height);
  return mismatch ? <span className="badge action" title="请求尺寸与实际成图尺寸不一致">{size[1]} × {size[2]} → {actual}</span>
    : <span>{actual}</span>;
}

export function authorTone(author: string, kind?: string) {
  if (kind === "user" || /^user$/i.test(author)) return "user";
  return author.toLowerCase().match(/claude|gemini|codex/)?.[0] ?? "agent";
}

export function ShortcutHelp({ dialog }: { dialog: RefObject<HTMLDialogElement | null> }) {
  const entries = [
    ["?", "快捷键帮助"], ["]", "展开或收起配方与批注"], ["← →", "选择上一张 / 下一张候选"],
    ["Enter", "网格候选进入精审"], ["P / X / F", "入围 / 淘汰 / 定稿"],
    ["W", "切换并排与卷帘"], ["V", "对照上一版最佳"], ["A", "选择锁定锚点验脸"],
  ];
  return <dialog ref={dialog} className="shortcut-dialog" aria-labelledby="shortcut-title">
    <div className="canvas-heading"><h2 id="shortcut-title">快捷键</h2>
      <button className="icon-button" aria-label="关闭快捷键帮助" onClick={() => dialog.current?.close()}><Icon name="close" /></button></div>
    <dl>{entries.map(([key, label]) => <div key={key}><dt><kbd>{key}</kbd></dt><dd>{label}</dd></div>)}</dl>
  </dialog>;
}

export function go(to: string) {
  history.pushState(null, "", to);
  window.dispatchEvent(new PopStateEvent("popstate"));
  window.scrollTo(0, 0);
}

export function Link({ to, children, className, label }: { to: string; children: ReactNode; className?: string; label?: string }) {
  return <a href={to} className={className} aria-label={label} onClick={(event) => {
    if (event.button || event.ctrlKey || event.metaKey || event.shiftKey || event.altKey) return;
    event.preventDefault();
    go(to);
  }}>{children}</a>;
}

export function Status({ state }: { state: string }) {
  return <span className={`badge status-${state}`}>{statusLabel(state)}</span>;
}

export function statusLabel(state: string) { return statusLabels[state] || state; }

export function Notice({ error, loading }: { error?: string; loading?: boolean }) {
  if (error) return <p role="alert" className="error">{error}</p>;
  if (loading) return <p className="muted" role="status">正在读取…</p>;
  return null;
}

export function LiteralView({ literal, sent }: { literal: Literal; sent: boolean }) {
  return <section className="panel section">
    <h2>{sent ? "实发字面请求" : "冻结字面请求"}</h2>
    <p className="mono muted">{literal.endpoint} · {literal.encoding}</p>
    {literal.encoding === "json"
      ? <pre>{JSON.stringify(literal.body, null, 2)}</pre>
      : <ol className="parts">
        {literal.parts.map((part, index) => <li key={index} data-part={part.name}>
          <div><code>{part.name}</code>{"value" in part ? <p className="literal-value">{part.value}</p> : <>
            <p className="literal-value">{part.filename}</p>
            <code className="sha">{part.asset_sha}</code>
            <span className="meta">{part.mime}</span>
          </>}</div>
          {"asset_sha" in part && <img src={assetUrl(part.asset_sha, "thumb?size=thumb")} alt={part.filename} />}
        </li>)}
      </ol>}
  </section>;
}

