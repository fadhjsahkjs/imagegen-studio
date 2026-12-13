import { useEffect, useState } from "react";
import { assetUrl, HttpError, message, post, uploadImage, useResource,
  type Asset, type Branch, type Reference, type Revision, type Run, type RunSummary, type Slot, type WorkRequest } from "../api";
import { Fee, ImageDimensions, Link, LiteralView, Notice, Status, statusLabel } from "../ui";
import { Icon } from "../icons";

type Draft = {
  branchId: string; head: string | null; base: string; prompt: string; intent: string; note: string;
  refs: Reference[]; baseRefs: Reference[]; changes: string; question: string; assignedTo: string;
};
type EditResult = { revision: Revision; run?: Run; request?: WorkRequest };

export function RecipePanel({ slot, branch, revision, focusedRun, requests, visible, onSaved, onBranch }: {
  slot: Slot; branch?: Branch; revision?: Revision; requests: WorkRequest[];
  visible: boolean; focusedRun?: string | null;
  onSaved: (revision: Revision, notice: string) => Promise<void>; onBranch: (name: string) => Promise<string>;
}) {
  const ownRuns = slot.runs.filter((run) => run.revision_id === revision?.id);
  const runs = ownRuns.length ? ownRuns : slot.runs.filter((run) => run.status === "succeeded");
  const [picked, setPicked] = useState<Record<string, string>>({});
  const runKey = focusedRun || revision?.id || branch?.id || "";
  const run = runs.find((item) => item.id === picked[runKey]) ?? runs.find((item) => item.id === focusedRun) ?? runs[0];
  const runId = run?.id;
  useEffect(() => {
    if (runId && !picked[runKey]) setPicked((old) => ({ ...old, [runKey]: runId }));
  }, [runId, runKey, picked]);
  const detail = useResource<Run>(visible && runId ? `/runs/${runId}` : "");
  const dimensions = new Map(detail.data?.images.filter((image) => image.width && image.height)
    .map((image) => [`${image.width}×${image.height}`, image]));
  const [draft, setDraft] = useState<Draft>();
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const [conflictHead, setConflictHead] = useState("");
  const conflicted = Boolean(conflictHead);
  const latest = useResource<Revision>(conflictHead ? `/revisions/${conflictHead}` : "");
  const [forkName, setForkName] = useState("");
  const anchors = useResource<{ items: Asset[] }>(draft ? "/anchors" : "");
  const ownRevision = slot.branches.flatMap((item) => item.revisions).find((item) => item.id === run?.revision_id);
  const recipe = revision ?? ownRevision;
  const baseline = slot.runs.find((item) => item.id === draft?.base);
  const inactiveDraft = !!draft && (branch?.id !== draft.branchId || Boolean(branch.archived_at));
  const directReason = !draft ? "" : draft.changes.trim() ? "模型、渠道或参数有改动，请交给 agent。" :
    JSON.stringify(draft.refs.map(cleanRef)) !== JSON.stringify(draft.baseRefs.map(cleanRef)) ?
      "参考图的内容、顺位或分工有改动，请交给 agent。" : "";

  function start(from: RunSummary) {
    if (!branch || !recipe || !ownRevision) return;
    setDraft({ branchId: branch.id, head: branch.head_revision_id, base: from.id, prompt: recipe.prompt,
      intent: recipe.intent, note: "", refs: recipe.refs.map(cleanRef), baseRefs: ownRevision.refs.map(cleanRef),
      changes: "", question: "", assignedTo: "" });
    setError("");
    setConflictHead("");
  }

  function update(fields: Partial<Draft>) {
    setDraft((old) => old && { ...old, ...fields });
  }

  function updateRef(index: number, fields: Partial<Reference>) {
    setDraft((old) => old && { ...old, refs: old.refs.map((ref, i) => i === index ? { ...ref, ...fields } : ref) });
  }

  function move(index: number, offset: number) {
    if (!draft) return;
    const refs = [...draft.refs];
    [refs[index], refs[index + offset]] = [refs[index + offset], refs[index]];
    update({ refs });
  }

  async function save(action: "direct" | "delegate") {
    if (!draft) return;
    setBusy(true);
    setError("");
    try {
      const result = await post<EditResult>(`/slots/${slot.id}/edits`, {
        action, branch_id: draft.branchId, expected_head: draft.head, base_run_id: draft.base,
        prompt: draft.prompt, intent: draft.intent, change_note: draft.note, refs: draft.refs.map(cleanRef),
        ...(action === "delegate" ? { question: draft.question || null, assigned_to: draft.assignedTo || null,
          requested_changes: draft.changes.trim() || null } : {}),
      });
      setDraft(undefined);
      setConflictHead("");
      await onSaved(result.revision, result.run?.status === "pending_approval" ? "修订已保存，运行待批" :
        result.run ? "修订已保存，运行已排队" : "修订已保存，已交给 agent");
    } catch (reason) {
      const head = reason instanceof HttpError && reason.status === 409 ? reason.details?.head_revision_id : undefined;
      setConflictHead(typeof head === "string" ? head : "");
      setError(reason instanceof TypeError || reason instanceof SyntaxError ? "提交结果未确认，请刷新版位查看最近修订" : message(reason));
    } finally { setBusy(false); }
  }

  return <section className="drawer-body" aria-label="配方与请求">
    {recipe && <>
      <div className="canvas-heading recipe-heading"><h3>修订 #{recipe.seq}{revision ? "" : " · 对照配方"}</h3>
        <span className="badge">{ownRuns.length} 次运行</span></div>
      <dl className="recipe-values"><dt>修订意图</dt><dd>{recipe.intent || "—"}</dd><dt>改动说明</dt><dd>{recipe.change_note || "—"}</dd></dl>
      <PromptReferences key={recipe.id} prompt={recipe.prompt} refs={recipe.refs} />
    </>}
    {!!runs.length && <label className="work-form">{ownRuns.length ? "运行" : "对照运行"}<select aria-label="配方运行" value={runId ?? ""}
      onChange={(event) => setPicked((old) => ({ ...old, [runKey]: event.target.value }))}>
      {runs.map((item) => <option key={item.id} value={item.id}>{item.model_key} · {statusLabel(item.status)} · {item.id.slice(0, 8)}</option>)}
    </select></label>}
    {run && <div className="actions"><Status state={run.status} /><Link to={`/runs/${run.id}`}>查看运行</Link><Fee /></div>}
    {!!dimensions.size && <div className="badges meta">成图尺寸 {[...dimensions.values()].map((image) =>
      <ImageDimensions key={image.id} width={image.width} height={image.height} run={run} />)}</div>}
    {detail.data && <details className="request-disclosure"><summary>{ownRuns.length ? "实发请求原文" : "上版请求，仅供对照"}</summary>
      <LiteralView literal={detail.data.literal} sent={detail.data.attempts.length > 0} /></details>}
    {!draft && <button className="primary" disabled={!run || run.status !== "succeeded" || !branch || Boolean(branch.archived_at)} onClick={() => run && start(run)}>编辑配方</button>}
    {!run && <p className="meta">可从本版位已完成的运行开始编辑配方。</p>}
    {draft && <div className="recipe-edit work-form">
      <h3>编辑配方</h3>
      <p className="work-notice">基线运行 #{draft.base.slice(0, 8)} · {baseline?.model_key}
        {typeof baseline?.request_size === "string" && ` · ${baseline.request_size}`}
        {typeof baseline?.request_quality === "string" && ` · ${baseline.request_quality}`}
        {` · 分支 ${slot.branches.find((item) => item.id === draft.branchId)?.name || "—"}`}</p>
      <label>提示词<textarea rows={5} value={draft.prompt} onChange={(event) => update({ prompt: event.target.value })} /></label>
      <label>意图<input value={draft.intent} onChange={(event) => update({ intent: event.target.value })} /></label>
      <label>改动说明<input value={draft.note} onChange={(event) => update({ note: event.target.value })} /></label>
      {draft.refs.map((ref, index) => <fieldset key={index} className="work-form">
        <legend>参考图 {index + 1}</legend>
        {/^[a-f0-9]{64}$/.test(ref.asset_sha) && <img className="ref-thumb" src={assetUrl(ref.asset_sha, "thumb")} alt={`编辑参考图 ${index + 1}`} />}
        <label>参考图 SHA<input value={ref.asset_sha} onChange={(event) => updateRef(index, { asset_sha: event.target.value })} /></label>
        <label>角色<input value={ref.role} onChange={(event) => updateRef(index, { role: event.target.value })} /></label>
        <label>分工<input value={ref.instruction} onChange={(event) => updateRef(index, { instruction: event.target.value })} /></label>
        <label>用文件替换<input type="file" accept="image/png,image/jpeg,image/webp" disabled={busy} onChange={async (event) => {
          const file = event.target.files?.[0];
          if (!file) return;
          setBusy(true);
          try { updateRef(index, { asset_sha: await uploadImage(file) }); }
          catch (reason) { setError(message(reason)); }
          finally { setBusy(false); }
        }} /></label>
        <div className="actions">
          <button disabled={busy || index === 0} onClick={() => move(index, -1)}>上移</button>
          <button disabled={busy || index === draft.refs.length - 1} onClick={() => move(index, 1)}>下移</button>
          <button disabled={busy} onClick={() => update({ refs: draft.refs.filter((_, i) => i !== index) })}>移除参考图</button>
        </div>
      </fieldset>)}
      <div className="actions"><button disabled={busy} onClick={() => update({ refs: [...draft.refs, { asset_sha: "", role: "", instruction: "" }] })}>添加参考图</button></div>
      {!!anchors.data?.items.length && <label>从锁定锚点添加<select value="" onChange={(event) => {
        if (event.target.value) update({ refs: [...draft.refs, { asset_sha: event.target.value, role: "锁定锚点", instruction: "" }] });
      }}><option value="">选择锚点</option>{anchors.data.items.map((item) =>
        <option key={item.sha256} value={item.sha256}>{item.sha256.slice(0, 12)} · {item.width} × {item.height}</option>)}</select></label>}
      <label>模型、渠道或参数说明<input value={draft.changes} onChange={(event) => update({ changes: event.target.value })} /></label>
      <label>给 agent 的问题<input value={draft.question} onChange={(event) => update({ question: event.target.value })} /></label>
      <label>指定对象<input placeholder="可选，仅作交接提示" value={draft.assignedTo} onChange={(event) => update({ assignedTo: event.target.value })} /></label>
      {directReason && <p className="work-notice">{directReason}</p>}
      <Notice error={error} />
      {conflicted && <div className="work-form">
        <p>分支已有新修订，当前草稿已保留。</p>
        <Notice error={latest.error} loading={latest.loading} />
        {latest.error && <button onClick={() => void latest.refresh()}>重新读取最新修订</button>}
        {latest.data?.id === conflictHead && <>
          <details><summary>查看新修订 #{latest.data.seq} · {latest.data.change_note || latest.data.intent || latest.data.author}</summary>
            <p className="literal-value">{latest.data.prompt}</p></details>
          <p className="meta">保留原配方和参考图，继续时会新增修订，不覆盖其他人的版本。核对后再发图。</p>
          <button disabled={busy || inactiveDraft} onClick={() => {
            update({ head: conflictHead }); setConflictHead(""); setError("");
          }}>保留草稿并继续当前分支</button>
        </>}
        <label>另开分支名称<input value={forkName} onChange={(event) => setForkName(event.target.value)} /></label>
        <button disabled={busy || !forkName.trim()} onClick={async () => {
          setBusy(true);
          try { update({ branchId: await onBranch(forkName), head: null }); setConflictHead(""); setError(""); }
          catch (reason) { setError(message(reason)); }
          finally { setBusy(false); }
        }}>保留草稿并新建分支</button>
      </div>}
      <div className="actions recipe-submit">
        {inactiveDraft && <p className="work-notice">请先切回草稿所属分支，已归档的分支可在管理分支中恢复。</p>}
        <button className="primary" disabled={busy || inactiveDraft || conflicted || Boolean(directReason)} onClick={() => void save("direct")}><Icon name="arrow" />直接发</button>
        <button disabled={busy || inactiveDraft || conflicted || draft.refs.some((ref) => !/^[a-f0-9]{64}$/.test(ref.asset_sha.trim()))}
          onClick={() => void save("delegate")}>交给 agent</button>
        <button disabled={busy} onClick={() => { setDraft(undefined); setError(""); }}>关闭编辑</button>
      </div>
    </div>}
    {!!requests.length && <><h3>协作待办</h3><ul className="work-requests">{requests.map((item) => <li key={item.id}>
      <div className="actions"><strong>{item.type === "generate" ? "发图委托" : "审图待办"}</strong><Status state={item.status} />
        {item.run_id && <Link to={`/runs/${item.run_id}`}>查看关联运行</Link>}</div>
      {item.assigned_to && <p className="meta">原指定给 {item.assigned_to} · 可由其他会话接续</p>}
      {item.submitted_by && <p className="meta">提交者 {[item.submitted_by, item.agent_model].filter(Boolean).join(" · ")}</p>}
      {item.question && <p className="literal-value">{item.question}</p>}
    </li>)}</ul></>}
  </section>;
}

