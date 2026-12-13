import { useEffect, useRef, useState, type FormEvent, type ReactNode } from "react";
import { createRoot } from "react-dom/client";
import "./style.css";
import {
  api, assetUrl, HttpError, message, post, submitDraft, uploadImage, useResource,
  type AssetImage, type Feed, type FeedItem, type Resolved, type Review,
  type Run, type RunSummary,
} from "./api";
import { date, Fee, go, ImageDimensions, keyAvailable, Link, LiteralView, Notice, ShortcutHelp, ShortId, Status } from "./ui";
import { Icon } from "./icons";
import { CopyPreview } from "./CopyPreview";
import { SlotPage } from "./workbench/SlotPage";
import { Slots } from "./workbench/Slots";
import { Assets } from "./workbench/Assets";

type Theme = "dark" | "light";
const initialTheme: Theme = document.documentElement.dataset.theme === "light" ? "light" : "dark";
document.documentElement.dataset.theme = initialTheme;

function Login({ onLogin, theme, toggleTheme }: { onLogin: () => void; theme: Theme; toggleTheme: () => void }) {
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  async function login(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const token = new FormData(event.currentTarget).get("token");
    setBusy(true);
    setError("");
    try {
      await post("/auth/session", { token });
      onLogin();
    } catch (reason) {
      setError(message(reason));
    } finally {
      setBusy(false);
    }
  }
  return <main className="login">
    <form className="panel" onSubmit={login}>
      <div className="canvas-heading"><div className="brand"><Icon name="logo" size={25} />生图工作台</div>
        <ThemeButton theme={theme} onClick={toggleTheme} /></div>
      <h1>进入工作台</h1>
      <label htmlFor="token">工作台用户令牌</label>
      <input id="token" name="token" type="password" autoComplete="current-password" required autoFocus />
      <Notice error={error} />
      <button className="primary" disabled={busy}>{busy ? "正在登录…" : "登录"}</button>
    </form>
  </main>;
}

