// Atom prompt-bar mascot overlay; atom_launch.py inlines __ATOM_SKIN_NAMES__ and pushes
// sprites on demand via window.__atom.__loadState / setBase / setMood / react.
(() => {
  if (window.__atom) return;

  const SKIN_NAMES = __ATOM_SKIN_NAMES__;
  const DEFAULT_SKIN = "__ATOM_DEFAULT_SKIN__";
  const DEFAULT_SCALE = __ATOM_DEFAULT_SCALE__;
  const DEFAULT_SUB_SCALE = __ATOM_DEFAULT_SUB_SCALE__;
  const SIZE = { min: 72, max: 132, ofBar: 0.09 };
  const INSET = 20;
  const SINK = 0.015;
  const MIN_DWELL_MS = 1200;
  const INSTANT_EXIT = new Set(["idle", "listening", "closed"]);
  const BLEND_MS = 140;
  const CUR = [540, 220, 520, 160];
  const MOOD_RAMP_MS = 650;
  const FIDGET_AFTER_MS = 7000;
  const LISTEN_MS = 2000;
  const REACTIONS = new Set(["happy", "sad", "angry", "error", "canceled", "tired", "done", "dance"]);
  const MF_RE = /\b(gemini|claude|gpt|opus|sonnet|haiku|flash|carbon|neon|hydrogen|orchestrator)\b/i;
  const DQ_RE = /(?:reached.*quota|quota\s*(?:limit|exhaust|exceed)|(?:rate|usage|5[-\s]?h(?:ou)?r|weekly)\s*limit|resume using this model|0% remaining)/i;
  const CHAT_RE = /message|conversation|chat|transcript|history|turn|\blog\b/i;
  const MOOD_LOOK = {
    angry: { body: { hue: 6, sat: 1.05, val: 0.98 }, eyes: "angry" },
    sad:   { body: { hue: 214, sat: 0.32, val: 0.78 }, eyes: "sad" },
  };
  const D = document, M = Math, P = performance;

  // Lazy recolour presets for states without custom sheets.
  const FALLBACK_LOOK = {
    idle:     { speed: 1 },
    typing:   { speed: 1.6 },
    thinking: { speed: 0.8, body: { hue: 252, sat: 1.0, val: 1.0 } },
    sad:      { speed: 0.6, body: { hue: 214, sat: 0.3, val: 0.8 }, rest: { sat: 0.3, val: 0.85 } },
    angry:    { speed: 1.8, body: { hue: 6, sat: 1.05, val: 1.0 } },
    happy:    { speed: 1.4, body: { hue: 186, sat: 1.1, val: 1.08 } },
    dance:    { speed: 1.5, body: { hue: 195, sat: 1.08, val: 1.06 } },
    closed:   { speed: 0.4, body: { hue: 222, sat: 0.55, val: 0.42 }, rest: { sat: 0.5, val: 0.5 } },
  };

  function readStorage(key) {
    try { return localStorage.getItem(key); } catch { return null; }
  }
  function writeStorage(key, value) {
    try { localStorage.setItem(key, value); } catch {}
  }

  const skinNames = [...SKIN_NAMES].sort((a, b) => (a === "atom" ? -1 : b === "atom" ? 1 : a.localeCompare(b)));
  const savedSkin = readStorage("atom.skin");
  // Saved choice first; on a fresh install Atom V2 (FIRST_SKIN) is the default.
  const FIRST_SKIN = "v2";
  let skin = skinNames.includes(DEFAULT_SKIN) ? DEFAULT_SKIN : (skinNames.includes(savedSkin) ? savedSkin : (skinNames.includes(FIRST_SKIN) ? FIRST_SKIN : skinNames[0]));
  const savedAlign = readStorage("atom.align");
  let align = savedAlign === "left" ? "left" : "right";
  const smoothFor = (n) => !/^(?:v2(?:-wardrobe)?|mad-scientist)(?:@|$)/.test(n || "");
  const cSc = (v) => (v = parseFloat(v), isFinite(v) ? M.round(M.min(3, M.max(0.5, v)) * 100) / 100 : 1);
  let scale = cSc(DEFAULT_SCALE ?? readStorage("atom.scale")), subScale = cSc(DEFAULT_SUB_SCALE ?? readStorage("atom.subScale"));
  const setSizes = (a, b) => {
    if (a != null) writeStorage("atom.scale", `${scale = cSc(a)}`);
    if (b != null) writeStorage("atom.subScale", `${subScale = cSc(b)}`);
    place(); scheduleTick();
  };

  const sheets = {};
  const recolouring = new Set();
  let loadingSkin = null;
  let syncedSkin = null;
  let labApi = null;
  let labReq = null;
  let swarmApi = null;
  let swarmArg = null;
  let menuPt = null;
  const closeBmp = (b) => b?.close?.();
  const yieldToMain = () => new Promise((r) => {
    if (typeof MessageChannel === "function") { const c = new MessageChannel(); c.port1.onmessage = r; c.port2.postMessage(null); }
    else setTimeout(r, 0);
  });

  async function decode(b64) {
    const bytes = typeof Uint8Array.fromBase64 === "function"
      ? Uint8Array.fromBase64(b64)
      : (() => {
          const bin = atob(b64);
          const out = new Uint8Array(bin.length);
          for (let i = 0; i < bin.length; i++) out[i] = bin.charCodeAt(i);
          return out;
        })();
    // createImageBitmap, unlike <img src=data:...>, isn't subject to the page's CSP.
    return createImageBitmap(new Blob([bytes], { type: "image/webp" }));
  }

  // Tilt neutral eyes in-place per sprite cell into angry (\ /) or sad (/ \) brows.
  function tiltMoodEyes(d, W, H, fw, fh, mode) {
    const cols = M.floor(W / fw), rows = M.floor(H / fh);
    const xEnd = M.min(fw, 104), yEnd = M.min(fh, 87);
    for (let r = 0; r < rows; r++) {
      const fy = r * fh;
      for (let c = 0; c < cols; c++) {
        const fx = c * fw;
        const runs = [];
        let cur = null;
        for (let x = 50; x < xEnd; x++) {
          let lo = 999, hi = -1;
          for (let y = 58; y < yEnd; y++) {
            const o = ((fy + y) * W + (fx + x)) * 4;
            if (d[o + 3] > 200 && d[o] < 35 && d[o + 1] < 35 && d[o + 2] < 35) {
              if (y < lo) lo = y;
              if (y > hi) hi = y;
            }
          }
          if (hi >= lo) {
            if (!cur) cur = { x0: x, x1: x, y0: lo, y1: hi };
            else { cur.x1 = x; if (lo < cur.y0) cur.y0 = lo; if (hi > cur.y1) cur.y1 = hi; }
          } else if (cur) {
            runs.push(cur);
            cur = null;
          }
        }
        if (cur) runs.push(cur);
        const eyes = runs.filter((e) => {
          const w = e.x1 - e.x0 + 1, h = e.y1 - e.y0 + 1;
          return w >= 4 && w <= 10 && h >= 4 && h <= 10;
        });
        let pair = null;
        for (let i = 0; i < eyes.length && !pair; i++) {
          for (let j = i + 1; j < eyes.length; j++) {
            const dx = (eyes[j].x0 + eyes[j].x1 - eyes[i].x0 - eyes[i].x1) * 0.5;
            const dy = M.abs((eyes[j].y0 + eyes[j].y1 - eyes[i].y0 - eyes[i].y1) * 0.5);
            if (dx >= 12 && dx <= 32 && dy <= 5) { pair = [eyes[i], eyes[j]]; break; }
          }
        }
        if (!pair) continue;
        const [L, R] = pair;
        const mo = ((fy + L.y0 + 1) * W + (fx + ((L.x1 + R.x0) >> 1))) * 4;
        if (d[mo + 3] <= 200) continue;
        const fr = d[mo], fg = d[mo + 1], fb = d[mo + 2];
        for (let idx = 0; idx < 2; idx++) {
          const e = pair[idx], isL = idx === 0, span = M.max(1, e.x1 - e.x0);
          for (let x = e.x0; x <= e.x1; x++) {
            const u = mode === "angry"
              ? (isL ? (x - e.x0) / span : (e.x1 - x) / span)
              : (isL ? (e.x1 - x) / span : (x - e.x0) / span);
            const cut = M.round(u * (mode === "angry" ? 3.2 : 3.5));
            const endY = M.min(e.y1, e.y0 + cut - 1);
            for (let y = e.y0; y <= endY; y++) {
              const o = ((fy + y) * W + (fx + x)) * 4;
              d[o] = fr; d[o + 1] = fg; d[o + 2] = fb; d[o + 3] = 255;
            }
            if (mode === "angry" && u < 0.45 && fy + e.y0 - 1 >= 0) {
              const bo = ((fy + e.y0 - 1) * W + (fx + x)) * 4;
              if (d[bo + 3] > 200) { d[bo] = 10; d[bo + 1] = 14; d[bo + 2] = 20; }
            }
          }
        }
      }
    }
  }

  // Atom's body is the saturated blue (hue ~204); electrons and beanie are other hues.
  async function recolour(bitmap, look, fw, fh) {
    const cv = new OffscreenCanvas(bitmap.width, bitmap.height);
    const c = cv.getContext("2d");
    c.drawImage(bitmap, 0, 0);
    const img = c.getImageData(0, 0, cv.width, cv.height);
    const d = img.data;
    const len = d.length;
    const body = look.body;
    const rest = look.rest;
    for (let i = 0; i < len; i += 4) {
      // Yield every 32,768 pixels without per-pixel array allocations.
      if (i > 0 && (i & 131071) === 0) {
        await yieldToMain();
        if (destroyed) return null;
      }
      if (!d[i + 3]) continue;
      const r = d[i], g = d[i + 1], b = d[i + 2];
      const max = r > g ? (r > b ? r : b) : (g > b ? g : b);
      const min = r < g ? (r < b ? r : b) : (g < b ? g : b);
      const delta = max - min;
      let h = 0;
      if (delta) {
        if (max === r) h = ((g - b) / delta) % 6;
        else if (max === g) h = (b - r) / delta + 2;
        else h = (r - g) / delta + 4;
        h *= 60;
        if (h < 0) h += 360;
      }
      let s = max ? delta / max : 0;
      let v = max / 255;
      if (body && h >= 196 && h <= 226 && s > 0.35) {
        h = body.hue;
        s = M.max(0, M.min(1, s * body.sat));
        v = M.max(0, M.min(1, v * body.val));
      } else if (rest) {
        s = M.max(0, M.min(1, s * rest.sat));
        v = M.max(0, M.min(1, v * rest.val));
      } else {
        continue;
      }
      const ch = v * s;
      const x = ch * (1 - M.abs(((h / 60) % 2) - 1));
      const m = v - ch;
      let [rr, gg, bb] = h < 60 ? [ch, x, 0] : h < 120 ? [x, ch, 0] : h < 180 ? [0, ch, x] : h < 240 ? [0, x, ch] : h < 300 ? [x, 0, ch] : [ch, 0, x];
      d[i] = (rr + m) * 255;
      d[i + 1] = (gg + m) * 255;
      d[i + 2] = (bb + m) * 255;
    }
    if (look.eyes && fw >= 104 && fh >= 87) tiltMoodEyes(d, cv.width, cv.height, fw, fh, look.eyes);
    c.putImageData(img, 0, 0);
    return createImageBitmap(cv);
  }

  async function cachedRecolour(key, srcBmp, look, fw, fh, onDone) {
    if (recolouring.has(key)) return;
    recolouring.add(key);
    try {
      const bitmap = await recolour(srcBmp, look, fw, fh);
      if (!bitmap) return;
      if (destroyed) { closeBmp(bitmap); return; }
      onDone(bitmap);
    } finally {
      recolouring.delete(key);
    }
  }

  function ensureStandIn(skinName, state, source, look) {
    return cachedRecolour(`${skinName}:${state}`, source.bitmap, look, source.w, source.h, (bitmap) => {
      const own = sheets[skinName];
      if (!own) { closeBmp(bitmap); return; }
      const nextEntry = { ...source, bitmap, look: { speed: look.speed }, _mood: null, _moodSrc: null };
      own[state] = nextEntry;
      if (moodColor) ensureMoodBitmap(skinName, state, nextEntry, moodColor);
      if (skinName === skin && playing === state) {
        sheet = nextEntry;
        draw();
      }
    });
  }

  function ensureMoodBitmap(skinName, state, entry, moodName) {
    const look = MOOD_LOOK[moodName];
    if (!entry || !entry.bitmap || !look) return;
    if (entry._moodSrc === entry.bitmap && entry._mood && entry._mood[moodName]) return;
    const effLook = (REACTIONS.has(state) || state === "closed") ? { ...look, eyes: null } : look;
    return cachedRecolour(`mood:${skinName}:${state}:${moodName}`, entry.bitmap, effLook, entry.w, entry.h, (bitmap) => {
      if (entry._moodSrc !== entry.bitmap) {
        if (entry._mood) Object.values(entry._mood).forEach(closeBmp);
        entry._mood = {};
        entry._moodSrc = entry.bitmap;
      }
      entry._mood[moodName] = bitmap;
      if ((skinName === skin || skinName === swarmApi?.leadSkin?.()) && moodColor === moodName) paintVisible();
    });
  }

  async function decodeState(s) {
    if (!s || !s.webp) return null;
    const b64 = s.webp;
    s.webp = null;
    const bitmap = await decode(b64);
    if (destroyed) { closeBmp(bitmap); return null; }
    const { webp: _drop, ...meta } = s;
    return { ...meta, bitmap, look: { speed: 1 } };
  }

  const unlockCurtain = () => { if (curtain && !curtain.openAt) { curtain.openAt = Math.max(performance.now(), curtain.startedAt + CUR[0] + CUR[1]); blend = null; } };
  async function loadState(name, state, s, isPreview = false) {
    if (destroyed || !s || typeof s !== "object") return;
    const prevLoad = loadingSkin;
    if (state === "idle") loadingSkin = name;
    try {
      const entry = await decodeState(s);
      if (!entry || destroyed) return;
      const own = sheets[name] || (sheets[name] = {});
      own[state] = entry;
      if (!isPreview && name === skin && state === "idle") syncedSkin = name;
      if (name === skin) unlockCurtain();
      if (name === skin && activated && (!playing || !sheet || sheetSkin !== skin || (playing === state && sheet !== sheetFor(playing)))) {
        start(playing || effectiveBase(), { isOneShot: oneShot });
        if (curtain) blend = null;
        place();
        paintVisible();
      } else if (name === skin && moodColor && playing === state) {
        ensureMoodBitmap(name, state, entry, moodColor);
      }
      if (labApi) labApi.refresh();
    } finally {
      if (state === "idle" && loadingSkin === name) loadingSkin = prevLoad === name ? null : prevLoad;
    }
  }

  async function loadSkin(name, states) {
    if (destroyed || !states || typeof states !== "object") return;
    loadingSkin = name;
    try {
      const decoded = {};
      for (const [state, s] of Object.entries(states)) {
        const entry = await decodeState(s);
        if (!entry) {
          if (destroyed) return;
          continue;
        }
        decoded[state] = entry;
      }
      sheets[name] = decoded;
      if (name === skin) { syncedSkin = name; unlockCurtain(); }
      if (name === skin && activated) {
        start(playing || effectiveBase(), { isOneShot: oneShot });
        if (curtain) blend = null;
        place();
        paintVisible();
      }
      if (labApi) labApi.refresh();
    } finally {
      if (loadingSkin === name) loadingSkin = null;
    }
  }

  // --- element -------------------------------------------------------------------
  const host = D.createElement("div");
  host.id = "atom-mascot";
  host.style.display = "none";
  const shadow = host.attachShadow({ mode: "closed" });
  shadow.innerHTML = `<style>:host{all:initial;position:fixed;z-index:2147483000;pointer-events:none;display:none;left:0;top:0}canvas{display:block;transition:opacity .12s ease}#hit{position:absolute;left:28%;width:44%;top:34%;height:52%;pointer-events:auto;cursor:pointer}</style><canvas></canvas><div id="hit"></div>`;
  const canvas = shadow.querySelector("canvas");
  const hit = shadow.querySelector("#hit");
  const ctx = canvas.getContext("2d");
  const paintVisible = (now) => {
    if (host.style.display !== "none") {
      draw(now);
      scheduleTick();
    }
  };

  const isVis = () => Boolean(sheet && activated && host.style.display !== "none" && !document.hidden);

  function setSkin(nextName) {
    if (!skinNames.includes(nextName)) return false;
    if (nextName === skin) return true;
    const prevSheet = sheet, prevFrame = frame, now = performance.now();
    const visible = isVis();
    skin = nextName; writeStorage("atom.skin", skin); syncedSkin = null; updateTitle(); swarmApi?.onSkin?.();
    const ready = Boolean(sheets[skin] && Object.keys(sheets[skin]).length);
    if (visible) {
      if (curtain && (!curtain.openAt || now < curtain.openAt)) curtain.openAt = ready ? Math.max(now, curtain.startedAt + CUR[0] + CUR[1]) : 0;
      else curtain = { from: prevSheet, fromFrame: prevFrame, startedAt: now, openAt: ready ? now + CUR[0] + CUR[1] : 0 };
    }
    if (oneShot && !REACTIONS.has(playing)) { playing = effectiveBase(); oneShot = false; }
    idleSince = now;
    if (ready && activated) { start(playing || effectiveBase(), { isOneShot: oneShot }); blend = null; place(); paintVisible(now); }
    else if (curtain) paintVisible(now);
    labApi?.refresh();
    return true;
  }
  const openMenu = (x, y) => {
    if (destroyed || !activated) return;
    menuPt = [x, y];
    if (labApi) labApi.toggleMenu(x, y); else labReq = labReq === "menu" ? null : "menu";
  };
  const openLab = () => {
    if (destroyed || !activated) return;
    if (labApi) { labReq = null; labApi.open(); } else labReq = "lab";
  };
  const closeLab = () => { labReq = null; if (labApi) labApi.close(); };
  const updateTitle = () => {
    const s = skinNames.length >= 2 ? ` · ${skin || "atom"} skin` : "";
    hit.title = `Atom${s} (click to dance, right-click for Atom Lab, Alt+click to switch side${skinNames.length >= 2 ? ", Shift+click to switch skin" : ""})`;
  };
  const triggerDance = () => {
    if (moodBlocksDance() || limitSleep) return;
    if (INSTANT_EXIT.has(playing) && sheet) { start("dance", { isOneShot: true }); paintVisible(); }
    else window.__atom.react("dance");
  };
  const toggleAlign = () => { align = align === "left" ? "right" : "left"; writeStorage("atom.align", align); updateTitle(); place(); };
  hit.addEventListener("contextmenu", (e) => { e.preventDefault(); e.stopPropagation(); openMenu(e.clientX, e.clientY); });
  hit.addEventListener("click", (e) => {
    e.stopPropagation();
    if (labApi) labApi.closeMenu(); else if (labReq === "menu") labReq = null;
    if (e.altKey) return toggleAlign();
    if (e.shiftKey && skinNames.length >= 2) return setSkin(skinNames[(skinNames.indexOf(skin) + 1) % skinNames.length]);
    triggerDance();
  });
  updateTitle();

  let base = "idle", playing = null, oneShot = false, pending = null, reaction = null, lastReactId = null;
  let sheet = null, sheetSkin = null, blend = null, curtain = null, frame = 0, nextAt = 0, widthCss = SIZE.min;
  let idleSince = performance.now(), stateSince = 0, activated = false, destroyed = false, timerId = 0, rafId = 0;
  let placeTimer = 0, waitTimer = 0, listenTimer = 0, dwellTimer = 0, listening = false;
  let mood = null, moodColor = null, moodFrom = 0, moodTo = 0, moodAt = 0;
  let hookModel = "", hookLimited = false, uiModel = "", domLimited = false, limitSleep = false, limitScanTimer = 0, prevDomBanner = "";
  const limitedModels = new Set();
  const moodBlocksDance = () => Boolean(mood || playing === "angry" || playing === "sad");

  const mNorm = (s) => String(s || "").toLowerCase().replace(/^models\//, "").replace(/[^a-z0-9]+/g, " ").trim();
  const mKey = (s) => mNorm(s).replace(/\b(?:high|low|medium|fast|thinking|preview|experimental|exp|latest|auto)\b/g, "").replace(/\s+/g, " ").trim() || mNorm(s);
  const mMatch = (a, b) => { const ka = mKey(a); return Boolean(ka && ka === mKey(b)); };
  const hasLim = (u) => [...limitedModels].some((m) => mMatch(m, u));
  const hasM = (nq, m) => { const k = mKey(m); return k.includes(" ") && ` ${nq} `.includes(` ${k} `); };
  const attr = (el, k) => el?.getAttribute?.(k) || "";
  const txt = (el) => String(el?.textContent || "").trim();
  const isEd = (el) => Boolean(el && (el.tagName === "TEXTAREA" || el.tagName === "INPUT" || (attr(el, "contenteditable") && attr(el, "contenteditable") !== "false")));
  const isChat = (el) => CHAT_RE.test(`${attr(el, "data-testid")} ${attr(el, "role")} ${el?.className || ""}`);
  function queueBase(target) {
    if (!sheet) return;
    if (!reaction) {
      const [, hi] = loopRange(sheet);
      if (target === playing && frame <= hi) { oneShot = false; pending = null; } else pending = target;
    }
    scheduleExit();
  }
  function syncLimitSleep() {
    const next = Boolean(domLimited || hookLimited);
    if (next === limitSleep) return;
    limitSleep = next;
    if (next) { listening = false; if (listenTimer) { clearTimeout(listenTimer); listenTimer = 0; } }
    queueBase(effectiveBase());
  }
  function scanQuotaDom(apply = true) {
    if (destroyed || !activated) return;
    const found = currentBar(), box = found?.box || null;
    let nextUi = "", fb = "", qt = "";
    const chkQ = (el) => {
      if (qt || !el || isEd(el) || isChat(el)) return;
      const t = txt(el);
      if (t && t.length <= 400 && DQ_RE.test(t)) qt = t;
    };
    if (box) {
      const q = [box];
      for (let i = 0; i < q.length && i < 200; i++) {
        const el = q[i];
        if (!el || isEd(el) || /^svg$/i.test(el.tagName)) continue;
        for (const c of el.children || []) q.push(c);
        if (el === box) continue;
        const tid = attr(el, "data-testid"), aria = attr(el, "aria-label"), role = attr(el, "role"), t = txt(el);
        if (!nextUi && /model/i.test(tid + aria)) {
          const cl = (t || aria.replace(/^(?:model|select\s+model)\s*[:\-]?\s*/i, "")).trim();
          if (cl && cl.length <= 64 && !DQ_RE.test(cl)) nextUi = cl;
        }
        if (!fb && (/^(?:BUTTON|SELECT)$/.test(el.tagName) || role === "button" || role === "combobox") && t && t.length <= 48 && MF_RE.test(t) && !DQ_RE.test(t)) fb = t;
        chkQ(el);
      }
      nextUi = (nextUi && MF_RE.test(nextUi) ? nextUi : fb) || nextUi;
      // Siblings holding rendered prose (p/li/pre) are chat, not a quota banner.
      if (!qt) for (const el of box.parentElement?.children || []) if (el !== box && !el.querySelector?.("p,li,pre")) chkQ(el);
    }
    if (!qt && document.querySelectorAll) {
      try {
        for (const el of document.querySelectorAll('[role="alert"],[role="status"],[data-testid*="quota" i],[data-testid*="limit" i]')) {
          let bad = false;
          for (let p = el; p && p !== document.body; p = p.parentElement) if (isChat(p)) { bad = true; break; }
          if (!bad) chkQ(el);
          if (qt) break;
        }
      } catch {}
    }
    const prevUi = uiModel, switched = Boolean(nextUi && prevUi && !mMatch(nextUi, prevUi));
    if (nextUi) uiModel = nextUi;
    if (qt) {
      const nq = mNorm(qt);
      const rec = [...limitedModels].find((m) => hasM(nq, m)) || (uiModel && hasM(nq, uiModel) ? uiModel : "") || (prevUi && switched && hasM(nq, prevUi) ? prevUi : "") || (!switched && !hookModel ? uiModel : "");
      if (rec) limitedModels.add(rec);
      domLimited = uiModel && hasLim(uiModel) ? true : uiModel && [...limitedModels].some((m) => hasM(nq, m) && !mMatch(m, uiModel)) ? false : !(switched && qt === prevDomBanner);
    } else domLimited = false;
    prevDomBanner = qt;
    if (uiModel) {
      if (hasLim(uiModel)) hookLimited = true;
      else if (switched || (hookModel && !mMatch(hookModel, uiModel))) hookLimited = false;
    }
    if (apply) syncLimitSleep();
  }
  function scheduleLimitScan() {
    if (destroyed || !activated || limitScanTimer) return;
    limitScanTimer = setTimeout(() => { limitScanTimer = 0; scanQuotaDom(true); }, 120);
  }

  function smooth01(t) {
    return t <= 0 ? 0 : t >= 1 ? 1 : t * t * (3 - 2 * t);
  }
  function moodMixAt(now) {
    if (!moodColor) return 0;
    const u = smooth01((now - moodAt) / MOOD_RAMP_MS);
    const v = moodFrom + (moodTo - moodFrom) * u;
    if (moodTo === 0 && u >= 1) {
      moodColor = null;
      return 0;
    }
    return v;
  }
  function moodRamping(now) {
    return Boolean(moodColor && moodFrom !== moodTo && now - moodAt < MOOD_RAMP_MS);
  }

  function effectiveBase() {
    if (limitSleep && (base === "idle" || base === "closed")) return "closed";
    return listening && (base === "idle" || base === "closed") ? "listening" : base;
  }

  function stopListening() {
    listenTimer = 0;
    if (!listening) return;
    listening = false;
    if (playing === "listening" && !reaction) {
      pending = effectiveBase();
      scheduleTick();
    }
  }

  function onPromptInput(e) {
    if (destroyed || !activated || !e || !e.target) return;
    const boxes = document.querySelectorAll('[data-testid="agent-input-box"]');
    let inside = false;
    for (let i = 0; i < boxes.length; i++) {
      if (boxes[i] === e.target || boxes[i].contains(e.target)) {
        inside = true;
        break;
      }
    }
    if (!inside) return;
    if (listenTimer) clearTimeout(listenTimer);
    listenTimer = setTimeout(stopListening, LISTEN_MS);
    if (limitSleep || (base !== "idle" && base !== "closed")) return;
    if (!listening) {
      listening = true;
      if (!reaction && !REACTIONS.has(playing) && playing !== "listening") {
        pending = "listening";
        scheduleTick();
      }
    }
  }

  function loopRange(s) {
    if (!s || !s.durations || !s.durations.length) return [0, 0];
    if (Array.isArray(s.loop) && s.loop.length === 2) {
      const lo = Math.max(0, Math.min(s.durations.length - 1, s.loop[0] | 0));
      const hi = Math.max(lo, Math.min(s.durations.length - 1, s.loop[1] | 0));
      return [lo, hi];
    }
    return [0, s.durations.length - 1];
  }

  function currentPhase() {
    if (!sheet) return null;
    const [lo, hi] = loopRange(sheet);
    if (frame < lo) return "intro";
    if (frame > hi) return "outro";
    return "loop";
  }

  const sheetFor = (state) => {
    const lsk = swarmApi?.leadSkin?.();
    const lo = lsk && sheets[lsk];
    if (lo && (lo[state] || lo.idle)) return lo[state] || lo.working || lo.idle;
    const own = sheets[skin];
    if (!own) return null;
    if (own[state]) return own[state];
    if (state === "reading" && own.exploring) return own.exploring;
    const source = own.idle || Object.values(own)[0] || null;
    if (!source) return null;
    const look = FALLBACK_LOOK[state];
    if (!look) return source;
    const standIn = { ...source, look: { speed: look.speed } };
    own[state] = standIn;
    if (look.body) ensureStandIn(skin, state, source, look);
    return standIn;
  };

  function start(state, opts = {}) {
    const nextSheet = sheetFor(state);
    const isOneShot = Boolean(opts.isOneShot);
    if (sheet && nextSheet && sheet !== nextSheet && host.style.display !== "none" && !document.hidden) {
      blend = { sheet, frame, startedAt: performance.now(), ms: BLEND_MS };
    } else if (!nextSheet || sheet === nextSheet) {
      blend = null;
    }
    stateSince = performance.now();
    if (dwellTimer) { clearTimeout(dwellTimer); dwellTimer = 0; }
    if (state === "idle" && playing !== "idle") idleSince = stateSince;
    playing = state;
    oneShot = isOneShot;
    if (pending === state) pending = null;
    sheet = nextSheet;
    sheetSkin = nextSheet ? skin : null;
    frame = 0;
    nextAt = 0;
    if (moodColor && sheet) ensureMoodBitmap(swarmApi?.leadSkin?.() || skin, state, sheet, moodColor);
  }

  function finishState() {
    if (reaction) {
      const r = reaction;
      reaction = null;
      pending = null;
      start(r, { isOneShot: true });
    } else {
      const next = pending || effectiveBase();
      pending = null;
      start(next, { isOneShot: false });
    }
  }

  function advanceFrame(now) {
    const [lo, hi] = loopRange(sheet);
    const hasOutro = hi < sheet.durations.length - 1;
    const dwellHold = !reaction && !oneShot && !INSTANT_EXIT.has(playing) && now - stateSince < MIN_DWELL_MS;

    if (!oneShot && frame < lo && INSTANT_EXIT.has(playing) && (reaction || pending)) {
      finishState();
      return true;
    }

    if (frame >= lo && frame <= hi) {
      if (!oneShot && (reaction || (pending && !dwellHold))) {
        if (hasOutro) {
          if (host.style.display !== "none" && !document.hidden) {
            blend = { sheet, frame, startedAt: now, ms: BLEND_MS };
          }
          frame = hi + 1;
          return false;
        }
        finishState();
        return true;
      }
      if (frame === hi) {
        if (!oneShot && !pending && !reaction) {
          if (effectiveBase() === "idle" && playing === "idle" && now - idleSince >= FIDGET_AFTER_MS) {
            start("typing", { isOneShot: true });
            return true;
          }
          frame = lo;
          return false;
        }
        if (!oneShot) {
          frame = lo;
          return false;
        }
        if (hasOutro) {
          frame = hi + 1;
          return false;
        }
        finishState();
        return true;
      }
    }

    frame += 1;
    if (frame >= sheet.durations.length) {
      finishState();
      return true;
    }
    return false;
  }

  function frameMs() {
    return sheet.durations[frame] / sheet.look.speed;
  }

  function cancelTick() {
    if (timerId) {
      clearTimeout(timerId);
      timerId = 0;
    }
    if (rafId) {
      cancelAnimationFrame(rafId);
      rafId = 0;
    }
  }

  function curtainPhase(now = performance.now()) {
    if (!curtain) return null;
    const el = now - curtain.startedAt;
    if (el < CUR[0]) return "closing";
    if (!curtain.openAt || now < curtain.openAt) return "holding";
    if (now < curtain.openAt + CUR[2]) return "opening";
    return now < curtain.openAt + CUR[2] + CUR[3] ? "fading" : null;
  }

  function scheduleTick() {
    cancelTick();
    if (destroyed || !activated || document.hidden || !sheet || host.style.display === "none") return;
    if (blend || moodRamping(performance.now()) || curtain || swarmApi?.active()) { rafId = requestAnimationFrame(tick); return; }
    const delay = nextAt ? Math.max(0, nextAt - performance.now()) : 0;
    if (delay <= 20) {
      rafId = requestAnimationFrame(tick);
    } else {
      timerId = setTimeout(() => {
        timerId = 0;
        if (!destroyed && !document.hidden && host.style.display !== "none") {
          rafId = requestAnimationFrame(tick);
        }
      }, Math.max(0, delay - 16));
    }
  }

  function tick(now) {
    rafId = 0;
    if (destroyed || !activated || document.hidden || !sheet || host.style.display === "none") {
      return;
    }
    if (now - lastPlaceAt >= 1000) {
      place();
      if (host.style.display === "none") return;
    }
    let needsDraw = Boolean(blend) || moodRamping(now) || Boolean(curtain);
    if (nextAt === 0) {
      nextAt = now + frameMs();
      needsDraw = true;
    } else if (now >= nextAt) {
      // Catch up modestly after a single frame boundary while skipping multi-frame rush stalls.
      for (let steps = 0; now >= nextAt && steps < 4; steps++) {
        if (advanceFrame(now)) {
          nextAt = now + frameMs();
          break;
        }
        nextAt += frameMs();
      }
      if (now - nextAt > 250) nextAt = now + frameMs(); // tab was hidden: don't fast-forward
      needsDraw = true;
    }
    if (needsDraw) draw(now);
    swarmApi?.tick(now);
    scheduleTick();
  }

  function scheduleExit() {
    if (!sheet) return;
    if (dwellTimer) { clearTimeout(dwellTimer); dwellTimer = 0; }
    if (oneShot && REACTIONS.has(playing)) return;
    if (!oneShot && !INSTANT_EXIT.has(playing)) {
      const rem = MIN_DWELL_MS - (performance.now() - stateSince);
      if (rem > 0) {
        dwellTimer = setTimeout(() => {
          dwellTimer = 0;
          if (!destroyed && (pending || reaction)) scheduleTick();
        }, rem);
        return;
      }
    }
    scheduleTick();
  }

  function drawSheetFrame(s, f, w, h, alpha, now, c = ctx, oMood) {
    const sx = (f % s.cols) * s.w;
    const sy = Math.floor(f / s.cols) * s.h;
    const mc = oMood !== undefined ? oMood : moodColor;
    const mix = oMood !== undefined ? (mc ? 1 : 0) : moodMixAt(now);
    const mb = mc && mix > 0.01 && s._mood && s._moodSrc === s.bitmap ? s._mood[mc] : null;
    if (mb && mix >= 0.99 && alpha >= 0.99) {
      c.globalAlpha = alpha;
      c.drawImage(mb, sx, sy, s.w, s.h, 0, 0, w, h);
      return;
    }
    c.globalAlpha = alpha;
    c.drawImage(s.bitmap, sx, sy, s.w, s.h, 0, 0, w, h);
    if (mb && mix > 0.01) {
      c.globalAlpha = alpha * mix;
      c.drawImage(mb, sx, sy, s.w, s.h, 0, 0, w, h);
    }
  }

  function drawCurtain(now, w, h) {
    const cn = curtain, K = ctx, el = now - cn.startedAt;
    let edge = 124, visS = null, visF = 0, rodA = 1, hand = false, rustle = 0, spark = 0, adx = 0, ady = 0, atilt = 0;
    if (el < CUR[0]) {
      visS = cn.from; visF = cn.fromFrame; rodA = M.min(1, el / 90);
      if (el < 110) {
        const g = smooth01(el / 110);
        adx = 26 * g; ady = -M.sin(g * M.PI) * 3; atilt = 0.1 * g; hand = g > 0.55;
      } else {
        const p = smooth01((el - 110) / 430);
        edge = 124 - 104 * p; adx = M.max(-34, M.min(26, edge - 98));
        ady = -M.abs(M.sin(p * M.PI * 3)) * 2.5; atilt = -0.15 * M.sin(p * M.PI); hand = p < 0.9;
      }
    } else if (!cn.openAt || now < cn.openAt) {
      if (!cn.openAt && el >= 3000) cn.openAt = now;
      edge = 20; rustle = M.sin((el - CUR[0]) * 0.045) * 2.5; spark = 1;
    } else if (now < cn.openAt + CUR[2]) {
      const q = smooth01((now - cn.openAt) / CUR[2]);
      edge = 20 + 104 * q; visS = sheet; visF = frame;
      adx = -12 * (1 - smooth01(q * 1.6));
      ady = -M.sin(q * M.PI) * 3; atilt = 0.11 * M.sin(q * M.PI); hand = q > 0.08 && q < 0.78;
    } else if (now < cn.openAt + CUR[2] + CUR[3]) {
      visS = sheet; visF = frame; rodA = M.max(0, 1 - (now - cn.openAt - CUR[2]) / CUR[3]); spark = 2;
    } else { curtain = null; return false; }
    const sx = w / 150, sy = h / 120, open = Boolean(cn.openAt && now >= cn.openAt);
    if (visS) {
      const bow = M.sin(smooth01((124 - edge) / 104) * M.PI) * 11;
      K.save?.();
      if (K.beginPath && K.rect && K.clip) { K.beginPath(); K.rect(0, 0, M.min(w, M.round(M.round((edge + 2 + bow) * 0.5) * 2 * sx)), h); K.clip(); }
      if (K.translate && K.rotate) { K.translate((75 + adx) * sx, (84 + ady) * sy); K.rotate(atilt); K.translate(-75 * sx, -84 * sy); }
      drawSheetFrame(visS, visF, w, h, 1, now);
      K.restore?.();
    }
    if (labApi?.drawCurtain) labApi.drawCurtain(K, w, h, { edge, rodA, hand, rustle, spark, el, adx, ady, open });
    else if (K.fillRect) {
      const px = (x, y, rw, rh, c) => { K.fillStyle = c; K.fillRect(M.round(x * sx), M.round(y * sy), M.max(1, M.round(rw * sx)), M.max(1, M.round(rh * sy))); };
      K.globalAlpha = rodA; px(16, 26, 118, 3, "#d4a238");
      const cw = 130 - edge;
      if (cw > 1) { const b = M.min(cw, 4); px(edge, 31, cw, 76, "#d41c2c"); px(130 - b, 31, b, 76, "#8f0f1a"); px(edge, 105, cw, 2, "#f6c945"); }
      if (hand) px(edge - 3, 73 + M.round(ady * 0.5), 5, 5, "#2494f4");
      K.globalAlpha = 1;
    }
    return true;
  }

  function draw(now = performance.now()) {
    if (!sheet) return;
    const dpr = Math.min(window.devicePixelRatio || 1, 2);
    const w = Math.round(widthCss * dpr);
    const h = Math.round(((widthCss * sheet.h) / sheet.w) * dpr);
    if (canvas.width !== w || canvas.height !== h) {
      canvas.width = w;
      canvas.height = h;
      canvas.style.width = `${w / dpr}px`;
      canvas.style.height = `${h / dpr}px`;
    }
    ctx.imageSmoothingEnabled = smoothFor(swarmApi?.leadSkin?.() || skin);
    ctx.imageSmoothingQuality = "low";
    ctx.clearRect(0, 0, w, h);

    if (curtain && drawCurtain(now, w, h)) return;

    if (blend) {
      const t = Math.max(0, Math.min(1, (now - blend.startedAt) / blend.ms));
      if (t < 1) {
        drawSheetFrame(blend.sheet, blend.frame, w, h, 1 - t, now);
        drawSheetFrame(sheet, frame, w, h, t, now);
        ctx.globalAlpha = 1;
        return;
      }
      blend = null;
    }
    ctx.globalAlpha = 1;
    drawSheetFrame(sheet, frame, w, h, 1, now);
  }

  // The prompt box is [data-testid="agent-input-box"]; find the rounded-border bar around its editor.
  const barCache = new WeakMap();
  let observedBar = null;
  let observedNodes = [];
  let lastPlaceAt = 0;
  let domObserver = null;
  let waitObserver = null;
  let footerObserver = null;

  const barResizeObserver = typeof ResizeObserver === "function"
    ? new ResizeObserver(() => place())
    : null;

  function observeBar(bar, box) {
    if (bar === observedBar) return;
    observedBar = bar;
    if (barResizeObserver) {
      for (const el of observedNodes) barResizeObserver.unobserve(el);
      observedNodes = [];
      const seen = new Set();
      const watch = (el) => {
        if (!el || seen.has(el)) return;
        seen.add(el);
        observedNodes.push(el);
        barResizeObserver.observe(el);
      };
      watch(bar);
      watch(box);
      // Watch pane/layout ancestors too so closing the side panel shifts Atom promptly even if bar width stays fixed.
      for (let el = (box || bar).parentElement, i = 0; el && i < 6 && el !== document.documentElement; el = el.parentElement, i++) {
        watch(el);
        if (el === document.body) break;
      }
    }
    if (footerObserver) { footerObserver.disconnect(); footerObserver = null; }
    if (typeof MutationObserver === "function") {
      footerObserver = new MutationObserver(schedulePlace);
      for (let el = box || bar, i = 0; el && i < 4 && el !== document.body && el !== document.documentElement && !isChat(el); el = el.parentElement, i++) {
        footerObserver.observe(el, { childList: true });
      }
    }
  }

  function barOf(box) {
    const cached = barCache.get(box);
    if (cached && cached.isConnected && box.contains(cached)) return cached;
    const editor = box.querySelector('[contenteditable]:not([contenteditable="false"]), textarea');
    let bar = null;
    for (let el = editor && editor.parentElement; el && el !== box; el = el.parentElement) {
      const cs = getComputedStyle(el);
      if (parseFloat(cs.borderTopWidth) > 0 || parseFloat(cs.borderTopLeftRadius) >= 8) bar = el;
    }
    bar = bar || editor || box;
    barCache.set(box, bar);
    return bar;
  }

  function currentBar() {
    const boxes = [...document.querySelectorAll('[data-testid="agent-input-box"]')].filter(
      (b) => b.getClientRects().length && b.getBoundingClientRect().width > 120,
    );
    if (!boxes.length) return null;
    const focused = boxes.find((b) => b.contains(document.activeElement));
    const box = focused || boxes[boxes.length - 1];
    return { box, bar: barOf(box) };
  }

  function hideHost() {
    curtain = null;
    if (canvas.style.opacity) canvas.style.opacity = "";
    if (hit.style.pointerEvents === "none") hit.style.pointerEvents = "auto";
    swarmApi?.hide();
    if (labApi) labApi.closeMenu();
    else if (labReq === "menu") labReq = null;
    if (host.style.display !== "none") {
      host.style.display = "none";
      cancelTick();
    }
  }

  let shownAt = "";
  function place(fromTick) {
    if (destroyed || !activated) return;
    const skipOcc = fromTick === true;
    lastPlaceAt = P.now();
    const found = currentBar();
    scanQuotaDom(true);
    if (!found || !sheet) {
      hideHost();
      return;
    }
    const { box, bar } = found;
    observeBar(bar, box);
    const r = bar.getBoundingClientRect();
    const vw = window.innerWidth || D.documentElement.clientWidth || 0;
    const vh = window.innerHeight || D.documentElement.clientHeight || 0;
    if (r.width <= 120 || r.height <= 0 || r.bottom <= 0 || r.top >= vh || r.right <= 0 || r.left >= vw) {
      hideHost();
      return;
    }
    const baseW = M.min(SIZE.max, M.max(SIZE.min, r.width * SIZE.ofBar));
    const width = M.round(baseW * scale * (swarmApi ? swarmApi.scale() : 1));
    const height = (width * sheet.h) / sheet.w;

    // Lightweight modal occlusion check (avoids elementFromPoint forced reflows).
    const modal = D.querySelector?.('[role="dialog"][aria-modal="true"], dialog[open]');
    if (modal && modal !== box && !box.contains(modal) && (typeof modal.contains !== "function" || !modal.contains(box))) {
      const mr = modal.getBoundingClientRect();
      if (mr.left < r.right && mr.right > r.left && mr.top < r.bottom && mr.bottom > r.top) {
        hideHost();
        return;
      }
    }

    if (width !== widthCss) {
      widthCss = width;
      draw();
    }
    // Detect compact stacked cards directly above the prompt box (e.g. Queued Messages / Steps),
    // walking up footer wrappers and skipping 0px spacers while ignoring tall chat containers.
    let topAnchor = r.top;
    const trackObs = (node) => {
      if (barResizeObserver && !observedNodes.includes(node)) {
        observedNodes.push(node);
        barResizeObserver.observe(node);
      }
    };
    for (let el = (bar !== box ? bar : box), d = 0; el && d < 6 && el !== D.body && el !== D.documentElement; el = el.parentElement, d++) {
      const p = el.parentElement;
      if (!p || p === D.body || p === D.documentElement || isChat(p)) break;
      const raw = p.children?.length ? p.children : [el.previousElementSibling];
      const sibs = [...raw].filter((s) => s && s !== el && !isChat(s) && typeof s.getBoundingClientRect === "function");
      for (let pass = 0, moved = 1; moved && pass < 5; pass++) {
        moved = 0;
        for (const s of sibs) {
          const sr = s.getBoundingClientRect();
          if (
            sr.height > 16 && sr.height < 320 && sr.width > 120 &&
            sr.left >= r.left - 48 && sr.right <= r.right + 48 &&
            sr.right > r.left + 16 && sr.left < r.right - 16 &&
            sr.bottom <= topAnchor + 8 && topAnchor - sr.bottom < 28 &&
            sr.top < topAnchor
          ) {
            topAnchor = sr.top;
            trackObs(s);
            moved = 1;
          }
        }
      }
    }
    const x = align === "left" ? M.round(r.left + INSET) : M.round(r.right - INSET - width);
    const y = M.max(0, M.round(topAnchor - height * (1 - SINK)));
    const key = `${x},${y}`;
    if (key !== shownAt) {
      host.style.transform = `translate(${x}px, ${y}px)`;
      shownAt = key;
    }
    const wasHidden = host.style.display === "none";
    host.style.display = "block";
    swarmApi?.place(r, topAnchor, align, width, height, baseW, x, y, box, skipOcc);
    if (wasHidden) {
      draw();
      scheduleTick();
    }
  }

  function schedulePlace() {
    if (destroyed || !activated || placeTimer) return;
    placeTimer = setTimeout(() => {
      placeTimer = 0;
      place();
    }, 150);
  }

  function onVisibilityChange() {
    if (document.hidden) {
      cancelTick();
    } else {
      place();
      scheduleTick();
    }
  }

  // --- API for the launcher -------------------------------------------------------------
  window.__atom = {
    needSkin() {
      if (destroyed || !activated || !skin) return null;
      if (loadingSkin !== skin && (syncedSkin !== skin || !sheets[skin]?.idle)) return skin;
      if (labReq === "menu" && !labApi) return { lab: true, previews: [] };
      const previews = (labReq === "lab" || labApi?.isOpen()) ? skinNames.filter((n) => !sheets[n]?.idle) : null;
      return previews && (!labApi || previews.length) ? { lab: !labApi, previews } : null;
    },
    setSkin, openLab, closeLab, openMenu, setSizes,
    __markSynced(n) { if (n === skin) syncedSkin = n; },
    __mountLab(factory) {
      if (destroyed || typeof factory !== "function") return;
      if (labApi) labApi.destroy();
      labApi = factory({
        host, skinNames, getSkin: () => skin, selectSkin: setSkin,
        getAlign: () => align, toggleAlign, canDance: () => !(moodBlocksDance() || limitSleep),
        getSizes: () => [scale, subScale], setSizes, smoothFor,
        dance: triggerDance, getSheet: (n, st) => (sheets[n] && (sheets[n][st] || sheets[n].idle)) || null,
        onClose: () => { if (labReq === "lab") labReq = null; },
      });
      if (!labApi) return;
      if (labReq === "lab") { labReq = null; labApi.open(); }
      else if (labReq === "menu") { labReq = null; labApi.openMenu(menuPt?.[0], menuPt?.[1]); }
    },
    setSwarm(v) { swarmArg = v; swarmApi?.set(v); scheduleTick(); },
    __mountSwarm(fn) {
      if (destroyed || typeof fn !== "function") return;
      swarmApi?.destroy();
      swarmApi = fn({
        shadow, canvas, hit, host, isChat, boxOf: () => currentBar()?.box,
        getSheet: (st, sk) => sheets[sk || skin]?.[st] || null,
        curSheet: () => (sheet ? { sheet, frame, state: playing } : null),
        skin: () => skin, mood: () => mood, ensureMood: ensureMoodBitmap,
        mainScale: () => scale, subScale: () => subScale, smoothFor,
        drawSheet: drawSheetFrame, loopRange, place, scheduleTick,
        refresh: (withCurtain) => {
          if (!activated || !playing) return;
          const prev = sheet, pf = frame, now = P.now();
          blend = null;
          sheet = sheetFor(playing);
          if (sheet) {
            const n = sheet.durations?.length || 1;
            if (frame >= n) frame %= n;
            if (moodColor) ensureMoodBitmap(swarmApi?.leadSkin?.() || skin, playing, sheet, moodColor);
          }
          if (withCurtain && prev && sheet && prev !== sheet && isVis()) {
            curtain = { from: prev, fromFrame: pf, startedAt: now, openAt: now + CUR[0] + CUR[1] };
          }
          paintVisible(now);
        },
      });
      if (swarmArg) swarmApi?.set(swarmArg);
    },
    setBase(state) {
      if (state === base) {
        if (!oneShot && !reaction && playing && playing !== effectiveBase() && !pending) queueBase(effectiveBase());
        return;
      }
      base = state;
      if (state !== "idle" && state !== "closed") {
        listening = false;
        if (listenTimer) { clearTimeout(listenTimer); listenTimer = 0; }
      }
      queueBase(effectiveBase());
    },
    setMood(nextMood) {
      const next = nextMood === "angry" || nextMood === "sad" ? nextMood : null;
      if (next === mood) return;
      const now = performance.now();
      const cur = moodMixAt(now);
      mood = next;
      moodAt = now;
      if (next) {
        moodColor = next;
        moodFrom = cur;
        moodTo = 1;
        if (sheet) ensureMoodBitmap(swarmApi?.leadSkin?.() || skin, playing, sheet, next);
      } else {
        moodFrom = cur;
        moodTo = 0;
      }
      paintVisible(now);
    },
    setLimit(info, modelName) {
      const obj = typeof info === "object" && info ? info : null;
      hookModel = String((obj ? obj.activeModel : modelName) || hookModel || "").trim();
      limitedModels.clear();
      if (obj && Array.isArray(obj.limitedModels)) { for (const m of obj.limitedModels) if (m) limitedModels.add(String(m)); }
      else if (info === true && hookModel) limitedModels.add(hookModel);
      const next = obj ? Boolean(obj.activeLimited) : Boolean(info);
      if (uiModel && limitedModels.size) {
        if (hasLim(uiModel)) hookLimited = true;
        else if (next && hookModel && !mMatch(hookModel, uiModel)) hookLimited = false;
        else hookLimited = next;
      } else hookLimited = next;
      if (typeof document !== "undefined") scanQuotaDom(false);
      syncLimitSleep();
    },
    checkLimit() {
      scanQuotaDom(true);
    },
    react(state, id) {
      if (state === "dance" && (moodBlocksDance() || limitSleep)) return;
      if (id != null) {
        if (id === lastReactId) return;
        lastReactId = id;
      }
      reaction = state;
      scheduleTick();
    },
    __loadState: loadState,
    __loadSkin: loadSkin,
    __resetSkin(n) {
      if (n !== skin) { delete sheets[n]; return; }
      const now = performance.now();
      if (isVis()) {
        curtain = { from: sheet, fromFrame: frame, startedAt: now, openAt: 0 };
        paintVisible(now);
      }
      sheets[n] = {};
    },
    destroy() {
      destroyed = true;
      blend = null;
      curtain = null;
      listening = false;
      mood = null;
      moodColor = null;
      hookLimited = false;
      domLimited = false;
      limitSleep = false;
      labReq = null;
      if (labApi) { labApi.destroy(); labApi = null; }
      if (swarmApi) { swarmApi.destroy(); swarmApi = null; }
      swarmArg = null;
      cancelTick();
      [placeTimer, waitTimer, listenTimer, dwellTimer, limitScanTimer].forEach((t) => t && clearTimeout(t));
      placeTimer = waitTimer = listenTimer = dwellTimer = limitScanTimer = 0;
      [waitObserver, domObserver, footerObserver, barResizeObserver].forEach((o) => o?.disconnect());
      waitObserver = domObserver = footerObserver = observedBar = null;
      observedNodes = [];
      document.removeEventListener("DOMContentLoaded", onReadyCheck);
      EV.forEach(([t, e, fn, cap]) => t.removeEventListener(e, fn, cap ? { capture: true } : undefined));
      for (const own of Object.values(sheets)) {
        for (const entry of Object.values(own)) {
          if (!entry) continue;
          closeBmp(entry.bitmap);
          if (entry._mood) Object.values(entry._mood).forEach(closeBmp);
        }
      }
      host.remove();
      delete window.__atom;
    },
    get state() {
      return {
        skin, skinTransition: curtainPhase(), align, playing, phase: currentPhase(),
        loop: sheet ? loopRange(sheet) : null, base, mood, listening, limitSleep,
        labOpen: Boolean(labReq === "lab" || labApi?.isOpen()),
        menuOpen: Boolean(labReq === "menu" || labApi?.isMenuOpen()),
        swarm: swarmApi ? swarmApi.info() : null,
        uiModel, pending, reaction, widthCss, scale, subScale, frame,
        frames: sheet && sheet.durations.length, activated,
      };
    },
  };

  const EV = [
    [window, "resize", place, 0, 1], [window, "scroll", schedulePlace, 1, 1], [window, "transitionend", schedulePlace, 0, 1],
    [D, "focusin", place, 0, 1], [D, "click", scheduleLimitScan, 1, 1],
    [D, "input", onPromptInput, 1, 1], [D, "keydown", onPromptInput, 1, 1], [D, "visibilitychange", onVisibilityChange, 0, 0],
  ];
  const hasPromptBox = () => Boolean(D.querySelector?.('[data-testid="agent-input-box"]'));

  const mount = () => {
    if (!destroyed && !host.isConnected && D.documentElement) {
      D.documentElement.appendChild(host);
    }
  };

  function onReadyCheck() {
    if (!destroyed && !activated && hasPromptBox()) activate();
  }

  function activate() {
    if (destroyed || activated) return;
    activated = true;
    waitObserver?.disconnect(); waitObserver = null;
    if (waitTimer) { clearTimeout(waitTimer); waitTimer = 0; }
    D.removeEventListener("DOMContentLoaded", onReadyCheck);
    mount();
    domObserver = new MutationObserver(() => { mount(); schedulePlace(); scheduleLimitScan(); });
    domObserver.observe(D.documentElement || D, { childList: true });
    if (D.body && D.body !== D.documentElement) try { domObserver.observe(D.body, { childList: true }); } catch {}
    EV.forEach(([t, e, fn, cap, pas]) => t.addEventListener(e, fn, cap || pas ? { ...(cap ? { capture: true } : {}), ...(pas ? { passive: true } : {}) } : undefined));
    scanQuotaDom(false);
  }

  if (hasPromptBox()) {
    activate();
  } else {
    D.addEventListener("DOMContentLoaded", onReadyCheck, { once: true });
    waitObserver = new MutationObserver(() => {
      if (waitTimer) return;
      waitTimer = setTimeout(() => {
        waitTimer = 0;
        onReadyCheck();
      }, 100);
    });
    waitObserver.observe(D, { childList: true, subtree: true });
  }
})();
