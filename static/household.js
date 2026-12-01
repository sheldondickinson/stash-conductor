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
let packingChoices = null;
let openPackingChoice = null;
let packingPointerDown = false;

function choiceField(id, label, kind, value, attributes, hint = "") {
  const browse = kind === "categories" ? "Browse categories" : "Browse " + label.toLowerCase() + "s";
  return `<div class="packing-choice" data-choice="${kind}"><label id="${id}-label" for="${id}-input">${label}</label>
    <div class="choice-control"><input id="${id}-input" ${attributes} role="combobox" aria-autocomplete="list" aria-expanded="false"
      aria-controls="${id}-list" ${hint ? `aria-describedby="${hint}"` : ""} maxlength="160" autocomplete="off"
      placeholder="Choose or type" value="${esc(value)}">
      <button type="button" class="secondary choice-browse" aria-label="${browse}" aria-haspopup="listbox" aria-controls="${id}-list" aria-expanded="false">Browse</button></div>
    <div id="${id}-list" role="listbox" aria-labelledby="${id}-label" hidden></div></div>`;
}
function categoryField(value, id = "category-options") {
  return choiceField(id, "Category", "categories", value, 'name="category"');
}
function roomFields(box, id) {
  const current = box.current_room || "";
  // Unsubmitted drafts from the original room field may carry only destination.
  const override = Object.hasOwn(box, "future_room_override") ? box.future_room_override : box.destination;
  return `<fieldset id="${id}" class="room-fields" data-follows="${!override}"><legend>Rooms</legend>
    ${choiceField(id + "-current", "Current room", "rooms", current, 'name="current_room"')}
    ${choiceField(id + "-future", "Future room", "rooms", override || current, "data-future-room", id + "-hint")}
    <div class="room-follow"><small id="${id}-hint" data-room-hint role="status"></small>
    <button type="button" class="link" data-follow-room>Use current room</button></div></fieldset>`;
}