function InboxCard({ item, markRead, changed, large }: { item: FeedItem; markRead: () => void; changed: () => Promise<void>; large: boolean }) {
  const { item_kind: kind, item_id: id, status } = item;
  const [error, setError] = useState("");
  const [action, setAction] = useState<"reject" | "restore">();
  const [busy, setBusy] = useState(false);
  const title = kind === "review_set" ? (item.has_html ? "审图组 · 整页 HTML" : "审图组")
    : kind === "request" ? "协作请求"
      : status === "succeeded" ? "新成图"
        : status === "unknown" ? "结果未知 · 待补录" : status === "pending_approval" ? "待审批" : "生图运行";
  const to = kind === "review_set" ? `/review-sets/${id}` : kind === "run" ? `/runs/${id}`
    : item.run_id ? `/runs/${item.run_id}` : item.slot_id ? `/slots/${item.slot_id}` : "";
  const covers = item.cover_shas ?? (item.cover_sha ? [item.cover_sha] : []);
  async function decide(decision: "approve" | "reject", reason?: FormDataEntryValue | null) {
    setBusy(true); setError("");
    try {
      await post(`/runs/${id}/${decision}`, reason === undefined ? undefined : { reason });
      setAction(undefined); await changed();
    } catch (failure) { setError(message(failure)); }
    finally { setBusy(false); }
  }
  return <article className="inbox-card panel" data-kind={kind} data-state={status} data-unread={!item.is_read}>
    {!!covers.length && <Link to={to} className="cover" label={`查看${title}缩略图`}>
      {covers.map((sha, index) => <img key={index} src={assetUrl(sha, `thumb?size=${large ? "medium" : "thumb"}`)} alt={`${title}封面 ${index + 1}`} loading="lazy" />)}
    </Link>}
    <div className="card-body">
      <div className="card-title">
        <h2>{to ? <Link to={to}>{title}</Link> : title}</h2><ShortId id={id} />
        {status && <Status state={status} />}
      </div>
      {item.question && <p className="question">{item.question}</p>}
      {status === "unknown" && <p className="unknown-note">结果未知：永远不自动重发</p>}
      {item.assigned_to && <p className="meta">原指定给 {item.assigned_to} · 可由其他会话接续</p>}
      <p className="meta">{[item.slot_name ?? item.review_slot_name, item.author, item.agent_model, item.model_key, item.expected_count != null && `预计 ${item.expected_count} 张`,
        item.elapsed_ms != null && `${(item.elapsed_ms / 1000).toFixed(1)} 秒`, item.stop_reason,
        date(item.created_at)].filter(Boolean).join(" · ")}</p>
      <div className="badges">
        <span className={item.is_read ? "badge" : "badge unread"}>{item.is_read ? "已读" : "未读"}</span>
        {item.needs_action && <span className="badge action">待处理</span>}
      </div>
    </div>
    <div className="inbox-actions actions">
      {kind === "review_set" && <>
        {item.html_ordinal != null && <Link className="button primary" to={`${to}/html/${item.html_ordinal}`}>打开整页 HTML <Icon name="arrow" /></Link>}
        <Link className="button" to={to}>进入审图</Link>
      </>}
      {kind === "run" && status === "pending_approval" && <>
        <button className="primary" disabled={busy} onClick={() => void decide("approve")}><Icon name="check" />批准</button>
        <button disabled={busy} onClick={() => setAction(action === "reject" ? undefined : "reject")}><Icon name="close" />拒绝</button>
      </>}
      {kind === "run" && status === "unknown" && <button onClick={() => setAction(action === "restore" ? undefined : "restore")}>拖入原图补录</button>}
      {status === "succeeded" && <Link className="button quiet" to={to}>查看实发请求</Link>}
      {!item.is_read && <button className="quiet read-button" onClick={markRead}>标为已读</button>}
    </div>
    {(action || error) && <div className="inbox-inline">
      <Notice error={error} />
      {action === "reject" && <form className="actions" onSubmit={(event) => {
        event.preventDefault(); void decide("reject", new FormData(event.currentTarget).get("reason"));
      }}><label>拒绝原因<input name="reason" /></label><button disabled={busy}>确认拒绝</button></form>}
      {action === "restore" && <InlineReconcile id={id} onSaved={async () => { setAction(undefined); await changed(); }} />}
    </div>}
  </article>;
}

function Inbox({ feed }: { feed: ReturnType<typeof useResource<Feed>> }) {
  const [filter, setFilter] = useState("all");
  const [size, setSize] = useState("medium");
  const [fresh, setFresh] = useState(false);
  const known = useRef<Set<string> | null>(null);
  const [actionError, setActionError] = useState("");
  const { data, error, loading, refresh } = feed;
  const items = data?.items.filter((item) => filter === "all" || item.needs_action);
  useEffect(() => {
    if (!data) return;
    const key = (item: FeedItem) => `${item.item_kind}/${item.item_id}`;
    const seen = known.current;
    if (seen && window.scrollY > 120 && data.items.some((item) => !seen.has(key(item)))) setFresh(true);
    known.current = new Set(data.items.map(key));
  }, [data]);

  async function markRead(item: FeedItem) {
    try {
      setActionError("");
      await post(`/inbox/${item.item_kind}/${item.item_id}/read`);
      await refresh();
    } catch (reason) {
      setActionError(message(reason));
    }
  }
  return <>
    <div className="page-heading inbox-heading">
      <div className="heading-title"><h1>收件箱</h1>{data && <div className="meta">上次同步 {date(data.server_time)} · {data.has_active_runs ? "运行中" : "空闲"}</div>}</div>
      <div className="actions">
        <div className="work-segments" aria-label="收件箱筛选">
          <button aria-pressed={filter === "all"} onClick={() => setFilter("all")}>全部</button>
          <button aria-pressed={filter === "actionable"} onClick={() => setFilter("actionable")}>待我处理</button>
        </div>
        <div className="work-segments" aria-label="看图尺寸">{[["small", "小"], ["medium", "中"], ["large", "大"]].map(([value, label]) =>
          <button key={value} aria-pressed={size === value} onClick={() => setSize(value)}>{label}</button>)}</div>
        <button onClick={() => void refresh()} disabled={loading}><Icon name="refresh" />刷新</button>
      </div>
    </div>
    {fresh && <button className="primary inbox-fresh" onClick={() => {
      setFresh(false); window.scrollTo({ top: 0, behavior: "smooth" });
    }}>↑ 有新记录</button>}
    <Notice error={actionError || error} loading={loading && !data} />
    <div className="stack inbox-list" data-image-size={size}>
      {items?.map((item) => <InboxCard key={`${item.item_kind}/${item.item_id}`} item={item}
        changed={refresh} large={size === "large"} markRead={() => void markRead(item)} />)}
      {items && !items.length && <p className="panel empty">{filter === "all" ? "收件箱暂无记录" : "暂无待处理记录"}</p>}
    </div>
  </>;
}

