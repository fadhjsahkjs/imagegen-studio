import { useCallback, useEffect, useRef, useState } from "react";

export const apiRoot = "/api/v1";

export class HttpError extends Error {
  constructor(public status: number, message: string, public details?: Record<string, unknown>) {
    super(message);
  }
}

export async function api<T>(path: string, options?: RequestInit): Promise<T> {
  const response = await fetch(apiRoot + path, { cache: "no-store", ...options });
  if (!response.ok) {
    if (response.status === 401 && path !== "/auth/session") {
      window.dispatchEvent(new Event("studio-session-expired"));
    }
    const body = await response.json().catch(() => ({}));
    throw new HttpError(response.status, body.error?.message || body.detail || `工作台返回 HTTP ${response.status}`,
      body.error?.details);
  }
  return response.json();
}

export function post<T>(path: string, body?: unknown): Promise<T> {
  return write<T>("POST", path, body);
}

export function write<T>(method: string, path: string, body?: unknown): Promise<T> {
  return api<T>(path, {
    method,
    headers: body === undefined ? undefined : { "Content-Type": "application/json" },
    body: body === undefined ? undefined : JSON.stringify(body),
  });
}

// Web Crypto requires a secure context. The fallback handles local-network HTTP workbenches.
export async function sha256(bytes: ArrayBuffer) {
  if (crypto.subtle) {
    const hash = await crypto.subtle.digest("SHA-256", bytes);
    return Array.from(new Uint8Array(hash), (byte) => byte.toString(16).padStart(2, "0")).join("");
  }
  const { sha256 } = await import("@noble/hashes/sha2.js");
  const { bytesToHex } = await import("@noble/hashes/utils.js");
  return bytesToHex(sha256(new Uint8Array(bytes)));
}

export async function uploadImage(file: File) {
  const bytes = await file.arrayBuffer();
  const sha = await sha256(bytes);
  const check = await post<{ missing: string[] }>("/assets/check", { shas: [sha] });
  if (check.missing.includes(sha)) await api(`/assets/${sha}/content`, { method: "PUT", body: bytes });
  return sha;
}

export async function submitDraft(id: string) {
  try {
    await post(`/runs/${id}/submit`);
  } catch (reason) {
    if (reason instanceof TypeError || reason instanceof SyntaxError) {
      throw new Error("提交结果未确认，请刷新运行详情");
    }
    throw reason;
  }
}

export function useResource<T>(path: string, refreshOnReturn = false) {
  const [result, setResult] = useState<{ path: string; data: T }>();
  const [error, setError] = useState("");
  const [loading, setLoading] = useState(true);
  const current = useRef<AbortController | null>(null);
  const refresh = useCallback(async () => {
    current.current?.abort();
    if (!path) { setLoading(false); setError(""); return; }
    const controller = new AbortController();
    current.current = controller;
    setLoading(true);
    try {
      const next = await api<T>(path, { signal: controller.signal });
      if (!controller.signal.aborted) {
        setResult({ path, data: next });
        setError("");
      }
    } catch (reason) {
      if (!controller.signal.aborted) setError(message(reason));
    } finally {
      if (!controller.signal.aborted) setLoading(false);
    }
  }, [path]);
  useEffect(() => {
    void refresh();
    return () => current.current?.abort();
  }, [refresh]);
  useEffect(() => {
    if (!refreshOnReturn) return;
    const visible = () => {
      if (document.visibilityState === "visible") void refresh();
    };
    document.addEventListener("visibilitychange", visible);
    window.addEventListener("focus", visible);
    return () => {
      document.removeEventListener("visibilitychange", visible);
      window.removeEventListener("focus", visible);
    };
  }, [refresh, refreshOnReturn]);
  return { data: result?.path === path ? result.data : undefined, error, loading, refresh };
}

export function message(reason: unknown) {
  return reason instanceof Error ? reason.message : "工作台请求失败";
}

export function assetUrl(sha: string, suffix: string) {
  if (suffix === "thumb") suffix = "thumb?size=thumb";
  return `${apiRoot}/assets/${encodeURIComponent(sha)}/${suffix}`;
}

