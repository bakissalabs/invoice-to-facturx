// Typed client for the extraction API (openapi.json). Amounts travel as decimal strings: never
// parse them into floats for arithmetic, only for display.

export interface Party {
  name: string;
  siren: string;
  vat_id: string;
  street: string;
  postcode: string;
  city: string;
  country: string;
}

export interface LineAllowance {
  amount: string;
  reason: string;
  percent: string | null;
  base: string | null;
}

export interface Line {
  number: number;
  description: string;
  quantity: string;
  unit_code: "C62" | "DAY" | "MON";
  unit_price: string;
  vat_rate: string;
  net_amount: string;
  allowance: LineAllowance | null;
}

export interface DocumentAllowance {
  amount: string;
  reason: string;
  vat_rate: string;
  percent: string | null;
  base: string | null;
}

export interface Vat {
  rate: string;
  taxable_amount: string;
  tax_amount: string;
}

export interface Totals {
  line_total: string;
  allowance_total: string;
  tax_basis: string;
  tax_total: string;
  grand_total: string;
  amount_due: string;
}

export interface Mark {
  kind: "note" | "amount" | "correction" | "stamp";
  text: string;
}

export interface Fields {
  number: string;
  issue_date: string;
  due_date: string;
  currency: string;
  seller: Party;
  buyer: Party;
  iban: string;
  payment_terms: string;
  lines: Line[];
  allowances: DocumentAllowance[];
  vat: Vat[];
  totals: Totals;
  marks: Mark[];
}

export type Status =
  | "queued"
  | "extracting"
  | "review"
  | "generating"
  | "generated"
  | "submitting"
  | "submitted"
  | "rejected"
  | "failed"
  | "submit_failed";

export interface PAStatus {
  code: string;
  name: string;
  at: string;
}

export interface Summary {
  id: string;
  created_at: string;
  updated_at: string;
  source: string;
  status: Status;
  invoice_number: string | null;
  seller_name: string | null;
  grand_total: string | null;
  review_reasons: string[];
  pa_status: PAStatus | null;
}

export interface Issue {
  code: string;
  fields: string[];
  message: string;
}

export interface Event {
  at: string;
  kind: string;
  actor: string;
  detail: Record<string, unknown>;
}

export interface Extraction extends Summary {
  provider: string;
  model: string;
  fields: Fields | null;
  issues: Issue[];
  retries: number;
  cost_usd: number;
  model_seconds: number;
  flow_id: string | null;
  error: string | null;
  photo_url: string;
  facturx_url: string | null;
  events: Event[];
}

export interface Answer {
  action: "approve" | "correct" | "reject";
  reviewer: string;
  fields?: Fields;
  note?: string;
}

export class ApiError extends Error {}

async function call<T>(path: string, init: RequestInit = {}, json = false): Promise<T> {
  const headers: Record<string, string> = { Accept: "application/json" };
  if (json) headers["Content-Type"] = "application/json";
  const response = await fetch(path, { ...init, headers });
  if (!response.ok) {
    const body = (await response.json().catch(() => null)) as { detail?: unknown } | null;
    const detail = typeof body?.detail === "string" ? body.detail : response.statusText;
    throw new ApiError(detail);
  }
  return (await response.json()) as T;
}

export const api = {
  list: () => call<Summary[]>("/extractions?limit=200"),
  get: (id: string) => call<Extraction>(`/extractions/${encodeURIComponent(id)}`),
  upload: (photo: File) => {
    const form = new FormData();
    form.append("photo", photo);
    return call<Extraction>("/extractions", { method: "POST", body: form });
  },
  fromDataset: (datasetId: string) => {
    const form = new FormData();
    form.append("dataset_id", datasetId);
    return call<Extraction>("/extractions", { method: "POST", body: form });
  },
  review: (id: string, answer: Answer) =>
    call<Extraction>(
      `/extractions/${encodeURIComponent(id)}/review`,
      { method: "POST", body: JSON.stringify(answer) },
      true,
    ),
  resubmit: (id: string) =>
    call<Extraction>(`/extractions/${encodeURIComponent(id)}/submit`, { method: "POST" }),
};
