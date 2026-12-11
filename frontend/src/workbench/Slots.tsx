import { useState } from "react";
import { assetUrl, message, useResource, write, type Project, type SlotCard, type Subject } from "../api";
import { Icon } from "../icons";
import { Fee, Link, Notice } from "../ui";

function SlotTile({ slot }: { slot: SlotCard }) {
  const cover = slot.final_image_id ? slot.cover_sha : slot.shortlist_sha ?? slot.cover_sha;
  return <Link to={`/slots/${slot.id}`} className="panel slot-card">
    <div className="slot-cover">{cover ? <img src={assetUrl(cover, "thumb?size=thumb")} alt="" loading="lazy" /> :
      <Icon name="folder" size={30} />}
      <span className="slot-code">#{slot.id.slice(0, 8)}</span>
      {slot.final_image_id && <span className="badge final-mark"><Icon name="star" size={13} />定稿</span>}</div>
    <div className="slot-card-body"><h3>{slot.name}</h3>
      <p className="meta slot-branches" title={slot.branches.map((branch) => branch.name).join(" / ")}>
        {slot.branches.map((branch) => branch.name).slice(0, 3).join(" / ")}{slot.branches.length > 3 && ` · 共 ${slot.branches.length} 个分支`}</p>
      <p className="meta">{slot.run_count} 次运行 · {slot.unresolved_annotations_count} 条未解决批注</p><Fee />
    </div>
  </Link>;
}

function SubjectApproval({ subject, refresh }: { subject: Subject; refresh: () => Promise<void> }) {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [saved, setSaved] = useState(false);
  return <details className="panel subject-approval">
    <summary><Icon name="settings" /> 小项目审批 · {subject.approval_required ? "已开启" : "已关闭"}
      {subject.batch_approval_threshold != null && ` · 单批阈值 ${subject.batch_approval_threshold} 张`}</summary>
    <form className="actions" key={`${subject.approval_required}/${subject.batch_approval_threshold}`} onSubmit={async (event) => {
      event.preventDefault();
      const form = new FormData(event.currentTarget);
      const limit = form.get("threshold");
      setBusy(true); setError(""); setSaved(false);
      try {
        await write("PATCH", `/subjects/${subject.id}/settings`, {
          approval_required: form.has("approval"), batch_approval_threshold: limit ? Number(limit) : null,
        });
        await refresh(); setSaved(true);
      } catch (reason) { setError(message(reason)); }
      finally { setBusy(false); }
    }}>
      <label className="check-field"><input type="checkbox" name="approval" defaultChecked={Boolean(subject.approval_required)} />开启审批</label>
      <label className="inline-field">单批审批阈值<input name="threshold" type="number" min={1} step={1}
        placeholder="无阈值" defaultValue={subject.batch_approval_threshold ?? ""} /></label>
      <button className="primary" disabled={busy}>保存小项目审批</button>
      {saved && <span className="badge shortlist" role="status">审批设置已保存</span>}
      <Notice error={error} />
    </form>
  </details>;
}

export function Slots() {
  const { data, error, loading, refresh } = useResource<{ projects: Project[] }>("/tree", true);
  const [projectId, setProjectId] = useState<string>();
  const [subjectId, setSubjectId] = useState<string>();
  const projects = data?.projects ?? [];
  const project = projects.find((item) => item.id === projectId);
  const subject = project?.subjects.find((item) => item.id === subjectId) ??
    (project?.subjects.length === 1 ? project.subjects[0] : undefined);
  const filtered = project ? [project] : projects;
  return <>
    <div className="page-heading"><div className="heading-title"><h1>版位</h1><Fee /></div></div>
    <Notice error={error} loading={loading && !data} />
    <div className="project-layout">
      <aside className="panel project-tree" aria-label="项目与版位树">
        <button className="quiet" aria-pressed={!project} onClick={() => { setProjectId(undefined); setSubjectId(undefined); }}>
          <Icon name="layers" />全部项目</button>
        {projects.map((item) => <div className="tree-project" key={item.id}>
          <button className="quiet" aria-pressed={item.id === projectId && !subjectId} onClick={() => {
            setProjectId(item.id); setSubjectId(undefined);
          }}><Icon name="folder" />{item.name}</button>
          {item.subjects.map((group) => <div className="tree-subject" key={group.id}>
            <button className="quiet" aria-pressed={group.id === subjectId} onClick={() => {
              setProjectId(item.id); setSubjectId(group.id);
            }}>{group.name}</button>
            {group.directions.flatMap((direction) => direction.slots.map((slot) => <Link key={slot.id} to={`/slots/${slot.id}`}>
              <span>{slot.name}</span>{slot.final_image_id && <span className="tree-final" title="已有定稿"><Icon name="star" size={13} /></span>}
              {!!slot.unresolved_annotations_count && <span className="badge" title="未解决批注">{slot.unresolved_annotations_count}</span>}
              {!!slot.pending_count && <span className="badge action" title="待处理">{slot.pending_count}</span>}
            </Link>))}
          </div>)}
        </div>)}
      </aside>
      <div className="slot-overview">
        {subject && <SubjectApproval key={subject.id} subject={subject} refresh={refresh} />}
        {filtered.map((item) => <section key={item.id}>
          <h2>{item.name}</h2>
          {(subject ? [subject] : item.subjects).flatMap((group) => group.directions.map((direction) => <section key={direction.id}>
            {(item.subjects.length > 1 || group.directions.length > 1) && <h3>
              {[item.subjects.length > 1 && group.name, group.directions.length > 1 && direction.name].filter(Boolean).join(" / ")}</h3>}
            <div className="slot-cards">{direction.slots.map((slot) => <SlotTile key={slot.id} slot={slot} />)}</div>
          </section>))}
        </section>)}
        {data && !filtered.some((item) => (subject ? [subject] : item.subjects).some((group) => group.directions
          .some((direction) => direction.slots.length))) && <p className="panel empty">暂无版位</p>}
      </div>
    </div>
  </>;
}