function Gallery({ images }: { images: (AssetImage & { slot_id?: string | null })[] }) {
  const [selected, setSelected] = useState<AssetImage | null>(null);
  const dialog = useRef<HTMLDialogElement>(null);
  useEffect(() => {
    if (selected && !dialog.current?.open) dialog.current?.showModal();
  }, [selected]);
  return <>
    <div className="gallery">
      {images.map((image) => <div className="gallery-entry" key={image.ordinal}>
        <button className="image-tile" onClick={() => setSelected(image)}>
          <img src={assetUrl(image.asset_sha, "thumb?size=thumb")} alt={`候选图 ${image.ordinal + 1}`} loading="lazy" />
        </button>
        {image.slot_id && <Link to={`/slots/${image.slot_id}?image=${image.id}`}>精审第 {image.ordinal + 1} 张</Link>}
      </div>)}
    </div>
    <dialog ref={dialog} className="viewer" onClose={() => setSelected(null)}>
      {selected && <>
        <div className="viewer-bar">
          <CopyPreview sha={selected.asset_sha} />
          <a className="button" href={assetUrl(selected.asset_sha, "content")} download>下载原图</a>
          <button autoFocus onClick={() => dialog.current?.close()}>关闭</button>
        </div>
        <img src={assetUrl(selected.asset_sha, "thumb?size=medium")} alt={`候选图 ${selected.ordinal + 1}中图`} />
      </>}
    </dialog>
  </>;
}

function InlineReconcile({ id, onSaved }: { id: string; onSaved: () => Promise<void> }) {
  const { data, error, loading } = useResource<Run>(`/runs/${id}`);
  return <><Notice error={error} loading={loading} />{data && (data.status === "unknown" ?
    <ReconcileForm run={data} onSaved={onSaved} /> : <p className="meta">此运行的状态已更新，请刷新收件箱。</p>)}</>;
}

