import test from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import vm from "node:vm";
import { fileURLToPath } from "node:url";

const ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..");
const INJECT_SRC = fs.readFileSync(path.join(ROOT, "atom_inject.js"), "utf8");
const LAB_SRC = fs.readFileSync(path.join(ROOT, "atom_lab.js"), "utf8");
const SWARM_SRC = fs.readFileSync(path.join(ROOT, "atom_swarm.js"), "utf8");

function makeHarness({
  withPromptBox = true,
  preDom = false,
  skinNames = ["atom"],
  defaultSkin = "",
  defaultScale = null,
  defaultSubScale = null,
  initialStorage = null,
  imageSize = { w: 200, h: 160 },
  onSeedPixels = null,
  capturedBuffers = null,
} = {}) {
  let nowMs = 1000;
  let nextTimerId = 1;
  let nextRafId = 1;
  const timers = new Map();
  const rafs = new Map();
  const listeners = new Map();
  const mutationObservers = [];
  const resizeObservers = [];
  const drawCalls = [];
  const fillCalls = [];
  const createdBitmaps = [];
  const offscreenCount = { count: 0 };
  let occludedModal = null;
  let popoverNodes = [];
  let hitTestFn = null;
  const alertNodes = [];
  let barRect = { left: 100, right: 1000, top: 600, bottom: 680, width: 900, height: 80 };

  class MockElement {
    constructor(tag) {
      this.tagName = tag.toUpperCase();
      this.id = "";
      this.className = "";
      this.style = { display: "", transform: "", setProperty: () => {} };
      this.children = [];
      this.parentElement = null;
      this.shadow = null;
      this.width = 0;
      this.height = 0;
      this.title = "";
      this.disabled = false;
      this.value = "";
      this.dataset = {};
      this._classes = new Set();
      this.classList = {
        add: (c) => this._classes.add(c),
        remove: (c) => this._classes.delete(c),
        contains: (c) => this._classes.has(c),
      };
      this.listeners = new Map();
      this.isConnected = false;
      this._attrs = new Map();
      this._text = "";
    }
    get previousElementSibling() {
      if (!this.parentElement) return null;
      const idx = this.parentElement.children.indexOf(this);
      return idx > 0 ? this.parentElement.children[idx - 1] : null;
    }
    get textContent() {
      if (this._text) return this._text;
      return this.children.map((c) => c.textContent).join(" ").trim();
    }
    set textContent(v) { this._text = String(v ?? ""); }
    setAttribute(k, v) { this._attrs.set(k, String(v)); }
    getAttribute(k) { return this._attrs.get(k) ?? null; }
    appendChild(child) {
      child.parentElement = this;
      child.isConnected = this.isConnected;
      this.children.push(child);
      return child;
    }
    remove() {
      this.removed = true;
      if (this.parentElement) {
        this.parentElement.children = this.parentElement.children.filter((c) => c !== this);
        this.parentElement = null;
      }
      this.isConnected = false;
    }
    contains(other) {
      let cur = other;
      while (cur) {
        if (cur === this) return true;
        cur = cur.parentElement;
      }
      return false;
    }
    attachShadow() {
      const root = new MockElement("shadow-root");
      root.innerHTML = "";
      root._q = {};
      root.querySelector = (sel) => {
        if (sel === "canvas") return root._canvas || (root._canvas = new MockElement("canvas"));
        if (sel === "#hit") return root._hit || (root._hit = new MockElement("div"));
        if (root._q[sel]) return root._q[sel];
        if ([".menu", ".backdrop", ".closeBtn", ".doneBtn", ".search", ".grid"].includes(sel)) {
          const el = new MockElement(sel.includes("Btn") ? "button" : sel === ".search" ? "input" : "div");
          root._q[sel] = el;
          return el;
        }
        return null;
      };
      this.shadow = root;
      return root;
    }
    addEventListener(type, fn) {
      if (!this.listeners.has(type)) this.listeners.set(type, []);
      this.listeners.get(type).push(fn);
    }
    getContext() {
      if (this._ctx) return this._ctx;
      let tx = 0, ty = 0;
      const stack = [];
      const ctxObj = {
        imageSmoothingEnabled: false,
        imageSmoothingQuality: "low",
        globalAlpha: 1,
        fillStyle: "#000000",
        save() { stack.push([tx, ty]); },
        restore() { const p = stack.pop(); if (p) [tx, ty] = p; },
        beginPath() {},
        rect() {},
        clip() {},
        translate(dx = 0, dy = 0) { tx += dx; ty += dy; },
        rotate() {},
        clearRect() {},
        fillRect(x, y, w, h) { fillCalls.push({ x, y, w, h, cy: y + ty, fillStyle: ctxObj.fillStyle, alpha: ctxObj.globalAlpha }); },
        drawImage(bmp, sx, sy) { drawCalls.push({ sx, sy, alpha: ctxObj.globalAlpha, smoothing: ctxObj.imageSmoothingEnabled, closed: Boolean(bmp?.closed) }); },
      };
      this._ctx = ctxObj;
      return ctxObj;
    }
    getClientRects() { return [this.getBoundingClientRect()]; }
    getBoundingClientRect() { return { ...barRect }; }
    querySelector(sel) {
      if (sel.includes("contenteditable") || sel.includes("textarea")) return this._editor || null;
      return null;
    }
  }

  const docEl = new MockElement("html");
  docEl.isConnected = true;
  docEl.clientWidth = 1280;
  docEl.clientHeight = 800;
  const body = new MockElement("body");
  docEl.appendChild(body);
  const panel = new MockElement("div");
  const pane = new MockElement("div");
  panel.appendChild(pane);
  body.appendChild(panel);

  let boxes = [];
  function createPromptBox() {
    const box = new MockElement("div");
    box.setAttribute("data-testid", "agent-input-box");
    const bar = new MockElement("div");
    const editor = new MockElement("textarea");
    bar.appendChild(editor);
    box.appendChild(bar);
    box._editor = editor;
    box._bar = bar;
    pane.appendChild(box);
    boxes.push(box);
    return box;
  }
  if (withPromptBox) createPromptBox();

  const storage = new Map(Object.entries(initialStorage || {}));
  const document = {
    documentElement: preDom ? null : docEl,
    body,
    activeElement: null,
    hidden: false,
    createElement: (tag) => new MockElement(tag),
    querySelector: (sel) => {
      if (sel === '[data-testid="agent-input-box"]') return boxes[0] || null;
      if (sel.includes('role="dialog"')) return occludedModal;
      return null;
    },
    querySelectorAll: (sel) => {
      if (sel === '[data-testid="agent-input-box"]') return boxes;
      if (sel.includes("alert") || sel.includes("quota") || sel.includes("limit")) return alertNodes;
      if (sel.includes("listbox") || sel.includes("menu")) return popoverNodes;
      return [];
    },
    elementFromPoint: (x, y) => (hitTestFn ? hitTestFn(x, y) : null),
    addEventListener: (type, fn) => {
      if (!listeners.has(type)) listeners.set(type, new Set());
      listeners.get(type).add(fn);
    },
    removeEventListener: (type, fn) => {
      listeners.get(type)?.delete(fn);
    },
  };

  const windowObj = {
    document,
    innerWidth: 1280,
    innerHeight: 800,
    devicePixelRatio: 1,
    localStorage: {
      getItem: (k) => (storage.has(k) ? storage.get(k) : null),
      setItem: (k, v) => storage.set(k, String(v)),
    },
    getComputedStyle: () => ({ borderTopWidth: "1px", borderTopLeftRadius: "12px" }),
    performance: { now: () => nowMs },
    setTimeout: (fn, delay = 0) => {
      const id = nextTimerId++;
      timers.set(id, { at: nowMs + Math.max(0, delay), fn });
      return id;
    },
    clearTimeout: (id) => timers.delete(id),
    requestAnimationFrame: (fn) => {
      const id = nextRafId++;
      rafs.set(id, { at: nowMs + 16, fn });
      return id;
    },
    cancelAnimationFrame: (id) => rafs.delete(id),
    addEventListener: (type, fn) => {
      if (!listeners.has(`win:${type}`)) listeners.set(`win:${type}`, new Set());
      listeners.get(`win:${type}`).add(fn);
    },
    removeEventListener: (type, fn) => {
      listeners.get(`win:${type}`)?.delete(fn);
    },
    atob: (s) => Buffer.from(s, "base64").toString("binary"),
    Blob: class MockBlob {},
    createImageBitmap: async (arg) => {
      const bmp = {
        width: (arg && arg.width) || imageSize.w,
        height: (arg && arg.height) || imageSize.h,
        closed: false,
        close() { this.closed = true; },
      };
      createdBitmaps.push(bmp);
      return bmp;
    },
    OffscreenCanvas: class MockOffscreenCanvas {
      constructor(w, h) {
        this.width = w;
        this.height = h;
        offscreenCount.count += 1;
      }
      getContext() {
        const data = new Uint8ClampedArray(this.width * this.height * 4);
        if (onSeedPixels) {
          onSeedPixels(data, this.width, this.height);
        } else {
          // Seed one saturated blue pixel (r=20, g=130, b=230, a=255)
          data[0] = 20; data[1] = 130; data[2] = 230; data[3] = 255;
        }
        return {
          drawImage() {},
          getImageData: () => ({ data }),
          putImageData(img) {
            if (capturedBuffers && img && img.data) {
              capturedBuffers.push(new Uint8ClampedArray(img.data));
            }
          },
        };
      }
    },
    MessageChannel: class MockMessageChannel {
      constructor() {
        this.port1 = { onmessage: null };
        this.port2 = { postMessage: () => queueMicrotask(() => this.port1.onmessage?.({ data: null })) };
      }
    },
    MutationObserver: class MockMutationObserver {
      constructor(cb) {
        this.cb = cb;
        this.disconnected = false;
        mutationObservers.push(this);
      }
      observe() {}
      disconnect() { this.disconnected = true; }
      trigger() { if (!this.disconnected) this.cb([]); }
    },
    ResizeObserver: class MockResizeObserver {
      constructor(cb) {
        this.cb = cb;
        this.targets = new Set();
        resizeObservers.push(this);
      }
      observe(el) { this.targets.add(el); }
      unobserve(el) { this.targets.delete(el); }
      disconnect() { this.targets.clear(); }
    },
    Uint8Array,
    WeakMap,
    Set,
    Map,
    Object,
    Math,
    JSON,
    Promise,
  };
  windowObj.window = windowObj;
  windowObj.globalThis = windowObj;

  const source = INJECT_SRC
    .replace("const SKIN_NAMES = __ATOM_SKIN_NAMES__;", `const SKIN_NAMES = ${JSON.stringify(skinNames)};`)
    .replace('"__ATOM_DEFAULT_SKIN__"', JSON.stringify(defaultSkin))
    .replace("__ATOM_DEFAULT_SCALE__", JSON.stringify(defaultScale))
    .replace("__ATOM_DEFAULT_SUB_SCALE__", JSON.stringify(defaultSubScale));
  vm.runInNewContext(source, windowObj);

  async function flushMicrotasks() {
    for (let i = 0; i < 6; i++) await Promise.resolve();
  }

  async function advance(ms) {
    const target = nowMs + ms;
    while (true) {
      let nextTime = Infinity;
      let kind = null;
      let key = null;
      for (const [id, t] of timers) {
        if (t.at <= target && t.at < nextTime) { nextTime = t.at; kind = "timer"; key = id; }
      }
      for (const [id, r] of rafs) {
        if (r.at <= target && r.at < nextTime) { nextTime = r.at; kind = "raf"; key = id; }
      }
      if (!kind) break;
      nowMs = nextTime;
      if (kind === "timer") {
        const t = timers.get(key);
        timers.delete(key);
        t.fn();
      } else {
        const r = rafs.get(key);
        rafs.delete(key);
        r.fn(nowMs);
      }
      await flushMicrotasks();
    }
    nowMs = target;
  }

  return {
    window: windowObj,
    document,
    docEl,
    panel,
    pane,
    boxes,
    timers,
    rafs,
    mutationObservers,
    resizeObservers,
    drawCalls,
    fillCalls,
    createdBitmaps,
    offscreenCount,
    createPromptBox,
    attachDocEl: () => { document.documentElement = docEl; },
    triggerDomContentLoaded: () => {
      for (const fn of [...(listeners.get("DOMContentLoaded") || [])]) fn();
    },
    triggerClick: () => {
      for (const fn of [...(listeners.get("click") || [])]) fn({});
    },
    alertNodes,
    createEl: (tag) => new MockElement(tag),
    triggerInput: (target = boxes[0]?._editor) => {
      for (const fn of [...(listeners.get("input") || [])]) fn({ target });
    },
    setOccludedModal: (modal) => { occludedModal = modal; },
    setPopovers: (list) => { popoverNodes = list || []; },
    setElementFromPoint: (fn) => { hitTestFn = fn || null; },
    setBarRect: (r) => { barRect = { ...barRect, ...r }; },
    triggerResize: () => {
      for (const fn of listeners.get("win:resize") || []) fn();
    },
    triggerResizeObserver: () => {
      for (const ro of resizeObservers) ro.cb([]);
    },
    triggerTransitionEnd: () => {
      for (const fn of listeners.get("win:transitionend") || []) fn();
    },
    triggerHitClick: (opts = {}) => {
      const host = docEl.children.find((c) => c.id === "atom-mascot");
      const hit = host?.shadow?.querySelector("#hit");
      const fns = hit?.listeners.get("click") || [];
      for (const fn of fns) fn({ stopPropagation() {}, shiftKey: Boolean(opts.shiftKey), altKey: Boolean(opts.altKey) });
      return hit;
    },
    triggerHitContextMenu: (opts = {}) => {
      const host = docEl.children.find((c) => c.id === "atom-mascot");
      const hit = host?.shadow?.querySelector("#hit");
      const fns = hit?.listeners.get("contextmenu") || [];
      for (const fn of fns) fn({ preventDefault() {}, stopPropagation() {}, clientX: opts.clientX ?? 200, clientY: opts.clientY ?? 300 });
      return hit;
    },
    triggerDocEvent: (type, evt = {}) => {
      for (const fn of [...(listeners.get(type) || [])]) fn(evt);
    },
    mountLab: (catalog = skinNames.map((id) => ({ id, name: id, tagline: "", accent: "#38bdf8", states: 19 }))) => {
      const labCode = LAB_SRC.replace(
        "const CATALOG = __ATOM_SKIN_CATALOG__;",
        `const CATALOG = ${JSON.stringify(catalog)};`,
      );
      vm.runInNewContext(labCode, windowObj);
      return docEl.children.find((c) => c.id === "atom-lab") || null;
    },
    mountSwarm: () => {
      vm.runInNewContext(SWARM_SRC, windowObj);
      const host = docEl.children.find((c) => c.id === "atom-mascot");
      return host?.shadow?.children.find((c) => c.id === "atom-swarm") || null;
    },
    storage,
    advance,
    flushMicrotasks,
  };
}

function fakeSkinPayload() {
  const b64 = Buffer.from("webp").toString("base64");
  return {
    idle: { webp: b64, w: 200, h: 160, cols: 4, durations: [100, 100, 100, 100] },
    typing: { webp: b64, w: 200, h: 160, cols: 4, durations: [100, 100, 100, 100] },
    thinking: { webp: b64, w: 200, h: 160, cols: 4, durations: [100, 100, 100, 100] },
  };
}

