import { useDeferredValue, useState, type FormEvent } from "react";
import { api, assetUrl, message, useResource, write, type Asset, type AssetUses } from "../api";
import { Link, Notice, ShortId } from "../ui";
import { Icon } from "../icons";
import { MediumSurface, OriginalSurface, type Region } from "./ImageSurfaces";
import { CopyPreview } from "../CopyPreview";

const anchor = "锁定锚点";
const tagName = (tag: string) => tag === "locked_anchor" ? anchor : tag;
const bytes = new Intl.NumberFormat("zh-CN");

export function Assets({ initial }: { initial?: string }) {
  const [legacy, setLegacy] = useState(false);
  return <div className="workbench asset-library">
    <div className="page-heading"><h1>资产库</h1></div>
    <div className="work-segments asset-sections" aria-label="资产库视图">
      <button aria-pressed={!legacy} onClick={() => setLegacy(false)}><Icon name="grid" />素材与成图</button>
      <button aria-pressed={legacy} onClick={() => setLegacy(true)}><Icon name="folder" />旧图目录索引</button>
    </div>
    {legacy ? <LegacyIndex /> : <AssetCatalogue initial={initial} />}
  </div>;
}

type LegacyItem = { source: string; rel_path: string; sha256: string; asset_sha: string | null;
  preview_sha: string | null; note: string | null };

function LegacyIndex() {
  const [query, setQuery] = useState("");
  const [source, setSource] = useState("");
  const q = useDeferredValue(query.trim());
  const device = useDeferredValue(source.trim());
  const params = new URLSearchParams({ q, source: device });
  const list = useResource<{ items: LegacyItem[] }>(`/legacy-index?${params}`, true);
  return <section aria-label="旧图目录索引">
    <div className="panel asset-filters legacy-filters">
      <label>关键词<input type="search" placeholder="目录、文件名或备注" value={query}
        onChange={(event) => setQuery(event.target.value)} /></label>
      <label>来源设备<input type="search" placeholder="输入完整来源名称" value={source}
        onChange={(event) => setSource(event.target.value)} /></label>
    </div>
    <Notice error={list.error} loading={list.loading && !list.data} />
    {list.data && !list.data.items.length && <p className="empty">没有符合条件的旧图</p>}
    <div className="asset-grid">{list.data?.items.map((item) => {
      const preview = item.preview_sha ?? item.asset_sha;
      return <article className="asset-card panel legacy-card" key={JSON.stringify([item.source, item.rel_path])}>
        {preview ? <a href={assetUrl(preview, "thumb?size=medium")} target="_blank" rel="noreferrer"
          aria-label={`打开 ${item.rel_path}`}>
          <img src={assetUrl(preview, "thumb")} alt="" loading="lazy" />
        </a> : <span className="asset-placeholder meta">仅目录记录</span>}
        <div><strong>{item.rel_path}</strong><span className="meta">{item.source}</span>
          {item.note && <span className="meta">{item.note}</span>}
          {item.asset_sha && <a href={assetUrl(item.asset_sha, "content")} download>下载原图</a>}</div>
      </article>;
    })}</div>
  </section>;
}