const referenceMention = /参考图\s*[#＃]?\s*([\d０-９]+|[零一二两三四五六七八九十]+)|第\s*([\d０-９]+|[零一二两三四五六七八九十]+)\s*张/g;

function referenceNumber(value: string) {
  const normalized = value.normalize("NFKC");
  if (/^\d+$/.test(normalized)) return Number(normalized);
  const digits = "零一二三四五六七八九";
  const [tens, ones] = normalized.replaceAll("两", "二").split("十");
  const digit = (text: string) => text ? digits.indexOf(text) : 0;
  return ones === undefined ? digit(tens) : 10 * (tens ? digit(tens) : 1) + digit(ones);
}

function PromptReferences({ prompt, refs }: { prompt: string; refs: Reference[] }) {
  const [hover, setHover] = useState<number>();
  const [focus, setFocus] = useState<number>();
  const segments = [];
  let offset = 0;
  for (const match of prompt.matchAll(referenceMention)) {
    const number = referenceNumber(match[1] ?? match[2]);
    const exists = number >= 1 && number <= refs.length;
    segments.push(prompt.slice(offset, match.index));
    segments.push(<mark key={match.index} className={exists ? "reference-mention" : "reference-mention missing"}
      data-reference={number} data-tone={(number - 1) % 4} data-linked={exists && (hover === number || focus === number)}
      title={exists ? `参考图 ${number} · ${refs[number - 1].role || "参考图"}` : `缺少参考图 ${number}`}
      tabIndex={exists ? 0 : undefined} onMouseEnter={() => setHover(number)} onMouseLeave={() => setHover(undefined)}
      onFocus={() => setFocus(number)} onBlur={() => setFocus(undefined)}>{match[0]}{!exists && <sup aria-label="缺少参考图">?</sup>}</mark>);
    offset = match.index + match[0].length;
  }
  segments.push(prompt.slice(offset));
  return <>
    <h3>完整提示词</h3><p className="literal-value recipe-prompt">{segments}</p>
    {!!refs.length && <><h3>有序参考图</h3><ol className="ordered-refs recipe-refs">{refs.map((ref, index) => {
      const number = index + 1;
      return <li key={index} data-reference={number} data-tone={index % 4} data-linked={hover === number || focus === number}
        tabIndex={0} onMouseEnter={() => setHover(number)} onMouseLeave={() => setHover(undefined)}
        onFocus={() => setFocus(number)} onBlur={() => setFocus(undefined)}>
        <span className="reference-index" aria-hidden="true">{number}</span>
        <img src={assetUrl(ref.asset_sha, "thumb?size=thumb")} alt={`参考图 ${number}`} loading="lazy" />
        <div><strong>{ref.role || "参考图"}</strong><p>{ref.instruction}</p></div>
      </li>;
    })}</ol></>}
  </>;
}

function cleanRef({ asset_sha, role, instruction }: Reference): Reference {
  return { asset_sha: asset_sha.trim(), role, instruction };
}