test("stays inert without prompt box, then activates when mounted", async () => {
  const h = makeHarness({ withPromptBox: false });
  assert.equal(h.window.__atom.needSkin(), null);
  assert.equal(h.timers.size, 0);
  assert.equal(h.rafs.size, 0);
  assert.equal(h.window.__atom.state.activated, false);

  h.createPromptBox();
  h.mutationObservers[0].trigger();
  await h.advance(120);

  assert.equal(h.window.__atom.state.activated, true);
  assert.equal(h.window.__atom.needSkin(), "atom");

  const payload = fakeSkinPayload();
  await h.window.__atom.__loadSkin("atom", payload);
  assert.equal(h.window.__atom.needSkin(), null);
  assert.equal(payload.idle.webp, null);
  assert.equal(h.offscreenCount.count, 0);
  assert.ok(h.docEl.children.some((c) => c.id === "atom-mascot"));
});

test("survives pre-DOM injection when documentElement is initially null", async () => {
  const h = makeHarness({ withPromptBox: false, preDom: true });
  assert.equal(h.window.__atom.state.activated, false);
  assert.equal(h.window.__atom.needSkin(), null);

  h.attachDocEl();
  h.createPromptBox();
  h.triggerDomContentLoaded();

  assert.equal(h.window.__atom.state.activated, true);
  assert.equal(h.window.__atom.needSkin(), "atom");
  await h.window.__atom.__loadSkin("atom", fakeSkinPayload());
  assert.ok(h.docEl.children.some((c) => c.id === "atom-mascot"));
});

test("active reaction is not rushed by setBase, while normal states are rushed", async () => {
  const h = makeHarness();
  await h.window.__atom.__loadSkin("atom", fakeSkinPayload());
  await h.advance(20);

  h.window.__atom.react("happy", 1);
  await h.advance(150);
  assert.equal(h.window.__atom.state.playing, "happy");

  const startMs = Date.now();
  void startMs;
  h.window.__atom.setBase("typing");
  // Happy has 4 frames * 100ms / 1.4 speed ~= 286ms total; verify after 100ms it is still playing happy cleanly
  await h.advance(100);
  assert.equal(h.window.__atom.state.playing, "happy");

  // Once happy finishes its loop naturally (~290ms total), it transitions to typing
  await h.advance(300);
  assert.equal(h.window.__atom.state.playing, "typing");
});

test("modal occlusion hides mascot and top-edge clamping keeps y >= 0", async () => {
  const h = makeHarness();
  await h.window.__atom.__loadSkin("atom", fakeSkinPayload());
  await h.advance(20);

  const host = h.docEl.children.find((c) => c.id === "atom-mascot");
  assert.equal(host.style.display, "block");

  // Ancestor container around box must NOT count as modal occlusion
  h.setOccludedModal({ contains: (el) => el === h.boxes[0], getBoundingClientRect: () => ({ left: 0, right: 1280, top: 0, bottom: 800 }) });
  h.triggerResize();
  assert.equal(host.style.display, "block");

  // Occlude with an overlapping aria-modal dialog outside prompt box
  h.setOccludedModal({ contains: () => false, getBoundingClientRect: () => ({ left: 200, right: 1100, top: 300, bottom: 720 }) });
  h.triggerResize();
  assert.equal(host.style.display, "none");
  assert.equal(h.timers.size, 0);
  assert.equal(h.rafs.size, 0);

  // Restore bar visibility near top of viewport -> y clamps to >= 0
  h.setOccludedModal(null);
  h.setBarRect({ top: 10, bottom: 90 });
  h.triggerResize();
  assert.equal(host.style.display, "block");
  assert.match(host.style.transform, /translate\(\d+px, 0px\)/);
});

test("idle fidget plays typing after 7s and lazy fallback recolours once", async () => {
  const h = makeHarness();
  await h.window.__atom.__loadSkin("atom", fakeSkinPayload());
  await h.advance(20);
  assert.equal(h.window.__atom.state.playing, "idle");

  await h.advance(7300);
  assert.equal(h.window.__atom.state.playing, "typing");

  await h.advance(500);
  assert.equal(h.window.__atom.state.playing, "idle");

  // Trigger lazy fallback state "sad" -> OffscreenCanvas runs once and caches
  h.window.__atom.react("sad", 2);
  await h.advance(600);
  assert.equal(h.window.__atom.state.playing, "sad");
  assert.equal(h.offscreenCount.count, 1);

  h.window.__atom.react("sad", 3);
  await h.advance(900);
  assert.equal(h.offscreenCount.count, 1);
});

test("destroy cleans up host, observers, timers, and global API", async () => {
  const h = makeHarness();
  await h.window.__atom.__loadSkin("atom", fakeSkinPayload());
  await h.advance(20);

  h.window.__atom.destroy();
  assert.equal(h.window.__atom, undefined);
  assert.equal(h.timers.size, 0);
  assert.equal(h.rafs.size, 0);
  assert.ok(!h.docEl.children.some((c) => c.id === "atom-mascot"));
  assert.ok(h.mutationObservers.every((m) => m.disconnected));
});

function phasedSkinPayload() {
  const b64 = Buffer.from("webp").toString("base64");
  return {
    idle: { webp: b64, w: 200, h: 160, cols: 10, durations: [100, 100, 100, 100], loop: [0, 3] },
    typing: {
      webp: b64,
      w: 200,
      h: 160,
      cols: 10,
      durations: [100, 100, 100, 100, 100, 100, 100, 100],
      loop: [2, 5],
    },
    thinking: {
      webp: b64,
      w: 200,
      h: 160,
      cols: 10,
      durations: [100, 100, 100, 100, 100, 100],
      loop: [1, 4],
    },
  };
}

test("sustained 3-phase typing stays in loop without closing laptop and cancels exit cleanly", async () => {
  const h = makeHarness();
  await h.window.__atom.__loadSkin("atom", phasedSkinPayload());
  await h.advance(20);

  const seenFrames = [];
  h.window.__atom.setBase("typing");
  // Wait for idle to rush/exit into typing
  await h.advance(500);
  assert.equal(h.window.__atom.state.playing, "typing");

  // Sample across 1.5s: typing must enter loop [2..5] and NEVER play outro [6..7]
  for (let i = 0; i < 15; i++) {
    await h.advance(100);
    seenFrames.push(h.window.__atom.state.frame);
    assert.equal(h.window.__atom.state.playing, "typing");
  }
  assert.ok(seenFrames.some((f) => f >= 2 && f <= 5));
  assert.ok(seenFrames.every((f) => f <= 5), `unexpected outro frames: ${seenFrames}`);

  // Start exiting toward idle, then return to typing before outro begins -> cancels exit
  h.window.__atom.setBase("idle");
  assert.equal(h.window.__atom.state.pending, "idle");
  h.window.__atom.setBase("typing");
  assert.equal(h.window.__atom.state.pending, null);
  await h.advance(600);
  assert.equal(h.window.__atom.state.playing, "typing");
  assert.ok(h.window.__atom.state.frame <= 5);
});

test("leaving 3-phase typing plays outro before crossfading into thinking", async () => {
  const h = makeHarness();
  await h.window.__atom.__loadSkin("atom", phasedSkinPayload());
  await h.advance(20);

  h.window.__atom.setBase("typing");
  await h.advance(800);
  assert.equal(h.window.__atom.state.playing, "typing");
  assert.equal(h.window.__atom.state.phase, "loop");

  h.window.__atom.setBase("thinking");
  let sawOutro = false;
  let switchedAt = -1;
  h.drawCalls.length = 0;
  for (let step = 0; step < 50; step++) {
    await h.advance(60);
    const st = h.window.__atom.state;
    if (st.playing === "typing" && st.phase === "outro") sawOutro = true;
    if (st.playing === "thinking" && switchedAt < 0) {
      switchedAt = step;
      break;
    }
  }
  assert.ok(sawOutro, "expected typing outro frames before switching to thinking");
  assert.ok(switchedAt >= 0, "expected transition to thinking");

  // Advance across the 140ms blend window and verify blended alpha draws then full opacity
  await h.advance(80);
  assert.ok(h.drawCalls.some((d) => d.alpha > 0 && d.alpha < 1), "expected crossfade alpha draws");
  await h.advance(160);
  assert.equal(h.drawCalls[h.drawCalls.length - 1].alpha, 1);
});

test("idle fidget plays 3-phase typing intro -> 1 loop -> outro and returns to idle", async () => {
  const h = makeHarness();
  await h.window.__atom.__loadSkin("atom", phasedSkinPayload());
  await h.advance(20);

  await h.advance(7500);
  assert.equal(h.window.__atom.state.playing, "typing");

  let sawOutro = false;
  for (let i = 0; i < 16; i++) {
    await h.advance(100);
    const st = h.window.__atom.state;
    if (st.playing === "typing" && st.phase === "outro") sawOutro = true;
    if (st.playing === "idle") break;
  }
  assert.ok(sawOutro, "expected fidget to play typing outro");
  assert.equal(h.window.__atom.state.playing, "idle");
});

test("__loadState loads per-state sprites on demand and upgrades active fallback", async () => {
  const h = makeHarness();
  const base = fakeSkinPayload();
  await h.window.__atom.__loadState("atom", "idle", base.idle);
  assert.equal(h.window.__atom.needSkin(), null);
  await h.advance(20);
  assert.equal(h.window.__atom.state.playing, "idle");

  // Switch to "running" before its sheet loads -> plays fallback, then upgrades seamlessly
  h.window.__atom.setBase("running");
  await h.advance(450);
  assert.equal(h.window.__atom.state.playing, "running");

  const runSheet = {
    webp: Buffer.from("webp").toString("base64"),
    w: 200,
    h: 160,
    cols: 10,
    durations: [100, 100, 100, 100, 100, 100],
    loop: [1, 4],
  };
  await h.window.__atom.__loadState("atom", "running", runSheet);
  assert.equal(runSheet.webp, null);
  assert.equal(h.window.__atom.state.frames, 6);
  assert.deepEqual([...h.window.__atom.state.loop], [1, 4]);
});

test("client-side listening triggers on prompt input and returns to idle after 2s", async () => {
  const h = makeHarness();
  const payload = {
    ...fakeSkinPayload(),
    listening: {
      webp: Buffer.from("webp").toString("base64"),
      w: 200,
      h: 160,
      cols: 10,
      durations: [100, 100, 100, 100],
      loop: [0, 3],
    },
  };
  await h.window.__atom.__loadSkin("atom", payload);
  await h.advance(20);
  assert.equal(h.window.__atom.state.playing, "idle");

  h.triggerInput();
  assert.equal(h.window.__atom.state.listening, true);
  await h.advance(450);
  assert.equal(h.window.__atom.state.playing, "listening");

  // After 2s of no typing, listening expires and Atom returns to idle
  await h.advance(2600);
  assert.equal(h.window.__atom.state.listening, false);
  assert.equal(h.window.__atom.state.playing, "idle");

  // Busy agent states are never overridden by prompt input
  h.window.__atom.setBase("typing");
  await h.advance(500);
  assert.equal(h.window.__atom.state.playing, "typing");
  h.triggerInput();
  assert.equal(h.window.__atom.state.playing, "typing");
});

test("new one-shot reactions (error, done, canceled, tired) are not rushed by setBase", async () => {
  for (const [idx, emo] of ["error", "done", "canceled", "tired"].entries()) {
    const h = makeHarness();
    const payload = {
      ...fakeSkinPayload(),
      [emo]: {
        webp: Buffer.from("webp").toString("base64"),
        w: 200,
        h: 160,
        cols: 10,
        durations: [200, 200, 200, 200],
        loop: [0, 3],
      },
    };
    await h.window.__atom.__loadSkin("atom", payload);
    await h.advance(20);

    h.window.__atom.react(emo, idx + 1);
    await h.advance(450);
    assert.equal(h.window.__atom.state.playing, emo);

    h.window.__atom.setBase("typing");
    await h.advance(300);
    // 4 frames * 200ms = 800ms natural loop -> still playing reaction after 300ms
    assert.equal(h.window.__atom.state.playing, emo);

    await h.advance(700);
    assert.equal(h.window.__atom.state.playing, "typing");
  }
});

test("click plays dance one-shot even with one skin; Shift+click switches with multiple skins", async () => {
  const makePayload = () => ({
    ...fakeSkinPayload(),
    dance: {
      webp: Buffer.from("webp").toString("base64"),
      w: 200,
      h: 160,
      cols: 4,
      durations: Array(8).fill(65),
      loop: [1, 6],
    },
  });
  const h1 = makeHarness({ skinNames: ["atom"] });
  await h1.window.__atom.__loadSkin("atom", makePayload());
  await h1.advance(20);

  const hit1 = h1.triggerHitClick();
  assert.ok(hit1 && !hit1.removed);
  await h1.advance(20);
  assert.equal(h1.window.__atom.state.playing, "dance");

  let sawOutro = false;
  for (let i = 0; i < 12; i++) {
    await h1.advance(60);
    const st = h1.window.__atom.state;
    if (st.playing === "dance" && st.phase === "outro") sawOutro = true;
    if (st.playing === "idle") break;
  }
  assert.ok(sawOutro, "expected dance to play outro cleanly back to idle");
  assert.equal(h1.window.__atom.state.playing, "idle");

  // Multi-skin: plain click starts dance immediately; Shift+click switches skin
  const h2 = makeHarness({ skinNames: ["atom", "alt"] });
  await h2.window.__atom.__loadSkin("atom", makePayload());
  await h2.window.__atom.__loadSkin("alt", makePayload());
  await h2.advance(20);
  assert.equal(h2.window.__atom.state.skin, "atom");
  h2.triggerHitClick({ shiftKey: false });
  await h2.advance(20);
  assert.equal(h2.window.__atom.state.playing, "dance");
  h2.triggerHitClick({ shiftKey: true });
  assert.equal(h2.window.__atom.state.skin, "alt");
});

test("fresh install defaults to Atom V2; a saved or injected choice still wins", () => {
  const fresh = makeHarness({ skinNames: ["atom", "base-qt", "v2"] });
  assert.equal(fresh.window.__atom.state.skin, "v2");
  fresh.window.__atom.destroy();

  const saved = makeHarness({ skinNames: ["atom", "v2"], initialStorage: { "atom.skin": "atom" } });
  assert.equal(saved.window.__atom.state.skin, "atom");
  saved.window.__atom.destroy();

  const injected = makeHarness({ skinNames: ["atom", "v2"], defaultSkin: "atom" });
  assert.equal(injected.window.__atom.state.skin, "atom");
  injected.window.__atom.destroy();

  const noV2 = makeHarness({ skinNames: ["atom", "chibi"] });
  assert.equal(noV2.window.__atom.state.skin, "atom");
  noV2.window.__atom.destroy();
});

