/* Feeding page: submit URLs, live-poll queue status until each feed is ready. */

(function () {
  const form = document.getElementById("feedForm");
  const input = document.getElementById("feedUrl");
  const btn = document.getElementById("feedBtn");
  const errEl = document.getElementById("feedError");
  const okEl = document.getElementById("feedOk");
  const live = document.getElementById("queueLive");
  const list = document.getElementById("feedList");
  const dz = document.getElementById("dropzone");

  const watching = new Map(); // video_id -> element being polled

  // ---- drag & drop a link onto the dropzone -----------------------------
  ["dragover", "dragenter"].forEach(ev =>
    dz.addEventListener(ev, e => { e.preventDefault(); dz.classList.add("dragover"); }));
  ["dragleave", "drop"].forEach(ev =>
    dz.addEventListener(ev, e => { e.preventDefault(); dz.classList.remove("dragover"); }));
  dz.addEventListener("drop", e => {
    const txt = e.dataTransfer.getData("text/uri-list") || e.dataTransfer.getData("text/plain");
    if (txt) { input.value = txt.trim(); submit(); }
  });

  form.addEventListener("submit", (e) => { e.preventDefault(); submit(); });

  async function submit() {
    const url = input.value.trim();
    if (!url) return;
    errEl.style.display = okEl.style.display = "none";
    btn.disabled = true; btn.textContent = "Queueing…";
    try {
      const d = await api("/api/feed", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ url }),
      });
      okEl.textContent = `Queued “${d.video.title || url}” — ingesting in background…`;
      okEl.style.display = "block";
      input.value = "";
      watch(d.video.video_id);
    } catch (err) {
      errEl.textContent = "⚠ " + err.message;
      errEl.style.display = "block";
    } finally {
      btn.disabled = false; btn.textContent = "Feed video ➜";
    }
  }

  // ---- poll any item currently pending/fetching -------------------------
  document.querySelectorAll(".queue-item").forEach(el => {
    const badge = el.querySelector(".badge");
    if (badge && /pending|fetching/.test(badge.className)) watch(el.dataset.id, el);
  });

  function watch(videoId, el) {
    if (watching.has(videoId)) return;
    watching.set(videoId, el || findRow(videoId) || makeRow(videoId));
    tick();
  }

  function findRow(id) { return document.querySelector(`.queue-item[data-id="${id}"]`); }

  function makeRow(id) {
    const div = document.createElement("div");
    div.className = "queue-item";
    div.dataset.id = id;
    div.innerHTML = `<img src="https://i.ytimg.com/vi/${id}/default.jpg" alt="">
      <div class="qi-main"><div class="qi-title">Queued…</div>
      <div class="qi-sub">waiting for worker</div>
      <div class="progress"><i></i></div></div>
      <span class="badge pending">pending</span>`;
    live.appendChild(div);
    return div;
  }

  let ticking = false;
  async function tick() {
    if (ticking || !watching.size) return;
    ticking = true;
    for (const [id, el] of [...watching]) {
      try {
        const v = await api(`/api/videos/${id}`);
        render(el, v);
        if (!/pending|fetching/.test(v.status)) watching.delete(id);
      } catch (e) { watching.delete(id); }
    }
    ticking = false;
    if (watching.size) setTimeout(tick, 1500);
    else setTimeout(() => location.reload(), 900); // refresh with final state
  }

  function render(el, v) {
    el.querySelector(".qi-title").textContent = v.title;
    el.querySelector(".qi-sub").textContent =
      `${v.channel} · ${v.lesson_count} modules · ${v.segment_count} caption lines`;
    const badge = el.querySelector(".badge");
    badge.className = "badge " + v.status;
    badge.textContent = v.status.replace("_", " ");
    const img = el.querySelector("img");
    if (v.thumbnail) img.src = v.thumbnail;
    const prog = el.querySelector(".progress");
    if (prog && !/pending|fetching/.test(v.status)) prog.remove();
    if (v.status === "ready" && !el.querySelector("a")) {
      const a = document.createElement("a");
      a.className = "btn btn-sm"; a.href = "/course/" + v.video_id;
      a.textContent = "Open transcript ▶";
      el.insertBefore(a, el.querySelector(".del-btn"));
    }
  }

  window.removeFeed = async function (id) {
    if (!confirm("Remove this feed from YouCera?")) return;
    try {
      await api("/api/videos/" + id, { method: "DELETE" });
      const el = findRow(id); if (el) el.remove();
      toast("Feed removed");
    } catch (e) { toast("⚠ " + e.message); }
  };
})();
