import "./style.css";
import { api, ApiError, type Answer, type Extraction, type Fields, type Status, type Summary } from "./api";

type View = "review" | "all";

interface State {
  view: View;
  reviewer: string;
  list: Summary[];
  open: Map<string, Extraction>;
  drafts: Map<string, Fields>;
  busy: boolean;
  notice: string;
  errors: Map<string, string>;
}

const REVIEWER_KEY = "invoice-review.reviewer";
const MOVING: Status[] = ["queued", "extracting", "generating", "submitting"];
const FINAL_PA = ["210", "212", "213"];

const state: State = {
  view: location.hash === "#all" ? "all" : "review",
  reviewer: localStorage.getItem(REVIEWER_KEY) ?? "",
  list: [],
  open: new Map(),
  drafts: new Map(),
  busy: false,
  notice: "",
  errors: new Map(),
};

const euros = new Intl.NumberFormat("en-IE", { style: "currency", currency: "EUR" });
const money = (amount: string | null): string => (amount === null ? "—" : euros.format(Number(amount)));
const when = (iso: string): string =>
  new Date(iso).toLocaleString("en-GB", { dateStyle: "short", timeStyle: "short" });

type Child = Node | string | null | false;

function h<K extends keyof HTMLElementTagNameMap>(
  tag: K,
  props: Partial<Record<string, string>> = {},
  ...children: Child[]
): HTMLElementTagNameMap[K] {
  const element = document.createElement(tag);
  for (const [name, value] of Object.entries(props)) {
    if (value !== undefined) element.setAttribute(name, value);
  }
  for (const child of children) {
    if (child !== null && child !== false) element.append(child);
  }
  return element;
}

function button(text: string, onClick: () => void, props: Partial<Record<string, string>> = {}) {
  const element = h("button", { type: "button", ...props }, text);
  element.disabled = state.busy;
  element.addEventListener("click", onClick);
  return element;
}

function message(error: unknown): string {
  return error instanceof ApiError || error instanceof Error ? error.message : String(error);
}

// Loading ----------------------------------------------------------------------------------------

let timer: number | undefined;

async function load(): Promise<void> {
  try {
    state.list = await api.list();
    const queue = state.list.filter((item) => item.status === "review");
    await Promise.all(
      queue
        .filter((item) => state.open.get(item.id)?.updated_at !== item.updated_at)
        .map(async (item) => {
          const full = await api.get(item.id);
          state.open.set(item.id, full);
          if (full.fields && !state.drafts.has(item.id))
            state.drafts.set(item.id, structuredClone(full.fields));
        }),
    );
  } catch (error) {
    state.notice = message(error);
  }
  // Never redraw under a reviewer's cursor: the form would lose what is being typed.
  if (!(document.activeElement instanceof HTMLInputElement && document.activeElement.closest(".card")))
    render();
  // Poll while something moves: an extraction running, or a deposit waiting for its last status.
  const moving = state.list.some(
    (item) =>
      MOVING.includes(item.status) ||
      (item.status === "submitted" && !FINAL_PA.includes(item.pa_status?.code ?? "")),
  );
  window.clearTimeout(timer);
  if (moving) timer = window.setTimeout(() => void load(), 2000);
}

async function act(work: () => Promise<unknown>, done: string): Promise<void> {
  state.busy = true;
  render();
  try {
    await work();
    state.notice = done;
  } catch (error) {
    state.notice = message(error);
  }
  state.busy = false;
  await load();
}

async function decide(item: Extraction, answer: Omit<Answer, "reviewer">): Promise<void> {
  if (!state.reviewer.trim()) {
    state.errors.set(item.id, "Enter your name first: every decision is signed.");
    render();
    document.getElementById("reviewer")?.focus();
    return;
  }
  state.busy = true;
  render();
  try {
    await api.review(item.id, { ...answer, reviewer: state.reviewer.trim() });
    state.errors.delete(item.id);
    state.drafts.delete(item.id);
    state.notice = `${item.invoice_number ?? item.id}: ${answer.action === "reject" ? "rejected" : "sent to the PA"}.`;
  } catch (error) {
    state.errors.set(item.id, message(error));
  }
  state.busy = false;
  await load();
}