test("Alt+click switches mascot side (left/right) and persists in storage", async () => {
  const h = makeHarness({ skinNames: ["atom"] });
  await h.window.__atom.__loadSkin("atom", fakeSkinPayload());
  await h.advance(20);
  const host = h.docEl.children.find((c) => c.id === "atom-mascot");
  const rightX = parseInt(host.style.transform.match(/translate\((-?\d+)px/)[1], 10);

  assert.equal(h.window.__atom.state.align, "right");
  h.triggerHitClick({ altKey: true });
  assert.equal(h.window.__atom.state.align, "left");
  assert.equal(h.window.localStorage.getItem("atom.align"), "left");
  const leftX = parseInt(host.style.transform.match(/translate\((-?\d+)px/)[1], 10);
  assert.equal(leftX, 120); // barRect.left (100) + INSET (20)
  assert.ok(leftX < rightX);

  h.triggerHitClick({ altKey: true });
  assert.equal(h.window.__atom.state.align, "right");
  assert.equal(h.window.localStorage.getItem("atom.align"), "right");
});

test("automatically hoists above compact stacked cards (e.g. Queued Messages) but ignores tall chat panes", async () => {
  const h = makeHarness({ skinNames: ["atom"] });
  await h.window.__atom.__loadSkin("atom", fakeSkinPayload());
  await h.advance(20);

  const host = h.docEl.children.find((c) => c.id === "atom-mascot");
  assert.ok(host.style.transform.includes("translate("));
  const normalY = parseInt(host.style.transform.match(/,\s*(\d+)px\)/)[1], 10);

  // Tall chat transcript above the prompt box should NOT hoist Atom
  const chatPane = h.createEl("div");
  chatPane.getBoundingClientRect = () => ({ top: 50, bottom: 600, left: 100, right: 1000, width: 900, height: 550 });
  chatPane.parentElement = h.pane;
  chatPane.isConnected = true;
  h.pane.children.unshift(chatPane);
  h.triggerResize();
  await h.advance(200);
  assert.equal(parseInt(host.style.transform.match(/,\s*(\d+)px\)/)[1], 10), normalY);

  // Compact queued-messages card directly above the prompt box SHOULD hoist Atom
  h.pane.children.shift();
  const queueCard = h.createEl("div");
  queueCard.getBoundingClientRect = () => ({ top: 540, bottom: 600, left: 100, right: 1000, width: 900, height: 60 });
  queueCard.parentElement = h.pane;
  queueCard.isConnected = true;
  h.pane.children.unshift(queueCard);

  h.triggerResize();
  await h.advance(200);

  const hoistedY = parseInt(host.style.transform.match(/,\s*(\d+)px\)/)[1], 10);
  assert.ok(hoistedY < normalY, `Expected hoisted Y (${hoistedY}) to be above normal Y (${normalY})`);
  assert.equal(normalY - hoistedY, 60);
});

test("hoists over nested/multi-stacked/inset cards on mutation and after switching skins", async () => {
  const b64 = Buffer.from("webp").toString("base64");
  const skin150 = () => ({
    idle: { webp: b64, w: 150, h: 120, cols: 10, durations: Array(10).fill(100), loop: [0, 9] },
    listening: { webp: b64, w: 150, h: 120, cols: 10, durations: Array(10).fill(100), loop: [0, 9] },
  });
  const h = makeHarness({ skinNames: ["atom", "chibi", "v2"], imageSize: { w: 150, h: 120 } });
  await h.window.__atom.__loadSkin("atom", skin150());
  await h.window.__atom.__loadSkin("chibi", skin150());
  await h.window.__atom.__loadSkin("v2", skin150());
  await h.advance(20);

  const host = h.docEl.children.find((c) => c.id === "atom-mascot");
  const normalY = parseInt(host.style.transform.match(/,\s*(\d+)px\)/)[1], 10);

  // Stacked cards placed on ancestor h.panel (above wrapper h.pane) with a 0px spacer & inset width
  const spacer = h.createEl("div");
  spacer.getBoundingClientRect = () => ({ top: 600, bottom: 600, left: 100, right: 1000, width: 900, height: 0 });
  const queueCard = h.createEl("div");
  queueCard.getBoundingClientRect = () => ({ top: 550, bottom: 600, left: 120, right: 980, width: 860, height: 50 });
  const stepsCard = h.createEl("div");
  stepsCard.getBoundingClientRect = () => ({ top: 510, bottom: 550, left: 120, right: 980, width: 860, height: 40 });
  const chatTranscript = h.createEl("div");
  chatTranscript.className = "conversation-messages";
  chatTranscript.getBoundingClientRect = () => ({ top: 410, bottom: 510, left: 100, right: 1000, width: 900, height: 100 });

  h.panel.children.unshift(chatTranscript, stepsCard, queueCard, spacer);
  for (const c of [chatTranscript, stepsCard, queueCard, spacer]) c.parentElement = h.panel;

  // Fire footer MutationObserver (last observer created by observeBar) -> schedules & runs place()
  h.mutationObservers.forEach((m) => m.trigger());
  await h.advance(200);

  const multiHoistedY = parseInt(host.style.transform.match(/,\s*(\d+)px\)/)[1], 10);
  assert.equal(normalY - multiHoistedY, 90, "should hoist over both 50px + 40px stacked cards, skip 0px spacer, ignore chatTranscript");

  // Switch skins (atom -> chibi -> v2) while stacked cards stay mounted -> hoisted Y stays intact
  for (const nextSkin of ["chibi", "v2"]) {
    h.window.__atom.setSkin(nextSkin);
    await h.advance(1400);
    const y = parseInt(host.style.transform.match(/,\s*(\d+)px\)/)[1], 10);
    assert.equal(y, multiHoistedY, `expected ${nextSkin} to stay hoisted at ${multiHoistedY}`);
  }
  h.window.__atom.destroy();
});

test("sustained angry base holds in 30f loop and exits cleanly via 6f outro on idle", async () => {
  const h = makeHarness();
  const payload = {
    ...fakeSkinPayload(),
    angry: {
      webp: Buffer.from("webp").toString("base64"),
      w: 200,
      h: 160,
      cols: 10,
      durations: Array(12).fill(80), // 0..1 intro, 2..8 loop, 9..11 outro
      loop: [2, 8],
    },
  };
  await h.window.__atom.__loadSkin("atom", payload);
  await h.advance(20);

  h.window.__atom.setBase("angry");
  await h.advance(500);
  assert.equal(h.window.__atom.state.playing, "angry");

  // Stays looping across several loop cycles until Stop resets base to idle
  await h.advance(1400);
  assert.equal(h.window.__atom.state.playing, "angry");
  assert.equal(h.window.__atom.state.phase, "loop");

  h.window.__atom.setBase("idle");
  let sawOutro = false;
  for (let i = 0; i < 30; i++) {
    await h.advance(60);
    const st = h.window.__atom.state;
    if (st.playing === "angry" && st.phase === "outro") sawOutro = true;
    if (st.playing === "idle") break;
  }
  assert.ok(sawOutro, "expected sustained angry mood to play outro on return to idle");
  assert.equal(h.window.__atom.state.playing, "idle");
});

test("side-panel shift repositions Atom via ancestor ResizeObserver, transitionend, and 1Hz tick", async () => {
  const h = makeHarness();
  await h.window.__atom.__loadSkin("atom", fakeSkinPayload());
  await h.advance(20);
  const host = h.docEl.children.find((c) => c.id === "atom-mascot");
  assert.equal(host.style.transform, "translate(899px, 536px)");

  // Ancestor layout containers (pane/panel) are observed along with bar/box
  const watched = h.resizeObservers[0]?.targets;
  assert.ok(watched && watched.has(h.pane) && watched.has(h.panel));

  // Side panel closes: bar keeps width 900 but shifts right to 1200 -> ancestor ResizeObserver updates Atom
  h.setBarRect({ left: 300, right: 1200, width: 900 });
  h.triggerResizeObserver();
  assert.equal(host.style.transform, "translate(1099px, 536px)");

  // Animated panel close via transitionend also repositions
  h.setBarRect({ left: 200, right: 1100, width: 900 });
  h.triggerTransitionEnd();
  await h.advance(180);
  assert.equal(host.style.transform, "translate(999px, 536px)");

  // Even without events, 1Hz visible tick check catches silent bar displacement
  h.setBarRect({ left: 100, right: 1000, width: 900 });
  await h.advance(1100);
  assert.equal(host.style.transform, "translate(899px, 536px)");
});

test("setMood tints across active work states lazily and cools smoothly on clear", async () => {
  const h = makeHarness();
  await h.window.__atom.__loadSkin("atom", fakeSkinPayload());
  await h.advance(20);

  h.window.__atom.setBase("thinking");
  h.window.__atom.setMood("angry");
  assert.equal(h.window.__atom.state.mood, "angry");
  await h.advance(450);
  assert.equal(h.window.__atom.state.playing, "thinking");
  const countAfterThinking = h.offscreenCount.count;
  assert.ok(countAfterThinking >= 1, "expected angry mood tint bitmap for thinking");

  // During 650ms climb, blended overlay alphas (0 < a < 1) are drawn
  assert.ok(h.drawCalls.some((d) => d.alpha > 0 && d.alpha < 1));

  // Switching to typing keeps angry mood alive and tints typing too
  await h.advance(1000);
  h.window.__atom.setBase("typing");
  await h.advance(800);
  assert.equal(h.window.__atom.state.playing, "typing");
  assert.equal(h.window.__atom.state.mood, "angry");
  assert.ok(h.offscreenCount.count > countAfterThinking, "expected angry mood tint bitmap for typing");

  // Clearing mood + returning to idle plays smooth 650ms cool-down then single-layer draws
  h.drawCalls.length = 0;
  h.window.__atom.setMood(null);
  h.window.__atom.setBase("idle");
  assert.equal(h.window.__atom.state.mood, null);
  await h.advance(300);
  assert.ok(h.drawCalls.some((d) => d.alpha > 0 && d.alpha < 1));
  await h.advance(1500);
  assert.equal(h.window.__atom.state.playing, "idle");
  assert.equal(h.drawCalls[h.drawCalls.length - 1].alpha, 1);

  h.window.__atom.destroy();
  assert.ok(h.createdBitmaps.length >= 4 && h.createdBitmaps.every((b) => b.closed));
});

test("a recoloured stand-in never closes the mood tint its source sheet still draws", async () => {
  const h = makeHarness();
  const b64 = Buffer.from("webp").toString("base64");
  await h.window.__atom.__loadSkin("atom", { idle: { webp: b64, w: 200, h: 160, cols: 4, durations: [100, 100, 100, 100] } });
  await h.advance(20);

  // Angry while idle builds idle's own mood tint.
  h.window.__atom.setMood("angry");
  await h.advance(800);
  // "thinking" is missing, so it plays a recoloured stand-in of idle, then tints that too.
  h.window.__atom.setBase("thinking");
  await h.advance(1500);
  assert.equal(h.window.__atom.state.playing, "thinking");
  h.window.__atom.setBase("idle");
  h.drawCalls.length = 0;
  await h.advance(1500);
  assert.equal(h.window.__atom.state.playing, "idle");
  assert.ok(h.drawCalls.length > 0);
  assert.ok(h.drawCalls.every((d) => !d.closed), "idle must not draw a closed mood bitmap");
  h.window.__atom.destroy();
});

test("anti-blitz MIN_DWELL_MS prevents rapid busy-state flicker while keeping idle wakeups fast", async () => {
  const h = makeHarness();
  const sheetSpec = (n = 4) => ({
    webp: Buffer.from("webp").toString("base64"),
    w: 200,
    h: 160,
    cols: 4,
    durations: Array(n).fill(100),
    loop: [0, n - 1],
  });
  await h.window.__atom.__loadSkin("atom", {
    ...fakeSkinPayload(),
    exploring: sheetSpec(),
    working: sheetSpec(),
  });
  await h.advance(20);

  // Idle wakeup is immediate (< 1200ms dwell does not delay leaving idle)
  h.window.__atom.setBase("exploring");
  await h.advance(450);
  assert.equal(h.window.__atom.state.playing, "exploring");

  // Rapid busy switches within 300ms hold exploring for >= 1200ms and jump straight to newest pending ("typing")
  const seenStates = [];
  h.window.__atom.setBase("working");
  await h.advance(150);
  h.window.__atom.setBase("typing");
  for (let i = 0; i < 6; i++) {
    await h.advance(100);
    seenStates.push(h.window.__atom.state.playing);
  }
  assert.ok(seenStates.every((s) => s === "exploring"), `expected dwell hold in exploring, got ${seenStates}`);

  await h.advance(1400);
  assert.equal(h.window.__atom.state.playing, "typing");
});

test("mood tilts neutral eyes into angry (\\ /) and sad (/ \\) across work states", async () => {
  const W = 150, H = 120;
  const capturedBuffers = [];
  const paintRect = (d, x0, x1, y0, y1, r, g, b) => {
    for (let y = y0; y <= y1; y++) {
      for (let x = x0; x <= x1; x++) {
        const o = (y * W + x) * 4;
        d[o] = r; d[o + 1] = g; d[o + 2] = b; d[o + 3] = 255;
      }
    }
  };
  const h = makeHarness({
    imageSize: { w: W, h: H },
    capturedBuffers,
    onSeedPixels: (d) => {
      paintRect(d, 45, 108, 50, 95, 20, 145, 240);
      paintRect(d, 55, 61, 65, 71, 10, 14, 20);
      paintRect(d, 82, 88, 65, 71, 10, 14, 20);
    },
  });
  const sheetSpec = {
    webp: Buffer.from("webp").toString("base64"),
    w: W,
    h: H,
    cols: 1,
    durations: [100],
    loop: [0, 0],
  };
  await h.window.__atom.__loadSkin("atom", {
    idle: { ...sheetSpec },
    thinking: { ...sheetSpec },
    typing: { ...sheetSpec },
  });
  await h.advance(20);

  const px = (d, x, y) => {
    const o = (y * W + x) * 4;
    return [d[o], d[o + 1], d[o + 2], d[o + 3]];
  };

  h.window.__atom.setBase("thinking");
  h.window.__atom.setMood("angry");
  await h.advance(80);
  assert.ok(capturedBuffers.length >= 1);
  const angryBuf = capturedBuffers[capturedBuffers.length - 1];
  for (const [x, y] of [[61, 65], [82, 65]]) {
    const [r, , b] = px(angryBuf, x, y);
    assert.ok(r > 180 && b < 80, `expected inner-top (${x},${y}) to tilt angry red, got (${r},${b})`);
  }
  for (const [x, y] of [[55, 71], [88, 71]]) {
    const [r, g, b] = px(angryBuf, x, y);
    assert.ok(r < 35 && g < 35 && b < 35, `expected outer-bottom (${x},${y}) to remain dark eye`);
  }

  h.window.__atom.setMood("sad");
  await h.advance(80);
  const sadBuf = capturedBuffers[capturedBuffers.length - 1];
  for (const [x, y] of [[55, 65], [88, 65]]) {
    const [r, , b] = px(sadBuf, x, y);
    assert.ok(b > r && b - r < 80 && r > 90, `expected outer-top (${x},${y}) to tilt sad grey-blue`);
  }
  for (const [x, y] of [[61, 65], [82, 65]]) {
    const [r, g, b] = px(sadBuf, x, y);
    assert.ok(r < 35 && g < 35 && b < 35, `expected inner-top (${x},${y}) to remain dark eye`);
  }
});