function ReconcileForm({ run, onSaved }: { run: Run; onSaved: () => Promise<void> }) {
  const [file, setFile] = useState<File>();
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const fileInput = useRef<HTMLInputElement>(null);
  let nextOrdinal = 0;
  for (const image of run.images) if (image.ordinal === nextOrdinal) nextOrdinal++;

  async function reconcile(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!file?.size || busy) return;
    const form = new FormData(event.currentTarget);
    await act(async () => {
      await post(`/runs/${run.id}/reconcile`, { asset_sha: await uploadImage(file),
        ordinal: Number(form.get("ordinal")), note: form.get("note"), mark_complete: form.has("complete") });
      setFile(undefined);
      if (fileInput.current) fileInput.current.value = "";
    });
  }

  async function act(action: () => Promise<unknown>) {
    setBusy(true); setError("");
    try { await action(); await onSaved(); }
    catch (reason) { setError(message(reason)); }
    finally { setBusy(false); }
  }

  return <form className="fields" onSubmit={(event) => void reconcile(event)}>
    <label className="drop-area" onDragOver={(event) => event.preventDefault()} onDrop={(event) => {
      event.preventDefault(); if (!busy) setFile(event.dataTransfer.files[0]);
    }}>原图文件 <input ref={fileInput} name="original" type="file" accept="image/png,image/jpeg,image/webp"
      onChange={(event) => setFile(event.target.files?.[0])} />{file && <span className="meta">已选择 {file.name}</span>}</label>
    <label>输出序号 <input key={nextOrdinal} name="ordinal" type="number" min={0} defaultValue={nextOrdinal} required /></label>
    <label>备注 <input name="note" /></label>
    <label className="check"><input name="complete" type="checkbox" /> 标记运行已完成</label>
    <Notice error={error} />
    <div className="actions">
      <button className="primary" disabled={busy || !file}>上传并补录</button>
      {run.stop_reason === "download_failed" && <button type="button" disabled={busy}
        onClick={() => void act(() => post(`/runs/${run.id}/retry-download`))}>重取图片</button>}
    </div>
  </form>;
}

function RunPage({ id, onRunsChanged }: { id: string; onRunsChanged: () => Promise<void> }) {
  const { data: run, error, loading, refresh } = useResource<Run>(`/runs/${id}`, true);
  const [actionError, setActionError] = useState("");
  const [busy, setBusy] = useState(false);
  const [rejecting, setRejecting] = useState(false);
  const active = run?.status === "queued" || run?.status === "sent" || run?.status === "pending_approval";
  useEffect(() => {
    if (!active) return;
    const interval = window.setInterval(() => void refresh(), 3000);
    return () => window.clearInterval(interval);
  }, [active, refresh]);
  async function act(action: () => Promise<unknown>) {
    setBusy(true);
    setActionError("");
    try {
      await action();
      await Promise.all([refresh(), onRunsChanged()]);
    } catch (reason) {
      setActionError(message(reason));
    } finally {
      setBusy(false);
    }
  }

  return <>
    <div className="crumbs"><Link to="/">返回收件箱</Link>
      {run && <Link to={`/slots/${run.slot_id}`}>查看版位</Link>}</div>
    <div className="page-heading"><h1>运行详情</h1>{run && <Status state={run.status} />}</div>
    <Notice error={error || actionError} loading={loading && !run} />
    {run && <div className="stack detail">
      <section className="panel section">
        <dl className="facts">
          <div><dt>模型</dt><dd className="mono">{run.model_key}</dd></div>
          {run.submitted_by && <div><dt>提交者</dt><dd>{[run.submitted_by, run.agent_model].filter(Boolean).join(" · ")}</dd></div>}
          <div><dt>端点</dt><dd className="mono">{run.endpoint}</dd></div>
          <div><dt>耗时</dt><dd>{run.elapsed_ms === null ? "—" : `${(run.elapsed_ms / 1000).toFixed(2)} 秒`}</dd></div>
          <div><dt>CPA 请求 ID</dt><dd className="mono">{run.cpa_request_id || "—"}</dd></div>
        </dl>
        <Fee />
        {(typeof run.request_size === "string" || typeof run.request_quality === "string") && <p className="meta">
          请求 {String(run.request_size ?? "自动尺寸")} · 质量 {String(run.request_quality ?? "—")}</p>}
        {run.images.some((image) => image.width) && <div className="badges meta">实际成图 {run.images.map((image) =>
          <ImageDimensions key={image.id} width={image.width} height={image.height} run={run} />)}</div>}
        {run.stop_reason && <p className="meta">停止原因 <code>{run.stop_reason === "queue_cancelled" ? "已取消排队" : run.stop_reason}</code></p>}
        {run.reject_reason && <p className="meta">拒绝原因 {run.reject_reason}</p>}
        {run.status === "draft" && <button className="primary draft-submit" disabled={busy}
          onClick={() => void act(() => submitDraft(id))}>提交草稿</button>}
        {run.status === "queued" && <button disabled={busy}
          onClick={() => void act(() => post(`/runs/${id}/cancel`))}>取消排队</button>}
      </section>
      {run.status === "pending_approval" && <section className="panel section">
        <h2>审批</h2>
        <div className="actions">
          <button className="primary" disabled={busy} onClick={() => void act(() => post(`/runs/${id}/approve`))}>批准</button>
          {!rejecting && <button disabled={busy} onClick={() => setRejecting(true)}>拒绝</button>}
        </div>
        {rejecting && <form className="fields" onSubmit={(event) => {
          event.preventDefault();
          const reason = new FormData(event.currentTarget).get("reason");
          void act(() => post(`/runs/${id}/reject`, { reason }));
        }}>
          <label>拒绝原因 <input name="reason" /></label>
          <button disabled={busy}>确认拒绝</button>
        </form>}
      </section>}
      {run.status === "unknown" && <section className="panel section">
        <h2>补录原图</h2>
        <p className="unknown-note">结果未知：永远不自动重发</p>
        <ReconcileForm run={run} onSaved={async () => { await Promise.all([refresh(), onRunsChanged()]); }} />
      </section>}
      {run.images.length > 0 && <section className="panel section"><h2>成图</h2><Gallery images={run.images} /></section>}
      <LiteralView literal={run.literal} sent={run.attempts.length > 0} />
      <section className="panel section">
        <h2>尝试记录</h2>
        {run.usage != null && <details><summary>用量（usage）</summary><pre>{JSON.stringify(run.usage, null, 2)}</pre></details>}
        {!run.attempts.length && <p className="muted">暂无发送记录</p>}
        {run.attempts.map((attempt) => <details key={attempt.ordinal}>
          <summary>尝试 {attempt.ordinal + 1} · {date(attempt.started_at)}
            {attempt.status_code ? ` · HTTP ${attempt.status_code}` : ""}
            {attempt.classification ? ` · ${attempt.classification}` : ""}</summary>
          <pre>{JSON.stringify({
            elapsed_ms: attempt.elapsed_ms, cpa_request_id: attempt.cpa_request_id,
            response: attempt.response_archive, policy: attempt.policy_snapshot,
          }, null, 2)}</pre>
        </details>)}
      </section>
    </div>}
  </>;
}