// Review card ------------------------------------------------------------------------------------

/** An input bound to one string field of the draft. */
function field(label: string, value: string, set: (value: string) => void, wide = false): HTMLElement {
  const input = h("input", { type: "text", value, "aria-label": label, spellcheck: "false" });
  input.addEventListener("input", () => {
    set(input.value);
  });
  return h("label", { class: wide ? "field wide" : "field" }, h("span", {}, label), input);
}

function partyFields(title: string, party: Fields["seller"]): HTMLElement {
  return h(
    "fieldset",
    {},
    h("legend", {}, title),
    field("Name", party.name, (v) => (party.name = v), true),
    field("SIREN", party.siren, (v) => (party.siren = v)),
    field("VAT number", party.vat_id, (v) => (party.vat_id = v)),
  );
}

function linesTable(fields: Fields): HTMLElement {
  const cell = (label: string, value: string, set: (v: string) => void): HTMLElement => {
    const input = h("input", { type: "text", value, "aria-label": label, class: "num" });
    input.addEventListener("input", () => {
      set(input.value);
    });
    return h("td", { "data-label": label }, input);
  };
  return h(
    "div",
    { class: "scroll" },
    h(
      "table",
      { class: "lines" },
      h(
        "thead",
        {},
        h(
          "tr",
          {},
          ...["Line", "Qty", "Unit price", "Discount", "VAT %", "Net"].map((t) =>
            h("th", { scope: "col" }, t),
          ),
        ),
      ),
      h(
        "tbody",
        {},
        ...fields.lines.map((line) =>
          h(
            "tr",
            {},
            h("td", { "data-label": "Line", class: "desc" }, `${String(line.number)}. ${line.description}`),
            cell("Qty", line.quantity, (v) => (line.quantity = v)),
            cell("Unit price", line.unit_price, (v) => (line.unit_price = v)),
            cell("Discount", line.allowance?.amount ?? "", (v) => {
              line.allowance = v.trim()
                ? { amount: v.trim(), reason: line.allowance?.reason ?? "Remise", percent: null, base: null }
                : null;
            }),
            cell("VAT %", line.vat_rate, (v) => (line.vat_rate = v)),
            cell("Net", line.net_amount, (v) => (line.net_amount = v)),
          ),
        ),
      ),
    ),
  );
}