test("click and react('dance') do not dance while angry or sad mood is active", async () => {
  const h = makeHarness({ skinNames: ["atom"] });
  const sheetSpec = {
    webp: Buffer.from("webp").toString("base64"),
    w: 200,
    h: 160,
    cols: 4,
    durations: [65, 65, 65, 65],
    loop: [0, 3],
  };
  await h.window.__atom.__loadSkin("atom", {
    ...fakeSkinPayload(),
    dance: sheetSpec,
    angry: sheetSpec,
    sad: sheetSpec,
  });
  await h.advance(20);

  // Blocked while mood === "angry" or "sad"
  h.window.__atom.setBase("thinking");
  h.window.__atom.setMood("angry");
  await h.advance(450);
  assert.equal(h.window.__atom.state.playing, "thinking");
  h.triggerHitClick();
  h.window.__atom.react("dance");
  await h.advance(100);
  assert.equal(h.window.__atom.state.playing, "thinking");

  h.window.__atom.setMood("sad");
  h.triggerHitClick();
  await h.advance(100);
  assert.equal(h.window.__atom.state.playing, "thinking");

  // Also blocked when playing angry reaction directly
  h.window.__atom.setMood(null);
  h.window.__atom.setBase("idle");
  await h.advance(1500);
  h.window.__atom.react("angry", 5);
  await h.advance(150);
  assert.equal(h.window.__atom.state.playing, "angry");
  h.triggerHitClick();
  assert.equal(h.window.__atom.state.reaction, null);

  // Once calm and idle again, click triggers dance immediately
  await h.advance(400);
  assert.equal(h.window.__atom.state.playing, "idle");
  h.triggerHitClick();
  await h.advance(20);
  assert.equal(h.window.__atom.state.playing, "dance");
});

test("crossfade blend schedules rAF directly at 60fps and long loops exit mid-loop into outro cleanly", async () => {
  const h = makeHarness();
  const b64 = Buffer.from("webp").toString("base64");
  const longTyping = {
    webp: b64,
    w: 200,
    h: 160,
    cols: 10,
    durations: Array(36).fill(100), // 0..2 intro, 3..32 loop (30f), 33..35 outro
    loop: [3, 32],
  };
  await h.window.__atom.__loadSkin("atom", {
    ...fakeSkinPayload(),
    typing: longTyping,
  });
  await h.advance(20);

  // Verify idle -> typing crossfade runs purely on requestAnimationFrame (no 33ms blend timer)
  h.drawCalls.length = 0;
  h.window.__atom.setBase("typing");
  await h.advance(120);
  assert.equal(h.window.__atom.state.playing, "typing");
  assert.ok(h.rafs.size >= 1 && h.timers.size === 0, "expected rAF-driven blend without setTimeout");
  for (let i = 0; i < 6; i++) await h.advance(16);
  const blendAlphas = h.drawCalls.filter((d) => d.alpha > 0 && d.alpha < 1).length;
  assert.ok(blendAlphas >= 4, `expected >= 4 60fps crossfade draws, got ${blendAlphas}`);

  // Dwell past MIN_DWELL_MS (~1200ms) while still early in the 30-frame loop
  await h.advance(1200);
  assert.equal(h.window.__atom.state.playing, "typing");
  assert.equal(h.window.__atom.state.phase, "loop");
  const midLoopFrame = h.window.__atom.state.frame;
  assert.ok(midLoopFrame >= 3 && midLoopFrame < 25, `expected early/mid loop frame, got ${midLoopFrame}`);

  // Exit mid-loop: switches straight into outro within 1 frame boundary (never steps 25+ loop frames)
  h.drawCalls.length = 0;
  h.window.__atom.setBase("thinking");
  await h.advance(150);
  assert.equal(h.window.__atom.state.playing, "typing");
  assert.equal(h.window.__atom.state.phase, "outro");
  assert.ok(h.drawCalls.some((d) => d.alpha > 0 && d.alpha < 1), "expected mid-loop -> outro blend");

  // Outro plays its 3 frames cleanly and transitions into thinking
  await h.advance(400);
  assert.equal(h.window.__atom.state.playing, "thinking");
});

test("setLimit puts Atom into closed sleep and suppresses listening and dance", async () => {
  const h = makeHarness();
  const sheetSpec = {
    webp: Buffer.from("webp").toString("base64"),
    w: 200,
    h: 160,
    cols: 4,
    durations: [100, 100, 100, 100],
    loop: [0, 3],
  };
  await h.window.__atom.__loadSkin("atom", {
    ...fakeSkinPayload(),
    closed: { ...sheetSpec },
    listening: { ...sheetSpec },
    dance: { ...sheetSpec },
  });
  await h.advance(20);
  assert.equal(h.window.__atom.state.playing, "idle");

  h.window.__atom.setLimit({ activeModel: "gemini-3-pro", activeLimited: true, limitedModels: ["gemini-3-pro"] });
  await h.advance(250);
  assert.equal(h.window.__atom.state.limitSleep, true);
  assert.equal(h.window.__atom.state.playing, "closed");

  // Typing or clicking does not wakeAtom from limit sleep
  h.triggerInput();
  h.triggerHitClick();
  h.window.__atom.react("dance");
  await h.advance(150);
  assert.equal(h.window.__atom.state.playing, "closed");
  assert.equal(h.window.__atom.state.listening, false);
});

test("switching prompt-box model selector wakes Atom from limit sleep and returning re-sleeps", async () => {
  const h = makeHarness();
  const modelBtn = h.createEl("button");
  modelBtn.setAttribute("data-testid", "model-selector");
  modelBtn.textContent = "Gemini 3 Pro (High)";
  h.boxes[0]._bar.appendChild(modelBtn);

  // Simulate lingering UI banner mentioning the exhausted model
  const banner = h.createEl("div");
  banner.setAttribute("role", "alert");
  banner.textContent = "You have reached the quota limit for Gemini 3 Pro. You can resume using this model at 6:00 PM.";
  h.alertNodes.push(banner);

  await h.window.__atom.__loadSkin("atom", {
    ...fakeSkinPayload(),
    closed: { webp: Buffer.from("webp").toString("base64"), w: 200, h: 160, cols: 4, durations: [100, 100, 100, 100], loop: [0, 3] },
  });
  await h.advance(20);

  h.window.__atom.setLimit({ activeModel: "gemini-3-pro", activeLimited: true, limitedModels: ["gemini-3-pro"] });
  await h.advance(250);
  assert.equal(h.window.__atom.state.uiModel, "Gemini 3 Pro (High)");
  assert.equal(h.window.__atom.state.limitSleep, true);
  assert.equal(h.window.__atom.state.playing, "closed");

  // Switching to an available model wakes Atom immediately even if Pro banner remains visible
  modelBtn.textContent = "Gemini 3 Flash";
  h.triggerClick();
  await h.advance(300);
  assert.equal(h.window.__atom.state.uiModel, "Gemini 3 Flash");
  assert.equal(h.window.__atom.state.limitSleep, false);
  assert.equal(h.window.__atom.state.playing, "idle");

  // Switching back to the exhausted model immediately puts Atom back to sleep
  modelBtn.textContent = "Gemini 3 Pro (High)";
  h.triggerClick();
  await h.advance(300);
  assert.equal(h.window.__atom.state.limitSleep, true);
  assert.equal(h.window.__atom.state.playing, "closed");
});

test("DOM quota alert sleeps Atom while chat transcript text does not false-trigger", async () => {
  const h = makeHarness();
  const chatFeed = h.createEl("div");
  chatFeed.setAttribute("data-testid", "chat-messages");
  chatFeed.textContent = "We hit the 5-hour limit and weekly quota earlier in this project.";
  h.pane.appendChild(chatFeed);

  const inTranscriptStatus = h.createEl("span");
  inTranscriptStatus.setAttribute("role", "status");
  inTranscriptStatus.textContent = "Rate limit reached";
  const convWrap = h.createEl("div");
  convWrap.className = "conversation-turn";
  convWrap.appendChild(inTranscriptStatus);
  h.alertNodes.push(inTranscriptStatus);

  await h.window.__atom.__loadSkin("atom", {
    ...fakeSkinPayload(),
    closed: { webp: Buffer.from("webp").toString("base64"), w: 200, h: 160, cols: 4, durations: [100, 100, 100, 100], loop: [0, 3] },
  });
  await h.advance(20);
  h.window.__atom.checkLimit();
  await h.advance(200);
  assert.equal(h.window.__atom.state.limitSleep, false);
  assert.equal(h.window.__atom.state.playing, "idle");

  // A genuine outside-transcript quota alert puts Atom to sleep
  const quotaAlert = h.createEl("div");
  quotaAlert.setAttribute("role", "alert");
  quotaAlert.textContent = "Weekly limit reached · 0% remaining";
  h.alertNodes.push(quotaAlert);
  h.window.__atom.checkLimit();
  await h.advance(300);
  assert.equal(h.window.__atom.state.limitSleep, true);
  assert.equal(h.window.__atom.state.playing, "closed");
});

test("right-click opens lazy context menu, toggles side, and opens Atom Lab to switch animated skins", async () => {
  const h = makeHarness({ skinNames: ["atom", "cyber"] });
  await h.window.__atom.__loadSkin("atom", fakeSkinPayload());
  await h.advance(30);
  assert.equal(h.window.__atom.needSkin(), null);

  // Right-click before atom_lab.js is loaded queues the menu request and asks needSkin for lab
  h.triggerHitContextMenu({ clientX: 900, clientY: 500 });
  assert.equal(h.window.__atom.state.menuOpen, true);
  assert.deepEqual(JSON.parse(JSON.stringify(h.window.__atom.needSkin())), { lab: true, previews: [] });

  // Mounting atom_lab.js immediately displays the context menu
  const labHost = h.mountLab([
    { id: "atom", name: "Atom", tagline: "Original", accent: "#38bdf8", states: 19 },
    { id: "cyber", name: "Cyber", tagline: "Neon", accent: "#22d3ee", states: 19 },
  ]);
  assert.ok(labHost);
  assert.equal(labHost.style.display, "block");
  const menuEl = labHost.shadow.querySelector(".menu");
  assert.equal(menuEl.style.display, "flex");
  assert.equal(menuEl.children.length, 4);

  // Clicking "Move to Left" updates alignment and closes the menu
  const alignBtn = menuEl.children[2];
  for (const fn of alignBtn.listeners.get("click") || []) fn({ stopPropagation() {} });
  assert.equal(h.window.__atom.state.align, "left");
  assert.equal(h.window.__atom.state.menuOpen, false);
  assert.equal(labHost.style.display, "none");

  // Re-opening menu then clicking outside closes it; Escape closes too
  h.triggerHitContextMenu({ clientX: 120, clientY: 500 });
  assert.equal(h.window.__atom.state.menuOpen, true);
  h.triggerDocEvent("pointerdown", { target: h.pane });
  assert.equal(h.window.__atom.state.menuOpen, false);

  h.triggerHitContextMenu({ clientX: 120, clientY: 500 });
  const labBtn = menuEl.children[0];
  for (const fn of labBtn.listeners.get("click") || []) fn({ stopPropagation() {} });
  assert.equal(h.window.__atom.state.menuOpen, false);
  assert.equal(h.window.__atom.state.labOpen, true);
  assert.deepEqual(JSON.parse(JSON.stringify(h.window.__atom.needSkin())), { lab: false, previews: ["cyber"] });

  // Preview load makes the second card ready & animated via Lab's shared rAF loop
  await h.window.__atom.__loadState("cyber", "idle", fakeSkinPayload().idle, true);
  assert.equal(h.window.__atom.needSkin(), null);
  const grid = labHost.shadow.querySelector(".grid");
  const cyberCard = grid.children[1];
  assert.equal(cyberCard.classList.contains("ready"), true);
  const drawsBefore = h.drawCalls.length;
  await h.advance(140);
  assert.ok(h.drawCalls.length > drawsBefore, "Lab rAF should animate card canvases");

  // Closing Lab via Escape hides #atom-lab and cancels Lab's rAF immediately
  const rafsWhileOpen = h.rafs.size;
  h.triggerDocEvent("keydown", { key: "Escape" });
  assert.equal(h.window.__atom.state.labOpen, false);
  assert.equal(labHost.style.display, "none");
  assert.equal(h.rafs.size, rafsWhileOpen - 1);

  // Re-opening Lab and clicking Cyber card equips it, closes Lab, requests sync, and starts red curtain
  h.window.__atom.openLab();
  assert.equal(h.window.__atom.state.labOpen, true);
  for (const fn of cyberCard.listeners.get("click") || []) fn({});
  assert.equal(h.window.__atom.state.skin, "cyber");
  assert.equal(h.storage.get("atom.skin"), "cyber");
  assert.equal(cyberCard.classList.contains("equipped"), true);
  assert.equal(h.window.__atom.state.labOpen, false);
  assert.equal(labHost.style.display, "none");
  assert.equal(h.window.__atom.needSkin(), "cyber");
  assert.equal(h.window.__atom.state.skinTransition, "closing");

  h.window.__atom.destroy();
  assert.equal(labHost.removed, true);
  assert.equal(h.rafs.size, 0);
});

test("skin switch plays red curtain transition (loaded, deferred-load, and fallback)", async () => {
  // 1. Loaded path with Atom Lab rich right-to-left pulling curtain mounted
  const h = makeHarness({ skinNames: ["atom", "alt", "cyber"] });
  await h.window.__atom.__loadSkin("atom", fakeSkinPayload());
  await h.window.__atom.__loadSkin("alt", fakeSkinPayload());
  await h.advance(30);
  h.mountLab([
    { id: "atom", name: "Atom", tagline: "", accent: "#38bdf8", states: 19 },
    { id: "alt", name: "Alt", tagline: "", accent: "#38bdf8", states: 19 },
    { id: "cyber", name: "Cyber", tagline: "", accent: "#22d3ee", states: 19 },
  ]);

  const width = h.window.__atom.state.widthCss;
  h.fillCalls.length = 0;
  assert.equal(h.window.__atom.setSkin("alt"), true);
  assert.equal(h.window.__atom.state.skin, "alt");
  assert.equal(h.window.__atom.state.skinTransition, "closing");

  // Early closing (~220ms) -> anchored on RIGHT half, pulling leftward
  await h.advance(220);
  assert.equal(h.window.__atom.state.skinTransition, "closing");
  const earlyXs = h.fillCalls.filter((c) => c.fillStyle === "#d41c2c").map((c) => c.x);
  assert.ok(earlyXs.length > 0, "expected crimson curtain folds during closing");
  assert.ok(Math.min(...earlyXs) > width * 0.5, "expected curtain to start on the right side");

  // Late closing (~460ms total) -> pulled across to LEFT half
  h.fillCalls.length = 0;
  await h.advance(240);
  assert.equal(h.window.__atom.state.skinTransition, "closing");
  const lateXs = h.fillCalls.filter((c) => c.fillStyle === "#d41c2c").map((c) => c.x);
  assert.ok(Math.min(...lateXs) < width * 0.35, "expected Atom to pull curtain right-to-left across stage");

  // Around 620ms total -> holding closed while changing skins + gold sparkles
  await h.advance(160);
  assert.equal(h.window.__atom.state.skinTransition, "holding");

  // Around 880ms total -> pulling open left-to-right to unveil new skin
  await h.advance(260);
  assert.equal(h.window.__atom.state.skinTransition, "opening");

  h.fillCalls.length = 0;
  await h.advance(220);
  assert.equal(h.window.__atom.state.skinTransition, "opening");
  const openXs = h.fillCalls.filter((c) => c.fillStyle === "#d41c2c").map((c) => c.x);
  assert.ok(Math.max(...openXs) > width * 0.5, "expected curtain to pull open back toward the right");

  // Around 1340ms total -> fading out brass rod & reveal sparkles
  await h.advance(240);
  assert.equal(h.window.__atom.state.skinTransition, "fading");

  // By ~1550ms -> transition completed cleanly with no stray 60fps loop
  await h.advance(220);
  assert.equal(h.window.__atom.state.skinTransition, null);

  // 2. Deferred-load path: switching to unloaded "cyber" holds curtain closed until idle sheet arrives
  assert.equal(h.window.__atom.setSkin("cyber"), true);
  await h.advance(700);
  assert.equal(h.window.__atom.state.skinTransition, "holding");
  await h.window.__atom.__loadState("cyber", "idle", fakeSkinPayload().idle, false);
  await h.advance(160);
  assert.equal(h.window.__atom.state.skinTransition, "opening");
  await h.advance(700);
  assert.equal(h.window.__atom.state.skinTransition, null);

  // 3. Compact fallback path (before atom_lab.js mounts) also renders red curtain & completes
  const h2 = makeHarness({ skinNames: ["atom", "alt"] });
  await h2.window.__atom.__loadSkin("atom", fakeSkinPayload());
  await h2.window.__atom.__loadSkin("alt", fakeSkinPayload());
  await h2.advance(30);
  h2.fillCalls.length = 0;
  assert.equal(h2.window.__atom.setSkin("alt"), true);
  assert.equal(h2.window.__atom.state.skinTransition, "closing");
  await h2.advance(240);
  assert.ok(h2.fillCalls.some((c) => c.fillStyle === "#d41c2c"), "expected compact red curtain fallback");
  await h2.advance(1400);
  assert.equal(h2.window.__atom.state.skinTransition, null);

  // Injected DEFAULT_SKIN wins over empty/stale localStorage on fresh localhost origin
  const h3 = makeHarness({ skinNames: ["atom", "base-qt"], defaultSkin: "base-qt" });
  assert.equal(h3.window.__atom.state.skin, "base-qt");
  assert.equal(h3.window.__atom.needSkin(), "base-qt");

  h.window.__atom.destroy();
  h2.window.__atom.destroy();
  h3.window.__atom.destroy();
});