function ReviewPage({ id, ordinal }: { id: string; ordinal?: string }) {
  const { data, error, loading } = useResource<Review>(`/review-sets/${id}`);
  const preview = data?.items.find((item) => String(item.ordinal) === ordinal && item.html_asset_sha);
  const images = data?.items.flatMap((item) => item.image_id ? [{ ...item, id: item.image_id }] : []) ?? [];
  if (ordinal !== undefined) return <>
    <div className="crumbs"><Link to={`/review-sets/${id}`}>返回图组</Link><Link to="/">返回收件箱</Link></div>
    <div className="page-heading"><h1>整页 HTML</h1></div>
    <Notice error={error || (data && !preview ? "找不到整页 HTML" : "")} loading={loading} />
    {preview && <iframe title="整页 HTML 预览" className="preview"
      sandbox="allow-scripts" src={assetUrl(preview.asset_sha, "html-preview")} />}
  </>;
  return <>
    <div className="crumbs"><Link to="/">返回收件箱</Link></div>
    <div className="page-heading"><h1>审图组</h1></div>
    <Notice error={error} loading={loading} />
    {data && <section className="panel section">
      {data.question && <h2 className="question">{data.question}</h2>}
      {data.author && <div className="meta">{[data.author, data.agent_model].filter(Boolean).join(" · ")}</div>}
      <Gallery images={images} />
      <div className="actions">
        {images.length === 2 && images[0].slot_id && images[0].slot_id === images[1].slot_id &&
          <Link className="button" to={`/slots/${images[0].slot_id}?image=${images[1].id}&compare=${images[0].id}`}>并排对比这两张</Link>}
        {data.items.filter((item) => item.html_asset_sha).map((item, index, items) => (
          <Link className="button" key={item.ordinal} to={`/review-sets/${id}/html/${item.ordinal}`}>
            打开整页 HTML{items.length > 1 ? ` ${index + 1}` : ""}
          </Link>
        ))}
      </div>
    </section>}
  </>;
}

