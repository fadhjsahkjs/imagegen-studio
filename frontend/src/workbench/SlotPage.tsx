import { useCallback, useEffect, useRef, useState } from "react";
import { api, assetUrl, HttpError, message, post, useResource, write,
  type Annotation, type Branch, type Revision, type Slot, type WorkImage, type WorkRequest } from "../api";
import { authorTone, ImageDimensions, keyAvailable, Link, Notice, ShortId, Status } from "../ui";
import { Icon } from "../icons";
import { Compare } from "./Compare";
import { InspectImage, AnnotationList } from "./InspectImage";
import { RecipePanel } from "./RecipePanel";
import { DerivePanel } from "./DerivePanel";
import type { PixelViewport } from "./ImageSurfaces";
import "./workbench.css";

const anchorTag = "锁定锚点";
const views = { grid: "网格", inspect: "精审", compare: "对比" } as const;
const tabs = { recipe: "配方与请求", annotations: "批注", lineage: "衍生谱系" } as const;
type View = keyof typeof views;
type Tab = keyof typeof tabs;
type Choice = { branch?: string; revision?: string; image?: string; view?: View; compareWith?: string };
type ImageAction = "shortlisted" | "rejected" | "final" | "anchor";

function isIndependent(item: WorkImage) {
  return !item.import_branch_id && !item.revision_id && !item.source_revision_ids?.length;
}

function readChoice(id: string): Choice {
  const query = new URLSearchParams(location.search);
  if (query.has("branch") || query.has("revision") || query.has("image")) {
    return { branch: query.get("branch") ?? undefined, revision: query.get("revision") ?? undefined,
      image: query.get("image") ?? undefined, compareWith: query.get("compare") ?? undefined,
      view: query.has("compare") ? "compare" : query.has("image") ? "inspect" : "grid" };
  }
  try { return JSON.parse(sessionStorage.getItem(`slot-${id}`) || "{}"); }
  catch { return {}; }
}

export function ImageBadges({ image }: { image: WorkImage }) {
  return <div className="badges image-badges">
    {image.is_final ? <span className="badge final-mark"><Icon name="star" size={13} />定稿</span> : null}
    {image.review_state !== "unreviewed" && <span className={`badge ${image.review_state === "shortlisted" ? "shortlist" : "status-failed"}`}>
      <Icon name={image.review_state === "shortlisted" ? "check" : "close"} size={13} />{image.review_state === "shortlisted" ? "入围" : "淘汰"}</span>}
    {image.locked_anchor ? <span className="badge anchor-mark"><Icon name="anchor" size={13} />锁定锚点</span> : null}
    {image.origin === "derived" && <span className="badge">衍生图</span>}
  </div>;
}

function Approval({ slot, saved }: { slot: Slot; saved: () => Promise<void> }) {
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  return <form className="work-form" onSubmit={async (event) => {
    event.preventDefault();
    const data = new FormData(event.currentTarget);
    const approval = data.get("approval");
    const threshold = data.get("threshold");
    setBusy(true);
    setError("");
    try {
      await write("PATCH", `/slots/${slot.id}/settings`, {
        approval_required: approval === "inherit" ? null : approval === "on",
        batch_approval_threshold: threshold === "" ? null : Number(threshold),
      });
      await saved();
    } catch (reason) { setError(message(reason)); }
    finally { setBusy(false); }
  }}>
    <label>版位审批<select name="approval" defaultValue={slot.approval_required === null ? "inherit" : slot.approval_required ? "on" : "off"}>
      <option value="inherit">继承小项目（{slot.subject_settings.approval_required ? "开启" : "关闭"}）</option>
      <option value="on">开启</option><option value="off">关闭</option>
    </select></label>
    <label>单批审批阈值<input name="threshold" type="number" min="0" step="1" defaultValue={slot.batch_approval_threshold ?? ""} /></label>
    <p className="meta">留空继承小项目（{slot.subject_settings.batch_approval_threshold ?? "无阈值"}），填 0 关闭单批阈值。</p>
    <Notice error={error} /><button disabled={busy}>保存审批设置</button>
  </form>;
}