test("switching skin during idle typing fidget does not get stuck in typing", async () => {
  const b64 = Buffer.from("webp").toString("base64");
  const makeThreePhaseSkin = () => ({
    idle: { webp: b64, w: 150, h: 120, cols: 10, durations: Array(10).fill(100), loop: [0, 9] },
    typing: { webp: b64, w: 150, h: 120, cols: 10, durations: Array(50).fill(100), loop: [7, 36] },
  });
  const h = makeHarness({ skinNames: ["atom", "base-qt", "cyber"] });
  await h.window.__atom.__loadSkin("atom", makeThreePhaseSkin());
  await h.window.__atom.__loadSkin("base-qt", makeThreePhaseSkin());
  await h.advance(30);
  assert.equal(h.window.__atom.state.playing, "idle");

  // Trigger idle fidget into 3-phase typing loop, then switch to preloaded base-qt
  await h.advance(7200);
  assert.equal(h.window.__atom.state.playing, "typing");
  h.window.__atom.setSkin("base-qt");
  assert.equal(h.window.__atom.state.skin, "base-qt");
  assert.equal(h.window.__atom.state.playing, "idle");
  await h.advance(2000);
  assert.equal(h.window.__atom.state.playing, "idle");

  // Trigger idle fidget again on base-qt, then switch to unloaded cyber
  await h.advance(7200);
  assert.equal(h.window.__atom.state.playing, "typing");
  h.window.__atom.setSkin("cyber");
  await h.advance(600);
  await h.window.__atom.__loadState("cyber", "idle", makeThreePhaseSkin().idle, false);
  await h.advance(1200);
  assert.equal(h.window.__atom.state.skin, "cyber");
  assert.equal(h.window.__atom.state.playing, "idle");
  h.window.__atom.destroy();
});

test("idle sheet with stand-then-sit intro enters loop and interrupts immediately on base/listening", async () => {
  const b64 = Buffer.from("webp").toString("base64");
  const h = makeHarness({ skinNames: ["atom", "chibi"], defaultSkin: "chibi" });
  await h.window.__atom.__loadSkin("chibi", {
    idle: { webp: b64, w: 150, h: 120, cols: 10, durations: Array(65).fill(100), loop: [35, 64] },
    listening: { webp: b64, w: 150, h: 120, cols: 10, durations: Array(30).fill(100), loop: [0, 29] },
    thinking: { webp: b64, w: 150, h: 120, cols: 10, durations: Array(44).fill(100), loop: [7, 36] },
  });
  await h.advance(30);
  assert.equal(h.window.__atom.state.playing, "idle");
  assert.equal(h.window.__atom.state.phase, "intro");

  // Advances smoothly past frame 35 into sitting loop without getting stuck
  await h.advance(3600);
  assert.equal(h.window.__atom.state.playing, "idle");
  assert.equal(h.window.__atom.state.phase, "loop");

  // Re-entering idle from thinking starts at standing intro, and listening interrupts intro promptly
  h.window.__atom.setBase("thinking");
  await h.advance(150);
  assert.equal(h.window.__atom.state.playing, "thinking");
  await h.advance(1250);
  h.window.__atom.setBase("idle");
  await h.advance(800);
  assert.equal(h.window.__atom.state.playing, "idle");
  assert.equal(h.window.__atom.state.phase, "intro");

  h.triggerInput();
  await h.advance(250);
  assert.equal(h.window.__atom.state.playing, "listening");
  h.window.__atom.destroy();
});

test("tiltMoodEyes handles 3/4 tilted work eyes (dx>=12, dy<=5) and skips reaction/closed sheets", async () => {
  const W = 150, H = 120;
  const capturedBuffers = [];
  const paintRect = (d, x0, x1, y0, y1, r, g, b) => {
    for (let y = y0; y <= y1; y++) {
      for (let x = x0; x <= x1; x++) {
        const o = (y * W + x) * 4;
        d[o] = r; d[o + 1] = g; d[o + 2] = b; d[o + 3] = 255;
      }
    }
  };
  const h = makeHarness({
    imageSize: { w: W, h: H },
    capturedBuffers,
    onSeedPixels: (d) => {
      paintRect(d, 45, 108, 50, 95, 20, 145, 240);
      // 3/4 tilted eye pair: dx = 78.5 - 65.5 = 13px, dy = |62 - 66| = 4px
      paintRect(d, 63, 68, 63, 69, 10, 14, 20);
      paintRect(d, 76, 81, 59, 65, 10, 14, 20);
    },
  });
  const sheetSpec = {
    webp: Buffer.from("webp").toString("base64"),
    w: W,
    h: H,
    cols: 1,
    durations: [100],
    loop: [0, 0],
  };
  await h.window.__atom.__loadSkin("atom", {
    idle: { ...sheetSpec },
    thinking: { ...sheetSpec },
    done: { ...sheetSpec },
    closed: { ...sheetSpec },
  });
  await h.advance(20);

  const px = (d, x, y) => {
    const o = (y * W + x) * 4;
    return [d[o], d[o + 1], d[o + 2]];
  };

  // Work state tilts 3/4 eyes
  h.window.__atom.setBase("thinking");
  h.window.__atom.setMood("angry");
  await h.advance(80);
  const workBuf = capturedBuffers[capturedBuffers.length - 1];
  assert.ok(px(workBuf, 68, 63)[0] > 180, "expected inner-top of left 3/4 eye to tilt angry red");
  assert.ok(px(workBuf, 76, 59)[0] > 180, "expected inner-top of right 3/4 eye to tilt angry red");

  // Closed & done reaction sheets keep custom eye pixels intact without tiltMoodEyes slicing
  h.window.__atom.setBase("closed");
  await h.advance(80);
  const closedBuf = capturedBuffers[capturedBuffers.length - 1];
  assert.ok(px(closedBuf, 68, 63)[0] < 35 && px(closedBuf, 76, 59)[0] < 35, "closed eyes must not be cut by tiltMoodEyes");

  h.window.__atom.setBase("idle");
  h.window.__atom.react("done", "d1");
  await h.advance(120);
  const doneBuf = capturedBuffers[capturedBuffers.length - 1];
  assert.ok(px(doneBuf, 68, 63)[0] < 35 && px(doneBuf, 76, 59)[0] < 35, "reaction (done) eyes must not be cut by tiltMoodEyes");
  h.window.__atom.destroy();
});

test("detects Carbon/Neon/Hydrogen/Orchestrator uiModel and swaps wardrobe via __resetSkin", async () => {
  const h = makeHarness();
  await h.window.__atom.__loadSkin("atom", fakeSkinPayload());
  await h.advance(20);

  // Attach a model-picker BUTTON matching MF_RE without needing "model" in data-testid,
  // preceded by >80 SVG/chip nodes and an unrelated "Model effort: Medium" button.
  for (let i = 0; i < 45; i++) {
    const svg = h.createEl("svg");
    svg.appendChild(h.createEl("path"));
    svg.appendChild(h.createEl("circle"));
    h.boxes[0]._bar.appendChild(svg);
  }
  const effortBtn = h.createEl("BUTTON");
  effortBtn.setAttribute("aria-label", "Model effort");
  effortBtn.textContent = "Medium";
  h.boxes[0]._bar.appendChild(effortBtn);

  const picker = h.createEl("BUTTON");
  picker.textContent = "Orchestrator";
  h.boxes[0]._bar.appendChild(picker);
  h.window.__atom.checkLimit();
  assert.equal(h.window.__atom.state.uiModel, "Orchestrator");

  for (const label of ["Carbon", "Neon", "Hydrogen"]) {
    picker.textContent = label;
    h.window.__atom.checkLimit();
    assert.equal(h.window.__atom.state.uiModel, label);
  }

  // Switching outfits on the active skin via __resetSkin closes curtain & requests fresh sprites
  h.window.__atom.__resetSkin("atom");
  assert.equal(h.window.__atom.state.skinTransition, "closing");
  assert.equal(h.window.__atom.needSkin(), "atom");

  await h.window.__atom.__loadState("atom", "idle", fakeSkinPayload().idle);
  assert.equal(h.window.__atom.needSkin(), null);
  h.window.__atom.destroy();
});

test("pixel drawCurtain renders quantized 75x60 velvet pleats, brass rod, paw, and pixel sparkles", async () => {
  const h = makeHarness({ skinNames: ["atom", "alt"] });
  let capturedApi = null;
  const origMount = h.window.__atom.__mountLab.bind(h.window.__atom);
  h.window.__atom.__mountLab = (factory) => {
    origMount((bridge) => {
      capturedApi = factory(bridge);
      return capturedApi;
    });
  };
  h.mountLab([
    { id: "atom", name: "Atom", tagline: "", accent: "#38bdf8", states: 19 },
    { id: "alt", name: "Alt", tagline: "", accent: "#38bdf8", states: 19 },
  ]);
  assert.ok(capturedApi && typeof capturedApi.drawCurtain === "function");

  const runCapture = (st) => {
    const rects = [], quads = [], arcs = [], grads = [];
    let strokes = 0;
    const ctx = {
      globalAlpha: 1, fillStyle: "", strokeStyle: "", lineWidth: 1, lineCap: "butt",
      fillRect(x, y, w, h) { rects.push({ x, y, w, h, fillStyle: ctx.fillStyle, alpha: ctx.globalAlpha }); },
      save() {}, restore() {}, translate() {}, rotate() {},
      beginPath() {}, closePath() {}, moveTo() {}, lineTo() {},
      bezierCurveTo() {},
      quadraticCurveTo(cx, cy, x, y) { quads.push({ cx, cy, x, y }); },
      arc(x, y, r) { arcs.push({ x, y, r }); },
      fill() {}, stroke() { strokes++; },
      createLinearGradient(x0, y0, x1, y1) {
        const stops = [];
        const g = { x0, y0, x1, y1, stops, addColorStop(t, c) { stops.push([t, c]); } };
        grads.push(g);
        return g;
      },
    };
    capturedApi.drawCurtain(ctx, 300, 240, st);
    return { rects, quads, arcs, grads, strokes };
  };

  // Mid-pull closing: pure fillRect quantized to U=2 (4px cells on 300x240 canvas), no vector curves/arcs/gradients
  const closing = runCapture({ edge: 72, rodA: 1, hand: true, rustle: 0, spark: 0, el: 325, adx: -10, ady: -2, open: false });
  assert.equal(closing.quads.length, 0, "expected zero vector quadratic curves");
  assert.equal(closing.arcs.length, 0, "expected zero vector circular arcs");
  assert.equal(closing.grads.length, 0, "expected zero linear gradients");
  assert.equal(closing.strokes, 0, "expected zero anti-aliased strokes");
  assert.ok(closing.rects.length >= 100, "expected rich pixel-art curtain rects");
  assert.ok(
    closing.rects.every((r) => r.x % 4 === 0 && r.y % 4 === 0 && r.w % 4 === 0 && r.h % 4 === 0 && r.w >= 4 && r.h >= 4),
    "expected all curtain rects snapped to the 75x60 (4px) pixel grid",
  );
  assert.ok(closing.rects.some((r) => r.fillStyle === "#d41c2c"), "expected crimson pleat fills");
  assert.ok(closing.rects.some((r) => r.fillStyle === "#e5b036"), "expected brass rod fills");
  assert.ok(closing.rects.some((r) => r.fillStyle === "#29a0f8"), "expected pixel blue paw");

  // Holding closed: adds crisp pixel 4-point sparkles above the rod
  const holding = runCapture({ edge: 20, rodA: 1, hand: false, rustle: 1.2, spark: 1, el: 610, adx: 0, ady: 0, open: false });
  assert.equal(holding.quads.length, 0);
  assert.ok(holding.rects.some((r) => r.fillStyle === "#ffffff" && r.y < 12 * 4), "expected pixel sparkle above rod while holding");

  h.window.__atom.destroy();
});