function bindPackingChoices(form) {
  form.querySelectorAll(".packing-choice").forEach((field) => {
    const input = field.querySelector("input");
    const browse = field.querySelector("button");
    const browseLabel = browse.getAttribute("aria-label");
    const list = field.querySelector('[role="listbox"]');
    const categories = field.dataset.choice === "categories";
    const starters = categories ? ["Books", "Clothing", "Decorations", "Electronics", "Kitchen", "Tools"] :
      ["Bedroom", "Dining room", "Garage", "Kitchen", "Laundry", "Living room", "Office"];
    let activeIndex = -1;
    let matches = [];
    let optionNodes = [];
    let filtered = false;
    let choosing = false;

    function close() {
      if (openPackingChoice?.field !== field) return;
      openPackingChoice = null;
      input.setAttribute("aria-expanded", "false");
      browse.setAttribute("aria-expanded", "false");
      browse.textContent = "Browse";
      browse.setAttribute("aria-label", browseLabel);
      input.removeAttribute("aria-activedescendant");
      list.hidden = true;
    }
    // The software keyboard shrinks the visual viewport on iOS even when the
    // layout viewport stays tall. Keep the input and its in-flow list together.
    function reveal() {
      if (list.hidden || !field.isConnected || packingPointerDown) return;
      const viewport = window.visualViewport;
      const top = viewport?.offsetTop || 0;
      const height = viewport?.height || window.innerHeight;
      list.style.maxHeight = Math.min(192, Math.max(48, Math.floor(height / 3))) + "px";
      const overflow = list.getBoundingClientRect().bottom + 8 - top - height;
      const available = field.getBoundingClientRect().top - top - 8;
      if (overflow > 0 && available > 0) (field.closest("dialog") || window).scrollBy(0, Math.min(overflow, available));
    }
    function open(query) {
      const opening = openPackingChoice?.field !== field;
      if (opening) openPackingChoice?.close();
      openPackingChoice = { field, close, reveal };
      const catalog = packingChoices?.[field.dataset.choice];
      const values = catalog ? [...catalog] : [...starters, ...tubs.flatMap((box) =>
        categories ? [box.category] : [box.current_room, box.future_room])];
      values.push(input.defaultValue);
      if (input.hasAttribute("data-future-room")) values.push(form.elements.current_room.value);
      const choices = new Map();
      for (const value of values) {
        const name = value?.trim();
        if (name && !choices.has(name.toLocaleLowerCase())) choices.set(name.toLocaleLowerCase(), name);
      }
      const locations = new Map();
      if (!categories) {
        for (const name of packingChoices?.locations || places.map((place) => place.name)) {
          const key = name.trim().toLocaleLowerCase();
          if (key && !choices.has(key) && !locations.has(key)) locations.set(key, name.trim());
        }
      }
      const typed = query.trim();
      const search = typed.toLocaleLowerCase();
      filtered = Boolean(typed);
      const matching = (values) => [...values].filter((value) => value.toLocaleLowerCase().includes(search))
        .sort((a, b) => a.localeCompare(b));
      const known = matching(choices.values());
      const namedPlaces = matching(locations.values());
      const custom = typed && !choices.has(search) && !locations.has(search);
      matches = [];
      const option = (value, caption = value) => {
        const index = matches.push(value) - 1;
        const selected = !filtered && input.value === value;
        return `<div id="${list.id}-${index}" role="option" aria-selected="${selected}" data-option="${index}">${esc(caption)}</div>`;
      };
      const group = (label, values) => values.length
        ? `<div role="group" aria-label="${label}"><div class="choice-group" aria-hidden="true">${label}</div>${values.map((v) => option(v)).join("")}</div>` : "";
      activeIndex = -1;
      input.removeAttribute("aria-activedescendant");
      list.innerHTML = (namedPlaces.length ? group("Rooms", known) + group("Saved locations", namedPlaces) : known.map((v) => option(v)).join("")) +
        (custom ? option(typed, "Use “" + typed + "”") : "");
      optionNodes = list.querySelectorAll('[role="option"]');
      list.scrollTop = 0;
      list.hidden = false;
      input.setAttribute("aria-expanded", "true");
      browse.setAttribute("aria-expanded", "true");
      browse.textContent = filtered ? "Browse" : "Close";
      browse.setAttribute("aria-label", filtered ? browseLabel : browseLabel.replace("Browse", "Close list of"));
      if (opening) requestAnimationFrame(reveal);
    }
    function choose(index) {
      const value = matches[index];
      if (value === undefined) return;
      input.value = value;
      // Send an edit even when the chosen future room equals the current room.
      // Choosing it explicitly pins it there if the current room changes later.
      choosing = true;
      input.dispatchEvent(new Event("input", { bubbles: true }));
      choosing = false;
      close();
    }
    function move(index) {
      if (!matches.length) return;
      list.querySelector('[aria-selected="true"]')?.setAttribute("aria-selected", "false");
      activeIndex = Math.max(0, Math.min(index, matches.length - 1));
      const option = optionNodes[activeIndex];
      option.setAttribute("aria-selected", "true");
      input.setAttribute("aria-activedescendant", option.id);
      if (option.offsetTop < list.scrollTop) list.scrollTop = option.offsetTop;
      else if (option.offsetTop + option.offsetHeight > list.scrollTop + list.clientHeight)
        list.scrollTop = option.offsetTop + option.offsetHeight - list.clientHeight;
    }

    input.addEventListener("focus", () => { if (list.hidden && !packingPointerDown) open(""); });
    input.addEventListener("click", () => { if (list.hidden) open(""); });
    input.addEventListener("input", () => { if (!choosing) open(input.value); });
    browse.onclick = () => {
      browse.focus({ preventScroll: true });
      if (list.hidden || filtered) open("");
      else close();
    };
    list.onmousedown = (event) => event.preventDefault();
    list.onclick = (event) => {
      const option = event.target.closest("[data-option]");
      if (!option) return;
      choose(Number(option.dataset.option));
      browse.focus({ preventScroll: true });
    };
    field.addEventListener("keydown", (event) => {
      if (event.isComposing) return;
      if (event.key === "ArrowDown" || event.key === "ArrowUp") {
        event.preventDefault();
        if (list.hidden) open("");
        input.focus({ preventScroll: true });
        const next = event.key === "ArrowDown" ? activeIndex + 1 : activeIndex < 0 ? matches.length - 1 : activeIndex - 1;
        move(next);
      } else if (event.key === "Escape" && !list.hidden) {
        event.preventDefault();
        event.stopPropagation();
        close();
      } else if (event.key === "Enter" && event.target === input && !list.hidden) {
        event.preventDefault();
        if (activeIndex >= 0) choose(activeIndex);
        else close(); // Keep the free text already in the form.
      }
    });
  });
}