function AssetCatalogue({ initial }: { initial?: string }) {
  const [query, setQuery] = useState("");
  const [tags, setTags] = useState<string[]>([]);
  const [role, setRole] = useState("");
  const [sha, setSha] = useState(initial);
  const q = useDeferredValue(query);
  const params = new URLSearchParams({ q, role });
  tags.forEach((tag) => params.append("tag", tag));
  const list = useResource<{ items: Asset[]; tags: string[]; roles: string[] }>(`/assets?${params}`, true);
  const options = list.data;
  const [lastList, setLastList] = useState<typeof options>();
  if (options && lastList !== options) setLastList(options);
  const facets = options ?? lastList;
  const tagOptions = [anchor, ...new Set((facets?.tags ?? []).map(tagName).filter((tag) => tag !== anchor))];
  const roleOptions = facets?.roles ?? [];

  return <div className="asset-browse">
    <div className="panel asset-filters">
      <label>关键词<input type="search" placeholder="SHA、标签、角色或分工" value={query}
        onChange={(event) => setQuery(event.target.value)} /></label>
      <label>按标签筛选<select value="" onChange={(event) => {
        if (event.target.value) setTags([...new Set([...tags, event.target.value])]);
      }}><option value="">添加标签筛选</option>{tagOptions.map((tag) =>
        <option key={tag} value={tag} disabled={tags.includes(tag)}>{tag}</option>)}</select></label>
      <label>按引用角色筛选<select value={role} onChange={(event) => setRole(event.target.value)}>
        <option value="">所有角色</option>{roleOptions.map((value) => <option key={value}>{value}</option>)}</select></label>
      <div className="actions asset-filter-tags" aria-label="常用标签">{tagOptions.slice(0, 6).filter((tag) => !tags.includes(tag)).map((tag) =>
        <button className="quiet" key={tag} onClick={() => setTags([...tags, tag])}>{tag}</button>)}</div>
      {tags.length > 0 && <div className="actions asset-filter-tags">{tags.map((tag) =>
        <button key={tag} onClick={() => setTags(tags.filter((value) => tag !== value))}>移除筛选「{tag}」</button>)}</div>}
    </div>
    <div className={`asset-layout${sha ? " has-asset" : ""}`}>
      <section aria-label="资产列表">
        <Notice error={list.error} loading={list.loading && !options} />
        {options && !options.items.length && <p className="empty">没有符合条件的资产</p>}
        <div className="asset-grid asset-wall">{options?.items.map((item) => <button key={item.sha256}
          aria-pressed={item.sha256 === sha} className="asset-card panel" onClick={() => setSha(item.sha256)}>
          {item.width ? <img src={assetUrl(item.sha256, "thumb")} alt="" loading="lazy" /> : <span className="asset-placeholder">HTML</span>}
          <div className="asset-card-caption"><span className={item.tags.length ? "asset-tags" : "mono"}>
            {item.tags.map(tagName).join(" · ") || `#${item.sha256.slice(0, 8)}`}</span>
            <span>{item.width ? `${item.width} × ${item.height} · ` : ""}{item.use_count} 次配方引用</span></div>
        </button>)}</div>
      </section>
      {sha && <AssetDetail key={sha} sha={sha} markInitially={sha === initial && new URLSearchParams(location.search).has("roi")}
        onClose={() => setSha(undefined)} onChanged={list.refresh} />}
    </div>
  </div>;
}