function RunList({ runs, choose, selected, busy }: { runs?: RunSummary[]; choose?: (id: string) => void;
  selected?: string[]; busy?: boolean }) {
  if (!runs) return null;
  if (!runs.length) return <p className="panel empty">暂无运行</p>;
  return <div className="stack">{runs.map((run) => <div key={run.id} className="panel queue-entry">
    {choose && run.status === "queued" && <input type="checkbox" aria-label={`选择排队任务 ${run.id.slice(0, 8)}`}
      disabled={busy} checked={selected?.includes(run.id) ?? false} onChange={() => choose(run.id)} />}
    <Link to={`/runs/${run.id}`} className="list-row">
    <div><strong>{run.model_key}</strong><div className="meta">{run.slot_name} · {run.branch_name} #{run.revision_seq} · {run.id.slice(0, 8)}</div>
      <div className="meta">{date(run.created_at)} · {run.endpoint}</div></div>
    <div className="badges">{run.elapsed_ms != null && <span className="meta">{(run.elapsed_ms / 1000).toFixed(1)} 秒</span>}
      <Status state={run.status} /><Icon name="arrow" /></div>
  </Link></div>)}</div>;
}

function Queue({ onRunsChanged }: { onRunsChanged: () => Promise<void> }) {
  const { data, error, loading, refresh } = useResource<{ items: RunSummary[] }>("/runs", true);
  const items = data?.items ?? [];
  const counts = [
    ["sent", "运行中"], ["queued", "排队中"], ["pending_approval", "待审批"], ["unknown", "结果未知"],
  ];
  const activeStatuses = new Set(counts.map(([state]) => state));
  const live = items.filter((run) => activeStatuses.has(run.status));
  const active = live.some((run) => run.status !== "unknown");
  const [selected, setSelected] = useState<string[]>([]);
  const [busy, setBusy] = useState(false);
  const [feedback, setFeedback] = useState("");
  const [actionError, setActionError] = useState("");
  const queued = live.filter((run) => run.status === "queued").map((run) => run.id);
  const checked = queued.filter((id) => selected.includes(id));
  function choose(id: string) {
    setSelected((prev) => prev.includes(id) ? prev.filter((item) => item !== id) : [...prev, id]);
  }
  async function cancelSelected() {
    if (busy || !checked.length) return;
    setBusy(true); setFeedback(""); setActionError("");
    try {
      const result = await post<{ cancelled: number; skipped: number }>("/runs/cancel", { run_ids: checked });
      setFeedback(`已取消 ${result.cancelled} 个排队任务` + (result.skipped ? `，${result.skipped} 个状态已变化，未取消` : ""));
      setSelected([]);
    } catch (reason) { setActionError(message(reason)); }
    finally { await Promise.all([refresh(), onRunsChanged()]); setBusy(false); }
  }
  useEffect(() => {
    if (!active) return;
    const tick = window.setInterval(() => { if (!document.hidden) void refresh(); }, 3000);
    return () => window.clearInterval(tick);
  }, [active, refresh]);
  return <>
    <div className="page-heading"><h1>队列</h1><button onClick={() => void refresh()} disabled={loading}><Icon name="refresh" />刷新</button></div>
    <div className="panel queue-summary">{counts.map(([state, name]) => <div key={state}>
      <span className={`badge status-${state}`}>{name}</span><strong>{items.filter((run) => run.status === state).length}</strong>
    </div>)}<Fee summary /></div>
    <Notice error={error} loading={loading && !data} />
    <Notice error={actionError} />
    {feedback && <p className="work-notice" role="status">{feedback}</p>}
    {data && <div className="stack queue-lists"><section><h2>活跃运行</h2>
      {!!queued.length && <div className="actions queue-controls">
        <button disabled={busy} onClick={() => setSelected(checked.length === queued.length ? [] : queued)}>
          {checked.length === queued.length ? "清空选择" : "全选排队任务"}</button>
        <button disabled={busy || !checked.length} onClick={() => void cancelSelected()}>取消所选排队任务（{checked.length}）</button>
        <span className="meta">已发出的任务继续运行</span>
      </div>}
      <RunList runs={live} choose={choose} selected={checked} busy={busy} /></section>
      <section><h2>历史运行</h2><RunList runs={items.filter((run) => !activeStatuses.has(run.status))} /></section></div>}
  </>;
}