export type AssetImage = { id: string; asset_sha: string; ordinal: number; width?: number; height?: number };
export type ReviewItem = { ordinal: number; image_id: string | null; slot_id: string | null; html_asset_sha: string | null; asset_sha: string };
export type Review = { id: string; question: string | null; items: ReviewItem[]; author?: string; agent_model?: string | null };
export type Part = { name: string; value: string } | { name: string; asset_sha: string; filename: string; mime: string };
export type Literal = { endpoint: string } & (
  { encoding: "json"; body: Record<string, unknown> } | { encoding: "multipart"; parts: Part[] }
);
export type RunSummary = {
  submitted_by?: string | null; agent_model?: string | null;
  id: string; slot_id: string; revision_id: string; status: string; model_key: string; endpoint: string; created_at: string;
  slot_name?: string; branch_name?: string; revision_seq?: number;
  elapsed_ms?: number | null; request_size?: unknown; request_quality?: unknown;
};
export type Attempt = {
  ordinal: number; status_code: number | null; elapsed_ms: number | null; classification: string | null;
  started_at: string; cpa_request_id: string | null; response_archive: unknown; policy_snapshot: unknown;
};
export type Run = RunSummary & {
  literal: Literal; attempts: Attempt[]; images: AssetImage[]; usage: unknown; elapsed_ms: number | null;
  cpa_request_id: string | null; stop_reason: string | null; reject_reason: string | null;
};
export type FeedItem = {
  author?: string | null; agent_model?: string | null; assigned_to?: string | null; run_id?: string | null;
  item_kind: "review_set" | "run" | "request"; item_id: string; created_at: string; needs_action: boolean;
  slot_id: string | null;
  is_read: boolean; question: string | null; status: string | null; model_key: string | null;
  slot_name: string | null; cover_sha: string | null; has_html: boolean;
  cover_shas?: string[] | null; review_slot_name?: string | null; html_ordinal?: number | null; expected_count?: number | null;
  stop_reason?: string | null; elapsed_ms?: number | null;
};
export type Feed = { items: FeedItem[]; has_active_runs: boolean; server_time: string; actionable_count?: number; active_count?: number };
export type Resolved = { kind: "image" | "run" | "review_set" | "slot" | "asset"; id: string; slot_id?: string; url: string };
export type Named = { id: string; name: string };
export type SlotCard = Named & { cover_sha: string | null; final_image_id: string | null; run_count: number;
  unresolved_annotations_count: number; pending_count?: number; shortlist_sha?: string | null; branches: Named[] };
export type Direction = Named & { slots: SlotCard[] };
export type Subject = Named & { directions: Direction[]; approval_required: boolean | number; batch_approval_threshold: number | null };
export type Project = Named & { subjects: Subject[] };
export type Slot = Named & {
  path: Record<"project" | "subject" | "direction" | "slot", Named>;
  runs: RunSummary[]; images: WorkImage[]; final_image_id: string | null; default_branch_id: string;
  branches: Branch[]; approval_required: boolean | null; batch_approval_threshold: number | null;
  subject_settings: { approval_required: boolean | number; batch_approval_threshold: number | null };
};
export type Branch = Named & { head_revision_id: string | null; revisions: Revision[]; archived_at: string | null };
export type Reference = { asset_sha: string; role: string; instruction: string };
export type Revision = { id: string; seq: number; branch_id: string; parent_id: string | null; prompt: string; author: string;
  agent_model?: string | null;
  intent: string; change_note: string; binding_status: "bound" | "needs_agent"; refs: Reference[]; base_literal: Literal | null };
export type ReviewState = "unreviewed" | "shortlisted" | "rejected";
export type WorkImage = AssetImage & { width: number; height: number; review_state: ReviewState;
  locked_anchor: boolean; is_final: boolean; revision_id: string | null; run_id: string | null; origin: string;
  import_branch_id?: string | null; source_revision_ids?: string[]; face_roi: Rect | null; note?: string | null };
export type Asset = { sha256: string; tags: string[]; width: number | null; height: number | null;
  face_roi: Rect | null; bytes: number; mime: string; use_count: number; roles: string[] };
export type Point = { x: number; y: number };
export type Rect = Point & { w: number; h: number };
export type FFTReport = { original_width: number; original_height: number; crop_size: number;
  bands: { label: string; sample_count: number; mean_power: number; db: number | null }[];
  sufficient_signal: boolean; high_frequency_mean_db: number | null; message: string | null; operation_id?: string };
export type AssetUses = {
  revisions: { path: Slot["path"]; slot_id: string; branch_id: string; revision_id: string; seq: number;
    ordinal: number; role: string; instruction: string; created_at: string }[];
  operations: { operation_id: string; kind: string; slot_id: string | null; ordinal: number; role: string;
    output_image_ids: string[]; created_at: string }[];
  images: { slot_id: string; image_id: string; origin: string; is_final: boolean }[];
};
export type Annotation = { id: string; image_id: string; number: number; text: string; rect: Rect | null; point: Point | null;
  agent_model?: string | null; note_source?: string | null;
  kind: "whole" | "rect" | "point"; actor_kind: "user" | "agent"; author: string; reply_to: string | null;
  adopted_from: string | null; disposition: "adopted" | "ignored" | null; resolved_at: string | null };
export type Lineage = { image: WorkImage; source_recorded: boolean; run?: Run; revision?: Revision;
  operation?: { kind: string; tool_name: string | null; tool_version: string | null; model_name: string | null;
    note: string | null; scale_factor: number | null; params: Record<string, unknown> };
  inputs?: { ordinal: number; asset_sha: string; image_id: string | null; role: string; lineage: Lineage | null }[] };
export type WorkRequest = { id: string; revision_id: string | null; status: string; type: "review" | "generate";
  assigned_to: string | null; submitted_by: string | null; agent_model: string | null;
  question: string | null; run_id: string | null; run_status: string | null };
