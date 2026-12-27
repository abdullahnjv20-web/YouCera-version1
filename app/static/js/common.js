/* Shared helpers + global trie-backed search autocomplete (home page). */

function fmtTime(sec) {
  sec = Math.max(0, Math.floor(sec));
  const h = Math.floor(sec / 3600), m = Math.floor((sec % 3600) / 60), s = sec % 60;
  return (h ? h + ":" + String(m).padStart(2, "0") : m) + ":" + String(s).padStart(2, "0");
}

function toast(msg) {
  const t = document.getElementById("toast");
  if (!t) return;
  t.textContent = msg;
  t.classList.add("show");
  clearTimeout(t._h);
  t._h = setTimeout(() => t.classList.remove("show"), 2600);
}

async function api(path, opts) {
  const r = await fetch(path, opts);
  const data = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error(data.detail || ("HTTP " + r.status));
  return data;
}

function initGlobalSearch() {
  const input = document.getElementById("globalSearch");
  const box = document.getElementById("suggestBox");
  if (!input || !box) return;
  let timer = null;

  const close = () => box.classList.remove("open");

  input.addEventListener("input", () => {
    clearTimeout(timer);
    const q = input.value.trim();
    if (q.length < 2) return close();
    timer = setTimeout(async () => {
      try {
        const d = await api("/api/suggest?q=" + encodeURIComponent(q));
        let html = "";
        for (const v of (d.videos || []).slice(0, 5)) {
          html += `<a href="/course/${v.video_id}">
            <img src="${v.thumbnail || 'https://i.ytimg.com/vi/' + v.video_id + '/default.jpg'}" alt="">
            <span><b>${escapeHtml(v.title)}</b><br>
            <small style="color:var(--dim)">${escapeHtml(v.channel)}</small></span></a>`;
        }
        for (const w of (d.words || []).slice(0, 4)) {
          html += `<a href="/?q=${encodeURIComponent(w)}"><span class="word">🔤 ${w}</span>
            <small style="color:var(--dim)">transcript word</small></a>`;
        }
        box.innerHTML = html;
        box.classList.toggle("open", !!html);
      } catch (e) { /* silent */ }
    }, 180);
  });

  document.addEventListener("click", (e) => {
    if (!box.contains(e.target) && e.target !== input) close();
  });
  input.addEventListener("keydown", (e) => { if (e.key === "Escape") close(); });
}

function escapeHtml(s) {
  return String(s || "").replace(/[&<>"']/g,
    (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
}