function ThemeButton({ theme, onClick }: { theme: Theme; onClick: () => void }) {
  return <button className="icon-button theme-toggle" title={theme === "dark" ? "切换浅色主题" : "切换深色主题"}
    aria-label="切换明暗主题" aria-pressed={theme === "light"} onClick={onClick}><Icon name={theme === "dark" ? "sun" : "moon"} /></button>;
}

const destinations = { image: "成图", run: "运行", review_set: "审图组", slot: "版位", asset: "资产" };

function QuickJump({ path }: { path: string }) {
  const [query, setQuery] = useState("");
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const [candidates, setCandidates] = useState<Resolved[]>([]);
  const input = useRef<HTMLInputElement>(null);
  useEffect(() => { setError(""); setCandidates([]); }, [path]);

  async function jump(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (busy || !query.trim()) return;
    setBusy(true); setError(""); setCandidates([]);
    try { const result = await api<Resolved>(`/resolve?q=${encodeURIComponent(query)}`); open(result); }
    catch (reason) {
      setError(message(reason));
      if (reason instanceof HttpError && reason.status === 409 && Array.isArray(reason.details?.candidates))
        setCandidates(reason.details.candidates as Resolved[]);
    } finally { setBusy(false); }
  }

  function open(target: Resolved) {
    input.current?.blur();
    go(target.url); setQuery(""); setError(""); setCandidates([]);
  }

  return <form className="quick-jump" onSubmit={(event) => void jump(event)} onKeyDown={(event) => {
    if (event.key === "Escape") { setError(""); setCandidates([]); }
  }}>
    <input ref={input} type="search" aria-label="短 ID 跳转" placeholder="#短ID 跳转" value={query}
      onChange={(event) => { setQuery(event.target.value); setError(""); setCandidates([]); }} />
    <button className="icon-button quiet" aria-label="跳转" disabled={busy}><Icon name="search" /></button>
    {error && <div className="panel jump-feedback"><Notice error={error} />{candidates.map((target) =>
      <button type="button" key={`${target.kind}/${target.id}`} onClick={() => open(target)}>
        {destinations[target.kind]} <code>{target.id.slice(0, 12)}</code></button>)}</div>}
  </form>;
}

