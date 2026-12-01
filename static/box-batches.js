/* Paper preparation uses committed boxes and independent, retryable PDF downloads. */
const paperInstructions = "A4, actual size or 100%, single sided. Cut along the guides and place labels on visible sides of the box.";
const bulkDraftKey = () => "bulk-boxes:" + me.namespace;
let bulkBusy = false;

function copiesInput(id, value = 3) {
  return `<label>Copies of each label<input id="${id}" type="number" min="1" max="20" step="1" required value="${value}"></label>`;
}
function copiesValue(id) {
  const value = Number($(id).value);
  if (!Number.isInteger(value) || value < 1 || value > 20) throw Error("Choose 1 to 20 copies per label.");
  return value;
}
function paperTotals(count, copies) {
  const labels = count * copies, pages = Math.ceil(labels / 24);
  return `${count} ${count === 1 ? "box" : "boxes"} · ${labels} ${labels === 1 ? "label" : "labels"} · ${pages} A4 ${pages === 1 ? "sheet" : "sheets"}`;
}
function paperDiagram(boxes, copies = 3) {
  return `<div class="paper-preview" aria-label="First A4 sheet. Four columns and six rows.">${Array.from({ length: 24 }, (_, index) => {
    const box = boxes[Math.floor(index / copies)];
    return box ? `<div class="paper-cell"><strong>${esc(boxName(box))}</strong><b>${esc(box.title)}</b><b>${esc(box.code)}</b>${box.designation === "moving" && box.future_room ? `<b>Room: ${esc(box.future_room)}</b>` : ""}<span class="paper-qr" aria-hidden="true">QR</span></div>` : '<div></div>';
  }).join("")}</div><p class="muted">First sheet preview. The downloaded PDF contains the scannable QR codes.</p>`;
}
async function downloadPaper(url, fallback = "stash-box-labels.pdf") {
  const response = await fetch(url, { credentials: "same-origin", headers: { "X-Stash-User": String(me.id) } });
  if (!response.ok) throw Error(response.status === 401 ? "Sign in again, then retry the PDF. Your saved boxes remain in Box batches." : "The PDF could not be downloaded. Your boxes are saved. Retry Download A4 labels.");
  const blob = await response.blob();
  const name = response.headers.get("Content-Disposition")?.match(/filename="([^"]+)"/)?.[1] || fallback;
  const link = document.createElement("a");
  link.href = URL.createObjectURL(blob);
  link.download = name;
  document.body.append(link);
  link.click();
  link.remove();
  setTimeout(() => URL.revokeObjectURL(link.href), 60000);
}