function card(item: Extraction): HTMLElement {
  const draft = state.drafts.get(item.id);
  const error = state.errors.get(item.id);
  const corrections = item.fields?.marks.filter((m) => m.kind === "correction") ?? [];
  const form = draft
    ? h(
        "form",
        { class: "fields", "aria-label": "Fields read" },
        h(
          "div",
          { class: "row" },
          field("Invoice no.", draft.number, (v) => (draft.number = v)),
          field("Issued", draft.issue_date, (v) => (draft.issue_date = v)),
          field("Due", draft.due_date, (v) => (draft.due_date = v)),
        ),
        h("div", { class: "row" }, partyFields("Seller", draft.seller), partyFields("Buyer", draft.buyer)),
        field("IBAN", draft.iban, (v) => (draft.iban = v), true),
        linesTable(draft),
        h(
          "fieldset",
          {},
          h("legend", {}, "VAT"),
          ...draft.vat.map((g) =>
            h(
              "div",
              { class: "row" },
              field(`Base ${g.rate} %`, g.taxable_amount, (v) => (g.taxable_amount = v)),
              field(`VAT ${g.rate} %`, g.tax_amount, (v) => (g.tax_amount = v)),
            ),
          ),
        ),
        h(
          "fieldset",
          {},
          h("legend", {}, "Totals"),
          h(
            "div",
            { class: "row" },
            field("Lines", draft.totals.line_total, (v) => (draft.totals.line_total = v)),
            field("Discounts", draft.totals.allowance_total, (v) => (draft.totals.allowance_total = v)),
            field("Excl. VAT", draft.totals.tax_basis, (v) => (draft.totals.tax_basis = v)),
            field("VAT", draft.totals.tax_total, (v) => (draft.totals.tax_total = v)),
            field("Total", draft.totals.grand_total, (v) => (draft.totals.grand_total = v)),
            field("Amount due", draft.totals.amount_due, (v) => (draft.totals.amount_due = v)),
          ),
        ),
      )
    : h("p", { class: "empty" }, "Nothing was read.");

  return h(
    "article",
    { class: "card", "aria-labelledby": `title-${item.id}` },
    h(
      "header",
      {},
      h(
        "h2",
        { id: `title-${item.id}` },
        `${item.seller_name ?? "Unknown seller"} · ${item.invoice_number ?? "no number"}`,
      ),
      h("span", { class: "amount" }, money(item.grand_total)),
    ),
    h(
      "p",
      { class: "meta" },
      `${item.source} · ${item.model} · ${String(item.retries)} retries · ${item.model_seconds.toFixed(1)} s`,
    ),
    h(
      "div",
      { class: "split" },
      h(
        "a",
        { href: item.photo_url, target: "_blank", rel: "noopener", class: "photo" },
        h("img", {
          src: item.photo_url,
          alt: `Photo of invoice ${item.invoice_number ?? item.id}`,
          loading: "lazy",
        }),
      ),
      h(
        "div",
        { class: "side" },
        h(
          "section",
          { class: "reasons", "aria-label": "Why it needs you" },
          h("h3", {}, "Why it needs you"),
          h("ul", {}, ...item.review_reasons.map((reason) => h("li", {}, reason))),
          corrections.length > 0 &&
            h(
              "p",
              { class: "hint" },
              "The printed amount due stands; a hand correction is a dispute for the issuer.",
            ),
        ),
        form,
      ),
    ),
    h(
      "div",
      { class: "actions" },
      item.issues.length === 0 &&
        button("Approve and send", () => void decide(item, { action: "approve" }), { class: "primary" }),
      draft !== undefined &&
        button("Send with corrections", () => void decide(item, { action: "correct", fields: draft }), {
          class: item.issues.length === 0 ? "" : "primary",
        }),
      button("Reset", () => {
        if (item.fields) state.drafts.set(item.id, structuredClone(item.fields));
        state.errors.delete(item.id);
        render();
      }),
      button("Reject", () => void decide(item, { action: "reject" }), { class: "danger" }),
    ),
    error ? h("p", { class: "error", role: "alert" }, error) : null,
  );
}

// All extractions --------------------------------------------------------------------------------

const LABELS: Record<Status, string> = {
  queued: "Queued",
  extracting: "Reading",
  review: "To review",
  generating: "Generating",
  generated: "Generated",
  submitting: "Depositing",
  submitted: "On the PA",
  rejected: "Rejected",
  failed: "Failed",
  submit_failed: "Deposit failed",
};