// Collapsing an in-flow list between pointerdown and click moves lower
// controls out from under a finger. Let the original control activate first.
document.addEventListener("pointerdown", () => { packingPointerDown = true; }, true);
for (const eventName of ["click", "pointercancel", "keydown"])
  document.addEventListener(eventName, () => { packingPointerDown = false; }, true);
function dismissOtherPackingChoice(event) {
  if (!packingPointerDown && openPackingChoice && !openPackingChoice.field.contains(event.target)) openPackingChoice.close();
}
document.addEventListener("click", dismissOtherPackingChoice);
document.addEventListener("focusin", dismissOtherPackingChoice);
window.visualViewport?.addEventListener("resize", () => openPackingChoice?.reveal());

function bindRoomFields(group) {
  const current = group.querySelector('[name="current_room"]');
  const future = group.querySelector("[data-future-room]");
  const reset = group.querySelector("[data-follow-room]");
  const hint = group.querySelector("[data-room-hint]");
  let follows = group.dataset.follows === "true";
  const showMode = () => {
    hint.textContent = follows ? "Future room follows the current room." : "Future room is set separately.";
    reset.hidden = follows;
  };
  current.addEventListener("input", () => { if (follows) future.value = current.value; });
  future.addEventListener("input", () => {
    follows = !future.value.trim();
    showMode();
  });
  const relink = () => {
    follows = true;
    future.value = current.value;
    showMode();
    group.dispatchEvent(new Event("input", { bubbles: true }));
  };
  future.addEventListener("blur", () => { if (follows && !future.value.trim()) future.value = current.value; });
  reset.onclick = () => { relink(); future.closest(".packing-choice").querySelector("button").focus({ preventScroll: true }); };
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
  bindPackingChoices(form);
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
      form.elements.category.defaultValue = record.category || "";
      form.elements.current_room.defaultValue = record.current_room || "";
      form.querySelector("[data-future-room]").defaultValue = record.future_room || "";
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
    <li><h2>Pack an item</h2><p>Under <strong>Add an item</strong>, type a few words you would search for later, such as “blue mixing bowl”. Add a photo if that helps, then tap <strong>Add item</strong>. The box stays open for the next item. Check <strong>Contents</strong> to see what has been saved. If an item is still on this device, tap <strong>Retry pending items</strong> in the same app. If the upload keeps stopping on Wi-Fi, try mobile data. Stash uses the same draft each time.</p></li>
    <li><h2>Correct the contents</h2><p>Next to an item, tap <strong>Edit</strong> to change its description or photo. Tap <strong>Remove</strong> if the record was added by mistake. If you take an item out to use it, tap its name and choose <strong>Take out</strong> to keep track of it.</p></li>
    <li><h2>Choose where the box belongs</h2><p>Under <strong>Box details</strong>, add a short title. Tap <strong>Browse</strong> beside a category or room to see the choices. You can also type to narrow the list or enter a new name. Choose <strong>Moving</strong> for boxes going to your next home, or <strong>Long-term storage</strong> for boxes you plan to keep packed. Choose or type a <strong>Current room</strong>. The <strong>Future room</strong> follows it. If the box will go elsewhere, choose or type that room under Future room. Tap <strong>Use current room</strong> to link them again. Tap <strong>Save box details</strong>.</p></li>
    <li><h2>Find what you packed</h2><p>Tap <strong>Find</strong> and search for the item, box name, title or room. Use <strong>Show boxes</strong> to narrow results to moving or storage. Open the result to check its location or see the box contents.</p></li></ol><a href="/packing">Open packing</a></article>`;
}
