/* Transcription page: loads segments, syncs highlight with the YouTube
   player (postMessage polling), binary-search jump, module tracking and
   in-transcript word search. */

(function () {
  const wrap = document.getElementById("transcript");
  if (!wrap) return;

  let segments = [];     // [{start, duration, text}]
  let starts = [];       // parallel sorted array for binary search
  let lessons = [];      // [{index,start,end,...}]
  let activeIdx = -1;
  let query = "";

  api(`/api/videos/${window.VIDEO_ID}/transcript`)
    .then((d) => {
      segments = d.segments;
      starts = segments.map(s => s.start);
      lessons = d.lessons;
      renderAll();
    })
    .catch(e => { wrap.innerHTML = `<div class="empty-state"><p>⚠ ${e.message}</p></div>`; });

  function renderAll() {
    const lessonStarts = new Set(lessons.map(l => l.segment_from));
    wrap.innerHTML = segments.map((s, i) => `
      <div class="tseg${lessonStarts.has(i) ? " lesson-start" : ""}" data-i="${i}">
        <span class="ts-time">${fmtTime(s.start)}</span>
        <span class="ts-text">${highlight(s.text)}</span>
      </div>`).join("");
    wrap.querySelectorAll(".tseg").forEach(el =>
      el.addEventListener("click", () => seek(parseFloat(segments[+el.dataset.i].start))));
    if (segments.length) setActive(0, false);
  }

  function highlight(text) {
    const safe = escapeHtml(text);
    if (!query) return safe;
    try {
      const rx = new RegExp("(" + query.replace(/[.*+?^${}()|[\]\\]/g, "\\$&") + ")", "ig");
      return safe.replace(rx, "<mark>$1</mark>");
    } catch (e) { return safe; }
  }

  // ---- binary search over segment start times ---------------------------
  function lowerBound(t) {
    let lo = 0, hi = starts.length;
    while (lo < hi) {
      const mid = (lo + hi) >> 1;
      if (starts[mid] <= t) lo = mid + 1; else hi = mid;
    }
    return Math.max(0, lo - 1);
  }

  function setActive(i, scroll = true) {
    if (i === activeIdx) return;
    const old = wrap.querySelector(".tseg.active");
    if (old) old.classList.remove("active");
    const el = wrap.children[i];
    if (!el) return;
    el.classList.add("active");
    activeIdx = i;
    if (scroll) {
      const box = wrap.getBoundingClientRect(), r = el.getBoundingClientRect();
      if (r.top < box.top || r.bottom > box.bottom)
        el.scrollIntoView({ block: "center", behavior: "smooth" });
    }
    // highlight owning module
    const li = lessons.findIndex(l => segments[i].start >= l.start && segments[i].start <= l.end + 0.5);
    document.querySelectorAll(".lesson").forEach((b, k) => b.classList.toggle("active", k === li));
  }

  // ---- player control via YT iframe postMessage API ---------------------
  const frame = document.getElementById("ytPlayer");
  let lastT = 0;

  function seek(t) {
    lastT = t;
    frame.contentWindow.postMessage(
      JSON.stringify({ event: "command", func: "seekTo", args: [t, true] }), "*");
    frame.contentWindow.postMessage(JSON.stringify({ event: "command", func: "playVideo", args: [] }), "*");
    setActive(lowerBound(t));
  }

  window.addEventListener("message", (ev) => {
    if (ev.source !== frame.contentWindow) return;
    let d; try { d = JSON.parse(ev.data); } catch (e) { return; }
    if (d.event === "onStateChange" && d.info && d.info.videoData) {
      // state changes also imply playback running; handled by poller below
    }
  });

  // Poll current time every 800ms (cheap, avoids full API script load).
  setInterval(() => {
    frame.contentWindow.postMessage(
      JSON.stringify({ event: "listening", id: "yc" }), "*");
  }, 800);
  window.addEventListener("message", (ev) => {
    if (ev.source !== frame.contentWindow) return;
    let d; try { d = JSON.parse(ev.data); } catch (e) { return; }
    if (d.event === "infoDelivery" && d.info && d.info.currentTime != null) {
      const t = d.info.currentTime;
      if (Math.abs(t - lastT) > 2) lastT = t;         // user scrubbed on player
      if (d.info.playerState === 1 || Math.abs(t - lastT) < 2) setActive(lowerBound(t));
    }
  });

  // Module click → seek + jump transcript
  document.querySelectorAll(".lesson").forEach(btn => {
    btn.addEventListener("click", () => {
      const from = parseInt(btn.dataset.from, 10);
      seek(segments[from] ? segments[from].start : parseFloat(btn.dataset.start));
      setActive(from);
    });
  });

  // ---- transcript word search -------------------------------------------
  const sInput = document.getElementById("tSearch");
  const sInfo = document.getElementById("tInfo");
  let debounce;
  sInput.addEventListener("input", () => {
    clearTimeout(debounce);
    debounce = setTimeout(async () => {
      query = sInput.value.trim().toLowerCase();
      if (query.length < 2) { sInfo.textContent = ""; renderAll(); return; }
      try {
        const d = await api(`/api/videos/${window.VIDEO_ID}/search?q=${encodeURIComponent(query)}`);
        const m = d.matches || [];
        sInfo.innerHTML = m.length
          ? `${m.length} match${m.length > 1 ? "es" : ""}${d.expanded_words?.length ? " · trie expanded: " + d.expanded_words.slice(0,4).map(w=>`<b style="color:var(--violet)">${w}</b>`).join(", ") : ""}`
          : "No matches in this transcript.";
        renderAll();
        if (m.length) { setActive(m[0].index); seek(segments[m[0].index].start); }
      } catch (e) { sInfo.textContent = "⚠ " + e.message; }
    }, 250);
  });
})();
