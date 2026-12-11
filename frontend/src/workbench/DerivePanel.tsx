import { useRef, useState, type FormEvent } from "react";
import { apiRoot, assetUrl, message, post, uploadImage, useResource, type Lineage, type Slot, type WorkImage } from "../api";
import { Link, LiteralView, Notice } from "../ui";

const kinds: Record<string, string> = { upscale: "超分", inpaint: "修补", retouch: "修图", composite: "合成",
  crop: "裁切", pad: "补边", blur_head: "头部羽化", chroma: "绿幕抠图" };

function LineageNode({ node }: { node: Lineage }) {
  return <div className="lineage-node">
    <a href={assetUrl(node.image.asset_sha, "content")} download aria-label="下载此谱系成图">
      <img src={assetUrl(node.image.asset_sha, "thumb")} alt={node.operation ? "衍生成图" : "来源成图"} loading="lazy" />
    </a>
    {!node.source_recorded && <p className="meta">来源未记录</p>}
    {!node.source_recorded && node.image.note && <p className="meta literal-value">{node.image.note}</p>}
    {node.operation && <>
      <strong>{kinds[node.operation.kind] || node.operation.kind}</strong>
      <p>{[node.operation.tool_name, node.operation.tool_version, node.operation.model_name,
        node.operation.scale_factor && `${node.operation.scale_factor}×`].filter(Boolean).join(" · ")}</p>
      {node.operation.note && <p>{node.operation.note}</p>}
      {Object.keys(node.operation.params).length > 0 && <details><summary>操作参数</summary>
        <pre>{JSON.stringify(node.operation.params, null, 2)}</pre></details>}
      {node.inputs?.length ? <ol className="lineage-inputs">{node.inputs.map((input) => <li key={input.ordinal}>
        <strong>{input.role}</strong>{input.lineage ? <LineageNode node={input.lineage} /> :
          <a href={assetUrl(input.asset_sha, "content")} download><img src={assetUrl(input.asset_sha, "thumb")} alt="输入资产" /></a>}
      </li>)}</ol> : <p className="meta">无已登记的输入</p>}
    </>}
    {node.run && node.revision && <>
      <p><Link to={`/runs/${node.run.id}`}>原始运行 · {node.run.model_key}</Link></p>
      <section aria-label="原始配方"><strong>修订 #{node.revision.seq}</strong><p className="literal-value">{node.revision.prompt}</p></section>
      {!!node.revision.refs.length && <ol className="lineage-refs">{node.revision.refs.map((ref, index) => <li key={index}>
        <a href={assetUrl(ref.asset_sha, "content")} download>{ref.role || "参考图"}</a> {ref.instruction}</li>)}</ol>}
      <details><summary>来源实发请求</summary><LiteralView literal={node.run.literal} sent={node.run.attempts.length > 0} /></details>
    </>}
  </div>;
}

export function DerivePanel({ slot, image, onImported }: { slot: Slot; image?: WorkImage;
  onImported: (image: WorkImage) => Promise<void> }) {
  const lineage = useResource<Lineage>(image ? `/images/${image.id}/lineage` : "", true);
  return <div className="drawer-body">
    <h3>当前图谱系</h3>
    {image && <div className="actions"><a className="button" href={`${apiRoot}/images/${image.id}/export.png`}
      download>导出含元数据 PNG</a></div>}
    <Notice error={lineage.error} loading={Boolean(image) && lineage.loading && !lineage.data} />
    {lineage.data ? <LineageNode node={lineage.data} /> : !image && <p className="meta">请选择成图查看谱系</p>}
    <ImportForm key={image?.id} slot={slot} image={image} onImported={onImported} />
  </div>;
}