async function bulkBoxesPanel() {
  const pending = (await drafts()).find((d) => d.id === bulkDraftKey());
  if (pending) {
    modal(`<h2>Resume box creation</h2><p>This device retained a request for ${pending.payload.count} boxes. It may already have reached Stash. Resume checks the same request and cannot create a second batch.</p><button id="bulk-resume" class="primary full">Resume the same request</button><button id="bulk-history" class="secondary full">View saved box batches</button><p id="form-error" role="alert"></p>`);
    $("#bulk-resume").onclick = guard(() => submitBoxBatch(pending));
    $("#bulk-history").onclick = guard(boxBatchesPanel);
    return;
  }
  places = (await api("locations")).locations;
  let proposal, previewVersion = 0;
  modal(`<h2>Create boxes in bulk</h2><p>Create up to 240 boxes at once. Choose how many copies to print for each box.</p><form id="box-bulk-form"><label>Box quantity<select id="bulk-quantity"><option value="12">12 boxes</option><option value="24">24 boxes</option><option value="36">36 boxes</option><option value="custom">Custom quantity</option></select></label><label id="bulk-custom-label" hidden>Custom box quantity<input id="bulk-custom" type="number" min="1" max="240" value="1"></label>${copiesInput("bulk-copies")}<details id="bulk-defaults"><summary>Batch name and shared defaults, optional</summary>${designationSelect("bulk-designation", "moving")}<label>Batch name, optional<input id="bulk-name" maxlength="160" placeholder="Moving week one"></label><label>Shared current physical location, optional<select id="bulk-place">${options(places, "", "Not set")}</select></label>${roomFields({}, "bulk-rooms")}</details><p id="bulk-summary" role="status">Loading the preview…</p><button id="bulk-create" class="primary full" disabled>Create 12 boxes and download labels</button><p>Stash assigns the final names and codes when you create the boxes.</p><div id="bulk-preview"></div><details><summary>Add optional titles</summary><div id="bulk-names"></div></details><p>${paperInstructions}</p><p id="form-error" role="alert"></p></form>`);
  bindPackingChoices($("#box-bulk-form"));
  const readRooms = bindRoomFields($("#bulk-rooms"));
  const count = () => Number($("#bulk-quantity").value === "custom" ? $("#bulk-custom").value : $("#bulk-quantity").value);
  const summary = () => {
    const n = count();
    const input = $("#bulk-copies");
    if (!input.validity.valid) {
      $("#bulk-summary").textContent = "Choose 1 to 20 copies per label.";
      $("#bulk-preview").replaceChildren();
      return;
    }
    const copies = copiesValue("#bulk-copies");
    $("#bulk-summary").textContent = paperTotals(n, copies);
    if (proposal?.count === n) {
      const rooms = readRooms();
      const shown = proposal.boxes.map((box, index) => ({ ...box, designation: $("#bulk-designation").value,
        current_room: rooms.current_room, future_room: rooms.future_room_override || rooms.current_room,
        title: document.querySelector(`[data-box-title="${index}"]`)?.value.trim() || "" }));
      $("#bulk-preview").innerHTML = paperDiagram(shown, copies);
    }
  };
  const preview = async () => {
    const version = ++previewVersion, n = count();
    $("#bulk-custom-label").hidden = $("#bulk-quantity").value !== "custom";
    $("#bulk-create").disabled = true;
    if (!Number.isInteger(n) || n < 1 || n > 240) {
      $("#bulk-summary").textContent = "Choose a whole number from 1 to 240.";
      return;
    }
    const result = await api("box-preview?count=" + n);
    if (version !== previewVersion || !$("#bulk-create")) return;
    proposal = result;
    $("#bulk-names").innerHTML = result.boxes.map((box, index) => `<label>${esc(boxName(box))} · ${esc(box.code)} · Title<input data-box-title="${index}" maxlength="160"></label>`).join("");
    $("#bulk-names").oninput = summary;
    summary();
    $("#bulk-create").textContent = `Create ${n} ${n === 1 ? "box" : "boxes"} and download labels`;
    $("#bulk-create").disabled = false;
  };
  $("#bulk-quantity").onchange = guard(preview);
  $("#bulk-custom").oninput = guard(preview);
  $("#bulk-copies").oninput = summary;
  $("#bulk-place").onchange = summary;
  $("#bulk-rooms").oninput = summary;
  $("#bulk-designation").onchange = summary;
  $("#box-bulk-form").onsubmit = guard(async (event) => {
    event.preventDefault();
    if (bulkBusy || !proposal || proposal.count !== count()) return;
    const titles = {};
    document.querySelectorAll("[data-box-title]").forEach((input) => {
      if (input.value.trim()) titles[input.dataset.boxTitle] = input.value.trim();
    });
    const requestId = crypto.randomUUID();
    const pending = { id: bulkDraftKey(), namespace: me.namespace, kind: "box-batch", state: "pending",
      created: Date.now(), copies: copiesValue("#bulk-copies"),
      payload: { request_id: requestId, count: proposal.count, name: $("#bulk-name").value.trim(),
        physical_location_id: $("#bulk-place").value || null, ...readRooms(),
        designation: $("#bulk-designation").value, proposed_names: proposal.boxes.map(boxName), titles } };
    // Save before the first network write. A response loss retains this exact payload and ID.
    bulkBusy = true;
    $("#bulk-create").disabled = true;
    try { await store("put", pending); }
    catch (error) { bulkBusy = false; $("#bulk-create").disabled = false; throw Error("Device storage failed. No boxes were submitted. Try again after allowing browser storage."); }
    bulkBusy = false;
    await submitBoxBatch(pending);
  });
  await preview();
}

async function submitBoxBatch(pending) {
  if (bulkBusy) return;
  if (!navigator.onLine) throw Error("Reconnect, then resume this request. No shared creation is confirmed while offline.");
  bulkBusy = true;
  try {
    const batch = await api("box-batches", pending.payload, pending.payload.request_id);
    await store("delete", pending.id);
    await refresh();
    const copies = pending.copies || 2; // Retained requests from the paired-label workflow.
    await showBoxBatch(batch.id, copies);
    try { await downloadPaper(`/api/box-batches/${batch.id}/labels.pdf?copies=${copies}`); }
    catch (error) { $("#batch-status").textContent = error.message; }
  } catch (error) {
    // Frozen payload stays recoverable even when a timeout hides a committed batch.
    modal(`<h2>Check box creation</h2><p>${esc(error.message)}</p><p>The original request is retained. Resume it instead of starting another batch.</p><button id="bulk-resume" class="primary full">Resume the same request</button><button id="bulk-history" class="secondary full">View saved box batches</button><p id="form-error" role="alert"></p>`);
    $("#bulk-resume").onclick = guard(() => submitBoxBatch(pending));
    $("#bulk-history").onclick = guard(boxBatchesPanel);
    if ([400, 404].includes(error.status)) {
      $("#form-error").innerHTML = '<p>Stash rejected this request before creating any boxes.</p><button id="bulk-correct" class="secondary full">Review settings and try again</button>';
      $("#bulk-correct").onclick = guard(async () => { await store("delete", pending.id); await bulkBoxesPanel(); });
    }
  } finally { bulkBusy = false; }
}

