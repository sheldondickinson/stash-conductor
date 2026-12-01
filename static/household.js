/* The permanent box link is also the packing workspace. */
const designationNames = { moving: "Moving", storage: "Long-term storage" };
let designationFilter = "";

function boxName(box) {
  return box.random_name || box.name || box.code;
}
function boxLabel(box) {
  return [boxName(box), box.title, box.code].filter(Boolean).join(" · ");
}
function countLabel(count) {
  return count === 0 ? "Empty · 0 items" : count + (count === 1 ? " item" : " items");
}
function designationSelect(name, value, all = false) {
  const options = Object.entries(designationNames).map(([key, label]) =>
    `<option value="${key}" ${value === key ? "selected" : ""}>${label}</option>`);
  return `<label>${all ? "Show boxes" : "Box is for"}<select name="${name}" id="${name}">${all ? '<option value="">Moving and storage</option>' : ""}${options.join("")}</select></label>`;
}
function categoryField(value, listId = "category-options") {
  const values = new Set(["Kitchen", "Clothing", "Books", "Electronics", "Tools", "Decorations",
    ...tubs.map((box) => box.category).filter(Boolean)]);
  return `<label>Category<input name="category" maxlength="160" list="${listId}" value="${esc(value)}" placeholder="Choose or type a category"></label>
    <datalist id="${listId}">${[...values].sort().map((v) => `<option value="${esc(v)}"></option>`).join("")}</datalist>`;
}
function roomFields(box, id) {
  const rooms = new Set(["Bedroom", "Dining room", "Garage", "Kitchen", "Laundry", "Living room", "Office",
    ...tubs.flatMap((c) => [c.current_room, c.future_room]).filter(Boolean)]);
  const current = box.current_room || "";
  // Unsubmitted drafts from the original room field may carry only destination.
  const override = Object.hasOwn(box, "future_room_override") ? box.future_room_override : box.destination;
  return `<fieldset id="${id}" class="room-fields" data-follows="${!override}"><legend>Rooms</legend>
    <label>Current room<input name="current_room" maxlength="160" list="${id}-rooms" placeholder="Choose or type a room" value="${esc(current)}"></label>
    <label>Future room<input data-future-room maxlength="160" list="${id}-rooms" value="${esc(override || current)}" aria-describedby="${id}-hint"></label>
    <datalist id="${id}-rooms">${[...rooms].sort().map((room) => `<option value="${esc(room)}"></option>`).join("")}</datalist>
    <div class="room-follow"><small id="${id}-hint" role="status"></small>
    <button type="button" class="link" data-follow-room>Use current room</button></div></fieldset>`;
}
function bindRoomFields(group) {
  const current = group.querySelector('[name="current_room"]');
  const future = group.querySelector("[data-future-room]");
  const reset = group.querySelector("[data-follow-room]");
  const hint = group.querySelector("[role=status]");
  let follows = group.dataset.follows === "true";
  const showMode = () => {
    hint.textContent = follows ? "Future room follows the current room." : "Future room is set separately.";
    reset.hidden = follows;
  };
  current.addEventListener("input", () => { if (follows) future.value = current.value; });
  future.addEventListener("input", () => {
    if (follows) { follows = false; showMode(); }
  });
  const relink = () => {
    follows = true;
    future.value = current.value;
    showMode();
    group.dispatchEvent(new Event("input", { bubbles: true }));
  };
  future.addEventListener("blur", () => { if (!future.value.trim()) relink(); });
  reset.onclick = () => { relink(); future.focus(); };
  showMode();
  return () => ({
    current_room: current.value.trim(),
    future_room_override: follows ? null : future.value.trim() || null,
  });
}
function roomSummary(box) {
  if (!box.current_room && !box.future_room) return "";
  const equal = box.current_room && box.current_room === box.future_room;
  return `<p class="location">${equal ? "Current and future room · " + esc(box.current_room) :
    [box.current_room && "Current room · " + esc(box.current_room), box.future_room && "Future room · " + esc(box.future_room)].filter(Boolean).join("<br>")}</p>`;
}
function boxCard(box, selectable = false) {
  const flags = [box.fragile && "Fragile", box.heavy && "Heavy", box.priority && "Priority"].filter(Boolean);
  return `<article class="card household-card">
    <div class="box-card-head"><small class="box-code">${esc(box.code)}</small><span class="contents-count">${countLabel(box.item_count)}</span></div>
    <h3><a href="/c/${encodeURIComponent(box.code)}">${esc(boxName(box))}</a></h3>
    <p class="box-title">${esc(box.title || "No title yet")}</p>
    <p class="box-classification"><strong>${designationNames[box.designation]}</strong><span>Category · ${esc(box.category || "Unsorted")}</span></p>
    ${roomSummary(box)}${box.effective_location || box.location ? `<p class="location">Location · ${esc(box.effective_location || box.location)}</p>` : ""}
    ${flags.length ? `<small>${flags.join(" · ")}</small>` : ""}
    ${selectable ? `<label class="check"><input type="checkbox" data-box-select="${box.id}" ${boxSelection.has(box.id) ? "checked" : ""}> Select ${esc(box.code)}</label>` : ""}
  </article>`;
}
function bindDesignation(list) {
  $("#designation-filter").onchange = (event) => {
    designationFilter = event.target.value;
    list();
  };
}