function ImportForm({ slot, image, onImported }: { slot: Slot; image?: WorkImage;
  onImported: (image: WorkImage) => Promise<void> }) {
  const [file, setFile] = useState<File>();
  const [dragging, setDragging] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [source, setSource] = useState(image?.id ?? "");
  const [extra, setExtra] = useState<string[]>([]);
  const [extraAssets, setExtraAssets] = useState<number[]>([]);
  const nextAsset = useRef(0);

  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!file || busy) return;
    const form = new FormData(event.currentTarget);
    const get = (key: string) => form.get(key) || null;
    setBusy(true); setError("");
    try {
      const params: unknown = JSON.parse(String(get("params") || "{}"));
      if (typeof params !== "object" || params === null || Array.isArray(params)) throw new Error("操作参数须为 JSON 对象");
      const assets = extraAssets.map((id) => {
        const value = String(get(`sha-${id}`) ?? "").trim();
        const input = form.get(`file-${id}`);
        const localFile = input instanceof File && input.size ? input : undefined;
        if (localFile ? Boolean(value) : !/^[0-9a-f]{64}$/.test(value)) {
          throw new Error("每个输入资产请选择文件或填写已入库的 SHA-256");
        }
        return { value, localFile, role: String(get(`role-${id}`) ?? "合成输入") };
      });
      const sha = await uploadImage(file);
      const inputs: { asset_sha: string; image_id?: string; role: string }[] = [source, ...extra].flatMap((id) =>
        slot.images.filter((item) => item.id === id).map((item) => ({
        asset_sha: item.asset_sha, image_id: item.id, role: id === source ? "底图" : String(get(`image-role-${id}`) ?? "合成输入"),
      })));
      for (const item of assets) {
        inputs.push({ asset_sha: item.localFile ? await uploadImage(item.localFile) : item.value, role: item.role });
      }
      const result = await post<{ image: WorkImage }>("/operations/import", {
        slot_id: slot.id, kind: form.get("kind"), output_asset_sha: sha, inputs, params,
        tool_name: get("tool"), tool_version: get("version"), model_name: get("model"),
        scale_factor: get("scale") ? Number(get("scale")) : null, note: get("note"), set_as_final: form.has("final"),
      });
      setFile(undefined);
      await onImported(result.image);
    } catch (reason) { setError(message(reason)); }
    finally { setBusy(false); }
  }

  return <form className="work-form upload-form" onSubmit={(event) => void submit(event)}>
    <h3>上传衍生图</h3>
    <label className={`drop-area ${dragging ? "dragging" : ""}`} onDragOver={(event) => { event.preventDefault(); setDragging(true); }}
      onDragLeave={() => setDragging(false)} onDrop={(event) => {
        event.preventDefault(); setDragging(false); if (!busy) setFile(event.dataTransfer.files[0]);
      }}>拖入修图或选择文件<input type="file" accept="image/png,image/jpeg,image/webp" disabled={busy}
        onChange={(event) => setFile(event.target.files?.[0])} /></label>
    {file && <p className="meta">已选择 {file.name}</p>}
    <label>操作类型<select name="kind">{Object.entries(kinds).map(([value, label]) => <option key={value} value={value}>{label}</option>)}</select></label>
    <label>来源成图<select value={source} onChange={(event) => { setSource(event.target.value); setExtra(extra.filter((id) => id !== event.target.value)); }}>
      <option value="">无已知来源</option>{slot.images.map((item, index) => <option value={item.id} key={item.id}>
        {item.id === image?.id ? "当前成图" : `成图 ${index + 1}`} · {item.id.slice(0, 8)}
      </option>)}</select></label>
    {slot.images.some((item) => item.id !== source) && <details><summary>其他输入成图</summary>
      {slot.images.map((item, index) => item.id !== source && <div key={item.id}>
        <label className="check-field"><input type="checkbox" checked={extra.includes(item.id)}
          onChange={(event) => setExtra(event.target.checked ? [...extra, item.id] : extra.filter((id) => id !== item.id))} />
          成图 {index + 1} · {item.id.slice(0, 8)}</label>
        {extra.includes(item.id) && <label>输入角色<input name={`image-role-${item.id}`} placeholder="例如修补块" /></label>}
      </div>)}
    </details>}
    {extraAssets.map((id) => <fieldset className="work-form" key={id}><legend>输入资产</legend>
      <label>输入角色<input name={`role-${id}`} placeholder="例如遮罩" /></label>
      <label>现有资产 SHA-256<input name={`sha-${id}`} /></label>
      <label>或选择输入文件<input type="file" name={`file-${id}`} accept="image/png,image/jpeg,image/webp" /></label>
      <button type="button" disabled={busy} onClick={() => setExtraAssets(extraAssets.filter((key) => key !== id))}>移除输入资产</button>
    </fieldset>)}
    <button type="button" disabled={busy} onClick={() => setExtraAssets([...extraAssets, nextAsset.current++])}>添加输入资产</button>
    <label>工具<input name="tool" placeholder="Upscayl" /></label>
    <label>工具版本<input name="version" /></label>
    <label>模型<input name="model" placeholder="digital-art-4x" /></label>
    <label>倍率<input name="scale" type="number" min="0.0001" step="any" /></label>
    <label>备注<input name="note" /></label>
    <details><summary>操作参数</summary><label>参数 JSON<textarea name="params" rows={2} placeholder='{"pos": [40, 30]}' /></label></details>
    <label className="check-field"><input name="final" type="checkbox" />同时设为版位定稿</label>
    <Notice error={error} />
    <button className="primary" disabled={!file || busy}>{busy ? "正在上传…" : "上传并登记"}</button>
  </form>;
}
