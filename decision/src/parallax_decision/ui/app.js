"use strict";

// Everything from the API is written with textContent: names in a payment are
// chosen by whoever sent it.
const $ = (id) => document.getElementById(id);
let key = "";
let open = null;

async function api(path, body) {
  const response = await fetch(path, {
    method: body === undefined ? "GET" : "POST",
    headers: { "X-API-Key": key, "Content-Type": "application/json" },
    body: body === undefined ? undefined : JSON.stringify(body),
  });
  const data = await response.json().catch(() => ({}));
  if (!response.ok) {
    const detail = data.detail ?? response.statusText;
    throw new Error(
      typeof detail === "string" ? detail : JSON.stringify(detail),
    );
  }
  return data;
}

function element(tag, text, className) {
  const node = document.createElement(tag);
  if (text !== undefined) node.textContent = text;
  if (className) node.className = className;
  return node;
}

function run(task) {
  $("message").textContent = "";
  task().catch((error) => ($("message").textContent = error.message));
}

async function showMode() {
  const { mode } = await api("/v1/drift");
  $("mode").textContent = mode;
  $("mode").className = `tag ${mode}`;
  $("resume").hidden = mode === "live";
}

async function showDecisions() {
  const query = new URLSearchParams({ newest_first: "true", limit: "200" });
  if ($("outcome").value) query.set("outcome", $("outcome").value);
  if ($("customer").value) query.set("customer_id", $("customer").value);
  const rows = await api(`/v1/decisions?${query}`);
  $("rows").replaceChildren(
    ...rows.map((row) => {
      const line = element("tr");
      line.tabIndex = 0;
      line.append(
        element("td", new Date(row.created_at).toLocaleString()),
        element("td", row.transaction_id),
        element("td", row.outcome, row.outcome),
      );
      const choose = () => run(() => showTimeline(row.decision_id, line));
      line.addEventListener("click", choose);
      line.addEventListener("keydown", (e) => e.key === "Enter" && choose());
      return line;
    }),
  );
}

function step(title, ...lines) {
  const item = element("li");
  item.append(element("b", title));
  item.append(...lines.filter(Boolean).map((line) => element("span", line)));
  return item;
}

async function showTimeline(id, line) {
  const reply = await api(`/v1/decisions/${encodeURIComponent(id)}`);
  const { payment, rules, market, model, outcome, patterns, trace } =
    reply.record;
  open = id;
  for (const row of $("rows").children) row.removeAttribute("aria-selected");
  line.setAttribute("aria-selected", "true");
  const took = (name) =>
    trace.timings_ms[name] === undefined
      ? null
      : `${trace.timings_ms[name]} ms`;
  const closes = market?.closes ?? [];
  $("timeline").replaceChildren(
    step(
      `Received from the ${reply.record.source === "bank" ? "bank feed" : "API"}`,
      `${payment.amount} ${payment.currency} to ${payment.counterparty_name ?? "(no name)"}`,
      `Customer ${payment.customer_id}, at ${reply.record.decided_at}`,
    ),
    step(
      `Rules: ${rules.verdict.status}`,
      ...rules.verdict.flag_reasons,
      took("rules"),
    ),
    step(
      "Market",
      closes.length
        ? `${market.symbol}: ${closes.length} hourly prices, ${closes[0]} to ${closes.at(-1)}`
        : "No prices were available",
      took("market"),
    ),
    step(
      "Patterns",
      ...(patterns.hits.length
        ? patterns.hits.map((hit) => hit.reason)
        : ["None"]),
    ),
    step(
      `Model: ${model.mode}`,
      model.score === null
        ? "Unavailable"
        : `Version ${model.version}, score ${model.score.toFixed(3)}`,
      took("model"),
    ),
    step(`Outcome: ${outcome.outcome}`, ...outcome.reasons),
    step(
      reply.sealed ? "Sealed in the audit chain" : "Not sealed yet",
      `Record hash ${reply.record_hash}`,
    ),
  );
  $("hint").hidden = true;
  $("receipt").hidden = false;
}

async function downloadReceipt() {
  const receipt = await api(
    `/v1/decisions/${encodeURIComponent(open)}/receipt`,
  );
  const file = new Blob([JSON.stringify(receipt, null, 2)], {
    type: "application/json",
  });
  const link = element("a");
  link.href = URL.createObjectURL(file);
  link.download = `receipt-${open}.json`;
  link.click();
  URL.revokeObjectURL(link.href);
}

async function replay() {
  $("replayed").textContent = "Replaying...";
  const result = await api("/v1/replay", {});
  $("replayed").textContent =
    `${result.matched} of ${result.checked} match` +
    (result.truncated ? " (not all were checked)" : "");
}

async function whatIf() {
  const changes = JSON.parse($("changes").value);
  $("summary").textContent = "Working...";
  const result = await api("/v1/whatif", { changes });
  $("summary").textContent =
    `${result.changed.length} of ${result.evaluated} would change` +
    (result.truncated ? " (not all were looked at)" : "");
  $("changed").replaceChildren(
    ...result.changed.slice(0, 500).map((item) => {
      const line = element("tr");
      line.append(
        element("td", item.transaction_id),
        element("td", item.before, item.before),
        element("td", item.after, item.after),
        element("td", item.reasons.join("; ")),
      );
      return line;
    }),
  );
}

$("login").addEventListener("submit", (event) => {
  event.preventDefault();
  key = $("key").value;
  run(async () => {
    await showDecisions();
    await showMode();
    $("app").hidden = false;
    $("key").value = "";
  });
});
$("filter").addEventListener("submit", (event) => {
  event.preventDefault();
  run(showDecisions);
});
$("whatif").addEventListener("submit", (event) => {
  event.preventDefault();
  run(whatIf);
});
$("replay").addEventListener("click", () => run(replay));
$("receipt").addEventListener("click", () => run(downloadReceipt));
$("resume").addEventListener("click", () =>
  run(async () => {
    await api("/v1/drift/resume", {});
    await showMode();
  }),
);