async function boxBatchesPanel() {
  modal('<h2>Box batches</h2><form id="batch-search-form"><label>Find a batch, box code or name<input id="batch-search" type="search"></label><button>Search batches</button></form><div id="box-batch-list"></div><button id="new-box-batch" class="primary full">Create boxes in bulk</button>');
  const search = async () => {
    const data = await api("box-batches?q=" + encodeURIComponent($("#batch-search").value));
    $("#box-batch-list").innerHTML = data.batches.map((b) => `<button class="secondary full" data-box-batch="${b.id}">${esc(b.name || "Box batch")} · ${b.count} boxes<small>${esc(new Date(b.created).toLocaleDateString("en-AU"))} · ${b.pages} A4 sheets · ${esc(b.first_code)} to ${esc(b.last_code)}</small></button>`).join("") || "<p>No saved batches match.</p>";
    document.querySelectorAll("[data-box-batch]").forEach((button) => button.onclick = guard(() => showBoxBatch(button.dataset.boxBatch)));
  };
  $("#batch-search-form").onsubmit = guard(async (e) => { e.preventDefault(); await search(); });
  $("#new-box-batch").onclick = guard(bulkBoxesPanel);
  await search();
}

async function showBoxBatch(id, initialCopies = 3) {
  const batch = await api("box-batches/" + id);
  modal(`<h2>${esc(batch.name || "Box batch")}</h2><p id="batch-status" role="status">These boxes are saved and shared with the household.</p>
    ${copiesInput("batch-copies", initialCopies)}<p id="batch-totals"></p><p>${paperInstructions}</p>
    <button id="batch-download" class="primary full">Download A4 labels</button><div class="actions"><button id="batch-reprint">Reprint selected boxes</button>
    <button id="batch-pack">Open packing mode</button><button id="batch-list">All box batches</button></div><div id="batch-preview"></div>
    <div class="batch-boxes">${batch.boxes.map((box) => `<div class="batch-box-row"><label class="check"><input type="checkbox" data-batch-box="${box.id}" checked> ${esc(boxLabel(box))}</label>
    <small>${countLabel(box.item_count)} · ${esc(designationNames[box.designation])} · ${esc(box.category || "Unsorted")}</small>
    <a href="/c/${encodeURIComponent(box.code)}">Open box</a></div>`).join("")}</div><p id="form-error" role="alert"></p>`);
  const update = () => {
    const copies = copiesValue("#batch-copies");
    $("#batch-totals").textContent = paperTotals(batch.count, copies);
    $("#batch-preview").innerHTML = paperDiagram(batch.boxes, copies);
  };
  update();
  $("#batch-copies").onchange = guard(update);
  $("#batch-download").onclick = guard(async () => {
    const copies = copiesValue("#batch-copies");
    await downloadPaper(`/api/box-batches/${id}/labels.pdf?copies=${copies}`);
    $("#batch-status").textContent = "PDF downloaded. Print at actual size.";
  });
  $("#batch-reprint").onclick = guard(() => paperSelection([...document.querySelectorAll("[data-batch-box]:checked")].map((x) => x.dataset.batchBox), copiesValue("#batch-copies")));
  $("#batch-pack").onclick = () => { closeDialog(); nav("packing"); };
  $("#batch-list").onclick = guard(boxBatchesPanel);
}

async function paperSelection(ids, initialCopies = 3) {
  if (!ids.length || ids.length > 240) throw Error("Select 1 to 240 boxes");
  const boxes = ids.map((id) => tub(id));
  if (boxes.some((b) => !b)) throw Error("Refresh the box list before printing");
  modal(`<h2>A4 labels for saved boxes</h2>${copiesInput("paper-copies", initialCopies)}<p id="paper-totals"></p><p>${paperInstructions}</p>
    <div id="paper-preview"></div><button id="selected-paper-download" class="primary full">Download A4 labels</button><p id="form-error" role="alert"></p>`);
  const update = () => {
    const copies = copiesValue("#paper-copies");
    $("#paper-totals").textContent = paperTotals(boxes.length, copies);
    $("#paper-preview").innerHTML = paperDiagram(boxes, copies);
  };
  update();
  $("#paper-copies").onchange = guard(update);
  $("#selected-paper-download").onclick = guard(() => downloadPaper("/api/box-labels.pdf?copies=" + copiesValue("#paper-copies") +
    "&codes=" + boxes.map((b) => encodeURIComponent(b.code)).join(",")));
}
