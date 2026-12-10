"use server";

import { redirect } from "next/navigation";
import { ApiError, apiPost, type Dataset, type DatasetVersion } from "@/lib/api";

function str(form: FormData, key: string): string {
  const v = form.get(key);
  return typeof v === "string" ? v.trim() : "";
}

function msg(e: unknown): string {
  return e instanceof ApiError ? e.message : "Unexpected error";
}

export async function createDataset(form: FormData) {
  const projectId = str(form, "project_id");
  let created: Dataset;
  try {
    created = await apiPost<Dataset>("/v1/datasets", {
      project_id: projectId,
      name: str(form, "name"),
      description: str(form, "description") || null,
    });
  } catch (e) {
    redirect(`/datasets?${new URLSearchParams({ project: projectId, error: msg(e) })}`);
  }
  redirect(`/datasets/${created.id}`);
}

const FORMATS: Record<string, string> = { csv: "csv", json: "json", jsonl: "jsonl" };

export async function uploadItems(form: FormData) {
  const id = str(form, "dataset_id");
  const file = form.get("file");
  const back = (q: Record<string, string>) => `/datasets/${id}?${new URLSearchParams(q)}`;
  if (!(file instanceof File) || file.size === 0) redirect(back({ error: "Choose a file to upload" }));
  const ext = file.name.split(".").pop()?.toLowerCase() ?? "";
  const format = FORMATS[ext];
  if (!format) redirect(back({ error: "File must end in .csv, .json or .jsonl" }));
  let version: DatasetVersion;
  try {
    version = await apiPost<DatasetVersion>(`/v1/datasets/${id}/upload`, await file.text(), {
      format,
      mode: str(form, "mode") === "replace" ? "replace" : "append",
      filename: file.name.slice(0, 150),
    });
  } catch (e) {
    redirect(back({ error: msg(e) }));
  }
  redirect(back({ msg: `Created version ${version.version} (${version.item_count} items)` }));
}

export async function addTraceToDataset(form: FormData) {
  const traceId = str(form, "trace_id");
  const datasetId = str(form, "dataset_id");
  const back = (q: Record<string, string>) => `/traces/${traceId}?${new URLSearchParams(q)}`;
  if (!datasetId) redirect(back({ error: "Choose a dataset" }));
  let version: DatasetVersion;
  try {
    version = await apiPost<DatasetVersion>(`/v1/datasets/${datasetId}/items/from-trace`, {
      trace_id: traceId,
    });
  } catch (e) {
    redirect(back({ error: msg(e) }));
  }
  redirect(back({ msg: `Added to dataset (now version ${version.version})`, dataset: datasetId }));
}