function AssetDetail({ sha, markInitially, onClose, onChanged }: {
  sha: string; markInitially: boolean; onClose: () => void; onChanged: () => Promise<void>;
}) {
  const asset = useResource<Asset>(`/assets/${sha}`);
  const uses = useResource<AssetUses>(`/assets/${sha}/uses`);
  const [mark, setMark] = useState(markInitially);
  const [original, setOriginal] = useState(false);
  const [pending, setPending] = useState<Region>();
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");

  async function change(action: () => Promise<unknown>) {
    setError(""); setBusy(true);
    try { await action(); await Promise.all([asset.refresh(), onChanged()]); }
    catch (reason) { setError(message(reason)); }
    finally { setBusy(false); }
  }

  function addTag(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const form = event.currentTarget;
    const tag = String(new FormData(form).get("tag")).trim();
    if (!tag) return;
    void change(async () => { await write("PUT", `/assets/${sha}/tags`, { tags: [tag] }); form.reset(); });
  }

  const item = asset.data;
  const image = item?.width && item.height ? { asset_sha: sha, width: item.width, height: item.height } : null;
  const rect = item?.face_roi;
  return <aside className="panel asset-detail" aria-label="资产详情">
    <div className="canvas-heading"><h2>资产详情</h2><button className="quiet" onClick={onClose}><Icon name="close" />关闭详情</button></div>
    <Notice error={error || asset.error} loading={asset.loading && !item} />
    {item && <>
      {image && <CopyPreview sha={sha} />}
      {image && (mark ? <>
        <p className="meta">拖拽框选脸部后保存</p>
        <div className="inspection-stack">
          <MediumSurface image={image} mode="rect" pending={pending} onRegion={setPending} />
          {original && <OriginalSurface image={image} mode="rect" pending={pending} onRegion={setPending} />}
        </div>
        <div className="actions">
          <button onClick={() => setOriginal(!original)}>{original ? "返回中图" : "1:1 原像素精审"}</button>
          <button className="primary" disabled={busy || pending?.kind !== "rect"} onClick={() => void change(async () => {
            if (pending?.kind !== "rect") return;
            await write("PATCH", `/assets/${sha}/roi`, { face_roi: pending.rect });
            setMark(false); setOriginal(false); setPending(undefined);
          })}>保存脸部框</button>
          <button onClick={() => { setMark(false); setOriginal(false); setPending(undefined); }}>取消框选</button>
        </div>
      </> : <img className="asset-detail-preview" src={assetUrl(sha, "thumb")} alt="资产预览" />)}
      <p className="meta">{image ? `${image.width} × ${image.height} px · ` : ""}{bytes.format(item.bytes)} 字节</p>
      <div><ShortId id={sha} /></div>
      {image && <div className="actions">
        <span className="meta">{rect ? `脸部框 ${rect.w} × ${rect.h} px · (${rect.x}, ${rect.y})` : "未标脸部框"}</span>
        {!mark && <button onClick={() => setMark(true)}>{rect ? "重选脸部框" : "框选脸部"}</button>}
        {rect && <button disabled={busy} onClick={() => void change(() =>
          write("PATCH", `/assets/${sha}/roi`, { face_roi: null }))}>清除脸部框</button>}
      </div>}
      <h3>标签</h3>
      <div className="actions">{item.tags.map((tag) => <button key={tag} disabled={busy}
        aria-label={`移除标签「${tagName(tag)}」`} onClick={() => void change(() =>
          api(`/assets/${sha}/tags/${encodeURIComponent(tag)}`, { method: "DELETE" }))}>{tagName(tag)} ×</button>)}</div>
      <form className="actions asset-tag-form" onSubmit={addTag}>
        <label>新标签<input name="tag" required /></label><button disabled={busy}>添加标签</button>
      </form>
      <h3>引用反查</h3>
      <Notice error={uses.error} loading={uses.loading && !uses.data} />
      {uses.data && <Uses data={uses.data} />}
    </>}
  </aside>;
}

function Uses({ data }: { data: AssetUses }) {
  return <div className="asset-uses">
    <h4>配方引用</h4>
    {data.revisions.length ? <ul>{data.revisions.map((use) => <li key={`${use.revision_id}-${use.ordinal}`}>
      <Link to={`/slots/${use.slot_id}?branch=${use.branch_id}&revision=${use.revision_id}`}>
        {Object.values(use.path).map((node) => node.name).join(" / ")}</Link>
      <p>修订 #{use.seq} · 顺位 {use.ordinal + 1} · {use.role || "参考图"}</p>
      {use.instruction && <p className="meta literal-value">{use.instruction}</p>}
    </li>)}</ul> : <p className="meta">暂无配方引用</p>}
    <h4>衍生使用</h4>
    {data.operations.length ? <ul>{data.operations.map((use) => <li key={`${use.operation_id}-${use.ordinal}`}>
      <p>{use.kind} · 顺位 {use.ordinal + 1} · {use.role}</p>
      {use.slot_id && (use.output_image_ids.length ? use.output_image_ids.map((id) =>
        <p key={id}><Link to={`/slots/${use.slot_id}?image=${id}`}>查看衍生成图 {id.slice(0, 8)}</Link></p>) :
        <Link to={`/slots/${use.slot_id}`}>打开版位</Link>)}
    </li>)}</ul> : <p className="meta">暂无衍生使用</p>}
    {data.images.length > 0 && <><h4>产出记录</h4><ul>{data.images.map((image) => <li key={image.image_id}>
      <Link to={`/slots/${image.slot_id}?image=${image.image_id}`}>查看成图 {image.image_id.slice(0, 8)}</Link>
      {image.is_final ? <span className="badge final-mark">定稿</span> : null}</li>)}</ul></>}
  </div>;
}