async function renderBox() {
  const box = tub(active);
  if (!box) return;
  const section = $("#view");
  section.innerHTML = `<div class="household-box">
    <header id="box-heading"></header>
    <div class="box-columns"><section><h2>Add an item</h2><div id="capture-area"></div><div id="draft-list"></div></section>
    <section aria-labelledby="contents-heading"><h2 id="contents-heading">Contents</h2><div id="box-contents"></div></section></div>
    <section class="box-meta" id="box-details" tabindex="-1"><h2>Box details</h2><form id="quick-box-form">
      <label>Title<input name="title" maxlength="160" value="${esc(box.title)}" placeholder="e.g. Kitchen utensils"></label>
      ${categoryField(box.category)}${designationSelect("designation", box.designation)}
      ${roomFields(box, "quick-rooms")}<button type="submit" class="secondary">Save box details</button><p id="quick-box-status" role="status"></p></form>
      <div class="actions"><button id="box-more" class="secondary">Location and packing notes</button>
      <button id="box-brother" class="secondary">Brother labels</button><button id="box-a4" class="secondary">A4 labels</button>
      <button id="box-tag-list" class="secondary">Tags</button><button id="box-changes" class="secondary">Box history</button></div>
    </section></div>`;
  updateBoxHeading(box);
  renderContents();
  let revision = box.revision;
  const form = $("#quick-box-form");
  const readRooms = bindRoomFields($("#quick-rooms"));
  form.onsubmit = guard(async (event) => {
    event.preventDefault();
    const status = $("#quick-box-status");
    const button = form.querySelector('button[type="submit"]');
    if (button.disabled) return;
    button.disabled = true;
    try {
      const payload = Object.fromEntries(new FormData(form));
      const { record } = await api("containers/" + box.id, { ...payload, ...readRooms(), revision });
      revision = record.revision;
      tubs = tubs.map((c) => c.id === box.id ? record : c);
      if (!form.isConnected) return;
      updateBoxHeading(record);
      status.textContent = "Box details saved.";
    } catch (error) {
      status.textContent = error.message;
      if (error.status === 409) {
        const reload = document.createElement("button");
        reload.type = "button";
        reload.className = "secondary";
        reload.textContent = "Load latest box details";
        reload.onclick = guard(async () => { await refresh(); await renderBox(); });
        status.append(" ", reload);
      }
    } finally { button.disabled = false; }
  });
  $("#box-more").onclick = guard(() => boxEditor(box.id));
  $("#box-brother").onclick = guard(() => printLabels(["box:" + box.id]));
  $("#box-a4").onclick = guard(() => paperSelection([box.id]));
  $("#box-tag-list").onclick = guard(() => boxTags(box.id));
  $("#box-changes").onclick = guard(() => recentPanel(box.id));
  await captureForm();
  await renderDrafts();
}
function updateBoxHeading(box) {
  const heading = $("#box-heading");
  if (!heading) return;
  heading.innerHTML = `<p class="box-card-head"><span class="eyebrow">Box ${esc(box.code)}</span><a class="box-details-link" href="#box-details">Edit box details</a></p><h1>${esc(boxName(box))}</h1>
    ${box.title ? `<p class="box-title">${esc(box.title)}</p>` : ""}
    <p class="box-classification"><strong>${designationNames[box.designation]}</strong><span>Category · ${esc(box.category || "Unsorted")}</span><span id="box-count" class="contents-count">${countLabel(box.item_count)}</span></p>
    ${roomSummary(box)}${box.effective_location || box.location ? `<p class="location">Location · ${esc(box.effective_location || box.location)}</p>` : ""}`;
}
function renderContents() {
  const list = $("#box-contents");
  if (!list || tab !== "box") return;
  const rows = items.filter((i) => i.container_id === active);
  $("#box-count").textContent = countLabel(rows.filter((i) => i.status === "stored").length);
  list.innerHTML = rows.map((item) => `<article class="box-item" data-contents-item="${item.id}">
      <div class="item-line">${item.photo ? `<img loading="lazy" src="${thumb(item.photo)}" alt="">` : ""}
        <div><button class="item-name" data-item="${item.id}">${esc(item.title)}</button>
        ${item.status !== "stored" ? `<small>${esc(statusNames[item.status])}</small>` : ""}
        ${item.quantity !== null ? `<small>Quantity · ${item.quantity} ${esc(item.unit)}</small>` : ""}</div></div>
      <div class="item-controls"><button class="link" data-quick-edit="${item.id}" aria-label="Edit ${esc(item.title)}">Edit</button>
      <button class="link" data-quick-remove="${item.id}" aria-label="Remove ${esc(item.title)}">Remove</button></div>
      <div class="inline-editor"></div></article>`).join("") || '<p class="muted">No items recorded yet.</p>';
  bindCards();
  list.querySelectorAll("[data-quick-edit]").forEach((button) => {
    button.onclick = () => {
      const item = items.find(i => i.id === button.dataset.quickEdit);
      const editor = button.closest("article").querySelector(".inline-editor");
      editor.innerHTML = `<form><label>Item description<input name="title" required maxlength="240" value="${esc(item.title)}"></label>
        <label>Replace photo (optional)<input type="file" accept="image/jpeg,image/png,image/webp"></label>
        <div class="actions"><button class="primary">Save item</button><button type="button" class="secondary">Cancel</button></div><p role="status"></p></form>`;
      editor.querySelector("input").focus();
      editor.querySelector("button[type=button]").onclick = () => { editor.replaceChildren(); button.focus(); };
      editor.querySelector("form").onsubmit = guard(async (event) => {
        event.preventDefault();
        const field = editor.querySelector("input[name=title]");
        const submit = editor.querySelector("button");
        if (submit.disabled) return;
        submit.disabled = true;
        try {
          const file = editor.querySelector("input[type=file]").files[0];
          if (file && file.size > 20 * 1024 * 1024) throw Error("Choose a photo under 20 MB.");
          await api("items/" + item.id, { revision: item.revision, title: field.value,
            ...(file ? {photo: await fileData(file)} : {}) });
          await refresh();
          renderContents();
          list.querySelector(`[data-quick-edit="${item.id}"]`)?.focus();
          notice("Item saved.");
        } catch (error) {
          editor.querySelector("[role=status]").textContent = error.message;
        } finally { submit.disabled = false; }
      });
    };
  });
  list.querySelectorAll("[data-quick-remove]").forEach((button) => {
    button.onclick = guard(async () => {
      const item = items.find(i => i.id === button.dataset.quickRemove);
      if (confirm('Remove “' + item.title + '” from your inventory? You can undo this.')) {
        await doAction(item, "remove", {});
      }
    });
  });
}

