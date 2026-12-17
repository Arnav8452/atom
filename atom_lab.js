// Atom Lab skin selector modal and right-click context menu; lazily injected by
// atom_launch.py and mounted via window.__atom.__mountLab(factory).
(() => {
  const CATALOG = __ATOM_SKIN_CATALOG__;
  const rootApi = window.__atom;
  if (!rootApi || typeof rootApi.__mountLab !== "function") return;

  const HEX_RE = /^#[0-9a-fA-F]{3,8}$/;
  const safeAccent = (v) => (typeof v === "string" && HEX_RE.test(v.trim()) ? v.trim() : "#38bdf8");

  rootApi.__mountLab((bridge) => {
    const host = document.createElement("div");
    host.id = "atom-lab";
    host.style.display = "none";
    const shadow = host.attachShadow({ mode: "closed" });
    shadow.innerHTML = `<style>
      :host { all: initial; position: fixed; inset: 0; z-index: 2147483100; display: none;
              pointer-events: none; font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Inter, sans-serif;
              color: #e2e8f0; }
      * { box-sizing: border-box; }
      .menu { position: fixed; min-width: 210px; padding: 5px; border-radius: 11px; display: none;
              flex-direction: column; gap: 2px; pointer-events: auto;
              background: linear-gradient(180deg, rgba(20, 25, 38, 0.98), rgba(13, 17, 26, 0.98));
              border: 1px solid rgba(148, 163, 184, 0.22);
              box-shadow: 0 14px 36px rgba(0, 0, 0, 0.55), 0 0 0 1px rgba(56, 189, 248, 0.08);
              font-size: 12px; color: #e2e8f0; }
      .menu button { all: unset; box-sizing: border-box; display: flex; align-items: center;
                     justify-content: space-between; gap: 10px; padding: 7px 10px; border-radius: 7px;
                     cursor: pointer; white-space: nowrap; font-family: inherit; font-size: 12px; }
      .menu button:hover:not(:disabled) { background: rgba(56, 189, 248, 0.16); color: #f8fafc; }
      .menu button:disabled { opacity: 0.42; cursor: default; }
      .mLeft { display: flex; align-items: center; gap: 7px; }
      .mb { font-size: 10px; font-weight: 600; padding: 1px 6px; border-radius: 999px;
            background: rgba(56, 189, 248, 0.18); color: #7dd3fc; }
      .mSize { border-top: 1px solid rgba(148, 163, 184, 0.14); margin-top: 3px;
               padding: 7px 10px 4px; display: flex; flex-direction: column; gap: 6px; }
      .mSizeHdr { display: flex; align-items: center; justify-content: space-between;
                  font-size: 10px; font-weight: 600; letter-spacing: 0.04em;
                  text-transform: uppercase; color: #94a3b8; }
      .menu .mReset { padding: 1px 5px; font-size: 10px; color: #7dd3fc; border-radius: 5px;
                      text-transform: none; letter-spacing: 0; }
      .mRow { display: flex; flex-direction: column; }
      .mLbl { display: flex; justify-content: space-between; font-size: 11px; color: #cbd5e1; }
      .mVal { color: #7dd3fc; font-variant-numeric: tabular-nums; }
      .mRange { width: 100%; height: 14px; margin: 2px 0 0; accent-color: #38bdf8; cursor: pointer; }
      .backdrop { position: fixed; inset: 0; background: rgba(6, 9, 15, 0.72);
                  backdrop-filter: blur(8px); display: none; align-items: center;
                  justify-content: center; padding: 20px; pointer-events: auto; }
      .panel { width: min(640px, 100%); max-height: min(82vh, 620px); display: flex;
               flex-direction: column; border-radius: 16px;
               background: linear-gradient(180deg, rgba(20, 25, 38, 0.98), rgba(13, 17, 26, 0.98));
               border: 1px solid rgba(148, 163, 184, 0.18);
               box-shadow: 0 24px 70px rgba(0, 0, 0, 0.6), 0 0 0 1px rgba(56, 189, 248, 0.08);
               overflow: hidden; }
      .hdr { display: flex; align-items: center; justify-content: space-between; gap: 12px;
             padding: 14px 18px; border-bottom: 1px solid rgba(148, 163, 184, 0.12); }
      .titleWrap { display: flex; align-items: center; gap: 10px; min-width: 0; }
      .icon { width: 28px; height: 28px; border-radius: 8px; display: grid; place-items: center;
              background: rgba(56, 189, 248, 0.12); border: 1px solid rgba(56, 189, 248, 0.28);
              color: #38bdf8; flex: none; }
      .title { font-size: 14px; font-weight: 600; color: #f8fafc; margin: 0; line-height: 1.2; }
      .sub { font-size: 11px; color: #94a3b8; margin-top: 2px; }
      .hdrRight { display: flex; align-items: center; gap: 8px; }
      .search { width: 170px; padding: 5px 10px; border-radius: 8px; font-size: 12px;
                color: #e2e8f0; background: rgba(15, 23, 42, 0.85);
                border: 1px solid rgba(148, 163, 184, 0.22); outline: none; }
      .search:focus { border-color: rgba(56, 189, 248, 0.65); }
      .closeBtn { width: 28px; height: 28px; border-radius: 8px; border: 1px solid transparent;
                  background: transparent; color: #94a3b8; font-size: 16px; line-height: 1;
                  cursor: pointer; display: grid; place-items: center; }
      .closeBtn:hover { background: rgba(148, 163, 184, 0.14); color: #f8fafc; }
      .body { padding: 16px 18px; overflow-y: auto; flex: 1; }
      .grid { display: grid; grid-template-columns: repeat(auto-fill, minmax(150px, 1fr)); gap: 12px; }
      .card { position: relative; display: flex; flex-direction: column; align-items: center;
              text-align: center; padding: 14px 10px 12px; border-radius: 12px;
              background: rgba(255, 255, 255, 0.03);
              border: 1px solid rgba(148, 163, 184, 0.14);
              color: inherit; cursor: pointer; font-family: inherit;
              transition: transform 140ms ease, border-color 140ms ease, background 140ms ease; }
      .card:hover { transform: translateY(-2px); background: rgba(255, 255, 255, 0.06);
                    border-color: rgba(148, 163, 184, 0.34); }
      .card.equipped { border-color: var(--accent, #38bdf8);
                       background: rgba(56, 189, 248, 0.09);
                       box-shadow: 0 0 0 1px var(--accent, #38bdf8) inset; }
      .pill { position: absolute; top: 8px; right: 8px; padding: 2px 7px; border-radius: 999px;
              font-size: 10px; font-weight: 600; letter-spacing: 0.02em;
              background: rgba(56, 189, 248, 0.18); color: #7dd3fc; display: none; }
      .card.equipped .pill { display: inline-block; }
      .stage { width: 96px; height: 77px; display: flex; align-items: center; justify-content: center;
               margin: 4px 0 8px; position: relative; }
      .stage canvas { display: block; width: 96px; height: 77px; }
      .shimmer { position: absolute; inset: 12px 18px; border-radius: 999px;
                 background: rgba(148, 163, 184, 0.14); }
      .card.ready .shimmer { display: none; }
      .cname { font-size: 13px; font-weight: 600; color: #f1f5f9; }
      .ctag { font-size: 11px; color: #94a3b8; margin-top: 2px; min-height: 14px; }
      .cmeta { font-size: 10px; color: #64748b; margin-top: 6px; }
      .vpills { display: flex; flex-wrap: wrap; justify-content: center; gap: 4px; margin-top: 6px; }
      .vpill { font-size: 9px; font-weight: 600; padding: 1px 6px; border-radius: 999px;
               background: rgba(148, 163, 184, 0.14); color: #cbd5e1; text-transform: capitalize; }
      .vpill[data-v="carbon"] { background: rgba(148, 163, 184, 0.24); color: #e2e8f0; }
      .vpill[data-v="neon"] { background: rgba(255, 58, 182, 0.20); color: #67e8f9; }
      .vpill[data-v="hydrogen"] { background: rgba(94, 226, 186, 0.20); color: #99f6e4; }
      .vpill[data-v="orchestrator"] { background: rgba(248, 198, 58, 0.24); color: #fde68a; }
      .slot { display: flex; flex-direction: column; align-items: center; justify-content: center;
              text-align: center; padding: 14px 12px; border-radius: 12px; min-height: 158px;
              border: 1px dashed rgba(148, 163, 184, 0.22); color: #64748b; font-size: 12px; }
      .slotTitle { color: #94a3b8; font-weight: 600; margin-bottom: 4px; }
      .ftr { display: flex; align-items: center; justify-content: space-between; gap: 12px;
             padding: 12px 18px; border-top: 1px solid rgba(148, 163, 184, 0.12);
             background: rgba(9, 12, 20, 0.45); font-size: 11px; color: #94a3b8; }
      .doneBtn { padding: 6px 14px; border-radius: 8px; border: 1px solid rgba(56, 189, 248, 0.35);
                 background: rgba(56, 189, 248, 0.16); color: #e0f2fe; font-size: 12px;
                 font-weight: 600; cursor: pointer; }
      .doneBtn:hover { background: rgba(56, 189, 248, 0.26); }
    </style>
    <div class="menu"></div>
    <div class="backdrop">
      <div class="panel" role="dialog" aria-modal="true" aria-label="Atom Lab">
        <div class="hdr">
          <div class="titleWrap">
            <div class="icon">
              <svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round">
                <path d="M9 3h6"/><path d="M10 3v6l-5 8a2 2 0 0 0 1.7 3h10.6a2 2 0 0 0 1.7-3l-5-8V3"/>
              </svg>
            </div>
            <div>
              <div class="title">Atom Lab</div>
              <div class="sub">Pick your companion skin · hover to preview dance</div>
            </div>
          </div>
          <div class="hdrRight">
            <input class="search" type="search" placeholder="Search skins..." hidden />
            <button class="closeBtn" type="button" aria-label="Close">×</button>
          </div>
        </div>
        <div class="body"><div class="grid"></div></div>
        <div class="ftr">
          <span class="hint">Shift+click Atom anytime to cycle skins</span>
          <button class="doneBtn" type="button">Done</button>
        </div>
      </div>
    </div>`;

    const menuEl = shadow.querySelector(".menu");
    const backdrop = shadow.querySelector(".backdrop");
    const closeBtn = shadow.querySelector(".closeBtn");
    const doneBtn = shadow.querySelector(".doneBtn");
    const searchInput = shadow.querySelector(".search");
    const grid = shadow.querySelector(".grid");

    const list = (Array.isArray(CATALOG) && CATALOG.length
      ? CATALOG
      : (bridge.skinNames || []).map((id) => ({ id, name: id, tagline: "", accent: "#38bdf8", states: 0 })));

    const mkMenuBtn = (label, badgeText) => {
      const b = document.createElement("button");
      b.type = "button";
      const left = document.createElement("span");
      left.className = "mLeft";
      left.textContent = label;
      b.appendChild(left);
      if (badgeText != null) {
        const sp = document.createElement("span");
        sp.className = "mb";
        sp.textContent = badgeText;
        b.appendChild(sp);
      }
      menuEl.appendChild(b);
      return { b, left };
    };
    const mLab = mkMenuBtn("Atom Lab", String(list.length));
    const mDance = mkMenuBtn("Dance");
    const mAlign = mkMenuBtn("Move to Left");

    const sizeBox = document.createElement("div");
    sizeBox.className = "mSize";
    const sizeHdr = document.createElement("div");
    sizeHdr.className = "mSizeHdr";
    const sizeTitle = document.createElement("span");
    sizeTitle.textContent = "Size";
    const resetBtn = document.createElement("button");
    resetBtn.type = "button";
    resetBtn.className = "mReset";
    resetBtn.textContent = "Reset";
    sizeHdr.appendChild(sizeTitle);
    sizeHdr.appendChild(resetBtn);
    sizeBox.appendChild(sizeHdr);

    const mkSlider = (label, ariaLabel, isMain) => {
      const row = document.createElement("div");
      row.className = "mRow";
      const lbl = document.createElement("div");
      lbl.className = "mLbl";
      const nameSpan = document.createElement("span");
      nameSpan.textContent = label;
      const valSpan = document.createElement("span");
      valSpan.className = "mVal";
      lbl.appendChild(nameSpan);
      lbl.appendChild(valSpan);
      const input = document.createElement("input");
      input.type = "range";
      input.className = "mRange";
      input.min = "50";
      input.max = "300";
      input.step = "5";
      input.setAttribute("aria-label", ariaLabel);
      input.addEventListener("input", (e) => {
        e?.stopPropagation?.();
        const v = Number(input.value) / 100;
        bridge.setSizes?.(isMain ? v : null, isMain ? null : v);
        syncSizes();
      });
      row.appendChild(lbl);
      row.appendChild(input);
      sizeBox.appendChild(row);
      return { input, valSpan };
    };
    const sMain = mkSlider("Main", "Main Atom size", true);
    const sSub = mkSlider("Subagents", "Subagent size", false);
    menuEl.appendChild(sizeBox);

    function syncSizes() {
      const [ms, ss] = bridge.getSizes?.() || [1, 1];
      const mp = Math.round(ms * 100);
      const sp = Math.round(ss * 100);
      sMain.input.value = String(mp);
      sMain.valSpan.textContent = `${mp}%`;
      sSub.input.value = String(sp);
      sSub.valSpan.textContent = `${sp}%`;
      resetBtn.hidden = ms === 1 && ss === 1;
    }
    resetBtn.addEventListener("click", (e) => {
      e.stopPropagation();
      bridge.setSizes?.(1, 1);
      syncSizes();
    });

    if (list.length > 6 && searchInput) {
      searchInput.hidden = false;
    }

    const cards = [];
    for (const item of list) {
      const btn = document.createElement("button");
      btn.type = "button";
      btn.className = "card";
      btn.style.setProperty("--accent", safeAccent(item.accent));
      btn.dataset.skin = item.id;

      const pill = document.createElement("span");
      pill.className = "pill";
      pill.textContent = "Equipped";

      const stage = document.createElement("div");
      stage.className = "stage";
      const shimmer = document.createElement("div");
      shimmer.className = "shimmer";
      const cv = document.createElement("canvas");
      stage.appendChild(shimmer);
      stage.appendChild(cv);

      const nameEl = document.createElement("div");
      nameEl.className = "cname";
      nameEl.textContent = item.name || item.id;

      const tagEl = document.createElement("div");
      tagEl.className = "ctag";
      tagEl.textContent = item.tagline || "";

      const hasVars = Array.isArray(item.variants) && item.variants.length > 0;
      const metaEl = document.createElement("div");
      metaEl.className = "cmeta";
      metaEl.textContent = hasVars
        ? `${item.variants.length} model outfits · ${item.states || 0} states`
        : (item.states ? `${item.states} states` : "Preview");

      btn.appendChild(pill);
      btn.appendChild(stage);
      btn.appendChild(nameEl);
      btn.appendChild(tagEl);
      btn.appendChild(metaEl);
      if (hasVars) {
        const vp = document.createElement("div");
        vp.className = "vpills";
        for (const v of item.variants) {
          const sp = document.createElement("span");
          sp.className = "vpill";
          sp.dataset.v = String(v);
          sp.textContent = String(v);
          vp.appendChild(sp);
        }
        btn.appendChild(vp);
      }

      const rec = {
        id: item.id,
        label: `${item.id} ${item.name || ""} ${item.tagline || ""}`.toLowerCase(),
        el: btn,
        cv,
        ctx: cv.getContext("2d"),
        hovered: false,
        sheet: null,
        frame: 0,
        nextAt: 0,
        visible: true,
      };
      btn.addEventListener("mouseenter", () => {
        rec.hovered = true;
        syncCardSheet(rec);
      });
      btn.addEventListener("mouseleave", () => {
        rec.hovered = false;
        syncCardSheet(rec);
      });
      btn.addEventListener("click", () => {
        const changed = rec.id !== bridge.getSkin();
        bridge.selectSkin(rec.id);
        refresh();
        if (changed) close();
      });
      grid.appendChild(btn);
      cards.push(rec);
    }

    if (list.length === 1) {
      const slot = document.createElement("div");
      slot.className = "slot";
      const t = document.createElement("div");
      t.className = "slotTitle";
      t.textContent = "More skins soon";
      const d = document.createElement("div");
      d.textContent = "Drop new skin packs in assets/ and pick them right here.";
      slot.appendChild(t);
      slot.appendChild(d);
      grid.appendChild(slot);
    }

    let isOpen = false;
    let menuOpen = false;
    let destroyed = false;
    let rafId = 0;

    function syncHostDisplay() {
      host.style.display = isOpen || menuOpen ? "block" : "none";
      backdrop.style.display = isOpen ? "flex" : "none";
      menuEl.style.display = menuOpen ? "flex" : "none";
    }

    function loopBounds(s) {
      if (!s || !s.durations || !s.durations.length) return [0, 0];
      if (Array.isArray(s.loop) && s.loop.length === 2) {
        const lo = Math.max(0, Math.min(s.durations.length - 1, s.loop[0] | 0));
        const hi = Math.max(lo, Math.min(s.durations.length - 1, s.loop[1] | 0));
        return [lo, hi];
      }
      return [0, s.durations.length - 1];
    }

    function drawCard(rec) {
      const s = rec.sheet;
      if (!s || !s.bitmap || !rec.ctx) return;
      const dpr = Math.min(window.devicePixelRatio || 1, 2);
      const cw = 96;
      const ch = Math.round((cw * s.h) / s.w);
      const pw = Math.round(cw * dpr);
      const ph = Math.round(ch * dpr);
      if (rec.cv.width !== pw || rec.cv.height !== ph) {
        rec.cv.width = pw;
        rec.cv.height = ph;
        rec.cv.style.width = `${cw}px`;
        rec.cv.style.height = `${ch}px`;
      }
      rec.ctx.imageSmoothingEnabled = bridge.smoothFor ? bridge.smoothFor(rec.id) : true;
      rec.ctx.imageSmoothingQuality = "low";
      rec.ctx.clearRect(0, 0, pw, ph);
      const sx = (rec.frame % s.cols) * s.w;
      const sy = Math.floor(rec.frame / s.cols) * s.h;
      rec.ctx.drawImage(s.bitmap, sx, sy, s.w, s.h, 0, 0, pw, ph);
    }

    function syncCardSheet(rec) {
      const next = bridge.getSheet(rec.id, rec.hovered ? "dance" : "idle");
      if (next !== rec.sheet) {
        rec.sheet = next;
        rec.frame = 0;
        rec.nextAt = 0;
        if (next) {
          rec.el.classList.add("ready");
          drawCard(rec);
        } else {
          rec.el.classList.remove("ready");
        }
      }
    }

    function refresh() {
      const active = bridge.getSkin();
      for (const rec of cards) {
        if (rec.id === active) rec.el.classList.add("equipped");
        else rec.el.classList.remove("equipped");
        syncCardSheet(rec);
      }
    }

    function stopRaf() {
      if (rafId) {
        cancelAnimationFrame(rafId);
        rafId = 0;
      }
    }

    function tick(now) {
      rafId = 0;
      if (destroyed || !isOpen || document.hidden) return;
      for (const rec of cards) {
        const s = rec.sheet;
        if (!rec.visible || !s || !s.durations || !s.durations.length) continue;
        if (rec.nextAt === 0) {
          drawCard(rec);
          rec.nextAt = now + s.durations[rec.frame];
          continue;
        }
        if (now >= rec.nextAt) {
          const [lo, hi] = loopBounds(s);
          rec.frame = rec.frame >= hi ? lo : rec.frame + 1;
          if (rec.frame >= s.durations.length) rec.frame = lo;
          drawCard(rec);
          const dur = s.durations[rec.frame] || 80;
          rec.nextAt = now - rec.nextAt > 250 ? now + dur : rec.nextAt + dur;
        }
      }
      rafId = requestAnimationFrame(tick);
    }

    function startRaf() {
      if (!rafId && isOpen && !destroyed && !document.hidden) {
        rafId = requestAnimationFrame(tick);
      }
    }

    function mount() {
      if (!destroyed && !host.isConnected && document.documentElement) {
        document.documentElement.appendChild(host);
      }
    }

    function openMenu(x, y) {
      if (destroyed) return;
      mount();
      menuOpen = true;
      mDance.b.disabled = !bridge.canDance();
      mAlign.left.textContent = bridge.getAlign() === "left" ? "Move to Right" : "Move to Left";
      syncSizes();
      const vw = window.innerWidth || document.documentElement?.clientWidth || 1280;
      const vh = window.innerHeight || document.documentElement?.clientHeight || 800;
      let px = x, py = y;
      if (!(Number.isFinite(px) && Number.isFinite(py) && (px || py))) {
        const hr = bridge.host?.getBoundingClientRect?.();
        px = hr ? hr.left + hr.width * 0.5 : 16;
        py = hr ? hr.top + 8 : 16;
      }
      syncHostDisplay();
      const mh = menuEl.offsetHeight || 226;
      const left = Math.max(8, Math.min(vw - 224, Math.round(px)));
      const top = py + 6 + mh > vh - 8 ? Math.max(8, Math.round(py - mh)) : Math.max(8, Math.round(py + 6));
      menuEl.style.left = `${left}px`;
      menuEl.style.top = `${top}px`;
    }

    function closeMenu() {
      if (!menuOpen) return;
      menuOpen = false;
      syncHostDisplay();
    }

    function toggleMenu(x, y) {
      if (menuOpen) closeMenu();
      else openMenu(x, y);
    }

    function requestClose() {
      close();
      if (typeof bridge.onClose === "function") bridge.onClose();
    }

    function open() {
      if (destroyed) return;
      mount();
      menuOpen = false;
      isOpen = true;
      syncHostDisplay();
      refresh();
      startRaf();
    }

    function close() {
      isOpen = false;
      syncHostDisplay();
      stopRaf();
    }

    function onVisibility() {
      if (document.hidden) stopRaf();
      else startRaf();
    }

    function onDocPointerDown(e) {
      if (menuOpen && e && e.target !== host && e.target !== bridge.host) closeMenu();
    }

    function onDocKeyDown(e) {
      if (!e || e.key !== "Escape") return;
      if (menuOpen) closeMenu();
      else if (isOpen) requestClose();
    }

    mLab.b.addEventListener("click", (e) => { e.stopPropagation(); closeMenu(); open(); });
    mDance.b.addEventListener("click", (e) => { e.stopPropagation(); closeMenu(); bridge.dance(); });
    mAlign.b.addEventListener("click", (e) => { e.stopPropagation(); closeMenu(); bridge.toggleAlign(); });

    if (searchInput) {
      searchInput.addEventListener("input", () => {
        const q = String(searchInput.value || "").trim().toLowerCase();
        for (const rec of cards) {
          rec.visible = !q || rec.label.includes(q);
          rec.el.style.display = rec.visible ? "" : "none";
        }
      });
    }

    backdrop.addEventListener("click", (e) => {
      if (e.target === backdrop) requestClose();
    });
    closeBtn.addEventListener("click", requestClose);
    doneBtn.addEventListener("click", requestClose);
    document.addEventListener("pointerdown", onDocPointerDown, { capture: true, passive: true });
    document.addEventListener("keydown", onDocKeyDown, { capture: true, passive: true });
    document.addEventListener("visibilitychange", onVisibility);

    function drawPixelStar(ctx, px, gx, gy, size, col, alpha) {
      if (alpha <= 0.02) return;
      const prevA = ctx.globalAlpha;
      ctx.globalAlpha = prevA * alpha;
      if (size <= 0) {
        px(gx, gy, 1, 1, col);
      } else if (size === 1) {
        px(gx - 1, gy, 3, 1, col);
        px(gx, gy - 1, 1, 3, col);
      } else {
        px(gx - 2, gy, 5, 1, col);
        px(gx, gy - 2, 1, 5, col);
        px(gx - 1, gy - 1, 3, 3, col);
        px(gx, gy, 1, 1, "#ffffff");
      }
      ctx.globalAlpha = prevA;
    }

    function drawCurtain(ctx, w, h, st) {
      if (!ctx || !ctx.fillRect) return;
      // Quantize onto Atom's 75x60 coarse pixel grid (U = 2 in 150x120 sprite coords).
      const ux = w / 75, uy = h / 60;
      const px = (gx, gy, gw, gh, col) => {
        if (gw <= 0 || gh <= 0) return;
        const x0 = Math.round(gx * ux), y0 = Math.round(gy * uy);
        const x1 = Math.round((gx + gw) * ux), y1 = Math.round((gy + gh) * uy);
        if (x1 > x0 && y1 > y0) {
          ctx.fillStyle = col;
          ctx.fillRect(x0, y0, x1 - x0, y1 - y0);
        }
      };

      const rightX = 131.5;
      const rightG = 66;
      const topGY = 15;
      const botGY = 53;
      const rodGY = 13;
      const u = Math.max(0, Math.min(1, (124 - st.edge) / 104));
      const swing = Math.sin(u * Math.PI);
      const isOpen = Boolean(st.open);
      const isHold = !isOpen && st.edge <= 20.5;
      const holdDt = Math.max(0, (st.el || 0) - 540);
      const settle = isHold ? -5.0 * Math.exp(-holdDt / 95) * Math.cos(holdDt * 0.042) : 0;
      const dir = isOpen ? 1 : -1;
      const cinch = Math.max(0, 1 - u * 4.0);

      const leadAt = (t) => {
        const topOff = -dir * 2.8 * swing - 1.2 * cinch;
        const midOff = dir * 3.4 * swing + 2.8 * cinch + (isHold ? Math.sin(holdDt * 0.02 + t * 3.1) * 1.3 : 0);
        const hemOff = -dir * 10.5 * swing - 2.6 * cinch + settle;
        const a = (1 - t) * (1 - t), b = 2 * (1 - t) * t, c = t * t;
        return st.edge + a * topOff + b * midOff + c * hemOff;
      };

      ctx.save?.();
      ctx.globalAlpha = st.rodA;

      const cw = rightX - st.edge;
      if (cw > 1.2) {
        const weights = [1.18, 1.12, 1.06, 1.0, 0.94, 0.88, 0.82];
        const N = weights.length;
        const fracs = [0];
        let acc = 0;
        for (let i = 0; i < N; i++) {
          acc += weights[i] / 7.0;
          fracs.push(acc);
        }

        const seamAt = (idx, t) => {
          const f = fracs[idx];
          const lx = leadAt(t);
          const rustleWave = isHold
            ? Math.sin(holdDt * 0.018 + idx * 1.15 + t * 2.4) * (1.6 * Math.sin(f * Math.PI) * (0.35 + 0.65 * t))
            : Math.sin((st.el || 0) * 0.014 + idx * 0.9) * (0.6 * swing * Math.sin(f * Math.PI));
          return lx + (rightX - lx) * f + rustleWave;
        };

        // 1. Stepped drop-shadow & 2. Pixelated crimson velvet pleats row-by-row
        for (let gy = topGY; gy <= botGY; gy++) {
          const t = (gy - topGY) / (botGY - topGY);
          const leadG = Math.round(leadAt(t) / 2);
          px(leadG - 1, gy, 1, 1, "rgba(8, 10, 22, 0.30)");

          for (let i = 0; i < N; i++) {
            const gx0 = i === 0 ? leadG : Math.round(seamAt(i, t) / 2);
            const gx1 = i === N - 1 ? rightG : Math.round(seamAt(i + 1, t) / 2);
            const pw = gx1 - gx0;
            if (pw <= 0) continue;
            const valleyL = i === 0 ? "#5a0610" : "#6b0814";
            if (pw === 1) {
              px(gx0, gy, 1, 1, "#d41c2c");
            } else if (pw === 2) {
              px(gx0, gy, 1, 1, "#d41c2c");
              px(gx0 + 1, gy, 1, 1, "#6b0814");
            } else if (pw === 3) {
              px(gx0, gy, 1, 1, valleyL);
              px(gx0 + 1, gy, 1, 1, "#d41c2c");
              px(gx0 + 2, gy, 1, 1, "#590610");
            } else if (pw === 4) {
              px(gx0, gy, 1, 1, valleyL);
              px(gx0 + 1, gy, 1, 1, "#d41c2c");
              px(gx0 + 2, gy, 1, 1, i % 2 === 0 ? "#f23d50" : "#e32f42");
              px(gx0 + 3, gy, 1, 1, "#590610");
            } else {
              px(gx0, gy, 1, 1, valleyL);
              px(gx0 + 1, gy, 1, 1, "#b81426");
              px(gx0 + 2, gy, pw - 4, 1, "#d41c2c");
              const rib = gx0 + Math.floor(pw * 0.46);
              px(rib, gy, 1, 1, i % 2 === 0 ? "#f23d50" : "#e32f42");
              px(gx1 - 2, gy, 1, 1, "#a81122");
              px(gx1 - 1, gy, 1, 1, "#590610");
            }
          }
        }

        // 3. Scalloped pixel hem, gold bullion trim & swaying fringe
        const ringGXs = [];
        for (let i = 0; i < N; i++) {
          const tx0 = Math.round(seamAt(i, 0) / 2);
          const tx1 = i === N - 1 ? rightG : Math.round(seamAt(i + 1, 0) / 2);
          ringGXs.push(Math.round((tx0 + tx1) * 0.5));

          const bx0 = Math.round(seamAt(i, 1) / 2);
          const bx1 = i === N - 1 ? rightG : Math.round(seamAt(i + 1, 1) / 2);
          const pw = bx1 - bx0;
          if (pw <= 0) continue;
          const rustleG = isHold ? Math.round(Math.sin(holdDt * 0.022 + i * 1.3) * 0.8) : 0;
          const hemY = botGY + rustleG;
          if (pw >= 3) {
            px(bx0 + 1, hemY, pw - 2, 1, "#b81426");
            px(bx0, hemY, 1, 1, "#f9d86a");
            px(bx1 - 1, hemY, 1, 1, "#f9d86a");
            px(bx0 + 1, hemY + 1, pw - 2, 1, "#f9d86a");
            const midBx = bx0 + Math.floor(pw * 0.5);
            const fOff = Math.round(-dir * swing * 0.8 + rustleG * 0.3);
            px(midBx + fOff, hemY + 2, 1, 1, "#b57912");
          } else {
            px(bx0, hemY, pw, 1, "#f9d86a");
          }
        }

        // 4. Pixel top pelmet / valance swags with gold trim
        const topLeftG = Math.round(leadAt(0) / 2);
        const topSpanG = Math.max(1, rightG - topLeftG);
        const swagN = Math.max(1, Math.min(4, Math.round(topSpanG / 13)));
        for (let s = 0; s < swagN; s++) {
          const sx0 = topLeftG + Math.round((topSpanG * s) / swagN);
          const sx1 = topLeftG + Math.round((topSpanG * (s + 1)) / swagN);
          const sw = sx1 - sx0;
          if (sw < 2) continue;
          px(sx0, topGY, sw, 1, "#8d0d1c");
          if (sw >= 4) {
            px(sx0 + 1, topGY, sw - 2, 1, "#c9172b");
            px(sx0, topGY, 1, 1, "#f6c945");
            px(sx1 - 1, topGY, 1, 1, "#f6c945");
            px(sx0 + 1, topGY + 1, sw - 2, 1, "#f6c945");
            if (sw >= 6) {
              px(sx0 + 2, topGY + 1, sw - 4, 1, "#a81122");
              px(sx0 + 2, topGY + 2, sw - 4, 1, "#f6c945");
            }
          } else {
            px(sx0, topGY, sw, 1, "#f6c945");
          }
        }

        // 5. Stepped gold tieback cord & pixel tassel on the leading edge
        const anchorGX = Math.round(leadAt(0.48) / 2) + 1;
        const swayG = Math.round((-dir * swing * 4.2 + settle * 0.55 + (isHold ? Math.sin(holdDt * 0.026) * 1.8 : 0)) / 2);
        const bobGX = anchorGX + swayG;
        for (let gy = 33; gy <= 39; gy++) {
          const t = (gy - 33) / 6;
          const cx = anchorGX + Math.round(swayG * t * t);
          px(cx, gy, 1, 1, "#fbd968");
        }
        px(bobGX, 40, 1, 1, "#f6c945");
        px(bobGX - 1, 41, 3, 1, "#f6c945");
        px(bobGX - 1, 42, 3, 1, "#b57912");

        // 6. Pixel brass curtain rings along the rod (spaced so gathered rings stay crisp)
        let lastRingX = -99;
        for (const rx of ringGXs) {
          if (rx - lastRingX < 2) continue;
          lastRingX = rx;
          px(rx, rodGY - 1, 2, 1, "#fde07a");
          px(rx, rodGY + 1, 2, 1, "#fde07a");
        }
      }

      // 7. Pixel brass curtain rod & chamfered spherical finials
      px(8, rodGY - 1, 59, 1, "#fff2a6");
      px(8, rodGY, 59, 1, "#e5b036");
      px(8, rodGY + 1, 59, 1, "#8c5810");
      for (const fx of [6, 68]) {
        px(fx, rodGY - 2, 2, 1, "#e5b036");
        px(fx - 1, rodGY - 1, 4, 1, "#e5b036");
        px(fx - 1, rodGY - 1, 1, 1, "#fff3b0");
        px(fx, rodGY - 1, 1, 1, "#f9d86a");
        px(fx - 1, rodGY, 4, 1, "#c98b1d");
        px(fx + 2, rodGY, 1, 1, "#8c5810");
        px(fx, rodGY + 1, 2, 1, "#8c5810");
      }

      // 8. Pixel blue arm & rounded pixel paw gripping the curtain waist
      if (st.hand) {
        const gripGX = Math.round(leadAt(0.55) / 2);
        const handGY = Math.round((73.5 + (st.ady || 0) * 0.45) / 2);
        const shGX = Math.round((75 + (st.adx || 0) + 19) / 2);
        if (gripGX > shGX - 1 && gripGX - shGX <= 12) {
          const ax0 = Math.min(shGX, gripGX);
          const aw = Math.abs(gripGX - shGX) + 1;
          px(ax0, handGY - 1, aw, 1, "#0c4b85");
          px(ax0, handGY, aw, 1, "#299cf6");
          px(ax0, handGY + 1, aw, 1, "#0c4b85");
        }
        px(gripGX - 1, handGY - 2, 2, 1, "#0c4b85");
        px(gripGX - 2, handGY - 1, 1, 2, "#0c4b85");
        px(gripGX + 1, handGY - 1, 1, 2, "#0c4b85");
        px(gripGX - 1, handGY - 1, 1, 1, "#8ce8ff");
        px(gripGX, handGY - 1, 1, 1, "#29a0f8");
        px(gripGX - 1, handGY, 2, 1, "#29a0f8");
        px(gripGX - 1, handGY + 1, 2, 1, "#0c4b85");
      }

      // 9. Crisp 4-point pixel '+' / star sparkles during hold & reveal
      const p1 = Math.sin((st.el || 0) * 0.016);
      const p2 = Math.cos((st.el || 0) * 0.016);
      const sz = (v) => (v > 0.35 ? 2 : v > -0.35 ? 1 : 0);
      if (st.spark === 1) {
        drawPixelStar(ctx, px, 27, 8, sz(p1), "#fde07a", 0.96);
        drawPixelStar(ctx, px, 47, 7, sz(p2), "#ffffff", 0.92);
        drawPixelStar(ctx, px, 37, 9, sz(-p1), "#fde07a", 0.85);
      } else if (st.spark === 2) {
        drawPixelStar(ctx, px, 22, 9, 2, "#ffffff", st.rodA);
        drawPixelStar(ctx, px, 52, 8, 2, "#fde07a", st.rodA);
        drawPixelStar(ctx, px, 37, 6, 1, "#ffffff", st.rodA);
      }

      ctx.restore?.();
    }

    return {
      open,
      close,
      openMenu,
      closeMenu,
      toggleMenu,
      refresh,
      drawCurtain,
      isOpen: () => isOpen,
      isMenuOpen: () => menuOpen,
      destroy() {
        destroyed = true;
        isOpen = false;
        menuOpen = false;
        stopRaf();
        document.removeEventListener("pointerdown", onDocPointerDown, { capture: true });
        document.removeEventListener("keydown", onDocKeyDown, { capture: true });
        document.removeEventListener("visibilitychange", onVisibility);
        host.remove();
      },
    };
  });
})();