export function SlotPage({ id, onRunsChanged }: { id: string; onRunsChanged: () => Promise<void> }) {
  const slotResource = useResource<Slot>(`/slots/${id}`, true);
  const { data: slot, refresh } = slotResource;
  const notes = useResource<{ items: Annotation[] }>(`/annotations?slot_id=${id}`, true);
  const tasks = useResource<{ items: WorkRequest[] }>(`/requests?slot_id=${id}`, true);
  const [choice, setChoice] = useState(() => readChoice(id));
  const [drawer, setDrawer] = useState(() => new URLSearchParams(location.search).has("revision") ||
    new URLSearchParams(location.search).has("image"));
  const [tab, setTab] = useState<Tab>(() => new URLSearchParams(location.search).has("image") ? "lineage" : "recipe");
  const [panel, setPanel] = useState<"approval" | "branch" | "manage" | null>(null);
  const [notice, setNotice] = useState("");
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const [highlight, setHighlight] = useState<string>();
  const [anchorVersion, setAnchorVersion] = useState(0);
  const [original, setOriginal] = useState(false);
  const viewport = useRef<PixelViewport | null>(null);
  const view = choice.view || "grid";
  const branches = slot?.branches.filter((branch) => !branch.archived_at) ?? [];
  const focused = slot?.images.find((item) => item.id === choice.image);
  const focusRevision = focused?.revision_id ?? focused?.source_revision_ids?.[0];
  const branch = slot?.branches.find((item) => item.id === choice.branch) ?? slot?.branches.find((item) =>
    item.id === focused?.import_branch_id || item.revisions.some((version) => version.id === (choice.revision ?? focusRevision))) ??
    branches.find((item) => item.id === slot?.default_branch_id);
  const independent = slot?.images.filter(isIndependent) ?? [];
  const viewingIndependent = independent.some((item) => item.id === choice.image);
  const revision = viewingIndependent ? undefined :
    branch?.revisions.find((item) => item.id === (choice.revision ?? focusRevision)) ?? branch?.revisions[0];
  const branchImages = viewingIndependent ? independent : slot?.images.filter((image) => {
    if (image.id === choice.image) return true;
    if (isIndependent(image)) return false;
    if (image.import_branch_id && image.import_branch_id !== branch?.id) return false;
    const sources = image.source_revision_ids ?? (image.revision_id ? [image.revision_id] : []);
    return sources.length ? sources.includes(revision?.id ?? "") : revision?.id === branch?.head_revision_id || !revision;
  }) ?? [];
  const image = branchImages.find((item) => item.id === choice.image) ??
    branchImages.find((item) => item.is_final) ?? branchImages.find((item) => item.revision_id === revision?.id) ?? branchImages[0];
  const active = slot?.runs.some((run) => ["queued", "sent", "pending_approval"].includes(run.status));

  useEffect(() => { sessionStorage.setItem(`slot-${id}`, JSON.stringify(choice)); }, [id, choice]);
  useEffect(() => {
    if (!active) return;
    const interval = window.setInterval(() => {
      if (!document.hidden) { void refresh(); void tasks.refresh(); }
    }, 2500);
    return () => clearInterval(interval);
  }, [active, refresh, tasks.refresh]);

  const actOnImage = useCallback(async (target: WorkImage, action: ImageAction) => {
    setError("");
    setNotice("");
    setBusy(true);
    try {
      if (action === "final") {
        await write("PUT", `/slots/${id}/final`, { image_id: target.id });
      } else if (action === "anchor") {
        if (target.locked_anchor) {
          await api(`/assets/${target.asset_sha}/tags/${encodeURIComponent(anchorTag)}`, { method: "DELETE" });
          await api(`/assets/${target.asset_sha}/tags/locked_anchor`, { method: "DELETE" });
        } else await write("PUT", `/assets/${target.asset_sha}/tags`, { tags: [anchorTag] });
        setAnchorVersion((value) => value + 1);
      } else {
        const path = `/images/${target.id}/review`;
        try { await write("PATCH", path, { review_state: action }); }
        catch (reason) {
          if (action !== "rejected" || !(reason instanceof HttpError) || reason.status !== 409) throw reason;
          if (window.confirm("此图是当前定稿。是否清除定稿并淘汰这张图？")) {
            await write("PATCH", path, { review_state: action, clear_final: true });
          }
        }
      }
      await refresh();
    } catch (reason) { setError(message(reason)); }
    finally { setBusy(false); }
  }, [id, refresh]);

  function setPixelMode(next: boolean) {
    if (!next) viewport.current = null;
    setOriginal(next);
  }

  const selectImage = useCallback((target: WorkImage, nextView = view) => {
    if (nextView !== "inspect") setPixelMode(false);
    setHighlight(undefined);
    const sources = target.source_revision_ids ?? (target.revision_id ? [target.revision_id] : []);
    const source = sources.includes(revision?.id ?? "") ? revision?.id : target.revision_id ?? sources[0];
    const owner = slot?.branches.find((item) => item.id === target.import_branch_id ||
      item.revisions.some((version) => version.id === source));
    setChoice((old) => ({ ...old, branch: owner?.id ?? branch?.id,
      revision: owner || source ? source : revision?.id ?? old.revision, image: target.id, view: nextView }));
  }, [view, revision?.id, branch?.id, slot?.branches]);

  useEffect(() => {
    function shortcuts(event: KeyboardEvent) {
      if (event.repeat || !keyAvailable(event)) return;
      if (event.key === "]") { event.preventDefault(); setDrawer((open) => !open); return; }
      if (!image || view === "compare") return;
      if (event.key === "ArrowLeft" || event.key === "ArrowRight") {
        event.preventDefault();
        const step = event.key === "ArrowLeft" ? -1 : 1;
        const adjacent = (items: WorkImage[]) => items[items.findIndex((item) => item.id === image.id) + step];
        const next = adjacent(branchImages) ?? (view === "inspect" ? adjacent(slot?.images ?? []) : undefined);
        if (next) selectImage(next);
        return;
      }
      if (view !== "grid" || busy) return;
      if (event.key === "Enter" && !(event.target instanceof HTMLElement &&
        event.target.closest('button:not(.work-thumb, .film-select[aria-pressed="true"]),a'))) {
        event.preventDefault(); selectImage(image, "inspect"); return;
      }
      const action = ({ p: "shortlisted", x: "rejected", f: "final" } as const)[event.key.toLowerCase() as "p" | "x" | "f"];
      if (action) { event.preventDefault(); void actOnImage(image, action); }
    }
    window.addEventListener("keydown", shortcuts);
    return () => window.removeEventListener("keydown", shortcuts);
  }, [view, image, busy, actOnImage, branchImages, slot?.images, selectImage]);

  async function makeBranch(name: string) {
    const created = await post<Branch>("/nodes", { kind: "branch", parent_id: id, name });
    await refresh();
    setChoice((old) => ({ ...old, branch: created.id, revision: undefined, image: undefined }));
    setPanel(null);
    setDrawer(true);
    setTab("recipe");
    return created.id;
  }

  async function changeBranch(target: Branch, action: "archive" | "restore" | "rename", name?: string) {
    setError("");
    setNotice("");
    setBusy(true);
    try {
      await write("PATCH", `/branches/${target.id}`, { action, name });
      if (action === "archive" && target.id === branch?.id) {
        setChoice({ branch: branches.find((item) => item.id !== target.id && item.name === "main")?.id, view: "grid" });
        setHighlight(undefined);
        setPixelMode(false);
      }
      await refresh();
      setNotice(action === "archive" ? `已归档「${target.name}」，可在管理分支中恢复` :
        action === "restore" ? `已恢复「${name}」` : `已改名为「${name}」`);
    } catch (reason) { setError(message(reason)); }
    finally { setBusy(false); }
  }

  async function editSaved(next: Revision, text: string) {
    setNotice(text);
    setChoice((old) => ({ ...old, branch: next.branch_id, revision: next.id, image: undefined }));
    await Promise.all([refresh(), tasks.refresh(), onRunsChanged()]);
  }

  if (!slot) return <Notice error={slotResource.error} loading={slotResource.loading} />;
  const finalImage = slot.images.find((item) => item.id === slot.final_image_id);
  const imageNotes = notes.data?.items.filter((item) => item.image_id === image?.id) ?? [];
  const revisions = slot.branches.flatMap((item) => item.revisions);
  return <div className="workbench">
    <header className="work-header">
      <div className="work-toolbar work-heading">
        <nav className="work-crumbs" aria-label="版位路径" title={Object.values(slot.path).map((node) => node.name).join(" / ")}>
          <Link to="/slots">{slot.path.project.name}</Link><h1>{slot.name}</h1></nav>
        <label className="inline-field branch-select">分支<select value={branch?.id ?? ""} onChange={(event) => {
          setHighlight(undefined);
          const next = event.currentTarget.value;
          setChoice((old) => ({ branch: next, view: old.view }));
        }}>
          {branch?.archived_at && <option disabled value={branch.id}>{branch.name}（已归档）</option>}
          {branches.map((item) => <option key={item.id} value={item.id}>{item.name}</option>)}
        </select></label>
        <button className="quiet" aria-expanded={panel === "branch"} onClick={() => setPanel(panel === "branch" ? null : "branch")}><Icon name="plus" />新建分支</button>
        <button className="quiet" aria-expanded={panel === "manage"} onClick={() => setPanel(panel === "manage" ? null : "manage")}>管理分支</button>
      </div>
      <div className="work-segments" aria-label="工作台视图">{(Object.entries(views) as [View, string][]).map(([key, name]) =>
        <button key={key} aria-pressed={view === key} onClick={() => {
          if (key !== "inspect") setPixelMode(false);
          setChoice((old) => ({ ...old, view: key }));
        }}><Icon name={key === "grid" ? "grid" : key} />{name}</button>)}</div>
      <div className="work-toolbar work-settings-actions">
        {finalImage && (image?.id !== finalImage.id || view !== "inspect") && <button className="final-action" onClick={() => {
          const sources = finalImage.source_revision_ids ?? [];
          const recorded = finalImage.revision_id ?? (sources.length === 1 ? sources[0] : undefined);
          const origin = slot.branches.find((item) => item.id === finalImage.import_branch_id ||
            item.revisions.some((version) => version.id === recorded));
          setHighlight(undefined);
          setChoice((old) => ({ ...old, branch: origin?.id ?? old.branch, revision: recorded,
            image: finalImage.id, view: "inspect" }));
          setDrawer(true);
          setTab("lineage");
        }}><Icon name="star" />查看定稿</button>}
        <button aria-expanded={panel === "approval"} onClick={() => setPanel(panel === "approval" ? null : "approval")}><Icon name="settings" />审批设置</button>
        <button className="drawer-toggle" aria-expanded={drawer} title="快捷键 ]" onClick={() => setDrawer(!drawer)}><Icon name="drawer" />配方与批注</button>
      </div>
    </header>
    {panel === "approval" && <div className="panel work-settings"><Approval key={String(slot.approval_required) + slot.batch_approval_threshold} slot={slot} saved={async () => {
      await refresh(); setPanel(null); setNotice("审批设置已保存");
    }} /></div>}
    {panel === "branch" && <form className="panel work-settings work-form" onSubmit={(event) => {
      event.preventDefault();
      const name = String(new FormData(event.currentTarget).get("branch"));
      void makeBranch(name).catch((reason) => setError(message(reason)));
    }}><label>分支名称<input name="branch" required autoFocus /></label><button>创建分支</button></form>}
    {panel === "manage" && <section className="panel branch-manager" aria-label="管理分支">
      <div className="canvas-heading"><h2>管理分支</h2><button className="quiet" onClick={() => setPanel(null)}>收起</button></div>
      <p className="meta">归档会从分支列表移除，保留图片、修订和批注。恢复时可改名。主分支始终保留。</p>
      {[...branches, ...slot.branches.filter((item) => item.archived_at)].map((item) => {
        const archived = Boolean(item.archived_at);
        const main = item.name === "main";
        return <form key={item.id + item.name + archived} onSubmit={(event) => {
          event.preventDefault();
          const name = String(new FormData(event.currentTarget).get("name")).trim();
          if (!busy && name && !main) void changeBranch(item, archived ? "restore" : "rename", name);
        }}>
          <input name="name" defaultValue={item.name} aria-label={`分支名 ${item.name}`} required disabled={main || busy} />
          <span className="meta">{archived ? "已归档 · " : item.id === branch?.id ? "当前 · " : ""}{item.revisions.length} 版</span>
          <div className="actions">{!main && <>
            <button disabled={busy}>{archived ? "恢复" : "改名"}</button>
            {!archived && <button type="button" disabled={busy || branches.length < 2}
              onClick={() => void changeBranch(item, "archive")}>归档</button>}
          </>}</div>
        </form>;
      })}
    </section>}
    {branch?.archived_at && <p className="work-notice">正在查看已归档分支「{branch.name}」。要继续发图，请在管理分支中恢复。</p>}
    <Notice error={error || slotResource.error} />
    {notice && <p className="work-notice" role="status">{notice}</p>}
    <div className={`work-layout ${drawer ? "drawer-open" : ""}`}>
      <section className="work-canvas" aria-label="主画布" data-testid="work-canvas">
        {viewingIndependent && <div className="canvas-heading">
          <span className="meta">版位独立图 · 未关联生成修订</span>
          <button onClick={() => { setHighlight(undefined); setPixelMode(false);
            setChoice({ branch: branch?.id, revision: choice.revision, view: "grid" }); }}>返回分支</button>
        </div>}
        {view === "grid" && <>
          <div className="canvas-heading"><h2>{revision ? `#${revision.seq} 候选图` : "候选图"}</h2>
            <span className="meta">{branchImages.length} 张</span></div>
          <div className="work-grid">{branchImages.map((target, index) => {
            const run = slot.runs.find((item) => item.id === target.run_id);
            const count = notes.data?.items.filter((item) => item.image_id === target.id).length;
            return <article className={`work-card ${image?.id === target.id ? "chosen" : ""}`} key={target.id}>
              <div className="work-card-media">
                <button className="work-thumb" aria-pressed={image?.id === target.id} onClick={() => selectImage(target)}>
                  <img src={assetUrl(target.asset_sha, "thumb?size=thumb")} alt={`候选图 ${index + 1}`} loading="lazy" />
                </button>
                <ShortId id={target.id} />
                <ImageBadges image={target} />
                <div className="work-card-actions">
                  <button disabled={busy} onClick={() => void actOnImage(target, "shortlisted")}><Icon name="check" />入围(P)</button>
                  <button disabled={busy} onClick={() => void actOnImage(target, "rejected")}><Icon name="close" />淘汰(X)</button>
                  <button disabled={busy} onClick={() => void actOnImage(target, "final")}><Icon name="star" />定稿(F)</button>
                  <button onClick={() => selectImage(target, "inspect")}><Icon name="inspect" />精审</button>
                  <button disabled={busy} onClick={() => void actOnImage(target, "anchor")}><Icon name="anchor" />{target.locked_anchor ? "移除锁定锚点" : "标为锁定锚点"}</button>
                </div>
              </div>
              <div className="work-card-meta"><span>{run?.model_key || (target.origin === "derived" ? "衍生" : "")}
                {typeof run?.request_quality === "string" && ` · ${run.request_quality}`}</span>
                <ImageDimensions width={target.width} height={target.height} run={run} />
                {!!count && <span>{count} 条批注</span>}</div>
            </article>;
          })}</div>
          {!branchImages.length && <p className="panel empty">{revision?.binding_status === "needs_agent" ? "发图委托已保存" : "当前修订暂无候选图"}</p>}
        </>}
        {view === "inspect" && image && branchImages.length > 1 && <div className="canvas-heading">
          <label className="inline-field inspection-picker">当前图片
            <select value={image.id} onChange={(event) => {
              const next = branchImages.find((item) => item.id === event.currentTarget.value);
              if (next) selectImage(next);
            }}>
              {branchImages.map((item, index) => <option key={item.id} value={item.id}>
                {index + 1} · {item.origin === "derived" ? "衍生图" : "候选图"} · {item.width} × {item.height} · #{item.id.slice(0, 8)}
              </option>)}
            </select>
          </label>
        </div>}
        {view === "inspect" && (image ? <InspectImage key={image.id} image={image} slotId={id} annotations={imageNotes}
          original={original} onOriginal={setPixelMode} viewport={viewport}
          highlight={highlight} onHighlight={(key) => { setHighlight(key); setDrawer(true); setTab("annotations"); }}
          onAnnotation={notes.refresh} onAnchor={() => actOnImage(image, "anchor")} onRoi={refresh} onReviewRequest={async () => {
            setNotice("审图待办已创建"); await Promise.all([tasks.refresh(), onRunsChanged()]);
          }} /> : <p className="panel empty">请选择有成图的修订</p>)}
        {view === "compare" && <Compare slot={slot} image={image} revision={revision} initialLeft={choice.compareWith}
          anchorVersion={anchorVersion} onInspect={(target) => selectImage(target, "inspect")} />}
        <div className="filmstrip" aria-label="修订胶片带">
          {independent.length > 0 && <div className="film-card independent-images">
            <button className="film-select" aria-pressed={viewingIndependent} onClick={() => selectImage(independent[0])}>
              <span className="film-images"><img src={assetUrl(independent[0].asset_sha, "thumb")} alt="" /></span>
              <span className="film-label">版位独立图<small>{independent.length} 张 · 未关联修订</small></span>
            </button>
          </div>}
          {[...(branch?.revisions ?? [])].reverse().map((item) => {
          const outputs = slot.images.filter((candidate) => candidate.revision_id === item.id ||
            candidate.source_revision_ids?.includes(item.id));
          const parent = revisions.find((version) => version.id === item.parent_id);
          const final = outputs.some((candidate) => candidate.is_final);
          const runs = slot.runs.filter((run) => run.revision_id === item.id);
          return <div key={item.id} className={`film-card${final ? " film-final" : ""}`}>
            <button className="film-select" aria-label={`修订 #${item.seq} ${item.change_note}`} aria-pressed={item.id === revision?.id} onClick={(event) => {
              const clicked = event.target instanceof HTMLImageElement ? event.target.dataset.image : undefined;
              setHighlight(undefined); setChoice((old) => ({ ...old, branch: item.branch_id, revision: item.id, image: clicked }));
            }}>
              <span className="film-images">{outputs.length ? outputs.slice(0, 3).map((cover) =>
                <img key={cover.id} data-image={cover.id} data-selected={cover.id === image?.id}
                  src={assetUrl(cover.asset_sha, "thumb?size=thumb")} alt="" loading="lazy" />) :
                <span className="filmstrip-placeholder" />}</span>
              <span className="film-label"><strong>#{item.seq}</strong> <span data-author={authorTone(item.author)}>{item.author}</span>
                {item.agent_model && <small title={item.agent_model}>{item.agent_model}</small>}
                {parent && <small>← #{parent.seq}</small>}<small title={item.change_note}>{item.change_note}</small></span>
              {final && <Icon name="star" size={14} />}
            </button>
            {!!runs.length && <div className="film-runs">{runs.map((run) => <Link key={run.id} to={`/runs/${run.id}`} label={`查看运行 ${run.model_key} ${run.id.slice(0, 8)}`}>
              <Status state={run.status} /></Link>)}</div>}
          </div>;
        })}</div>
      </section>
      <aside className="panel work-drawer" aria-label="配方与批注抽屉" hidden={!drawer}>
        <div className="drawer-header"><h2>配方与批注</h2><button className="quiet" onClick={() => setDrawer(false)}><Icon name="drawer" />收起抽屉</button></div>
        <div role="tablist" className="work-segments" aria-label="抽屉标签">{Object.entries(tabs).map(([key, label]) =>
          <button key={key} role="tab" aria-selected={tab === key} onClick={() => setTab(key as Tab)}>{label}</button>)}</div>
        {tab === "recipe" && viewingIndependent && <p className="meta">此图没有关联配方，请查看衍生谱系。</p>}
        <div hidden={tab !== "recipe" || viewingIndependent}><RecipePanel slot={slot} branch={branch} revision={revision} focusedRun={image?.run_id} visible={!viewingIndependent && drawer && tab === "recipe"} requests={tasks.data?.items ?? []}
          onSaved={editSaved} onBranch={makeBranch} /></div>
        {tab === "annotations" && <AnnotationList key={image?.id} image={image} items={imageNotes}
          highlight={highlight} onHighlight={(key) => { setHighlight(key); setChoice((old) => ({ ...old, view: "inspect" })); }}
          onChanged={notes.refresh} />}
        {tab === "lineage" && <DerivePanel slot={slot} image={image} onImported={async (result) => {
          await refresh(); selectImage(result, "inspect"); setNotice("衍生图已登记");
        }} />}
      </aside>
    </div>
  </div>;
}
