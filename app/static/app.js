const el = (id) => document.getElementById(id);
const money = (value) =>
  (Number(value) / 100).toLocaleString("ru-RU", {
    style: "currency",
    currency: "RUB",
    minimumFractionDigits: 0,
    maximumFractionDigits: 0,
  });
const when = (value) =>
  new Date(value).toLocaleString("ru-RU", { timeZone: "Europe/Moscow" });
const params = new URLSearchParams(location.search);
const returned = params.get("return");
const token = params.get("order") || (returned && sessionStorage.getItem("order-" + returned));
if (returned && token) {
  history.replaceState(null, "", "/?order=" + token);
  sessionStorage.removeItem("order-" + returned);
}
const states = {
  reserved: "Зарезервирован",
  paying: "Оплата уточняется",
  paid: "Оплачен",
  expired: "Резерв завершён",
};
const captions = {
  id: "Номер",
  name: "Название",
  title: "Концерт",
  address: "Адрес",
  venue_id: "№ площадки",
  starts_at: "Начало (МСК)",
  category_id: "№ категории",
  concert_id: "№ концерта",
  price: "Цена, ₽",
  quota: "Квота",
  tickets: "Билеты",
  amount: "Выручка",
  day: "Дата",
  revenue: "Выручка",
  cumulative: "Накопленная выручка",
  change: "Изменение",
  place: "Место",
  group_orders: "Групповые заказы",
  orders: "Заказы",
  reserved_until: "Срок (МСК)",
  quantity: "Количество",
  available: "Свободно",
  occupied: "Занято",
};
let offset = 0,
  catOffset = 0,
  selected;