function renderHouseholdHelp() {
  $("#view").innerHTML = `<article class="household-guide"><h1>How to use Stash</h1>
    <ol><li><h2>Create and label a box</h2><p>In <a href="/packing">Pack</a>, choose <strong>New box</strong> for one box or <strong>Create boxes in bulk</strong> for a batch. Stash gives each box a name and a code. Stick a label where you can see it when boxes are stacked.</p>
    <p>Open the box and choose <strong>Brother labels</strong> or <strong>A4 labels</strong>. Moving-box labels show the future room when one is set. Choose how many copies you want. Print paper labels at actual size. If a Brother job shows an uncertain result, check the printer before requesting another copy.</p></li>
    <li><h2>Open the box</h2><p>Point your phone camera at the QR code and tap the link. A linked NFC sticker opens the same box. You can also tap <strong>Scan</strong> in Stash and type the code on the label.</p></li>
    <li><h2>Pack an item</h2><p>Under <strong>Add an item</strong>, type a few words you would search for later, such as “blue mixing bowl”. Add a photo if that helps, then tap <strong>Add item</strong>. The box stays open for the next item. Check <strong>Contents</strong> to see what has been saved.</p></li>
    <li><h2>Correct the contents</h2><p>Next to an item, tap <strong>Edit</strong> to change its description or photo. Tap <strong>Remove</strong> if the record was added by mistake. If you take an item out to use it, tap its name and choose <strong>Take out</strong> to keep track of it.</p></li>
    <li><h2>Choose where the box belongs</h2><p>Under <strong>Box details</strong>, add a short title and choose or type a category. Choose <strong>Moving</strong> for boxes going to your next home, or <strong>Long-term storage</strong> for boxes you plan to keep packed. Choose or type a <strong>Current room</strong>. The <strong>Future room</strong> follows it. If the box will go elsewhere, type that room under Future room. Tap <strong>Use current room</strong> to link them again. Tap <strong>Save box details</strong>.</p></li>
    <li><h2>Find what you packed</h2><p>Tap <strong>Find</strong> and search for the item, box name, title or room. Use <strong>Show boxes</strong> to narrow results to moving or storage. Open the result to check its location or see the box contents.</p></li></ol><a href="/packing">Open packing</a></article>`;
}