function App() {
  const [loggedIn, setLoggedIn] = useState<boolean>();
  const [path, setPath] = useState(location.pathname + location.search);
  const [error, setError] = useState("");
  const [theme, setTheme] = useState<Theme>(initialTheme);
  const help = useRef<HTMLDialogElement>(null);
  const hasSessionFeed = useRef(false);
  const [, section, id, view, ordinal] = path.split("?")[0].split("/");
  const feed = useResource<Feed>(loggedIn ? "/inbox?filter=all" : "", true);
  const refreshFeed = feed.refresh;
  const active = feed.data?.has_active_runs;
  useEffect(() => {
    if (loggedIn && !section && hasSessionFeed.current) void refreshFeed();
    hasSessionFeed.current = Boolean(loggedIn);
  }, [loggedIn, section, refreshFeed]);
  useEffect(() => {
    if (!active) return;
    const timer = window.setInterval(() => { if (!document.hidden) void refreshFeed(); }, 3000);
    return () => window.clearInterval(timer);
  }, [active, refreshFeed]);
  useEffect(() => {
    function shortcuts(event: KeyboardEvent) {
      if (event.key !== "?" || event.repeat || !keyAvailable(event)) return;
      event.preventDefault(); help.current?.showModal();
    }
    window.addEventListener("keydown", shortcuts);
    return () => window.removeEventListener("keydown", shortcuts);
  }, []);
  useEffect(() => {
    const expired = () => setLoggedIn(false);
    const navigate = () => setPath(location.pathname + location.search);
    window.addEventListener("studio-session-expired", expired);
    window.addEventListener("popstate", navigate);
    void api("/session").then(() => setLoggedIn(true)).catch(() => setLoggedIn(false));
    return () => {
      window.removeEventListener("studio-session-expired", expired);
      window.removeEventListener("popstate", navigate);
    };
  }, []);
  function toggleTheme() {
    const next = theme === "dark" ? "light" : "dark";
    localStorage.setItem("studio-theme", next);
    document.documentElement.dataset.theme = next;
    setTheme(next);
  }
  if (loggedIn === undefined) return <main className="shell"><Notice loading /></main>;
  if (!loggedIn) return <Login onLogin={() => setLoggedIn(true)} theme={theme} toggleTheme={toggleTheme} />;
  let page: ReactNode;
  if (!section) page = <Inbox feed={feed} />;
  else if (section === "runs" && id) page = <RunPage id={id} onRunsChanged={refreshFeed} />;
  else if (section === "review-sets" && id) page = <ReviewPage id={id} ordinal={view === "html" ? ordinal : undefined} />;
  else if (section === "slots") page = id ? <SlotPage id={id} onRunsChanged={refreshFeed} /> : <Slots />;
  else if (section === "assets") page = <Assets initial={id} />;
  else if (section === "queue") page = <Queue onRunsChanged={refreshFeed} />;
  else page = <><h1>页面不存在</h1><Link to="/">返回收件箱</Link></>;
  return <>
    <header className="top">
      <div className="top-inner">
        <Link to="/" className="brand"><Icon name="logo" size={25} />生图工作台</Link>
        <nav aria-label="工作台导航">
          <Link to="/" className={!section || section === "review-sets" ? "current" : undefined}><Icon name="inbox" />收件箱
            {!!feed.data?.actionable_count && <span aria-hidden="true" className="nav-count">{feed.data.actionable_count}</span>}</Link>
          <Link to="/slots" className={section === "slots" ? "current" : undefined}><Icon name="grid" />版位</Link>
          <Link to="/assets" className={section === "assets" ? "current" : undefined}><Icon name="folder" />资产库</Link>
          <Link to="/queue" className={section === "queue" || section === "runs" ? "current" : undefined}><Icon name="layers" />队列
            {!!feed.data?.active_count && <span aria-hidden="true" className="nav-count active-count">{feed.data.active_count}</span>}</Link>
        </nav>
        <div className="top-controls"><QuickJump path={path} /><Fee />
        <ThemeButton theme={theme} onClick={toggleTheme} />
        <button className="icon-button quiet" aria-label="快捷键帮助" title="快捷键帮助 (?)" onClick={() => help.current?.showModal()}><Icon name="help" /></button>
        <button className="quiet logout" onClick={() => {
          void api("/auth/session", { method: "DELETE" }).then(() => {
            go("/");
            setLoggedIn(false);
          }).catch((reason) => setError(message(reason)));
        }}>退出</button></div>
      </div>
    </header>
    <main className={`shell ${section === "slots" || section === "assets" ? "studio-shell" : ""} ${section === "slots" && id ? "work-shell" : ""}`}
      key={path}><Notice error={error} />{page}</main>
    <ShortcutHelp dialog={help} />
  </>;
}

createRoot(document.getElementById("root")!).render(<App />);