function show(id) {
  document
    .querySelectorAll("main section")
    .forEach((x) => (x.hidden = x.id !== id));
  el("message").textContent = "";
}
async function request(path, data) {
  const res = await fetch(
    path,
    data === undefined
      ? {}
      : {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify(data),
        },
  );
  const body = await res.json();
  if (!res.ok)
    throw Error(
      typeof body.detail === "string" ? body.detail : "Проверьте поля формы",
    );
  return body;
}
function run(fn) {
  return async (event) => {
    event?.preventDefault();
    try {
      el("message").textContent = "";
      await fn();
    } catch (e) {
      el("message").textContent = e.message;
    }
  };
}
function node(tag, text) {
  const n = document.createElement(tag);
  n.textContent = text;
  return n;
}
function table(id, rows) {
  const box = el(id);
  box.replaceChildren();
  if (!rows.length) {
    box.textContent = "Записей нет";
    return;
  }
  const t = node("table", ""),
    head = t.insertRow();
  Object.keys(rows[0]).forEach((k) =>
    head.append(node("th", captions[k] || k)),
  );
  for (const row of rows) {
    const tr = t.insertRow();
    for (const [k, v] of Object.entries(row)) {
      tr.insertCell().textContent =
        v === null
          ? "—"
          : ["price", "amount", "revenue", "cumulative", "change"].includes(k)
            ? money(v)
            : ["starts_at", "reserved_until"].includes(k)
              ? when(v)
              : v;
    }
  }
  box.append(t);
}
function dates(form, past, future) {
  for (const [name, delta] of [
    ["from", past],
    ["to", future],
  ]) {
    const d = new Date(Date.now() + delta * 86400000);
    form.elements[name].value = d.toLocaleDateString("sv-SE", {
      timeZone: "Europe/Moscow",
    });
  }
}
async function poster() {
  const q = new URLSearchParams(new FormData(el("filters")));
  q.set("limit", 12);
  q.set("offset", offset);
  const rows = await request("/concerts?" + q);
  const box = el("list");
  box.replaceChildren();
  if (!rows.length) box.textContent = "Концертов за этот период нет.";
  for (const r of rows) {
    const a = node("article", ""),
      b = node("button", "Выбрать");
    b.disabled = r.available < 1;
    b.onclick = () => {
      selected = r;
      show("reserve");
      el("choice").textContent =
        r.title + " · " + when(r.starts_at) + " МСК · " + r.category + " · " + money(r.price);
    };
    a.append(
      node("strong", r.title),
      node(
        "small",
        when(r.starts_at) +
          " МСК · " +
          r.venue +
          " · " +
          r.category +
          " · " +
          money(r.price) +
          " · свободно " +
          r.available,
      ),
      b,
    );
    box.append(a);
  }
  el("prev").disabled = !offset;
  el("next").disabled = rows.length < 12;
}
async function order() {
  const o = await request("/orders/" + token);
  show("order");
  el("summary").replaceChildren(
    node("h2", o.title),
    node("p", o.category + " · " + o.quantity + " шт. · " + money(o.amount)),
    node("p", "Заказ № " + o.id + " · " + states[o.status]),
    node("p", "Срок оплаты: " + when(o.reserved_until) + " МСК"),
    ...o.tickets.map((code) => node("p", code)),
  );
  el("copyStatus").textContent = "";
  el("refresh").hidden = o.status === "paid";
  el("start").hidden = !["reserved", "paying"].includes(o.status);
}
el("filters").onsubmit = run(() => {
  offset = 0;
  return poster();
});
el("next").onclick = run(() => {
  offset += 12;
  return poster();
});
el("prev").onclick = run(() => {
  offset = Math.max(0, offset - 12);
  return poster();
});
el("booking").onsubmit = run(async () => {
  const f = Object.fromEntries(new FormData(el("booking")));
  const r = await request("/orders", {
    ...f,
    quantity: +f.quantity,
    concert_id: selected.concert_id,
    category_id: selected.category_id,
  });
  location.assign(r.url);
});
el("copyLink").onclick = async () => {
  const status = el("copyStatus");
  status.textContent = "";
  try {
    await navigator.clipboard.writeText(location.origin + "/?order=" + token);
    status.textContent = "Ссылка скопирована";
  } catch {
    status.textContent = "Не удалось скопировать ссылку. Скопируйте адрес из строки браузера.";
  }
};
el("refresh").onclick = run(order);
el("start").onclick = run(async () => {
  const r = await request("/orders/" + token + "/payment", {});
  if (r.url) {
    // Провайдеру нужен только номер заказа. Закрытая ссылка остаётся в этой вкладке.
    sessionStorage.setItem("order-" + token.split(".")[0], token);
    location.assign(r.url);
  } else {
    await order();
    el("message").textContent = r.message || states[r.status];
  }
});
const attrs = {
  venue: ["name", "address"],
  concert: ["venue_id", "title", "starts_at"],
  ticket_category: ["name"],
  concert_category: ["price", "quota"],
};
function keys() {
  return el("entity").value === "concert_category"
    ? ["concert_id", "category_id"]
    : el("action").value === "create"
      ? []
      : ["id"];
}
function fields() {
  const box = el("fields");
  box.replaceChildren();
  for (const key of [
    ...keys(),
    ...(el("action").value === "delete" ? [] : attrs[el("entity").value]),
  ]) {
    const label = node("label", captions[key]);
    const i = node("input", "");
    i.name = key;
    i.required = true;
    if (key === "starts_at") i.type = "datetime-local";
    else if (!["title", "name", "address"].includes(key)) {
      i.type = "number";
      i.min = 1;
      if (key === "price") i.max = 1000000;
    }
    label.append(i);
    box.append(label);
  }
}
async function catalog() {
  const q = new URLSearchParams(new FormData(el("catalogFilters")));
  q.set("entity", el("entity").value);
  q.set("limit", 10);
  q.set("offset", catOffset);
  const rows = await request("/catalog?" + q);
  table("catalogRows", rows);
  el("catPrev").disabled = !catOffset;
  el("catNext").disabled = rows.length < 10;
}
el("catalogFilters").onsubmit = run(() => {
  catOffset = 0;
  return catalog();
});
el("catPrev").onclick = run(() => {
  catOffset = Math.max(0, catOffset - 10);
  return catalog();
});
el("catNext").onclick = run(() => {
  catOffset += 10;
  return catalog();
});
el("entity").onchange = run(() => {
  catOffset = 0;
  el("catalogFilters").reset();
  fields();
  return catalog();
});
el("action").onchange = fields;
el("adminNav").onclick = run(async () => {
  show("admin");
  fields();
  try {
    await catalog();
    el("login").hidden = true;
    el("office").hidden = false;
  } catch {
    el("login").hidden = false;
    el("office").hidden = true;
  }
});
el("login").onsubmit = run(async () => {
  await request(
    "/admin/session",
    Object.fromEntries(new FormData(el("login"))),
  );
  el("login").reset();
  el("login").hidden = true;
  el("office").hidden = false;
  fields();
  await catalog();
});
el("editor").onsubmit = run(async () => {
  const data = { entity: el("entity").value, action: el("action").value };
  const values = {};
  for (const i of el("fields").querySelectorAll("input")) {
    let v = i.type === "number" ? i.valueAsNumber : i.value;
    if (i.name === "price") v *= 100; // В форме рубли, в API копейки.
    if (i.name === "starts_at") v += ":00+03:00";
    if (keys().includes(i.name)) data[i.name] = v;
    else values[i.name] = v;
  }
  if (data.action !== "delete") data.fields = values;
  else if (!confirm("Удалить запись?")) return;
  const result = await request("/catalog", data);
  await catalog();
  el("message").textContent =
    "Сохранено. Ключ: " + Object.values(result).join(", ");
});
el("reports").onsubmit = run(async () => {
  const q = new URLSearchParams(new FormData(el("reports")));
  const r = q.get("report");
  q.delete("report");
  const rows = await request(
    "/reports/" + (r === "sales" ? "sales" : "analysis/" + r) + "?" + q,
  );
  table("reportRows", Array.isArray(rows) ? rows : [rows]);
});
dates(el("filters"), 0, 31);
dates(el("reports"), -30, 0);
run(async () => {
  if (token) await order();
  else if (returned) el("message").textContent = "Откройте сохранённую ссылку на заказ.";
  else await poster();
})();