test("swarm controller grows main Atom, wears orchestrator & model outfits, squishes on absorb, and rolls overflow bucket", async () => {
  const h = makeHarness();
  await h.window.__atom.__loadSkin("atom", fakeSkinPayload());
  await h.window.__atom.__loadState("v2-wardrobe@orchestrator", "idle", fakeSkinPayload().idle, true);
  await h.window.__atom.__loadState("v2-wardrobe@hydrogen", "idle", fakeSkinPayload().idle, true);
  await h.advance(20);

  const baseWidth = h.window.__atom.state.widthCss;
  const swarmBox = h.mountSwarm();
  assert.ok(swarmBox, "expected #atom-swarm inside shadow root");
  const mainHost = h.docEl.children.find((c) => c.id === "atom-mascot");
  const mainCanvas = mainHost.shadow.querySelector("canvas");
  const bucketCanvas = swarmBox.children[0];

  h.window.__atom.setSwarm({
    count: 3,
    workers: [
      { id: "w1", state: "thinking", mood: null, variant: "hydrogen", err: false },
      { id: "w2", state: "typing", mood: null, variant: "neon", err: true },
      { id: "w3", state: "idle", mood: null, variant: "carbon", err: false },
    ],
  });
  await h.advance(16);

  // Immediately on spawn, mini-Atoms begin near Big Atom's center and Big Atom wears Orchestrator outfit
  const parseX = (tr) => {
    const m = /translate\((-?\d+)px/.exec(String(tr || ""));
    return m ? Number(m[1]) : null;
  };
  assert.equal(h.window.__atom.state.swarm.leadSkin, "v2-wardrobe@orchestrator");
  assert.ok(h.window.__atom.state.skinTransition !== null, "expected built-in red curtain transition when equipping orchestrator outfit");
  await h.advance(160);
  assert.ok(h.window.__atom.state.skinTransition !== null);
  assert.ok(h.fillCalls.some((c) => c.fillStyle === "#d41c2c"), "expected built-in red curtain to render");
  const startX = parseX(swarmBox.children[2].style.transform);
  assert.ok(startX !== null && startX >= 0, `expected mini-Atom to emerge from inside Big Atom (x=${startX})`);

  await h.advance(1450);
  assert.equal(h.window.__atom.state.skinTransition, null);

  const grownState = h.window.__atom.state;
  assert.ok(grownState.widthCss > baseWidth, `expected grown widthCss (${grownState.widthCss}) > ${baseWidth}`);
  assert.equal(grownState.swarm.count, 3);
  assert.equal(grownState.swarm.minis, 3);
  assert.equal(swarmBox.children.length, 5); // bucketCanvas + fxCanvas + 3 mini-Atom canvases
  assert.equal(swarmBox.style.display, "block");
  const arrivedX = parseX(swarmBox.children[2].style.transform);
  const arrivedSlot2X = parseX(swarmBox.children[4].style.transform);
  assert.ok(arrivedX < startX, `expected right-aligned mini-Atom to walk left to its slot (${arrivedX} < ${startX})`);

  // Trigger all 3 conversation directions: main->w1, w1->w2, w2->main
  const fillsBefore = h.fillCalls.length;
  h.window.__atom.setSwarm({
    count: 3,
    workers: [
      { id: "w1", state: "thinking", mood: null, variant: "hydrogen", err: false },
      { id: "w2", state: "typing", mood: null, variant: "neon", err: true },
      { id: "w3", state: "idle", mood: null, variant: "carbon", err: false },
    ],
    messages: [
      { id: "m1", from: "main", to: "w1", ts: 10 },
      { id: "m2", from: "w1", to: "w2", ts: 11 },
      { id: "m3", from: "w2", to: "main", ts: 12 },
    ],
  });
  await h.advance(450);
  assert.equal(h.window.__atom.state.swarm.chats, 3);
  assert.ok(h.fillCalls.length > fillsBefore, "expected speech bubbles and message packets to draw on fxCanvas");

  await h.advance(1200);
  assert.equal(h.window.__atom.state.swarm.chats, 0);

  // Test rolling overflow bucket when 8 workers spawn (> MAX_VISIBLE 6 -> 5 visible + +3 bucket)
  h.window.__atom.setSwarm({
    count: 8,
    workers: Array.from({ length: 8 }, (_, i) => ({ id: `ov-${i}`, state: "working", mood: null })),
    messages: [],
  });
  await h.advance(1600);
  assert.equal(h.window.__atom.state.swarm.minis, 5);
  assert.equal(h.window.__atom.state.swarm.overflow, 3);
  assert.equal(bucketCanvas.style.display, "block");
  const rotM = /rotate\((-?[\d.]+)rad\)/.exec(String(bucketCanvas.style.transform || ""));
  assert.ok(rotM && Math.abs(Number(rotM[1])) <= 0.06, `expected upright wheeled bucket glide, got ${bucketCanvas.style.transform}`);

  // Narrowing prompt bar dynamically moves more workers into the overflow bucket
  h.setBarRect({ width: 240, right: 340 });
  h.triggerResize();
  await h.advance(50);
  assert.ok(h.window.__atom.state.swarm.overflow > 3, "expected overflow count to increase on narrow bar");
  h.setBarRect({ width: 900, right: 1000 });
  h.triggerResize();
  await h.advance(50);

  // Finish all workers -> mini-Atoms & bucket return, Big Atom squishes on absorb, then shrinks & removes orchestrator outfit
  h.window.__atom.setSwarm({ count: 0, workers: [], messages: [] });
  await h.advance(250);
  assert.ok(swarmBox.children.length > 2, "expected mini-Atoms to still be walking back / handing off");

  let sawSquish = false;
  for (let step = 0; step < 45; step++) {
    await h.advance(100);
    if (String(mainCanvas.style.transform || "").includes("scale(")) {
      sawSquish = true;
    }
  }
  assert.ok(sawSquish, "expected Big Atom to squish/bounce while absorbing returning mini-Atoms");

  const doneState = h.window.__atom.state;
  assert.equal(doneState.widthCss, baseWidth);
  assert.equal(doneState.swarm.count, 0);
  assert.equal(doneState.swarm.minis, 0);
  assert.equal(doneState.swarm.overflow, 0);
  assert.equal(doneState.swarm.leadSkin, null);
  assert.equal(bucketCanvas.style.display, "none");
  assert.equal(swarmBox.children.length, 2); // bucketCanvas + fxCanvas remain hidden
  assert.equal(swarmBox.style.display, "none");

  // Worker canceled before stagger finishes is removed immediately without teleporting
  h.window.__atom.setSwarm({
    count: 2,
    workers: [
      { id: "s1", state: "thinking", mood: null },
      { id: "s2", state: "typing", mood: null },
    ],
    messages: [],
  });
  await h.advance(16);
  h.window.__atom.setSwarm({ count: 0, workers: [], messages: [] });
  await h.advance(1600);
  assert.equal(swarmBox.children.length, 2);

  h.window.__atom.destroy();
  assert.equal(swarmBox.removed, true);
});

test("per-element popover occlusion fades covered minis, bucket, and Big Atom independently and restores when closed", async () => {
  const h = makeHarness();
  await h.window.__atom.__loadSkin("atom", fakeSkinPayload());
  await h.advance(20);

  const swarmBox = h.mountSwarm();
  const mainHost = h.docEl.children.find((c) => c.id === "atom-mascot");
  const mainCanvas = mainHost.shadow.querySelector("canvas");
  const mainHit = mainHost.shadow.querySelector("#hit");
  const bucketCanvas = swarmBox.children[0];

  // Spawn 8 workers -> 5 visible minis + overflow bucket (+3), prompt bar right=1000
  h.window.__atom.setSwarm({
    count: 8,
    workers: Array.from({ length: 8 }, (_, i) => ({ id: `w${i + 1}`, state: "working", mood: null })),
    messages: [],
  });
  await h.advance(1600);

  const hostTr = /translate\((-?\d+)px,\s*(-?\d+)px\)/.exec(mainHost.style.transform);
  assert.ok(hostTr, "expected host transform");
  const hostX = Number(hostTr[1]);
  const hostY = Number(hostTr[2]);
  const miniCanvases = swarmBox.children.slice(2);
  assert.equal(miniCanvases.length, 5);

  const screenXOf = (el) => {
    const m = /translate\((-?\d+)px/.exec(String(el.style.transform || ""));
    return m ? hostX + Number(m[1]) : null;
  };
  const w1X = screenXOf(miniCanvases[0]);
  const w2X = screenXOf(miniCanvases[1]);
  const w5X = screenXOf(miniCanvases[4]);
  assert.ok(w1X !== null && w5X !== null && w5X < w1X);

  // 1) ARIA listbox popover covering only the outer-left minis (w4, w5) and bucket, leaving w1/w2 & Big Atom visible
  const listbox = h.createEl("div");
  listbox.setAttribute("role", "listbox");
  listbox.getBoundingClientRect = () => ({ left: 20, right: w2X - 8, top: hostY - 20, bottom: 680 });
  h.setPopovers([listbox]);
  h.triggerResize();
  await h.advance(140);

  const occ1 = h.window.__atom.state.swarm.occluded;
  assert.equal(occ1.main, false);
  assert.equal(occ1.bucket, true);
  assert.ok(occ1.minis.includes("w5") && !occ1.minis.includes("w1"));
  assert.equal(bucketCanvas.style.opacity, "0");
  assert.equal(miniCanvases[4].style.opacity, "0");
  assert.equal(miniCanvases[0].style.opacity, "1.000");
  assert.notEqual(mainCanvas.style.opacity, "0");
  assert.notEqual(mainHit.style.pointerEvents, "none");

  // 2) Hovering a Usage portal (no ARIA role, appended to body -> detected via elementFromPoint) covering Big Atom + w1..w2
  h.setPopovers([]);
  const usageCard = h.createEl("div");
  usageCard.style.position = "fixed";
  usageCard.getBoundingClientRect = () => ({ left: w2X - 4, right: hostX + 95, top: hostY - 10, bottom: 690 });
  const usageInner = h.createEl("span");
  usageCard.appendChild(usageInner);
  h.window.document.body.appendChild(usageCard);

  h.setElementFromPoint((px, py) => {
    const ur = usageCard.getBoundingClientRect();
    if (px >= ur.left && px <= ur.right && py >= ur.top && py <= ur.bottom) return usageInner;
    return h.boxes[0];
  });
  h.triggerDocEvent("mouseover", {});
  await h.advance(140);

  const occ2 = h.window.__atom.state.swarm.occluded;
  assert.equal(occ2.main, true, "expected Big Atom covered by Usage portal");
  assert.ok(occ2.minis.includes("w1") && occ2.minis.includes("w2"), "expected inner minis covered by Usage portal");
  assert.equal(occ2.minis.includes("w5"), false, "expected far-left uncovered mini to stay visible");
  assert.equal(mainCanvas.style.opacity, "0");
  assert.equal(mainHit.style.pointerEvents, "none");
  assert.equal(miniCanvases[0].style.opacity, "0");
  assert.equal(miniCanvases[4].style.opacity, "1.000");

  // 3) Close Usage portal -> everything restores cleanly
  usageCard.remove();
  h.setElementFromPoint(null);
  h.triggerDocEvent("mouseover", {});
  await h.advance(140);

  const occ3 = h.window.__atom.state.swarm.occluded;
  assert.equal(occ3.main, false);
  assert.equal(occ3.bucket, false);
  assert.equal(occ3.minis.length, 0);
  assert.equal(mainCanvas.style.opacity, "");
  assert.equal(mainHit.style.pointerEvents, "auto");
  assert.equal(miniCanvases[0].style.opacity, "1.000");

  h.window.__atom.destroy();
  assert.equal(swarmBox.removed, true);
});

test("bridge.refresh clamps frame on shorter lead outfit sheet without NaN freeze and keeps mood synced", async () => {
  const b64 = Buffer.from("webp").toString("base64");
  const longIdle = { webp: b64, w: 200, h: 160, cols: 8, durations: Array(65).fill(50) };
  const shortOrch = { webp: b64, w: 200, h: 160, cols: 6, durations: Array(30).fill(50) };
  const h = makeHarness();
  await h.window.__atom.__loadSkin("atom", { idle: longIdle, typing: { ...longIdle }, thinking: { ...longIdle } });
  // Advance to frame >= 40 on the 65-frame skin sheet
  await h.advance(42 * 50);
  assert.ok(h.window.__atom.state.frame >= 35, `expected frame >= 35, got ${h.window.__atom.state.frame}`);

  h.window.__atom.setMood("angry");
  h.mountSwarm();
  await h.window.__atom.__loadState("v2-wardrobe@orchestrator", "idle", shortOrch, true);
  h.window.__atom.setSwarm({ count: 1, workers: [{ id: "w1", state: "working", mood: null }], messages: [] });
  await h.advance(16);

  const s1 = h.window.__atom.state;
  assert.equal(s1.swarm.leadSkin, "v2-wardrobe@orchestrator");
  assert.ok(Number.isFinite(s1.frame) && s1.frame >= 0 && s1.frame < 30, `expected clamped frame < 30, got ${s1.frame}`);
  const f1 = s1.frame;
  await h.advance(250);
  const f2 = h.window.__atom.state.frame;
  assert.ok(Number.isFinite(f2) && f2 !== f1, `expected frame to keep advancing (${f1} -> ${f2})`);

  h.window.__atom.destroy();
});

test("unequipping orchestrator outfit plays built-in red curtain transition and hides swarmBox once minis finish", async () => {
  const h = makeHarness();
  await h.window.__atom.__loadSkin("atom", fakeSkinPayload());
  await h.window.__atom.__loadState("v2-wardrobe@orchestrator", "idle", fakeSkinPayload().idle, true);
  await h.advance(20);

  const swarmBox = h.mountSwarm();
  h.window.__atom.setSwarm({ count: 1, workers: [{ id: "w1", state: "working", mood: null }], messages: [] });
  await h.advance(1600);
  assert.equal(h.window.__atom.state.skinTransition, null);

  h.window.__atom.setSwarm({ count: 0, workers: [], messages: [] });
  let sawUnequipCurtain = false;
  for (let i = 0; i < 60; i++) {
    await h.advance(60);
    const st = h.window.__atom.state;
    if (st.swarm.minis === 0 && st.swarm.leadSkin === null && st.skinTransition !== null) {
      sawUnequipCurtain = true;
    }
  }
  assert.ok(sawUnequipCurtain, "expected built-in red curtain transition when unequipping orchestrator outfit");
  assert.equal(h.window.__atom.state.skinTransition, null);
  assert.equal(swarmBox.style.display, "none");

  h.window.__atom.destroy();
});

test("early-canceled entering mini tucks without teleporting and leaving bucket ignores fromBucketX and preserves badge", async () => {
  const h = makeHarness();
  await h.window.__atom.__loadSkin("atom", fakeSkinPayload());
  await h.advance(20);
  const swarmBox = h.mountSwarm();
  const bucketCanvas = swarmBox.children[0];
  const parseX = (tr) => {
    const m = /translate\((-?\d+)px/.exec(String(tr || ""));
    return m ? Number(m[1]) : null;
  };

  // (c) Early-canceled entering mini near Big Atom tucks back without jumping outward
  h.window.__atom.setSwarm({ count: 1, workers: [{ id: "e1", state: "working", mood: null }], messages: [] });
  await h.advance(16);
  const miniCanvas = swarmBox.children[2];
  const initialX = parseX(miniCanvas.style.transform);
  h.window.__atom.setSwarm({ count: 0, workers: [], messages: [] });
  await h.advance(32);
  if (swarmBox.children.length > 2) {
    const tuckX = parseX(miniCanvas.style.transform);
    assert.ok(tuckX >= initialX - 8, `expected right-aligned early tuck not to jump left toward hx (${tuckX} vs ${initialX})`);
  }
  await h.advance(500);
  assert.equal(swarmBox.children.length, 2);

  // (d) Leaving bucket: info.overflow is 0, badge stays visible, and new mini spawns from Big Atom rather than departing bucket
  h.window.__atom.setSwarm({
    count: 8,
    workers: Array.from({ length: 8 }, (_, i) => ({ id: `b${i}`, state: "working", mood: null })),
    messages: [],
  });
  await h.advance(1600);
  const activeBucketX = parseX(bucketCanvas.style.transform);
  assert.ok(activeBucketX < -50, `expected active bucket far left (${activeBucketX})`);

  h.window.__atom.setSwarm({
    count: 2,
    workers: [{ id: "b0", state: "working", mood: null }, { id: "b1", state: "working", mood: null }],
    messages: [],
  });
  await h.advance(32);
  assert.equal(h.window.__atom.state.swarm.overflow, 0);
  assert.equal(bucketCanvas.style.display, "block");

  h.window.__atom.setSwarm({
    count: 3,
    workers: [
      { id: "b0", state: "working", mood: null },
      { id: "b1", state: "working", mood: null },
      { id: "b-new", state: "working", mood: null },
    ],
    messages: [],
  });
  await h.advance(300);
  const newMiniCanvas = swarmBox.children[swarmBox.children.length - 1];
  const spawnX = parseX(newMiniCanvas.style.transform);
  assert.ok(spawnX !== null && spawnX >= 0, `expected new mini to emerge from Big Atom (>=0), not leaving bucket (${activeBucketX}), got ${spawnX}`);

  h.window.__atom.destroy();
});

test("occlude stays inert while host is hidden", async () => {
  const h = makeHarness();
  await h.window.__atom.__loadSkin("atom", fakeSkinPayload());
  await h.advance(20);
  h.mountSwarm();
  h.window.__atom.setSwarm({ count: 1, workers: [{ id: "o1", state: "working", mood: null }], messages: [] });
  await h.advance(800);

  // Hide host by moving bar offscreen
  h.setBarRect({ width: 0, right: 0 });
  h.triggerResize();
  const mainHost = h.docEl.children.find((c) => c.id === "atom-mascot");
  assert.equal(mainHost.style.display, "none");

  let hitCalls = 0;
  h.setElementFromPoint(() => { hitCalls++; return null; });
  h.triggerDocEvent("mouseover", {});
  h.triggerDocEvent("click", {});
  await h.advance(250);
  assert.equal(hitCalls, 0, "expected occlude() and scheduleOcc() not to probe elementFromPoint while host is hidden");

  h.window.__atom.destroy();
});

test("overflow bucket messages render on fxCanvas and narrow panes collapse cleanly into bucket", async () => {
  const h = makeHarness();
  await h.window.__atom.__loadSkin("atom", fakeSkinPayload());
  await h.advance(20);
  const swarmBox = h.mountSwarm();
  const fxCanvas = swarmBox.children[1];

  // 8 workers -> w0..w4 visible, w5..w7 in overflow bucket
  const workers8 = Array.from({ length: 8 }, (_, i) => ({ id: `w${i}`, state: "working", mood: null }));
  h.window.__atom.setSwarm({ count: 8, workers: workers8, messages: [] });
  await h.advance(1400);
  assert.equal(h.window.__atom.state.swarm.overflow, 3);

  // Main -> overflow worker w7 renders on fxCanvas
  h.window.__atom.setSwarm({
    count: 8,
    workers: workers8,
    messages: [{ id: "m-ov1", from: "main", to: "w7", ts: 1 }],
  });
  await h.advance(120);
  assert.equal(fxCanvas.style.display, "block");

  // Two overflow workers messaging each other (w6 -> w7) also renders bubble on bucket
  await h.advance(1600);
  h.window.__atom.setSwarm({
    count: 8,
    workers: workers8,
    messages: [{ id: "m-ov2", from: "w6", to: "w7", ts: 2 }],
  });
  await h.advance(120);
  assert.equal(fxCanvas.style.display, "block");

  // Narrow bar (<200px) with 3 workers collapses cleanly to 0 minis + "+3" bucket (no slot collision)
  const workers3 = workers8.slice(0, 3);
  h.window.__atom.setSwarm({ count: 3, workers: workers3, messages: [] });
  await h.advance(1200);
  h.setBarRect({ left: 100, right: 270, width: 170 });
  h.triggerResize();
  await h.advance(1200);
  assert.equal(h.window.__atom.state.swarm.minis, 0);
  assert.equal(h.window.__atom.state.swarm.overflow, 3);

  // Widening bar expands minis back out from bucket
  h.setBarRect({ left: 100, right: 1000, width: 900 });
  h.triggerResize();
  await h.advance(1200);
  assert.equal(h.window.__atom.state.swarm.minis, 3);
  assert.equal(h.window.__atom.state.swarm.overflow, 0);

  h.window.__atom.destroy();
});

test("Alt+Click side flip mirrors in-flight mini coordinates without crossing Big Atom", async () => {
  const h = makeHarness();
  await h.window.__atom.__loadSkin("atom", fakeSkinPayload());
  await h.advance(20);
  const swarmBox = h.mountSwarm();
  const parseX = (tr) => {
    const m = /translate\((-?\d+)px/.exec(String(tr || ""));
    return m ? Number(m[1]) : null;
  };

  // Right-aligned by default -> entering mini walks left (negative X)
  h.window.__atom.setSwarm({ count: 1, workers: [{ id: "f1", state: "working", mood: null }], messages: [] });
  await h.advance(300);
  const miniCanvas = swarmBox.children[2];
  const beforeX = parseX(miniCanvas.style.transform);
  assert.ok(beforeX !== null && beforeX < 25, `expected mini moving left on right-aligned bar, got ${beforeX}`);

  // Alt+Click flips align to "left" -> mini should mirror to positive side (> mainW/2) immediately
  h.triggerHitClick({ altKey: true });
  await h.advance(32);
  const afterX = parseX(miniCanvas.style.transform);
  assert.ok(afterX !== null && afterX > 40, `expected mirrored positive X on left-aligned bar, got ${afterX}`);

  // Complete entering, start leaving, then flip back to "right" mid-leave -> stays on negative side
  await h.advance(1000);
  h.window.__atom.setSwarm({ count: 0, workers: [], messages: [] });
  await h.advance(200);
  h.triggerHitClick({ altKey: true });
  await h.advance(32);
  const leaveRightX = parseX(miniCanvas.style.transform);
  assert.ok(leaveRightX !== null && leaveRightX < 30, `expected mirrored leaving X on right side, got ${leaveRightX}`);

  h.window.__atom.destroy();
});

test("manual skin switch mid-swarm overrides orchestrator lead until swarm ends, and worker mood tints independently", async () => {
  const h = makeHarness({ skinNames: ["atom", "chibi"] });
  await h.window.__atom.__loadSkin("atom", fakeSkinPayload());
  await h.window.__atom.__loadSkin("chibi", fakeSkinPayload());
  await h.window.__atom.__loadState("v2-wardrobe@orchestrator", "idle", fakeSkinPayload().idle, true);
  await h.window.__atom.__loadState("v2-wardrobe@hydrogen", "idle", fakeSkinPayload().idle, true);
  await h.window.__atom.__loadState("v2-wardrobe@neon", "idle", fakeSkinPayload().idle, true);
  await h.advance(20);
  h.mountSwarm();

  // Start swarm with angry hydrogen worker and calm neon worker
  h.window.__atom.setSwarm({
    count: 2,
    workers: [
      { id: "m1", state: "working", mood: "angry", variant: "hydrogen" },
      { id: "m2", state: "working", mood: null, variant: "neon" },
    ],
    messages: [],
  });
  await h.advance(400);
  assert.equal(h.window.__atom.state.swarm.leadSkin, "v2-wardrobe@orchestrator");
  assert.ok(h.offscreenCount.count > 0, "expected per-worker angry mood to trigger mood bitmap recolouring");

  // Manual skin switch mid-swarm releases orchestrator override immediately
  assert.equal(h.window.__atom.setSkin("chibi"), true);
  assert.equal(h.window.__atom.state.skin, "chibi");
  assert.equal(h.window.__atom.state.swarm.leadSkin, null);

  // Clearing swarm and starting a new swarm re-equips orchestrator
  h.window.__atom.setSwarm({ count: 0, workers: [], messages: [] });
  await h.advance(3500);
  h.window.__atom.setSwarm({ count: 1, workers: [{ id: "m3", state: "working", mood: null }], messages: [] });
  await h.advance(100);
  assert.equal(h.window.__atom.state.swarm.leadSkin, "v2-wardrobe@orchestrator");

  h.window.__atom.destroy();
});

test("6->7 rolls +1 bucket to scoop 6th mini into +2, and 7->6 sends +1 bucket back leaving 6th behind", async () => {
  const h = makeHarness();
  await h.window.__atom.__loadSkin("atom", fakeSkinPayload());
  await h.advance(20);
  const swarmBox = h.mountSwarm();
  const bucketCanvas = swarmBox.children[0];
  const parseX = (tr) => {
    const m = /translate\((-?\d+)px/.exec(String(tr || ""));
    return m ? Number(m[1]) : null;
  };

  const mk = (ids) => ids.map((id) => ({ id, state: "working", mood: null }));

  // Start with 6 settled minis (w0..w5), bucket hidden
  h.window.__atom.setSwarm({ count: 6, workers: mk(["w0", "w1", "w2", "w3", "w4", "w5"]), messages: [] });
  await h.advance(2000);
  assert.equal(h.window.__atom.state.swarm.minis, 6);
  assert.equal(h.window.__atom.state.swarm.overflow, 0);
  assert.equal(bucketCanvas.style.display, "none");
  const w5Canvas = swarmBox.children[swarmBox.children.length - 1];
  const w5SlotX = parseX(w5Canvas.style.transform);

  // 6 -> 7: bucket slides out with +1 & only 1 peeking blue head (#38bdf8), while w5 waits at slot 5 (zIndex 2) and boards bucket
  h.fillCalls.length = 0;
  h.window.__atom.setSwarm({ count: 7, workers: mk(["w0", "w1", "w2", "w3", "w4", "w5", "w6"]), messages: [] });
  await h.advance(80);
  assert.equal(h.window.__atom.state.swarm.minis, 5);
  assert.equal(h.window.__atom.state.swarm.overflow, 2);
  assert.equal(h.window.__atom.state.swarm.bucketDisplay, 1, "expected sliding bucket to start at +1 while 6th mini waits to board");
  assert.equal(w5Canvas.style.zIndex, "2", "expected boarding mini to render above bucket rim");
  assert.ok(h.fillCalls.some((c) => c.fillStyle === "#38bdf8"), "expected 1st peeking blue head on +1 bucket");
  assert.ok(!h.fillCalls.some((c) => c.fillStyle === "#7dd3fc"), "expected NO 2nd peeking blue head before 6th mini boards");
  assert.equal(parseX(w5Canvas.style.transform), w5SlotX, "expected 6th mini to stay at slot 5 instead of walking back to Big Atom");

  // Once bucket arrives at slot 5 and w5 hops in, bucketDisplay becomes +2 and 2nd blue head appears
  await h.advance(1600);
  h.fillCalls.length = 0;
  await h.advance(32);
  assert.equal(h.window.__atom.state.swarm.bucketDisplay, 2);
  assert.ok(h.fillCalls.some((c) => c.fillStyle === "#38bdf8") && h.fillCalls.some((c) => c.fillStyle === "#7dd3fc"), "expected 2 peeking blue heads after 6th mini boards");
  assert.equal(swarmBox.children.length, 7); // bucket + fx + 5 minis
  const bucketSlotX = parseX(bucketCanvas.style.transform);

  // 7 -> 6 (w6 finishes, w5 stays): +1 bucket slides back with ONLY 1 peeking blue head, leaving w5 behind at slot 5
  h.fillCalls.length = 0;
  h.window.__atom.setSwarm({ count: 6, workers: mk(["w0", "w1", "w2", "w3", "w4", "w5"]), messages: [] });
  await h.advance(48);
  assert.equal(h.window.__atom.state.swarm.minis, 6);
  assert.equal(h.window.__atom.state.swarm.overflow, 0);
  assert.equal(h.window.__atom.state.swarm.bucketDisplay, 1, "expected returning bucket to show +1 after leaving 6th mini behind");
  assert.ok(h.fillCalls.some((c) => c.fillStyle === "#38bdf8"), "expected 1st peeking blue head on returning +1 bucket");
  assert.ok(!h.fillCalls.some((c) => c.fillStyle === "#7dd3fc"), "expected NO 2nd peeking blue head on returning +1 bucket");
  assert.equal(bucketCanvas.style.display, "block");
  const promotedW5 = swarmBox.children[swarmBox.children.length - 1];
  assert.equal(promotedW5.style.zIndex, "2", "expected unboarding mini to render above bucket rim");
  const promotedX = parseX(promotedW5.style.transform);
  assert.ok(Math.abs(promotedX - bucketSlotX) <= 16, `expected 6th mini left behind at slot 5 (${promotedX} vs ${bucketSlotX})`);

  // After bucket rolls back to Big Atom, it hides and all 6 minis stay active
  await h.advance(1500);
  assert.equal(bucketCanvas.style.display, "none");
  assert.equal(h.window.__atom.state.swarm.bucketDisplay, 0);
  assert.equal(h.window.__atom.state.swarm.minis, 6);

  // 6 -> 7 -> 6 where a visible mini (w1) finishes instead: both w5 & w6 step out, empty bucket fades in place
  h.window.__atom.setSwarm({ count: 7, workers: mk(["w0", "w1", "w2", "w3", "w4", "w5", "w6"]), messages: [] });
  await h.advance(1800);
  assert.equal(h.window.__atom.state.swarm.bucketDisplay, 2);
  h.window.__atom.setSwarm({ count: 6, workers: mk(["w0", "w2", "w3", "w4", "w5", "w6"]), messages: [] });
  await h.advance(48);
  assert.equal(h.window.__atom.state.swarm.bucketDisplay, 0, "expected empty bucket displayCount=0 when all bucket workers step out");
  await h.advance(500);
  assert.equal(bucketCanvas.style.display, "none");

  h.window.__atom.destroy();
});

test("right-click menu size sliders resize Main Atom and Subagents live, persist, clamp, and reset", async () => {
  const h = makeHarness();
  await h.window.__atom.__loadSkin("atom", fakeSkinPayload());
  await h.advance(20);
  const swarmBox = h.mountSwarm();
  const baseWidth = h.window.__atom.state.widthCss;
  assert.equal(h.window.__atom.state.scale, 1);
  assert.equal(h.window.__atom.state.subScale, 1);

  h.window.__atom.setSwarm({
    count: 7,
    workers: ["w0", "w1", "w2", "w3", "w4", "w5", "w6"].map((id) => ({ id, state: "working", mood: null })),
    messages: [],
  });
  await h.advance(1800);
  const swarmMainWidth = h.window.__atom.state.widthCss;
  const bucketCanvas = swarmBox.children[0];
  const miniCanvas = swarmBox.children[2];
  const origMiniW = miniCanvas.width;
  const origBucketW = bucketCanvas.width;
  const origVisibleMinis = h.window.__atom.state.swarm.minis;

  // Open context menu and mount Lab
  h.triggerHitContextMenu({ clientX: 900, clientY: 500 });
  const labHost = h.mountLab([{ id: "atom", name: "Atom", tagline: "Original", accent: "#38bdf8", states: 19 }]);
  const menuEl = labHost.shadow.querySelector(".menu");
  const sizeBox = menuEl.children[3];
  const resetBtn = sizeBox.children[0].children[1];
  const mainSlider = sizeBox.children[1].children[1];
  const mainVal = sizeBox.children[1].children[0].children[1];
  const subSlider = sizeBox.children[2].children[1];
  const subVal = sizeBox.children[2].children[0].children[1];

  assert.equal(resetBtn.hidden, true);
  assert.equal(mainSlider.value, "100");
  assert.equal(mainVal.textContent, "100%");
  assert.equal(subSlider.value, "100");
  assert.equal(subVal.textContent, "100%");

  // Adjust Main slider to 150%
  mainSlider.value = "150";
  for (const fn of mainSlider.listeners.get("input") || []) fn({ stopPropagation() {} });
  assert.equal(h.window.__atom.state.scale, 1.5);
  assert.equal(h.storage.get("atom.scale"), "1.5");
  assert.equal(mainVal.textContent, "150%");
  assert.equal(resetBtn.hidden, false);
  assert.ok(h.window.__atom.state.widthCss > baseWidth, "expected Main Atom widthCss to grow");

  // Adjust Subagents slider to 180% -> resizes minis & bucket live and shrinks visible cap if needed
  subSlider.value = "180";
  for (const fn of subSlider.listeners.get("input") || []) fn({ stopPropagation() {} });
  await h.advance(32);
  assert.equal(h.window.__atom.state.subScale, 1.8);
  assert.equal(h.storage.get("atom.subScale"), "1.8");
  assert.equal(subVal.textContent, "180%");
  assert.ok(miniCanvas.width > origMiniW, "expected mini canvas to grow");
  assert.ok(bucketCanvas.width > origBucketW, "expected overflow bucket canvas to grow");
  assert.ok(h.window.__atom.state.swarm.minis <= origVisibleMinis, "expected visible cap to adjust when minis grow");

  // Reset restores (1, 1), updates storage, resizes back, and hides Reset
  for (const fn of resetBtn.listeners.get("click") || []) fn({ stopPropagation() {} });
  await h.advance(32);
  assert.equal(h.window.__atom.state.scale, 1);
  assert.equal(h.window.__atom.state.subScale, 1);
  assert.equal(h.storage.get("atom.scale"), "1");
  assert.equal(h.storage.get("atom.subScale"), "1");
  assert.equal(h.window.__atom.state.widthCss, swarmMainWidth);
  assert.equal(miniCanvas.width, origMiniW);
  assert.equal(bucketCanvas.width, origBucketW);
  assert.equal(resetBtn.hidden, true);
  h.window.__atom.destroy();

  // Reloading restores valid saved scales and clamps out-of-range / invalid values
  const h2 = makeHarness({ initialStorage: { "atom.scale": "1.35", "atom.subScale": "99" } });
  assert.equal(h2.window.__atom.state.scale, 1.35);
  assert.equal(h2.window.__atom.state.subScale, 3);
  h2.window.__atom.destroy();

  const h3 = makeHarness({ initialStorage: { "atom.scale": "0.1", "atom.subScale": "bad" } });
  assert.equal(h3.window.__atom.state.scale, 0.5);
  assert.equal(h3.window.__atom.state.subScale, 1);
  h3.window.__atom.destroy();
});

test("Main and Subagent size sliders are decoupled and Big Atom swarm animation steps smoothly when scaled", async () => {
  const h = makeHarness();
  await h.window.__atom.__loadSkin("atom", fakeSkinPayload());
  await h.advance(20);
  const swarmBox = h.mountSwarm();
  h.window.__atom.setSwarm({
    count: 7,
    workers: ["w0", "w1", "w2", "w3", "w4", "w5", "w6"].map((id) => ({ id, state: "working", mood: null })),
    messages: [],
  });
  await h.advance(1800);

  const bucketCanvas = swarmBox.children[0];
  const miniCanvas = swarmBox.children[2];
  const origMainW = h.window.__atom.state.widthCss;
  const origMiniW = miniCanvas.width;
  const origBucketW = bucketCanvas.width;

  // Scaling Main Atom up must NOT resize Subagents or overflow bucket
  h.window.__atom.setSizes(1.8, null);
  await h.advance(48);
  assert.ok(h.window.__atom.state.widthCss > origMainW, "expected Main Atom to grow");
  assert.equal(miniCanvas.width, origMiniW, "expected mini width to stay independent of Main slider");
  assert.equal(bucketCanvas.width, origBucketW, "expected bucket width to stay independent of Main slider");

  // Scaling Subagents up must NOT resize Main Atom
  const scaledMainW = h.window.__atom.state.widthCss;
  h.window.__atom.setSizes(null, 1.6);
  await h.advance(48);
  assert.equal(h.window.__atom.state.widthCss, scaledMainW, "expected Main Atom to stay independent of Subagent slider");
  assert.ok(miniCanvas.width > origMiniW, "expected mini to grow with Subagent slider");
  assert.ok(bucketCanvas.width > origBucketW, "expected bucket to grow with Subagent slider");

  // Big Atom swarm grow animation steps smoothly at 200% Main scale (multiple distinct intermediate widths)
  h.window.__atom.setSwarm({ count: 0, workers: [], messages: [] });
  await h.advance(5000);
  h.window.__atom.setSizes(2, 1);
  assert.equal(h.window.__atom.state.swarm.scale, 1);
  const idleScaledW = h.window.__atom.state.widthCss;
  h.window.__atom.setSwarm({ count: 4, workers: ["a", "b", "c", "d"].map((id) => ({ id, state: "working", mood: null })), messages: [] });
  const widths = new Set([idleScaledW]);
  for (let i = 0; i < 20; i++) {
    await h.advance(16);
    widths.add(h.window.__atom.state.widthCss);
  }
  assert.ok(widths.size >= 6, `expected smooth multi-step grow at 2x scale, saw widths: ${[...widths]}`);

  // Big Atom swarm shrink animation also steps smoothly at 200% Main scale
  await h.advance(1000);
  const grownScaledW = h.window.__atom.state.widthCss;
  h.window.__atom.setSwarm({ count: 0, workers: [], messages: [] });
  const shrinkWidths = new Set([grownScaledW]);
  for (let i = 0; i < 90; i++) {
    await h.advance(40);
    shrinkWidths.add(h.window.__atom.state.widthCss);
  }
  assert.ok(shrinkWidths.size >= 6, `expected smooth multi-step shrink at 2x scale, saw widths: ${[...shrinkWidths]}`);
  assert.equal(h.window.__atom.state.widthCss, idleScaledW, "expected shrink to return to idle 2x width");
  h.window.__atom.destroy();
});

test("pixel-art skins use nearest-neighbor while smooth skins keep smoothing across Main, Subagents, and Lab", async () => {
  const pixelSkins = ["v2", "v2-wardrobe", "mad-scientist"];
  const smoothSkins = ["atom", "base-qt", "chibi", "neon-cat"];
  const allSkins = [...smoothSkins, ...pixelSkins];
  const h = makeHarness({ skinNames: allSkins, defaultSkin: "atom" });
  for (const s of [...allSkins, "v2-wardrobe@orchestrator", "v2-wardrobe@neon"]) {
    await h.window.__atom.__loadSkin(s, fakeSkinPayload());
  }
  await h.advance(20);
  const mainCanvas = h.docEl.children.find((c) => c.id === "atom-mascot").shadow.querySelector("canvas");

  for (const s of pixelSkins) {
    h.window.__atom.setSkin(s);
    await h.advance(1500);
    assert.equal(mainCanvas._ctx.imageSmoothingEnabled, false, `expected nearest-neighbor for Main ${s}`);
  }
  for (const s of smoothSkins) {
    h.window.__atom.setSkin(s);
    await h.advance(1500);
    assert.equal(mainCanvas._ctx.imageSmoothingEnabled, true, `expected smoothing for Main ${s}`);
  }

  // Swarm: smooth Main ("atom") puts on v2-wardrobe@orchestrator -> nearest-neighbor;
  // neon variant worker -> nearest-neighbor; plain worker on "atom" -> smoothing
  const swarmBox = h.mountSwarm();
  h.window.__atom.setSkin("atom");
  await h.advance(1500);
  h.window.__atom.setSwarm({
    count: 2,
    workers: [
      { id: "w-neon", state: "working", mood: null, variant: "neon" },
      { id: "w-plain", state: "working", mood: null },
    ],
    messages: [],
  });
  await h.advance(1500);
  assert.equal(mainCanvas._ctx.imageSmoothingEnabled, false, "expected nearest-neighbor for orchestrator lead outfit");
  const miniCanvases = swarmBox.children.slice(2);
  assert.equal(miniCanvases[0]._ctx.imageSmoothingEnabled, false, "expected nearest-neighbor for v2-wardrobe@neon mini");
  assert.equal(miniCanvases[1]._ctx.imageSmoothingEnabled, true, "expected smoothing for atom mini");

  // Atom Lab preview cards match pixel-art vs smooth per card
  h.window.__atom.openLab();
  const labHost = h.mountLab(allSkins.map((id) => ({ id, name: id, tagline: "", accent: "#38bdf8", states: 19 })));
  await h.advance(32);
  const grid = labHost.shadow.querySelector(".grid");
  for (const card of grid.children) {
    const id = card.dataset.skin;
    const cv = card.children[1].children[1];
    assert.equal(
      cv._ctx.imageSmoothingEnabled,
      !pixelSkins.includes(id),
      `expected Lab card ${id} smoothing=${!pixelSkins.includes(id)}`,
    );
  }
  h.window.__atom.destroy();
});

test("fxCanvas top padding expands when Subagents are taller than Main Atom so bubbles never clip", async () => {
  const h = makeHarness();
  await h.window.__atom.__loadSkin("atom", fakeSkinPayload());
  await h.advance(20);
  const swarmBox = h.mountSwarm();
  const fxCanvas = swarmBox.children[1];

  // Normal 100%/100%: padTop stays 36px
  h.window.__atom.setSwarm({
    count: 1,
    workers: [{ id: "w0", state: "working", mood: null, err: true }],
    messages: [],
  });
  await h.advance(900);
  assert.match(fxCanvas.style.transform, /translate\(-?\d+px, -36px\)/);

  // Small Main (50%) + Tall Subagents (200%): padTop expands > 36 and all alert/chat bubble pixels stay >= 0
  h.window.__atom.setSizes(0.5, 2.0);
  h.window.__atom.setSwarm({
    count: 1,
    workers: [{ id: "w0", state: "working", mood: null, err: true }],
    messages: [{ id: "m1", from: "w0", to: "main" }],
  });
  h.fillCalls.length = 0;
  await h.advance(48);
  const m = /translate\(-?\d+px, -(\d+)px\)/.exec(fxCanvas.style.transform);
  assert.ok(m, `unexpected fxCanvas transform: ${fxCanvas.style.transform}`);
  const padTop = Number(m[1]);
  assert.ok(padTop > 36, `expected expanded padTop > 36 when minis are taller than Main, got ${padTop}`);
  assert.ok(h.fillCalls.length > 0, "expected alert/chat bubble fillRect calls on fxCanvas");
  assert.ok(h.fillCalls.every((c) => c.cy >= 0), `expected no clipped bubble pixels (cy < 0), min cy=${Math.min(...h.fillCalls.map((c) => c.cy))}`);

  // DPR = 2 + narrow prompt bar where overflow bucket is active and taller than Main
  h.window.devicePixelRatio = 2;
  h.setBarRect({ left: 100, right: 360, width: 260 });
  h.window.__atom.setSizes(0.5, 2.0);
  h.window.__atom.setSwarm({
    count: 5,
    workers: ["w0", "w1", "w2", "w3", "w4"].map((id) => ({ id, state: "working", mood: null })),
    messages: [],
  });
  await h.advance(1200);
  h.window.__atom.setSwarm({
    count: 5,
    workers: ["w0", "w1", "w2", "w3", "w4"].map((id) => ({ id, state: "working", mood: null })),
    messages: [{ id: "m-bucket", from: "w4", to: "main" }],
  });
  h.fillCalls.length = 0;
  await h.advance(500);
  const m2 = /translate\(-?\d+px, -(\d+)px\)/.exec(fxCanvas.style.transform);
  assert.ok(m2 && Number(m2[1]) > 36, `expected expanded padTop at dpr=2 with active bucket, got ${fxCanvas.style.transform}`);
  assert.ok(h.fillCalls.length > 0, "expected bucket chat/arc fillRect calls");
  assert.ok(h.fillCalls.every((c) => c.cy >= 0), `expected no clipped pixels at dpr=2 with bucket, min cy=${Math.min(...h.fillCalls.map((c) => c.cy))}`);
  h.window.__atom.destroy();
});

test("right-click menu bottom-edge flip uses actual menuEl.offsetHeight with 226 fallback", async () => {
  const h = makeHarness();
  await h.window.__atom.__loadSkin("atom", fakeSkinPayload());
  await h.advance(20);
  h.triggerHitContextMenu({ clientX: 300, clientY: 200 });
  const labHost = h.mountLab([{ id: "atom", name: "Atom", tagline: "", accent: "#38bdf8", states: 19 }]);
  const menuEl = labHost.shadow.querySelector(".menu");
  h.window.__atom.openMenu(300, 200); // close initial menu

  // Simulate real browser behavior: offsetHeight is only non-zero once display === "flex"
  let mockH = 280;
  Object.defineProperty(menuEl, "offsetHeight", {
    get() { return menuEl.style.display === "flex" ? mockH : 0; },
    configurable: true,
  });

  // With offsetHeight=280 and vh=800, py=540 would clip below (540+6+280=826 > 792) -> flips up to 540-280=260
  h.window.__atom.openMenu(300, 540);
  assert.equal(menuEl.style.display, "flex");
  assert.equal(menuEl.style.top, "260px");

  // Close and reopen at py=500 -> fits below (500+6+280=786 <= 792) -> opens down at 506px
  h.window.__atom.openMenu(300, 540); // toggle closed
  h.window.__atom.openMenu(300, 500);
  assert.equal(menuEl.style.top, "506px");

  // Fallback to 226 when offsetHeight is 0
  h.window.__atom.openMenu(300, 500); // toggle closed
  mockH = 0;
  h.window.__atom.openMenu(300, 600);
  assert.equal(menuEl.style.top, "374px");
  h.window.__atom.destroy();
});

test("injected DEFAULT_SCALE and DEFAULT_SUB_SCALE restore sizes on fresh origin while localStorage wins when present", () => {
  // Fresh origin (empty localStorage) restores injected defaults
  const h1 = makeHarness({ defaultScale: 1.65, defaultSubScale: 0.75 });
  assert.equal(h1.window.__atom.state.scale, 1.65);
  assert.equal(h1.window.__atom.state.subScale, 0.75);
  h1.window.__atom.destroy();

  // localStorage wins over injected defaults so reload within probe window keeps recent changes
  const h2 = makeHarness({
    defaultScale: 2.1,
    defaultSubScale: 1.4,
    initialStorage: { "atom.scale": "0.8", "atom.subScale": "0.9" },
  });
  assert.equal(h2.window.__atom.state.scale, 0.8);
  assert.equal(h2.window.__atom.state.subScale, 0.9);
  h2.window.__atom.destroy();

  // Null defaults fall back to localStorage
  const h3 = makeHarness({
    defaultScale: null,
    defaultSubScale: null,
    initialStorage: { "atom.scale": "1.25", "atom.subScale": "1.6" },
  });
  assert.equal(h3.window.__atom.state.scale, 1.25);
  assert.equal(h3.window.__atom.state.subScale, 1.6);
  h3.window.__atom.destroy();
});
