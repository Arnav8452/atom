// Swarm / subagent companion controller; lazily injected by atom_launch.py and
// mounted via window.__atom.__mountSwarm(factory).
(() => {
  const rootApi = window.__atom;
  if (!rootApi || typeof rootApi.__mountSwarm !== "function") return;

  const WALK_IN_STAGGER_MS = 140;
  const LEAVE_STAGGER_MS = 160;
  const WALK_SPEED_PX_PER_MS = 0.13;
  const MIN_WALK_MS = 140;
  const MAX_WALK_MS = 1050;
  const REPOSITION_MS = 340;
  const HANDOFF_MS = 680;
  const TUCK_MS = 320;
  const BOARD_MS = 260;
  const ABSORB_MS = 340;
  const ABSORB_HOLD_MS = 180;
  const MSG_DURATION_MS = 1450;
  const MAX_VISIBLE = 6;
  const MINI_RATIO = 0.44;
  const GAP = 6;
  const LEAD_SKIN = "v2-wardrobe@orchestrator";

  function hashId(id) {
    let h = 2166136261;
    const s = String(id || "");
    for (let i = 0; i < s.length; i++) {
      h ^= s.charCodeAt(i);
      h = Math.imul(h, 16777619);
    }
    return (h >>> 0) / 4294967296;
  }

  function targetScaleFor(count) {
    if (!count || count <= 0) return 1;
    return Math.min(1.42, 1.16 + 0.065 * (count - 1));
  }

  function smooth01(t) {
    const c = Math.min(1, Math.max(0, t));
    return c * c * (3 - 2 * c);
  }

  function walkDuration(dist) {
    return Math.min(MAX_WALK_MS, Math.max(MIN_WALK_MS, Math.abs(dist) / WALK_SPEED_PX_PER_MS));
  }

  // Compact 3x5 pixel bitmap glyphs for "+0".."+"9" on the overflow bucket
  const DIGITS = {
    "+": [0, 2, 7, 2, 0],
    "0": [7, 5, 5, 5, 7],
    "1": [2, 6, 2, 2, 7],
    "2": [7, 1, 7, 4, 7],
    "3": [7, 1, 7, 1, 7],
    "4": [5, 5, 7, 1, 1],
    "5": [7, 4, 7, 1, 7],
    "6": [7, 4, 7, 5, 7],
    "7": [7, 1, 1, 2, 2],
    "8": [7, 5, 7, 5, 7],
    "9": [7, 5, 7, 1, 7],
  };

  rootApi.__mountSwarm((bridge) => {
    const box = document.createElement("div");
    box.id = "atom-swarm";
    box.style.position = "absolute";
    box.style.left = "0";
    box.style.top = "0";
    box.style.pointerEvents = "none";
    box.style.display = "none";
    bridge.shadow.appendChild(box);

    const bucketCanvas = document.createElement("canvas");
    bucketCanvas.style.position = "absolute";
    bucketCanvas.style.left = "0";
    bucketCanvas.style.top = "0";
    bucketCanvas.style.pointerEvents = "none";
    bucketCanvas.style.display = "none";
    bucketCanvas.style.transformOrigin = "center bottom";
    bucketCanvas.style.transition = "opacity 0.12s ease";
    bucketCanvas.style.zIndex = "1";
    box.appendChild(bucketCanvas);
    const bucketCtx = bucketCanvas.getContext("2d");

    const fxCanvas = document.createElement("canvas");
    fxCanvas.style.position = "absolute";
    fxCanvas.style.left = "0";
    fxCanvas.style.top = "0";
    fxCanvas.style.pointerEvents = "none";
    fxCanvas.style.display = "none";
    fxCanvas.style.zIndex = "2";
    box.appendChild(fxCanvas);
    const fxCtx = fxCanvas.getContext("2d");

    if (bridge.canvas) {
      bridge.canvas.style.transformOrigin = "center bottom";
    }

    let destroyed = false;
    let count = 0;
    let curScale = 1;
    let tgtScale = 1;
    let lastTickAt = 0;
    let absorbAt = 0;
    let absorbHoldUntil = 0;
    let appliedLeadSkin = null;
    let userSkinOverride = false;
    let layout = null;
    let lastInfo = null;
    let mainOccluded = false;
    let mainFade = false;
    let lastOccAt = 0;
    let occTimer = 0;
    let appliedCap = MAX_VISIBLE;
    let activePopovers = [];
    const hitEl = bridge.hit || bridge.shadow?.querySelector?.("#hit");
    const hostEl = bridge.host || null;
    const isChatEl = bridge.isChat || (() => false);
    const POP_SEL = '[role="menu"],[role="listbox"],[role="dialog"]:not([aria-modal="true"]),[data-radix-popper-content-wrapper]';
    const minis = new Map();
    let overflowIds = new Set();
    const seenMsgs = new Set();
    const chats = [];

    function subScaleOf() {
      const v = typeof bridge.subScale === "function" ? bridge.subScale() : 1;
      return Number.isFinite(v) && v > 0 ? v : 1;
    }

    function miniDims(baseW) {
      const w = Math.max(26, Math.round(baseW * MINI_RATIO * subScaleOf()));
      return [w, Math.round(w * 0.8)];
    }

    function bucketDims(baseW) {
      const w = Math.max(24, Math.round(baseW * 0.36 * subScaleOf()));
      return [w, w];
    }

    function sizeCanvas(cv, cssW, cssH, dpr) {
      const pw = Math.round(cssW * dpr);
      const ph = Math.round(cssH * dpr);
      if (cv.width !== pw || cv.height !== ph) {
        cv.width = pw;
        cv.height = ph;
        cv.style.width = `${pw / dpr}px`;
        cv.style.height = `${ph / dpr}px`;
      }
      return [pw, ph];
    }

    const bucket = {
      mode: "hidden", // "hidden" | "entering" | "active" | "leaving" | "tucking"
      count: 0,
      displayCount: 0,
      slot: 0,
      curX: null,
      bornAt: 0,
      moveFromX: null,
      moveAt: 0,
      moveMs: 0,
      leaveFromX: null,
      exitingAt: 0,
      tuckAt: 0,
      pulseAt: 0,
      rollDist: 0,
      occluded: false,
    };

    function removeMini(id, m) {
      m.canvas.remove();
      minis.delete(id);
    }

    function triggerAbsorb(now) {
      absorbAt = now;
      absorbHoldUntil = now + ABSORB_HOLD_MS;
    }

    function maxVisibleCap() {
      if (!layout) return count > MAX_VISIBLE ? Math.max(1, MAX_VISIBLE - 1) : MAX_VISIBLE;
      const [miniW] = miniDims(layout.baseW);
      const step = Math.round(miniW * 0.92);
      const maxFit = Math.floor((layout.r.width - layout.mainW - 28) / step);
      if (maxFit <= 0) return 0;
      const rawCap = Math.min(MAX_VISIBLE, maxFit);
      if (count <= rawCap) return rawCap;
      return rawCap <= 1 ? 0 : rawCap - 1;
    }

    function computeSlotX(slot, wPx) {
      if (!layout) return 0;
      const { r, align, mainW, hostX, baseW } = layout;
      const [miniW] = miniDims(baseW);
      const step = Math.round(miniW * 0.92);
      let x = align === "left"
        ? mainW + GAP + slot * step
        : -GAP - wPx - slot * step;
      if (typeof hostX === "number") {
        const minX = r.left + 8 - hostX;
        const maxX = r.right - 8 - wPx - hostX;
        x = Math.max(minX, Math.min(maxX, x));
      }
      return x;
    }

    function originXFor(wPx) {
      if (!layout) return 0;
      return Math.round((layout.mainW - wPx) * 0.5);
    }

    function handoffXFor(wPx) {
      if (!layout) return 0;
      return layout.align === "left" ? layout.mainW + GAP : -GAP - wPx;
    }

    function bucketActive() {
      return bucket.mode !== "hidden";
    }

    function shouldLead() {
      return count > 0 || minis.size > 0 || bucketActive() || Boolean(absorbAt);
    }

    function resolvedLeadSkin() {
      if (!shouldLead() || userSkinOverride) return null;
      return bridge.getSheet("idle", LEAD_SKIN) ? LEAD_SKIN : null;
    }

    function onSkin() {
      if (shouldLead()) {
        userSkinOverride = true;
        appliedLeadSkin = null;
      }
    }

    function syncLeadOutfit() {
      const want = resolvedLeadSkin();
      if (want !== appliedLeadSkin) {
        appliedLeadSkin = want;
        bridge.refresh?.(true);
      } else if (want) {
        const cur = bridge.curSheet?.();
        const exact = cur?.state ? bridge.getSheet(cur.state, want) : null;
        if (exact && cur.sheet !== exact) {
          bridge.refresh?.();
        }
      }
    }

    function syncTargetScale(now = performance.now()) {
      if (now < absorbHoldUntil) return;
      let activeOrReturning = count;
      if (activeOrReturning <= 0 && (minis.size > 0 || bucketActive())) {
        activeOrReturning = 0.5;
      }
      tgtScale = targetScaleFor(activeOrReturning);
    }

    function applySwarmState(info, isSet) {
      if (destroyed) return;
      const now = performance.now();
      const obj = info && typeof info === "object" ? info : {};
      if (isSet) lastInfo = obj;
      const workers = Array.isArray(obj.workers) ? obj.workers : [];
      const msgs = isSet && Array.isArray(obj.messages) ? obj.messages : [];
      count = typeof obj.count === "number" ? obj.count : workers.length;

      const cap = appliedCap = maxVisibleCap();
      const visibleWorkers = workers.slice(0, cap);
      const overflowWorkers = workers.slice(cap);
      const prevOverflowIds = overflowIds;
      overflowIds = new Set(overflowWorkers.filter((w) => w && w.id).map((w) => String(w.id)));
      const overflowCount = overflowWorkers.length;
      const fromBucketX = (bucket.mode === "active" || bucket.mode === "entering") && bucket.count > 0 && bucket.curX !== null ? bucket.curX : null;

      const seen = new Set();
      let promotedFromBucket = 0;
      let slot = 0;
      for (const w of visibleWorkers) {
        if (!w || !w.id) continue;
        const id = String(w.id);
        seen.add(id);
        let m = minis.get(id);
        if (!m) {
          const fromBucket = fromBucketX !== null && prevOverflowIds.has(id);
          if (fromBucket) promotedFromBucket++;
          const spawnX = fromBucket ? fromBucketX : null;
          const canvas = document.createElement("canvas");
          canvas.style.position = "absolute";
          canvas.style.left = "0";
          canvas.style.top = "0";
          canvas.style.pointerEvents = "none";
          canvas.style.transformOrigin = "center bottom";
          canvas.style.transition = "opacity 0.12s ease";
          box.appendChild(canvas);
          m = {
            id,
            state: String(w.state || "working"),
            mood: w.mood || null,
            variant: w.variant ? String(w.variant) : null,
            err: Boolean(w.err),
            slot,
            phaseMode: "entering", // "entering" | "working" | "boarding" | "leaving" | "handoff" | "tucking"
            bornAt: spawnX !== null ? now : now + slot * WALK_IN_STAGGER_MS,
            fromBucket,
            moveFromX: spawnX,
            moveAt: 0,
            moveMs: 0,
            curX: spawnX,
            leaveAt: 0,
            exitingAt: 0,
            leaveFromX: null,
            handoffAt: 0,
            tuckAt: 0,
            boardStartAt: 0,
            boardFromX: null,
            phase: hashId(id) * Math.PI * 2,
            walkDist: 0,
            frame: 0,
            nextAt: now,
            occluded: false,
            canvas,
            ctx: canvas.getContext("2d"),
          };
          minis.set(id, m);
        } else {
          if (m.phaseMode === "leaving" || m.phaseMode === "handoff" || m.phaseMode === "tucking" || m.phaseMode === "boarding") {
            m.phaseMode = "entering";
            m.exitingAt = 0;
            m.leaveAt = 0;
            m.handoffAt = 0;
            m.tuckAt = 0;
            m.boardStartAt = 0;
            m.boardFromX = null;
            m.fromBucket = false;
            m.bornAt = now;
            m.moveFromX = m.curX;
            m.moveAt = 0;
            m.moveMs = 0;
            m.leaveFromX = null;
          } else if (m.slot !== slot && m.phaseMode === "working" && m.curX !== null) {
            m.moveFromX = m.curX;
            m.moveAt = now;
            m.moveMs = REPOSITION_MS;
          }
          m.state = String(w.state || m.state || "working");
          m.mood = w.mood || null;
          m.variant = w.variant ? String(w.variant) : null;
          m.err = Boolean(w.err);
          m.slot = slot;
        }
        slot++;
      }

      let leaveIdx = 0;
      const miniWEst = layout ? miniDims(layout.baseW)[0] : 32;
      for (const [id, m] of minis) {
        if (seen.has(id)) continue;
        if (overflowIds.has(id)) {
          if (m.phaseMode !== "boarding") {
            if (m.curX === null && now < m.bornAt) {
              removeMini(id, m);
            } else {
              m.phaseMode = "boarding";
              m.boardStartAt = 0;
              m.boardFromX = m.curX;
              m.exitingAt = 0;
              m.leaveAt = 0;
              m.handoffAt = 0;
              m.tuckAt = 0;
            }
          }
          continue;
        }
        if (m.phaseMode !== "leaving" && m.phaseMode !== "handoff" && m.phaseMode !== "tucking") {
          if (m.curX === null && now < m.bornAt) {
            removeMini(id, m);
          } else if (m.phaseMode === "entering" && layout && Math.abs((m.curX ?? 0) - originXFor(miniWEst)) < 8) {
            m.phaseMode = "tucking";
            m.tuckAt = now;
            m.leaveFromX = m.curX !== null ? m.curX : originXFor(miniWEst);
          } else {
            m.phaseMode = "leaving";
            m.leaveAt = now + leaveIdx * LEAVE_STAGGER_MS;
            m.exitingAt = m.leaveAt;
            m.leaveFromX = m.curX;
            m.boardStartAt = 0;
            m.boardFromX = null;
            leaveIdx++;
          }
        }
      }

      let boardingCount = 0;
      for (const [, m] of minis) {
        if (m.phaseMode === "boarding") boardingCount++;
      }

      // Update rolling overflow bucket
      if (overflowCount > 0) {
        const nextSlot = visibleWorkers.length;
        const targetDisplay = Math.max(0, overflowCount - boardingCount);
        if (bucket.mode === "hidden") {
          bucket.mode = "entering";
          bucket.bornAt = boardingCount > 0 ? now : now + Math.min(3, nextSlot) * WALK_IN_STAGGER_MS;
          bucket.curX = null;
          bucket.moveFromX = null;
          bucket.rollDist = 0;
          bucket.displayCount = targetDisplay;
        } else if (bucket.mode === "leaving" || bucket.mode === "tucking") {
          bucket.mode = "entering";
          bucket.bornAt = now;
          bucket.moveFromX = bucket.curX;
          bucket.moveAt = 0;
          bucket.moveMs = 0;
          bucket.leaveFromX = null;
          bucket.displayCount = targetDisplay;
        } else {
          if (bucket.slot !== nextSlot && bucket.mode === "active" && bucket.curX !== null) {
            bucket.moveFromX = bucket.curX;
            bucket.moveAt = now;
            bucket.moveMs = REPOSITION_MS;
          }
          bucket.displayCount = Math.max(targetDisplay, Math.min(overflowCount, bucket.displayCount));
        }
        if (bucket.count !== overflowCount) bucket.pulseAt = now;
        bucket.count = overflowCount;
        bucket.slot = nextSlot;
      } else if (bucketActive() && bucket.mode !== "leaving" && bucket.mode !== "tucking") {
        const remaining = Math.max(0, (bucket.displayCount || bucket.count) - promotedFromBucket);
        if (bucket.curX === null && now < bucket.bornAt) {
          bucket.mode = "hidden";
          bucket.displayCount = 0;
          bucketCanvas.style.display = "none";
        } else if (remaining <= 0) {
          bucket.mode = "tucking";
          bucket.tuckAt = now;
          bucket.displayCount = 0;
        } else {
          bucket.mode = "leaving";
          bucket.exitingAt = now;
          bucket.leaveFromX = bucket.curX;
          if (remaining !== bucket.displayCount) bucket.pulseAt = now;
          bucket.displayCount = remaining;
        }
        bucket.count = 0;
      }

      for (const msg of msgs) {
        if (!msg || !msg.id || !msg.from || !msg.to) continue;
        const mid = String(msg.id);
        if (seenMsgs.has(mid)) continue;
        seenMsgs.add(mid);
        if (seenMsgs.size > 64) {
          const first = seenMsgs.values().next().value;
          seenMsgs.delete(first);
        }
        const fromId = String(msg.from);
        const toId = String(msg.to);
        if (overflowIds.has(fromId) || overflowIds.has(toId)) bucket.pulseAt = now;
        chats.push({
          id: mid,
          from: fromId,
          to: toId,
          startedAt: now,
          dur: MSG_DURATION_MS,
          kind: fromId !== "main" && toId !== "main" ? "peer" : (fromId === "main" ? "down" : "up"),
        });
      }

      if (!shouldLead()) userSkinOverride = false;
      syncLeadOutfit();
      syncTargetScale(now);
      if (isSet) {
        bridge.place();
        bridge.scheduleTick();
      }
    }

    function setMainFade(occ) {
      const f = Boolean(occ);
      if (f === mainFade) return;
      mainFade = f;
      if (bridge.canvas) {
        bridge.canvas.style.opacity = f ? "0" : "";
        if (!bridge.canvas.style.transition) bridge.canvas.style.transition = "opacity 0.12s ease";
      }
      if (hitEl) hitEl.style.pointerEvents = f ? "none" : "auto";
    }

    function popRectOf(el, promptBox, vw, vh) {
      if (!el || el === hostEl || el === promptBox || el.contains?.(promptBox)) return null;
      const cs = typeof getComputedStyle === "function" ? getComputedStyle(el) : el.style;
      if ((cs?.display ?? el.style?.display) === "none" || (cs?.visibility ?? el.style?.visibility) === "hidden" || (cs?.opacity ?? el.style?.opacity) === "0") return null;
      const rr = el.getBoundingClientRect?.();
      if (!rr) return null;
      const w = rr.width ?? (rr.right - rr.left);
      const h = rr.height ?? (rr.bottom - rr.top);
      if (w < 32 || h < 22 || (w >= vw * 0.88 && h >= vh * 0.78)) return null;
      return { left: rr.left, top: rr.top, right: rr.right, bottom: rr.bottom };
    }

    function collectPopovers(promptBox) {
      const vw = window.innerWidth || document.documentElement?.clientWidth || 0;
      const vh = window.innerHeight || document.documentElement?.clientHeight || 0;
      const out = [];
      try {
        for (const el of document.querySelectorAll?.(POP_SEL) || []) {
          const r = popRectOf(el, promptBox, vw, vh);
          if (r) out.push(r);
        }
      } catch {}
      return out;
    }

    function rectOccluded(rx, ry, rw, rh, promptBox, pops) {
      for (const p of pops) {
        if (p.left < rx + rw && p.right > rx && p.top < ry + rh && p.bottom > ry) return true;
      }
      if (typeof document.elementFromPoint !== "function") return false;
      const vw = window.innerWidth || document.documentElement?.clientWidth || 0;
      const vh = window.innerHeight || document.documentElement?.clientHeight || 0;
      let appRoot = promptBox;
      while (appRoot && appRoot.parentElement && appRoot.parentElement !== document.body) {
        appRoot = appRoot.parentElement;
      }
      if (!appRoot || appRoot.parentElement !== document.body) appRoot = null;
      const prevPe = hitEl ? hitEl.style.pointerEvents : "";
      if (hitEl) hitEl.style.pointerEvents = "none";
      try {
        for (const [fx, fy] of [[0.5, 0.5], [0.22, 0.6], [0.78, 0.6]]) {
          const px = rx + rw * fx;
          const py = ry + rh * fy;
          if (px < 0 || py < 0 || (vw && px >= vw) || (vh && py >= vh)) continue;
          const el = document.elementFromPoint(px, py);
          if (!el) continue;
          const inApp = Boolean(appRoot && (appRoot === el || appRoot.contains?.(el)));
          let best = null;
          for (let c = el; c && c !== document.body && c !== document.documentElement && c !== appRoot && c !== promptBox; c = c.parentElement) {
            if (c === hostEl || (promptBox && c.contains?.(promptBox)) || (inApp && isChatEl(c))) break;
            const pr = popRectOf(c, promptBox, vw, vh);
            if (!pr) continue;
            const role = c.getAttribute?.("role") || "";
            const hasRole = role === "menu" || role === "listbox" || role === "dialog" || c.getAttribute?.("data-radix-popper-content-wrapper") != null;
            const cs = typeof getComputedStyle === "function" ? getComputedStyle(c) : c.style;
            const pos = cs?.position || c.style?.position;
            if (!hasRole && pos !== "fixed" && pos !== "absolute" && inApp) continue;
            if (
              !hasRole &&
              typeof cs?.backgroundColor === "string" &&
              (cs.backgroundColor === "rgba(0, 0, 0, 0)" || cs.backgroundColor === "transparent") &&
              (!cs.boxShadow || cs.boxShadow === "none") &&
              !(parseFloat(cs.borderTopWidth) > 0)
            ) {
              continue;
            }
            best = pr;
          }
          if (best) {
            pops.push(best);
            return true;
          }
        }
      } finally {
        if (hitEl) hitEl.style.pointerEvents = prevPe;
      }
      return false;
    }

    function occlude(now = performance.now()) {
      lastOccAt = now;
      if (!layout || hostEl?.style.display === "none") return;
      const { mainW, mainH, baseW, hostX, box: promptBox } = layout;
      const hostY = typeof layout.hostY === "number"
        ? layout.hostY
        : Math.max(0, Math.round((layout.topAnchor ?? layout.r.top) - mainH * 0.985));
      const pops = collectPopovers(promptBox);
      activePopovers = pops;

      mainOccluded = typeof hostX === "number"
        ? rectOccluded(hostX + mainW * 0.16, hostY + mainH * 0.16, mainW * 0.68, mainH * 0.78, promptBox, pops)
        : false;
      setMainFade(mainOccluded);

      const dpr = Math.min(window.devicePixelRatio || 1, 2);
      const [miniW, defMiniH] = miniDims(baseW);
      for (const [, m] of minis) {
        const mx = m.curX !== null
          ? m.curX
          : (m.phaseMode === "entering" ? originXFor(miniW) : computeSlotX(m.slot, miniW));
        const effH = m.canvas.height ? Math.round(m.canvas.height / dpr) : defMiniH;
        m.occluded = typeof hostX === "number"
          ? rectOccluded(hostX + mx + miniW * 0.14, hostY + mainH - effH + effH * 0.12, miniW * 0.72, effH * 0.84, promptBox, pops)
          : false;
      }

      if (bucketActive() && typeof hostX === "number") {
        const [bW, bH] = bucketDims(baseW);
        const bx = bucket.curX !== null ? bucket.curX : computeSlotX(bucket.slot, bW);
        bucket.occluded = rectOccluded(hostX + bx, hostY + mainH - bH, bW, bH, promptBox, pops);
      } else {
        bucket.occluded = false;
      }
    }

    function scheduleOcc() {
      if (destroyed || occTimer || !layout || hostEl?.style.display === "none") return;
      occTimer = setTimeout(() => {
        occTimer = 0;
        if (destroyed || !layout || hostEl?.style.display === "none") return;
        occlude(performance.now());
        if (hostEl?.style.display !== "none" && (minis.size > 0 || bucketActive())) {
          bridge.scheduleTick?.();
        }
      }, 100);
    }

    const bodyObserver = typeof MutationObserver === "function" && document.body
      ? new MutationObserver(() => scheduleOcc())
      : null;
    if (bodyObserver) {
      try { bodyObserver.observe(document.body, { childList: true }); } catch {}
    }
    document.addEventListener?.("mouseover", scheduleOcc, { capture: true, passive: true });
    document.addEventListener?.("click", scheduleOcc, { capture: true, passive: true });

    function set(info) {
      applySwarmState(info, true);
      if (layout) occlude(performance.now());
    }

    function place(r, topAnchor, align, mainW, mainH, baseW, hostX, hostY, promptBox, skipOcc) {
      const prevAlign = layout?.align;
      layout = { r, topAnchor, align, mainW, mainH, baseW, hostX, hostY, box: promptBox || bridge.boxOf?.() || null };
      if (prevAlign && prevAlign !== align) {
        const [miniW] = miniDims(baseW);
        const [bW] = bucketDims(baseW);
        const mirror = (x, w) => (x === null ? null : 2 * originXFor(w) - x);
        for (const [, m] of minis) {
          m.curX = mirror(m.curX, miniW);
          m.moveFromX = mirror(m.moveFromX, miniW);
          m.leaveFromX = mirror(m.leaveFromX, miniW);
          m.boardFromX = mirror(m.boardFromX, miniW);
        }
        bucket.curX = mirror(bucket.curX, bW);
        bucket.moveFromX = mirror(bucket.moveFromX, bW);
        bucket.leaveFromX = mirror(bucket.leaveFromX, bW);
      }
      if (lastInfo && maxVisibleCap() !== appliedCap) {
        applySwarmState(lastInfo, false);
      }
      if (!skipOcc) occlude(performance.now());
      if (!minis.size && !bucketActive() && !chats.length) {
        box.style.display = "none";
        return;
      }
      box.style.display = "block";
    }

    function hide() {
      lastTickAt = 0;
      if (occTimer) { clearTimeout(occTimer); occTimer = 0; }
      mainOccluded = false;
      bucket.occluded = false;
      activePopovers = [];
      setMainFade(false);
      box.style.display = "none";
      fxCanvas.style.display = "none";
      bucketCanvas.style.display = "none";
      if (bridge.canvas) bridge.canvas.style.transform = "";
    }

    function advanceMini(m, s, now) {
      const durs = s.durations || [40];
      const [lo, hi] = bridge.loopRange(s);
      if (m.frame >= durs.length || m.frame < lo || m.frame > hi) {
        m.frame = lo;
      }
      if (now >= m.nextAt) {
        const ms = Math.max(24, (durs[m.frame] || 40) * 1.15);
        m.frame = m.frame >= hi ? lo : m.frame + 1;
        m.nextAt = now + ms;
      }
    }

    function chatRoleFor(id, now) {
      for (let i = chats.length - 1; i >= 0; i--) {
        const ch = chats[i];
        if (now - ch.startedAt >= ch.dur) continue;
        if (ch.from === id || ch.to === id) {
          return { chat: ch, otherId: ch.from === id ? ch.to : ch.from, isSender: ch.from === id };
        }
      }
      return null;
    }

    function endpointCenter(id, miniW, miniH) {
      if (!layout) return null;
      if (id === "main") {
        return { x: layout.mainW * 0.5, topY: Math.round(layout.mainH * 0.14), midY: Math.round(layout.mainH * 0.45) };
      }
      const m = minis.get(id);
      if (m && m.curX !== null) {
        return {
          x: m.curX + miniW * 0.5,
          topY: Math.round(layout.mainH - miniH + miniH * 0.12),
          midY: Math.round(layout.mainH - miniH * 0.45),
        };
      }
      if (overflowIds.has(id) && bucketActive() && bucket.curX !== null) {
        const [bW, bH] = bucketDims(layout.baseW);
        return {
          x: bucket.curX + bW * 0.5,
          topY: Math.round(layout.mainH - bH + bH * 0.12),
          midY: Math.round(layout.mainH - bH * 0.45),
          isBucket: true,
        };
      }
      return null;
    }

    function drawWalkingFrame(m, s, pw, ph, walkDir, walkPhase, now, effMood) {
      const c = m.ctx;
      const sx = (m.frame % s.cols) * s.w;
      const sy = Math.floor(m.frame / s.cols) * s.h;
      const tilt = walkDir * 0.08 + Math.sin(walkPhase) * 0.07;
      const squash = Math.cos(walkPhase * 2) * 0.045;
      const scX = (1 + squash) * walkDir;
      const scY = 1 - squash;

      if (c.save) c.save();
      if (c.translate) c.translate(pw * 0.5, ph);
      if (c.rotate) c.rotate(tilt);
      if (typeof c.scale === "function") c.scale(scX, scY);
      if (c.translate) c.translate(-pw * 0.5, -ph);

      const splitRatio = 0.80;
      const srcTopH = Math.round(s.h * splitRatio);
      const srcLegH = s.h - srcTopH;
      const dstTopH = Math.round(ph * splitRatio);
      const dstLegH = ph - dstTopH;
      const halfSrcW = s.w >> 1;
      const halfDstW = pw * 0.5;
      const liftAmp = Math.max(1.5, ph * 0.07);
      const strideAmp = Math.max(1, pw * 0.045);
      const leftSin = Math.sin(walkPhase);
      const rightSin = -leftSin;
      const leftLift = Math.max(0, leftSin) * liftAmp;
      const rightLift = Math.max(0, rightSin) * liftAmp;
      const leftDx = leftSin * strideAmp;
      const rightDx = rightSin * strideAmp;

      c.globalAlpha = 1;
      const bmp = (effMood && s._moodSrc === s.bitmap && s._mood?.[effMood]) || s.bitmap;
      if (bmp && srcLegH > 0) {
        c.drawImage(bmp, sx, sy, s.w, srcTopH, 0, 0, pw, dstTopH + 0.5);
        c.drawImage(bmp, sx, sy + srcTopH, halfSrcW, srcLegH, leftDx, dstTopH - leftLift, halfDstW, dstLegH);
        c.drawImage(bmp, sx + halfSrcW, sy + srcTopH, s.w - halfSrcW, srcLegH, halfDstW + rightDx, dstTopH - rightLift, pw - halfDstW, dstLegH);
      } else {
        bridge.drawSheet(s, m.frame, pw, ph, 1, now, c, effMood);
      }
      if (c.restore) c.restore();
    }

    function drawFacingFrame(m, s, pw, ph, dir, nod, now, effMood) {
      const c = m.ctx;
      if (c.save) c.save();
      if (c.translate) c.translate(pw * 0.5, ph);
      if (c.rotate) c.rotate(nod);
      if (typeof c.scale === "function") c.scale(dir, 1);
      if (c.translate) c.translate(-pw * 0.5, -ph);
      bridge.drawSheet(s, m.frame, pw, ph, 1, now, c, effMood);
      if (c.restore) c.restore();
    }

    function drawPixelBubble(c, bx, by, px, glyph, accent, alpha, now) {
      if (alpha <= 0.02) return;
      const bw = 18 * px, bh = 11 * px;
      const x = Math.round(bx - bw * 0.5);
      const y = Math.round(by - bh);
      c.globalAlpha = alpha;
      c.fillStyle = "#0f172a";
      c.fillRect(x + px, y, bw - 2 * px, bh);
      c.fillRect(x, y + px, bw, bh - 2 * px);
      c.fillStyle = "#f8fafc";
      c.fillRect(x + px, y + px, bw - 2 * px, bh - 2 * px);
      c.fillStyle = "#0f172a";
      c.fillRect(Math.round(bx - 2 * px), y + bh, 4 * px, px);
      c.fillRect(Math.round(bx - px), y + bh + px, 2 * px, px);
      c.fillStyle = "#f8fafc";
      c.fillRect(Math.round(bx - px), y + bh, 2 * px, px);

      if (glyph === "check") {
        c.fillStyle = accent;
        c.fillRect(x + 5 * px, y + 6 * px, 2 * px, 2 * px);
        c.fillRect(x + 7 * px, y + 7 * px, 2 * px, 2 * px);
        c.fillRect(x + 9 * px, y + 5 * px, 2 * px, 2 * px);
        c.fillRect(x + 11 * px, y + 3 * px, 2 * px, 2 * px);
      } else if (glyph === "alert") {
        c.fillStyle = accent;
        c.fillRect(x + 8 * px, y + 2 * px, 2 * px, 4 * px);
        c.fillRect(x + 8 * px, y + 7 * px, 2 * px, 2 * px);
      } else {
        const activeDot = Math.floor(now / 180) % 3;
        for (let i = 0; i < 3; i++) {
          c.fillStyle = i === activeDot ? accent : "#64748b";
          const dy = i === activeDot ? -px : 0;
          c.fillRect(x + (4 + i * 4) * px, y + 4 * px + dy, 2 * px, 2 * px);
        }
      }
    }

    function drawPacketArc(c, p0, p1, t, px, color) {
      const ease = smooth01(t);
      const arcH = Math.min(34 * px, Math.max(16 * px, Math.abs(p1.x - p0.x) * 0.28));
      for (let k = 0; k < 3; k++) {
        const tk = Math.max(0, ease - k * 0.08);
        if (tk <= 0) continue;
        const x = p0.x + (p1.x - p0.x) * tk;
        const y = p0.midY + (p1.midY - p0.midY) * tk - Math.sin(tk * Math.PI) * arcH;
        const sz = (3 - k) * px;
        c.globalAlpha = 1 - k * 0.28;
        c.fillStyle = k === 0 ? "#ffffff" : color;
        c.fillRect(Math.round(x - sz * 0.5), Math.round(y - sz * 0.5), sz, sz);
      }
    }

    function drawBucket(now) {
      if (!layout || !bucketCtx || bucket.mode === "hidden") {
        bucketCanvas.style.display = "none";
        return;
      }
      const { mainH, baseW } = layout;
      const [bW, bH] = bucketDims(baseW);
      const dpr = Math.min(window.devicePixelRatio || 1, 2);
      const [pw, ph] = sizeCanvas(bucketCanvas, bW, bH, dpr);

      const ox = originXFor(bW);
      const slotX = computeSlotX(bucket.slot, bW);
      let x = slotX;
      let sc = 1;
      let alpha = 1;
      let rolling = false;
      let moveDir = 0;

      if (bucket.mode === "entering") {
        if (now < bucket.bornAt) {
          bucket.curX = ox;
          bucketCanvas.style.display = "none";
          return;
        }
        const fromX = bucket.moveFromX !== null ? bucket.moveFromX : ox;
        const dur = walkDuration(slotX - fromX);
        const p = Math.min(1, Math.max(0, (now - bucket.bornAt) / dur));
        x = fromX + (slotX - fromX) * smooth01(p);
        rolling = p < 1;
        moveDir = slotX === fromX ? 0 : (slotX > fromX ? 1 : -1);
        const emerge = Math.min(1, p / 0.25);
        sc = bucket.moveFromX !== null ? 1 : (0.45 + 0.55 * smooth01(emerge));
        alpha = bucket.moveFromX !== null ? 1 : Math.min(1, emerge * 1.15);
        if (p >= 1) {
          bucket.mode = "active";
          bucket.moveFromX = null;
          rolling = false;
        }
      } else if (bucket.mode === "leaving") {
        const fromX = bucket.leaveFromX !== null ? bucket.leaveFromX : (bucket.curX !== null ? bucket.curX : slotX);
        const dur = walkDuration(ox - fromX);
        const p = Math.min(1, Math.max(0, (now - bucket.exitingAt) / dur));
        x = fromX + (ox - fromX) * smooth01(p);
        rolling = p < 1;
        moveDir = ox === fromX ? 0 : (ox > fromX ? 1 : -1);
        const tuck = Math.max(0, (p - 0.72) / 0.28);
        sc = Math.max(0.42, 1 - 0.58 * smooth01(tuck));
        alpha = Math.max(0, 1 - smooth01(tuck));
        if (p >= 1) {
          bucket.mode = "hidden";
          bucket.displayCount = 0;
          bucket.curX = null;
          bucketCanvas.style.display = "none";
          triggerAbsorb(now);
          return;
        }
      } else if (bucket.mode === "tucking") {
        x = bucket.curX !== null ? bucket.curX : slotX;
        const tp = Math.min(1, Math.max(0, (now - bucket.tuckAt) / TUCK_MS));
        sc = Math.max(0.42, 1 - 0.58 * smooth01(tp));
        alpha = Math.max(0, 1 - smooth01(tp));
        if (tp >= 1) {
          bucket.mode = "hidden";
          bucket.displayCount = 0;
          bucket.curX = null;
          bucketCanvas.style.display = "none";
          return;
        }
      } else if (bucket.moveAt) {
        const fromX = bucket.moveFromX !== null ? bucket.moveFromX : slotX;
        const p = bucket.moveMs > 0 ? Math.min(1, Math.max(0, (now - bucket.moveAt) / bucket.moveMs)) : 1;
        x = fromX + (slotX - fromX) * smooth01(p);
        rolling = p < 1;
        moveDir = slotX === fromX ? 0 : (slotX > fromX ? 1 : -1);
        if (p >= 1) { bucket.moveAt = 0; bucket.moveFromX = null; }
      }

      if (bucket.curX !== null) {
        bucket.rollDist += (x - bucket.curX);
      }
      bucket.curX = x;
      bucketCanvas.style.display = "block";

      const pulse = bucket.pulseAt && now - bucket.pulseAt < 260
        ? Math.sin(((now - bucket.pulseAt) / 260) * Math.PI) * 0.14
        : 0;
      const tilt = rolling && moveDir ? moveDir * 0.035 : 0;
      const bounceY = rolling ? -Math.abs(Math.sin(bucket.rollDist * 0.35)) * 0.8 : 0;
      const y = Math.round(mainH - bH + bounceY);

      bucketCanvas.style.transform = `translate(${Math.round(x)}px, ${y}px) rotate(${tilt.toFixed(3)}rad) scale(${(sc + pulse).toFixed(3)})`;
      bucketCanvas.style.opacity = bucket.occluded ? "0" : alpha.toFixed(3);

      // Draw pixel-art upright Atom overflow bucket on spinning wheels
      const c = bucketCtx;
      const u = Math.max(1, Math.floor(Math.min(pw, ph) / 16));
      const oxPx = Math.floor((pw - 16 * u) * 0.5);
      const oyPx = Math.floor((ph - 16 * u) * 0.5);
      const p = (gx, gy, gw, gh, col) => {
        c.fillStyle = col;
        c.fillRect(oxPx + gx * u, oyPx + gy * u, gw * u, gh * u);
      };
      c.clearRect(0, 0, pw, ph);
      c.globalAlpha = 1;
      // Peeking blue Atom head(s) match displayCount (0 = empty, 1 = single head, 2+ = two heads)
      const shownCount = bucket.displayCount;
      if (shownCount >= 1) {
        p(4, 0, 3, 3, "#38bdf8");
        p(5, 1, 1, 1, "#e0f2fe");
      }
      if (shownCount >= 2) {
        p(9, 1, 3, 2, "#7dd3fc");
      }
      // Metallic bucket rim & body
      p(2, 3, 12, 2, "#475569");
      p(3, 3, 10, 1, "#94a3b8");
      p(3, 5, 10, 8, "#1e293b");
      p(4, 5, 8, 7, "#334155");
      p(4, 11, 8, 1, "#0f172a");
      p(2, 5, 1, 7, "#0f172a");
      p(13, 5, 1, 7, "#0f172a");
      // Undercarriage axle & two spinning pixel wheels
      p(5, 13, 6, 1, "#475569");
      const spoke = ((Math.floor(bucket.rollDist * 0.25) % 4) + 4) % 4;
      const spokeOff = [[1, 0], [2, 1], [1, 2], [0, 1]][spoke];
      for (const wx of [3, 10]) {
        p(wx, 13, 3, 3, "#0f172a");
        p(wx + 1, 14, 1, 1, "#94a3b8");
        p(wx + spokeOff[0], 13 + spokeOff[1], 1, 1, "#e2e8f0");
      }
      // Crisp "+N" pixel digits on the bucket front
      if (shownCount > 0) {
        const label = `+${Math.min(99, shownCount)}`;
        const glyphs = label.split("").map((ch) => DIGITS[ch]).filter(Boolean);
        const totalW = glyphs.length * 4 - 1;
        let gx0 = Math.floor((16 - totalW) * 0.5);
        for (const rows of glyphs) {
          for (let r = 0; r < 5; r++) {
            for (let col = 0; col < 3; col++) {
              if ((rows[r] >> (2 - col)) & 1) {
                p(gx0 + col, 6 + r, 1, 1, "#f8fafc");
              }
            }
          }
          gx0 += 4;
        }
      }
    }

    function drawFx(now) {
      if (!layout || !fxCtx) return;
      const { r, mainW, mainH, baseW, hostX } = layout;
      const [miniW, miniH] = miniDims(baseW);

      for (let i = chats.length - 1; i >= 0; i--) {
        if (now - chats[i].startedAt >= chats[i].dur) chats.splice(i, 1);
      }

      const activeEffects = [];
      const mainPt = endpointCenter("main", miniW, miniH);
      for (const ch of chats) {
        const p0 = endpointCenter(ch.from, miniW, miniH);
        const p1 = endpointCenter(ch.to, miniW, miniH);
        if (p0 && p1) activeEffects.push({ type: "chat", ch, p0, p1 });
      }
      for (const [, m] of minis) {
        const p0 = (m.phaseMode === "handoff" || (m.err && m.phaseMode === "working")) ? endpointCenter(m.id, miniW, miniH) : null;
        if (!p0) continue;
        if (m.phaseMode === "handoff" && mainPt) {
          activeEffects.push({ type: "handoff", m, p0, p1: mainPt });
        } else if (m.err && m.phaseMode === "working") {
          activeEffects.push({ type: "err", m, p0 });
        }
      }

      if (!activeEffects.length) {
        fxCanvas.style.display = "none";
        return;
      }

      const [, bH] = bucketDims(baseW);
      const padTop = 36 + Math.max(0, Math.ceil(Math.max(miniH, bH) - mainH));
      const minX = typeof hostX === "number" ? r.left - hostX - 12 : -320;
      const maxX = typeof hostX === "number" ? r.right - hostX + 12 : mainW + 320;
      const fxW = Math.max(mainW + 40, Math.round(maxX - minX));
      const fxH = Math.round(mainH + padTop + 8);
      const dpr = Math.min(window.devicePixelRatio || 1, 2);
      const [pw, ph] = sizeCanvas(fxCanvas, fxW, fxH, dpr);
      box.style.display = "block";
      fxCanvas.style.display = "block";
      fxCanvas.style.transform = `translate(${Math.round(minX)}px, ${-padTop}px)`;

      fxCtx.clearRect(0, 0, pw, ph);
      if (fxCtx.save) fxCtx.save();
      if (fxCtx.translate) fxCtx.translate(Math.round(-minX * dpr), Math.round(padTop * dpr));

      const isEpOcc = (id, pt) => (id === "main" ? mainOccluded : (pt?.isBucket ? bucket.occluded : Boolean(minis.get(id)?.occluded)));
      const scalePt = (pt) => ({ x: pt.x * dpr, topY: pt.topY * dpr, midY: pt.midY * dpr });
      const px = Math.max(1, Math.round(1.5 * dpr));
      for (const ef of activeEffects) {
        if (ef.type === "err") {
          if (ef.m?.occluded) continue;
          drawPixelBubble(fxCtx, ef.p0.x * dpr, ef.p0.topY * dpr - 4 * px, px, "alert", "#ef4444", 1, now);
          continue;
        }
        if (ef.type === "handoff") {
          if (ef.m?.occluded || mainOccluded) continue;
          const hp = Math.min(1, Math.max(0, (now - ef.m.handoffAt) / HANDOFF_MS));
          const p0 = scalePt(ef.p0);
          const p1 = scalePt(ef.p1);
          const bAlpha = hp < 0.7 ? Math.min(1, hp / 0.2) : Math.max(0, 1 - (hp - 0.7) / 0.3);
          drawPixelBubble(fxCtx, p0.x, p0.topY - 4 * px, px, "check", "#10b981", bAlpha, now);
          if (hp > 0.22 && hp < 0.92) {
            drawPacketArc(fxCtx, p0, p1, (hp - 0.22) / 0.7, px, "#34d399");
          }
          continue;
        }

        const { ch, p0: raw0, p1: raw1 } = ef;
        const occ0 = isEpOcc(ch.from, raw0);
        const occ1 = isEpOcc(ch.to, raw1);
        const p = Math.min(1, Math.max(0, (now - ch.startedAt) / ch.dur));
        const p0 = scalePt(raw0);
        const p1 = scalePt(raw1);
        const color = ch.kind === "down" ? "#38bdf8" : (ch.kind === "up" ? "#34d399" : "#22d3ee");

        if (raw0.isBucket && raw1.isBucket) {
          if (!occ0) {
            const a = p < 0.14 ? p / 0.14 : (p > 0.80 ? Math.max(0, 1 - (p - 0.80) / 0.20) : 1);
            drawPixelBubble(fxCtx, p0.x, p0.topY - 4 * px, px, "dots", color, a, now);
          }
          continue;
        }

        if (!occ0 && p < 0.55) {
          const a = p < 0.14 ? p / 0.14 : (p > 0.42 ? Math.max(0, 1 - (p - 0.42) / 0.13) : 1);
          drawPixelBubble(fxCtx, p0.x, p0.topY - 4 * px, px, "dots", color, a, now);
        }
        if (!occ0 && !occ1 && p >= 0.20 && p <= 0.65) {
          drawPacketArc(fxCtx, p0, p1, (p - 0.20) / 0.45, px, color);
        }
        if (!occ1 && p >= 0.56) {
          const rp = (p - 0.56) / 0.44;
          const a = rp < 0.2 ? rp / 0.2 : (rp > 0.75 ? Math.max(0, 1 - (rp - 0.75) / 0.25) : 1);
          const replyGlyph = ch.kind === "peer" ? "dots" : "check";
          const replyAccent = ch.kind === "peer" ? "#f59e0b" : "#10b981";
          drawPixelBubble(fxCtx, p1.x, p1.topY - 4 * px, px, replyGlyph, replyAccent, a, now);
          if (!occ0 && ch.kind === "peer" && rp >= 0.15 && rp <= 0.85) {
            drawPacketArc(fxCtx, p1, p0, (rp - 0.15) / 0.7, px, "#fbbf24");
          }
        }
      }

      fxCtx.globalAlpha = 1;
      if (fxCtx.restore) fxCtx.restore();
    }

    function updateMainCanvasFx(now) {
      if (!bridge.canvas) return;
      let sx = 1;
      let sy = 1;
      let rot = 0;

      if (absorbAt) {
        const ap = (now - absorbAt) / ABSORB_MS;
        if (ap >= 1) {
          absorbAt = 0;
        } else {
          // Damped jelly squish (wide/short on impact -> tall bounce -> settle)
          const wave = Math.sin(ap * Math.PI * 2.3) * Math.exp(-ap * 3.1);
          sy = Math.max(0.80, 1 - 0.20 * wave);
          sx = 1 / Math.sqrt(sy);
        }
      }

      if (!absorbAt && layout) {
        const mainRole = chatRoleFor("main", now);
        if (mainRole && mainRole.isSender) {
          const cp = Math.min(1, Math.max(0, (now - mainRole.chat.startedAt) / mainRole.chat.dur));
          if (cp < 0.55) {
            const [miniW, miniH] = miniDims(layout.baseW);
            const other = endpointCenter(mainRole.otherId, miniW, miniH);
            const dir = other ? (other.x >= layout.mainW * 0.5 ? 1 : -1) : -1;
            const pulse = Math.sin((cp / 0.55) * Math.PI * 3);
            rot = dir * 0.045 + pulse * 0.025;
            sy = 1 + Math.abs(pulse) * 0.04;
            sx = 1 / Math.sqrt(sy);
          }
        }
      }

      if (Math.abs(sx - 1) > 0.002 || Math.abs(sy - 1) > 0.002 || Math.abs(rot) > 0.002) {
        bridge.canvas.style.transform = `scale(${sx.toFixed(3)}, ${sy.toFixed(3)}) rotate(${rot.toFixed(3)}rad)`;
      } else if (bridge.canvas.style.transform) {
        bridge.canvas.style.transform = "";
      }
    }

    function workerSheet(m, state) {
      const vSkin = m.variant ? `v2-wardrobe@${m.variant}` : null;
      if (vSkin) {
        const vs = bridge.getSheet(state, vSkin);
        if (vs) return { sheet: vs, skin: vSkin, state };
      }
      const fallback = bridge.getSheet(state);
      return fallback ? { sheet: fallback, skin: bridge.skin?.() || "v2", state } : null;
    }

    function drawMini(m, now) {
      if (!layout || !m.ctx) return false;
      const idleInfo = workerSheet(m, "idle") || workerSheet(m, "working") || workerSheet(m, "thinking");
      const workInfo = workerSheet(m, m.state) || workerSheet(m, "working") || workerSheet(m, "thinking") || idleInfo;
      const walking = m.phaseMode === "entering" || (m.phaseMode === "leaving" && now >= m.leaveAt) || m.phaseMode === "tucking" || (m.moveAt && now < m.moveAt + m.moveMs);
      const role = chatRoleFor(m.id, now);
      const sInfo = (walking || m.phaseMode === "handoff" || role) ? (idleInfo || workInfo) : workInfo;
      const s = sInfo?.sheet;
      if (!s || !s.bitmap) return false;

      const effMood = m.mood || bridge.mood?.() || null;
      if ((effMood === "angry" || effMood === "sad") && !(s._moodSrc === s.bitmap && s._mood?.[effMood])) {
        bridge.ensureMood?.(sInfo.skin, sInfo.state, s, effMood);
      }

      advanceMini(m, s, now);

      const { align, mainH, baseW } = layout;
      const [miniW] = miniDims(baseW);
      const miniH = Math.round((miniW * s.h) / s.w);
      const dpr = Math.min(window.devicePixelRatio || 1, 2);
      const [pw, ph] = sizeCanvas(m.canvas, miniW, miniH, dpr);

      const ox = originXFor(miniW);
      const hx = handoffXFor(miniW);
      const slotX = computeSlotX(m.slot, miniW);
      let x = slotX;
      let sc = 1;
      let alpha = 1;
      let stepY = 0;
      let walkDir = align === "left" ? 1 : -1;
      let isWalkingNow = false;
      let customHop = false;
      let faceDir = null;
      let faceNod = 0;

      if (m.phaseMode === "entering") {
        if (now < m.bornAt) {
          m.curX = ox;
          m.canvas.style.display = "none";
          return false;
        }
        const fromX = m.moveFromX !== null ? m.moveFromX : ox;
        if (m.fromBucket && Math.abs(slotX - fromX) < 12) {
          const p = Math.min(1, Math.max(0, (now - m.bornAt) / BOARD_MS));
          x = fromX + (slotX - fromX) * smooth01(p);
          sc = 0.55 + 0.45 * smooth01(p);
          alpha = Math.min(1, p * 2.2);
          stepY = -Math.sin(p * Math.PI) * (miniH * 0.45);
          customHop = true;
          if (p >= 1) {
            m.phaseMode = "working";
            m.moveFromX = null;
            m.fromBucket = false;
          }
        } else {
          const dur = walkDuration(slotX - fromX);
          const p = Math.min(1, Math.max(0, (now - m.bornAt) / dur));
          x = fromX + (slotX - fromX) * smooth01(p);
          walkDir = slotX >= fromX ? 1 : -1;
          isWalkingNow = p < 1;
          const emerge = Math.min(1, p / 0.28);
          sc = m.moveFromX !== null ? 1 : (0.45 + 0.55 * smooth01(emerge));
          alpha = m.moveFromX !== null ? 1 : Math.min(1, emerge * 1.15);
          if (p >= 1) {
            m.phaseMode = "working";
            m.moveFromX = null;
            m.fromBucket = false;
            isWalkingNow = false;
          }
        }
      } else if (m.phaseMode === "boarding") {
        const [bW] = bucketDims(baseW);
        const bSlotX = computeSlotX(bucket.slot, bW);
        const bx = bucket.curX !== null ? bucket.curX : bSlotX;
        const fromX = m.boardFromX !== null ? m.boardFromX : (m.curX !== null ? m.curX : slotX);
        const targetX = bx + (bW - miniW) * 0.5;
        if (!m.boardStartAt) {
          x = fromX;
          faceDir = targetX >= fromX ? 1 : -1;
          if (bucket.mode === "active" || (bucket.curX !== null && Math.abs(bx - fromX) <= miniW * 1.15)) {
            m.boardStartAt = now;
            m.boardFromX = x;
          }
        }
        if (m.boardStartAt) {
          const bp = Math.min(1, Math.max(0, (now - m.boardStartAt) / BOARD_MS));
          x = fromX + (targetX - fromX) * smooth01(bp);
          sc = Math.max(0.35, 1 - 0.65 * smooth01(bp));
          alpha = Math.max(0, 1 - smooth01(Math.max(0, (bp - 0.55) / 0.45)));
          stepY = -Math.sin(bp * Math.PI) * (miniH * 0.55);
          customHop = true;
          if (bp >= 1) {
            bucket.displayCount = Math.min(Math.max(1, bucket.count), (bucket.displayCount || 0) + 1);
            bucket.pulseAt = now;
            return true;
          }
        }
      } else if (m.phaseMode === "leaving") {
        if (now < m.leaveAt) {
          x = m.leaveFromX !== null ? m.leaveFromX : slotX;
        } else {
          const fromX = m.leaveFromX !== null ? m.leaveFromX : (m.curX !== null ? m.curX : slotX);
          if (Math.abs(hx - fromX) < 2) {
            x = hx;
            m.phaseMode = "handoff";
            m.handoffAt = now;
            isWalkingNow = false;
          } else {
            const dur = walkDuration(hx - fromX);
            const p = Math.min(1, Math.max(0, (now - m.exitingAt) / dur));
            x = fromX + (hx - fromX) * smooth01(p);
            walkDir = hx >= fromX ? 1 : -1;
            isWalkingNow = p < 1;
            if (p >= 1) {
              m.phaseMode = "handoff";
              m.handoffAt = now;
              isWalkingNow = false;
            }
          }
        }
      } else if (m.phaseMode === "handoff") {
        x = hx;
        const hp = Math.min(1, Math.max(0, (now - m.handoffAt) / HANDOFF_MS));
        faceDir = ox >= hx ? 1 : -1;
        faceNod = Math.sin(hp * Math.PI * 3) * 0.08;
        stepY = -Math.abs(Math.sin(hp * Math.PI * 2)) * 3;
        if (hp >= 1) {
          m.phaseMode = "tucking";
          m.tuckAt = now;
          m.leaveFromX = hx;
        }
      } else if (m.phaseMode === "tucking") {
        const tp = Math.min(1, Math.max(0, (now - m.tuckAt) / TUCK_MS));
        const fromX = m.leaveFromX !== null ? m.leaveFromX : hx;
        x = fromX + (ox - fromX) * smooth01(tp);
        walkDir = ox >= fromX ? 1 : -1;
        isWalkingNow = tp < 1;
        sc = Math.max(0.42, 1 - 0.58 * smooth01(tp));
        alpha = Math.max(0, 1 - smooth01(tp));
        if (tp >= 1) {
          triggerAbsorb(now);
          return true;
        }
      } else if (m.moveAt) {
        const fromX = m.moveFromX !== null ? m.moveFromX : slotX;
        const p = m.moveMs > 0 ? Math.min(1, Math.max(0, (now - m.moveAt) / m.moveMs)) : 1;
        x = fromX + (slotX - fromX) * smooth01(p);
        walkDir = slotX >= fromX ? 1 : -1;
        isWalkingNow = p < 1;
        if (p >= 1) { m.moveAt = 0; m.moveFromX = null; }
      }

      if (m.curX !== null) {
        m.walkDist += Math.abs(x - m.curX);
      }
      m.curX = x;
      m.canvas.style.display = "block";

      if (!isWalkingNow && m.phaseMode === "working" && role) {
        const other = endpointCenter(role.otherId, miniW, miniH);
        const selfX = x + miniW * 0.5;
        if (other) faceDir = other.x >= selfX ? 1 : -1;
        const cp = Math.min(1, Math.max(0, (now - role.chat.startedAt) / role.chat.dur));
        const activeSpeaker = (role.isSender && cp < 0.55) || (!role.isSender && cp >= 0.55);
        if (activeSpeaker) {
          faceNod = Math.sin(cp * Math.PI * 6) * 0.09;
          stepY = -Math.abs(Math.sin(cp * Math.PI * 4)) * 3.5;
        } else {
          faceNod = (faceDir || 1) * 0.04;
        }
      }

      const walkPhase = m.walkDist * 0.16 + (now - (m.exitingAt || m.bornAt)) * 0.0085;
      let errDx = 0;
      if (isWalkingNow) {
        stepY = -Math.abs(Math.sin(walkPhase)) * (miniH * 0.09);
      } else if (faceDir === null && !customHop) {
        stepY = Math.sin(now * 0.0036 + m.phase) * 1.5;
        if (m.err && m.phaseMode === "working") {
          errDx = Math.sin(now * 0.055) * 2.2;
        }
      }

      const y = Math.round(mainH - miniH + stepY);
      m.canvas.style.zIndex = (m.phaseMode === "boarding" || (m.phaseMode === "entering" && m.fromBucket)) ? "2" : "";
      m.canvas.style.transform = `translate(${Math.round(x + errDx)}px, ${y}px) scale(${sc.toFixed(3)})`;
      m.canvas.style.opacity = m.occluded ? "0" : alpha.toFixed(3);

      m.ctx.imageSmoothingEnabled = bridge.smoothFor ? bridge.smoothFor(sInfo.skin) : true;
      m.ctx.imageSmoothingQuality = "low";
      m.ctx.clearRect(0, 0, pw, ph);
      if (isWalkingNow) {
        drawWalkingFrame(m, s, pw, ph, walkDir, walkPhase, now, effMood);
      } else if (faceDir !== null) {
        drawFacingFrame(m, s, pw, ph, faceDir, faceNod, now, effMood);
      } else {
        bridge.drawSheet(s, m.frame, pw, ph, 1, now, m.ctx, effMood);
      }
      m.ctx.globalAlpha = 1;
      return false;
    }

    function active() {
      return Math.abs(tgtScale - curScale) > 0.002 || minis.size > 0 || bucketActive() || chats.length > 0 || Boolean(absorbAt);
    }

    function tick(now) {
      if (destroyed) return false;
      const dt = lastTickAt ? Math.min(100, Math.max(1, now - lastTickAt)) : 16;
      lastTickAt = now;

      if (layout && now - lastOccAt >= 120 && (minis.size > 0 || bucketActive() || mainOccluded || activePopovers.length > 0)) {
        occlude(now);
      }

      for (const [id, m] of [...minis]) {
        const doneLeaving = drawMini(m, now);
        if (doneLeaving) {
          removeMini(id, m);
        }
      }

      drawBucket(now);
      drawFx(now);
      updateMainCanvasFx(now);

      if (!shouldLead()) userSkinOverride = false;
      syncLeadOutfit();
      syncTargetScale(now);
      if (now >= absorbHoldUntil) {
        if (Math.abs(tgtScale - curScale) > 0.002) {
          const prev = curScale;
          curScale += (tgtScale - curScale) * (1 - Math.exp(-dt / 120));
          if (Math.abs(tgtScale - curScale) <= 0.002) curScale = tgtScale;
          const mainBaseW = layout ? layout.baseW * (typeof bridge.mainScale === "function" ? bridge.mainScale() : 1) : 0;
          if (!layout || Math.round(mainBaseW * curScale) !== Math.round(mainBaseW * prev)) {
            bridge.place(true);
          }
        } else {
          curScale = tgtScale;
        }
      }

      if (!minis.size && !bucketActive() && !chats.length) {
        box.style.display = "none";
      }
      const stillActive = active();
      if (!stillActive) lastTickAt = 0;
      return stillActive;
    }

    function destroy() {
      destroyed = true;
      chats.length = 0;
      overflowIds.clear();
      absorbAt = 0;
      appliedLeadSkin = null;
      userSkinOverride = false;
      mainOccluded = false;
      bucket.occluded = false;
      activePopovers = [];
      if (occTimer) { clearTimeout(occTimer); occTimer = 0; }
      bodyObserver?.disconnect();
      document.removeEventListener?.("mouseover", scheduleOcc, { capture: true });
      document.removeEventListener?.("click", scheduleOcc, { capture: true });
      setMainFade(false);
      if (bridge.canvas) bridge.canvas.style.transform = "";
      for (const [id, m] of [...minis]) removeMini(id, m);
      bucketCanvas.remove();
      fxCanvas.remove();
      box.remove();
    }

    return {
      set,
      onSkin,
      place,
      occlude,
      hide,
      tick,
      active,
      scale: () => curScale,
      leadSkin: () => appliedLeadSkin,
      info: () => ({
        count,
        scale: Number(curScale.toFixed(3)),
        minis: [...minis.values()].filter((m) => m.phaseMode !== "leaving" && m.phaseMode !== "handoff" && m.phaseMode !== "tucking" && m.phaseMode !== "boarding").length,
        overflow: bucket.count,
        bucketDisplay: bucket.displayCount,
        leadSkin: appliedLeadSkin,
        chats: chats.length,
        occluded: {
          main: mainOccluded,
          minis: [...minis.values()].filter((m) => m.occluded).map((m) => m.id),
          bucket: bucket.occluded,
        },
      }),
      destroy,
    };
  });
})();