function table(): HTMLElement {
  if (state.list.length === 0) return h("p", { class: "empty" }, "No invoice sent yet.");
  return h(
    "div",
    { class: "scroll" },
    h(
      "table",
      { class: "all" },
      h(
        "thead",
        {},
        h(
          "tr",
          {},
          ...["Sent", "Invoice", "Seller", "Total", "Status", "PA status", ""].map((t) =>
            h("th", { scope: "col" }, t),
          ),
        ),
      ),
      h(
        "tbody",
        {},
        ...state.list.map((item) =>
          h(
            "tr",
            {},
            h("td", { "data-label": "Sent" }, when(item.created_at)),
            h("td", { "data-label": "Invoice" }, item.invoice_number ?? item.source),
            h("td", { "data-label": "Seller" }, item.seller_name ?? "—"),
            h("td", { "data-label": "Total", class: "num" }, money(item.grand_total)),
            h(
              "td",
              { "data-label": "Status" },
              h("span", { class: `badge ${item.status}` }, LABELS[item.status]),
            ),
            h(
              "td",
              { "data-label": "PA status" },
              item.pa_status ? `${item.pa_status.code} ${item.pa_status.name}` : "—",
            ),
            h(
              "td",
              { "data-label": "" },
              item.status === "submit_failed"
                ? button("Deposit again", () => void act(() => api.resubmit(item.id), "Deposited again."))
                : ["generated", "submitted", "submitting"].includes(item.status)
                  ? h("a", { href: `/extractions/${item.id}/facturx` }, "Factur-X")
                  : "",
            ),
          ),
        ),
      ),
    ),
  );
}

// Page -------------------------------------------------------------------------------------------

function render(): void {
  const root = document.getElementById("app");
  if (!root) return;
  const queue = state.list.filter((item) => item.status === "review");
  const reviewer = h("input", {
    id: "reviewer",
    type: "text",
    autocomplete: "name",
    placeholder: "Your name",
    value: state.reviewer,
  });
  reviewer.addEventListener("change", () => {
    state.reviewer = reviewer.value;
    localStorage.setItem(REVIEWER_KEY, state.reviewer);
  });
  const upload = h("input", { id: "photo", type: "file", accept: "image/jpeg,image/png", class: "sr-only" });
  upload.addEventListener("change", () => {
    const file = upload.files?.[0];
    if (file) void act(() => api.upload(file), `${file.name} sent: reading it…`);
  });
  const sample = h("input", {
    id: "sample",
    type: "text",
    placeholder: "INV-001",
    value: "",
    "aria-label": "Dataset invoice",
  });
  const tab = (view: View, text: string) =>
    button(
      text,
      () => {
        location.hash = view === "all" ? "all" : "";
        state.view = view;
        render();
      },
      { role: "tab", "aria-selected": String(state.view === view), class: "tab" },
    );

  const onPA = state.list.filter((item) => item.status === "submitted").length;
  root.replaceChildren(
    h(
      "header",
      { class: "top" },
      h(
        "div",
        {},
        h("h1", {}, "Invoice review"),
        h(
          "p",
          { class: "sub" },
          `${String(queue.length)} waiting · ${String(onPA)} on the PA · ${String(state.list.length)} in all`,
        ),
      ),
      h(
        "div",
        { class: "controls" },
        h("label", { for: "reviewer" }, "Reviewer"),
        reviewer,
        h("label", { for: "photo", class: state.busy ? "upload disabled" : "upload" }, "Send a photo"),
        upload,
        sample,
        button("Run sample", () => {
          const id = sample.value.trim() || "INV-001";
          void act(() => api.fromDataset(id), `${id} sent: reading it…`);
        }),
      ),
    ),
    h(
      "nav",
      { role: "tablist" },
      tab("review", `To review (${String(queue.length)})`),
      tab("all", "All invoices"),
    ),
    h("p", { class: "notice", role: "status", ...(state.notice ? {} : { hidden: "" }) }, state.notice),
    h(
      "main",
      {},
      state.view === "all"
        ? table()
        : queue.length === 0
          ? h("p", { class: "empty" }, "No invoice waits for review.")
          : h(
              "div",
              { class: "cards" },
              ...queue
                .map((item) => state.open.get(item.id))
                .filter((x): x is Extraction => x !== undefined)
                .map(card),
            ),
    ),
  );
}

// The tab lives in the URL, so the back button and a pasted link land on it too.
window.addEventListener("hashchange", () => {
  state.view = location.hash === "#all" ? "all" : "review";
  render();
});
render();
void load();
