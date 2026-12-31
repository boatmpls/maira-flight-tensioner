(() => {
  const $ = (id) => document.getElementById(id);

  let state = {
    config: null,
    profiles: [],
    active_profile: null,
    sandbox: null,
    ports: [],
    snapshot: null,
  };

  let profileSaveTimer = null;
  let hwSaveTimer = null;
  let toastTimer = null;

  function showToast(msg) {
    const el = $("toast");
    el.textContent = msg;
    el.classList.add("show");
    clearTimeout(toastTimer);
    toastTimer = setTimeout(() => el.classList.remove("show"), 2600);
  }

  async function api(method, url, body) {
    const opts = { method, headers: { "Content-Type": "application/json" } };
    if (body !== undefined) opts.body = JSON.stringify(body);
    const res = await fetch(url, opts);
    if (!res.ok) {
      const txt = await res.text();
      throw new Error(txt || res.statusText);
    }
    return res.json();
  }

  // --- Tabs ---
  document.querySelectorAll(".tab-btn").forEach((btn) => {
    btn.addEventListener("click", () => {
      document.querySelectorAll(".tab-btn").forEach((b) => b.classList.remove("active"));
      document.querySelectorAll(".tab-panel").forEach((p) => p.classList.remove("active"));
      btn.classList.add("active");
      $(btn.dataset.tab).classList.add("active");
      if (btn.dataset.tab === "tab-dcs") loadDcsStatus();
      if (btn.dataset.tab === "tab-gload") drawGCurve();
    });
  });

  // --- G-Transfer Curve Preview (matches mixer.py math) ---
  function evalVerticalGNorm(ayG, vg) {
    if (!vg || !vg.enabled) return 0;
    const delta = ayG - 1.0;
    if (Math.abs(delta) <= vg.deadzone_g) return 0;
    const eff = Math.sign(delta) * (Math.abs(delta) - vg.deadzone_g);
    const posSpan = Math.max(0.5, vg.pos_max_g - 1.0 - vg.deadzone_g);
    const negSpan = Math.max(0.25, 1.0 - vg.neg_max_g - vg.deadzone_g);
    const power = Math.pow(2.0, -vg.curve);
    const curve = (u) => (u <= 0 ? 0 : Math.pow(u, power));
    const clamp = (v, lo, hi) => Math.max(lo, Math.min(hi, v));

    if (vg.mode === "pos_tighten_neg_relax") {
      if (eff > 0) return clamp(curve(clamp(eff / posSpan, 0, 1.5)) * vg.pos_gain, -1, 1);
      return clamp(-curve(clamp(Math.abs(eff) / negSpan, 0, 1.5)) * vg.neg_gain, -1, 1);
    }
    if (vg.mode === "both_tighten") {
      if (ayG >= 1.0) return clamp(curve(clamp(eff / posSpan, 0, 1.5)) * vg.pos_gain, -1, 1);
      if (ayG >= 0.0) {
        const unload = clamp(Math.abs(eff) / Math.max(0.2, 1.0 - vg.deadzone_g), 0, 1);
        return -0.25 * unload * vg.neg_gain;
      }
      const hangSpan = Math.max(0.5, Math.abs(vg.neg_max_g));
      return clamp(curve(clamp(Math.abs(ayG) / hangSpan, 0, 1.5)) * vg.neg_gain, -1, 1);
    }
    // neg_tighten_only
    if (eff < 0) return clamp(curve(clamp(Math.abs(eff) / negSpan, 0, 1.5)) * vg.neg_gain, -1, 1);
    return clamp(-0.3 * curve(clamp(eff / posSpan, 0, 1.5)) * vg.pos_gain, -1, 1);
  }

  function drawGCurve() {
    const canvas = $("g-curve-canvas");
    if (!canvas || !state.active_profile) return;
    const ctx = canvas.getContext("2d");
    const W = canvas.width;
    const H = canvas.height;
    const padL = 44, padR = 16, padT = 16, padB = 26;
    const plotW = W - padL - padR;
    const plotH = H - padT - padB;
    const minG = -2.0, maxG = 7.0;

    const xOf = (g) => padL + ((g - minG) / (maxG - minG)) * plotW;
    const yOf = (n) => padT + ((1.0 - n) / 2.0) * plotH;

    ctx.clearRect(0, 0, W, H);

    // Grid
    ctx.strokeStyle = "#1e293b";
    ctx.lineWidth = 1;
    ctx.font = "11px Consolas, monospace";
    ctx.fillStyle = "#64748b";
    for (let g = -2; g <= 7; g++) {
      const x = xOf(g);
      ctx.beginPath();
      ctx.moveTo(x, padT);
      ctx.lineTo(x, H - padB);
      ctx.stroke();
      ctx.fillText(`${g}G`, x - 8, H - 8);
    }

    // Horizontal lines: Max, Neutral, Min
    const hLabels = [
      { n: 1, lbl: "Max" },
      { n: 0, lbl: "Neu" },
      { n: -1, lbl: "Min" },
    ];
    hLabels.forEach(({ n, lbl }) => {
      const y = yOf(n);
      ctx.strokeStyle = n === 0 ? "#334155" : "#1e293b";
      ctx.beginPath();
      ctx.moveTo(padL, y);
      ctx.lineTo(W - padR, y);
      ctx.stroke();
      ctx.fillText(lbl, 8, y + 4);
    });

    // 1G baseline vertical accent
    ctx.strokeStyle = "rgba(56, 189, 248, 0.45)";
    ctx.setLineDash([4, 4]);
    ctx.beginPath();
    ctx.moveTo(xOf(1.0), padT);
    ctx.lineTo(xOf(1.0), H - padB);
    ctx.stroke();
    ctx.setLineDash([]);

    // Curve
    const vg = state.active_profile.vertical_g;
    ctx.strokeStyle = "#f59e0b";
    ctx.lineWidth = 2.5;
    ctx.beginPath();
    for (let i = 0; i <= 180; i++) {
      const g = minG + (i / 180) * (maxG - minG);
      const n = evalVerticalGNorm(g, vg);
      const x = xOf(g);
      const y = yOf(n);
      if (i === 0) ctx.moveTo(x, y);
      else ctx.lineTo(x, y);
    }
    ctx.stroke();

    // Live G dot
    if (state.snapshot && state.snapshot.telemetry) {
      const liveG = Math.max(minG, Math.min(maxG, state.snapshot.telemetry.ay_g));
      const liveN = evalVerticalGNorm(liveG, vg);
      ctx.fillStyle = "#22c55e";
      ctx.beginPath();
      ctx.arc(xOf(liveG), yOf(liveN), 5.5, 0, Math.PI * 2);
      ctx.fill();
      ctx.strokeStyle = "#0b0f17";
      ctx.lineWidth = 1.5;
      ctx.stroke();
    }
  }

  // --- Bind Profile Controls ---
  function renderProfileControls() {
    const p = state.active_profile;
    if (!p) return;

    const sel = $("sel-profile");
    sel.innerHTML = "";
    state.profiles.forEach((pr) => {
      const opt = document.createElement("option");
      opt.value = pr.id;
      opt.textContent = pr.name;
      if (pr.id === p.id) opt.selected = true;
      sel.appendChild(opt);
    });
    $("profile-desc").textContent = p.description || "";
    $("chk-auto-switch").checked = !!state.config.auto_switch_profile;

    // Vertical G
    $("vg-enabled").checked = p.vertical_g.enabled;
    document.querySelectorAll(".mode-card").forEach((c) => {
      c.classList.toggle("selected", c.dataset.mode === p.vertical_g.mode);
    });
    setRange("vg-pos-max", p.vertical_g.pos_max_g, "lbl-vg-posmax", (v) => `${v.toFixed(1)} G`);
    setRange("vg-neg-max", p.vertical_g.neg_max_g, "lbl-vg-negmax", (v) => `${v.toFixed(1)} G`);
    setRange("vg-pos-gain", p.vertical_g.pos_gain, "lbl-vg-posgain", (v) => `${Math.round(v * 100)}%`);
    setRange("vg-neg-gain", p.vertical_g.neg_gain, "lbl-vg-neggain", (v) => `${Math.round(v * 100)}%`);
    setRange("vg-dz", p.vertical_g.deadzone_g, "lbl-vg-dz", (v) => `${v.toFixed(2)} G`);
    setRange("vg-curve", p.vertical_g.curve, "lbl-vg-curve", (v) => `${v >= 0 ? "+" : ""}${v.toFixed(2)}`);
    setRange("vg-smooth", p.vertical_g.smoothing, "lbl-vg-smooth", (v) => v.toFixed(2));
    setRange("master-gain", p.master_gain, "lbl-master-gain", (v) => `${Math.round(v * 100)}%`);

    // AoA Buffet
    $("aoa-enabled").checked = p.aoa_buffet.enabled;
    setRange("aoa-onset", p.aoa_buffet.onset_deg, "lbl-aoa-onset", (v) => `${v.toFixed(1)}°`);
    setRange("aoa-max", p.aoa_buffet.max_deg, "lbl-aoa-max", (v) => `${v.toFixed(1)}°`);
    setRange("aoa-ias", p.aoa_buffet.min_ias_kts, "lbl-aoa-ias", (v) => `${Math.round(v)} kts`);
    $("aoa-min-freq").value = p.aoa_buffet.min_freq_hz;
    $("aoa-max-freq").value = p.aoa_buffet.max_freq_hz;
    $("lbl-aoa-freq").textContent = `${p.aoa_buffet.min_freq_hz} → ${p.aoa_buffet.max_freq_hz} Hz`;
    setRange("aoa-max-amp", p.aoa_buffet.max_amp_deg, "lbl-aoa-amp", (v) => `${Math.round(v)}°`);
    setRange("aoa-asym", p.aoa_buffet.slip_asymmetry_gain, "lbl-aoa-asym", (v) => `${Math.round(v * 100)}%`);
    $("aoa-headroom").checked = p.aoa_buffet.headroom_protection;

    // Roll & Slip
    $("rs-enabled").checked = p.roll_slip.enabled;
    setRange("rs-roll-gain", p.roll_slip.roll_gain, "lbl-rs-rollgain", (v) => `${Math.round(v * 100)}%`);
    setRange("rs-roll-max", p.roll_slip.roll_max_deg_s, "lbl-rs-rollmax", (v) => `${Math.round(v)}°/s`);
    setRange("rs-slip-gain", p.roll_slip.slip_gain, "lbl-rs-slipgain", (v) => `${Math.round(v * 100)}%`);
    setRange("rs-smooth", p.roll_slip.smoothing, "lbl-rs-smooth", (v) => v.toFixed(2));
    $("rs-tighten-only").checked = p.roll_slip.tighten_only;
    $("rs-roll-invert").checked = p.roll_slip.roll_invert;
    $("rs-slip-invert").checked = p.roll_slip.slip_invert;

    // Ground & Air Surge
    $("gnd-enabled").checked = p.ground.enabled;
    setRange("gnd-brake-gain", p.ground.braking_gain, "lbl-gnd-brake", (v) => `${Math.round(v * 100)}%`);
    setRange("gnd-brake-max", p.ground.braking_max_g, "lbl-gnd-brakemax", (v) => `${v.toFixed(2)} G`);
    setRange("gnd-td-gain", p.ground.touchdown_gain, "lbl-gnd-td", (v) => `${Math.round(v * 100)}%`);
    $("gnd-rumble-enabled").checked = p.ground.runway_rumble_enabled;
    $("gnd-brake-invert").checked = p.ground.braking_invert;
    setRange("gnd-rumble-amp", p.ground.runway_rumble_max_amp_deg, "lbl-gnd-rumble-amp", (v) => `${Math.round(v)}°`);
    $("air-surge-enabled").checked = p.air_surge.enabled;
    $("air-surge-invert").checked = p.air_surge.invert;
    setRange("air-surge-gain", p.air_surge.gain, "lbl-air-surge", (v) => `${Math.round(v * 100)}%`);

    // Weapons & Engine
    $("wpn-gun-enabled").checked = p.weapons.gunfire_enabled;
    setRange("wpn-recoil", p.weapons.gunfire_recoil_gain, "lbl-wpn-recoil", (v) => `${Math.round(v * 100)}%`);
    setRange("wpn-freq", p.weapons.gunfire_freq_hz, "lbl-wpn-freq", (v) => `${Math.round(v)} Hz`);
    setRange("wpn-amp", p.weapons.gunfire_amp_deg, "lbl-wpn-amp", (v) => `${Math.round(v)}°`);
    $("wpn-ord-enabled").checked = p.weapons.ordnance_thump_enabled;
    $("eng-enabled").checked = p.engine.enabled;
    $("eng-gnd-only").checked = p.engine.ground_only;
    setRange("eng-amp", p.engine.max_amp_deg, "lbl-eng-amp", (v) => `${Math.round(v)}°`);

    // Update AoA markers on top gauge
    const onsetPct = Math.min(100, Math.max(0, (p.aoa_buffet.onset_deg / 24) * 100));
    const maxPct = Math.min(100, Math.max(0, (p.aoa_buffet.max_deg / 24) * 100));
    $("marker-aoa-onset").style.left = `${onsetPct}%`;
    $("marker-aoa-max").style.left = `${maxPct}%`;

    drawGCurve();
  }

  function setRange(inputId, val, lblId, fmt) {
    $(inputId).value = val;
    $(lblId).textContent = fmt(Number(val));
  }

  function queueProfileSave() {
    drawGCurve();
    clearTimeout(profileSaveTimer);
    profileSaveTimer = setTimeout(async () => {
      try {
        const p = state.active_profile;
        await api("PUT", `/api/profiles/${encodeURIComponent(p.id)}`, p);
      } catch (err) {
        showToast("Error saving profile: " + err.message);
      }
    }, 80);
  }

  function bindProfileSlider(id, lblId, fmt, setter) {
    $(id).addEventListener("input", (e) => {
      const v = Number(e.target.value);
      $(lblId).textContent = fmt(v);
      setter(state.active_profile, v);
      queueProfileSave();
    });
  }

  function bindProfileCheckbox(id, setter) {
    $(id).addEventListener("change", (e) => {
      setter(state.active_profile, e.target.checked);
      queueProfileSave();
    });
  }

  // Wire Vertical G
  document.querySelectorAll(".mode-card").forEach((card) => {
    card.addEventListener("click", () => {
      state.active_profile.vertical_g.mode = card.dataset.mode;
      document.querySelectorAll(".mode-card").forEach((c) => c.classList.toggle("selected", c === card));
      queueProfileSave();
    });
  });

  bindProfileCheckbox("vg-enabled", (p, v) => (p.vertical_g.enabled = v));
  bindProfileSlider("vg-pos-max", "lbl-vg-posmax", (v) => `${v.toFixed(1)} G`, (p, v) => (p.vertical_g.pos_max_g = v));
  bindProfileSlider("vg-neg-max", "lbl-vg-negmax", (v) => `${v.toFixed(1)} G`, (p, v) => (p.vertical_g.neg_max_g = v));
  bindProfileSlider("vg-pos-gain", "lbl-vg-posgain", (v) => `${Math.round(v * 100)}%`, (p, v) => (p.vertical_g.pos_gain = v));
  bindProfileSlider("vg-neg-gain", "lbl-vg-neggain", (v) => `${Math.round(v * 100)}%`, (p, v) => (p.vertical_g.neg_gain = v));
  bindProfileSlider("vg-dz", "lbl-vg-dz", (v) => `${v.toFixed(2)} G`, (p, v) => (p.vertical_g.deadzone_g = v));
  bindProfileSlider("vg-curve", "lbl-vg-curve", (v) => `${v >= 0 ? "+" : ""}${v.toFixed(2)}`, (p, v) => (p.vertical_g.curve = v));
  bindProfileSlider("vg-smooth", "lbl-vg-smooth", (v) => v.toFixed(2), (p, v) => (p.vertical_g.smoothing = v));
  bindProfileSlider("master-gain", "lbl-master-gain", (v) => `${Math.round(v * 100)}%`, (p, v) => (p.master_gain = v));

  // Wire AoA
  bindProfileCheckbox("aoa-enabled", (p, v) => (p.aoa_buffet.enabled = v));
  bindProfileSlider("aoa-onset", "lbl-aoa-onset", (v) => `${v.toFixed(1)}°`, (p, v) => {
    p.aoa_buffet.onset_deg = v;
    if (p.aoa_buffet.max_deg <= v + 0.5) {
      p.aoa_buffet.max_deg = v + 1.0;
      setRange("aoa-max", p.aoa_buffet.max_deg, "lbl-aoa-max", (x) => `${x.toFixed(1)}°`);
    }
    $("marker-aoa-onset").style.left = `${Math.min(100, (v / 24) * 100)}%`;
  });
  bindProfileSlider("aoa-max", "lbl-aoa-max", (v) => `${v.toFixed(1)}°`, (p, v) => {
    p.aoa_buffet.max_deg = Math.max(v, p.aoa_buffet.onset_deg + 0.5);
    $("marker-aoa-max").style.left = `${Math.min(100, (p.aoa_buffet.max_deg / 24) * 100)}%`;
  });
  bindProfileSlider("aoa-ias", "lbl-aoa-ias", (v) => `${Math.round(v)} kts`, (p, v) => (p.aoa_buffet.min_ias_kts = v));
  $("aoa-min-freq").addEventListener("input", (e) => {
    state.active_profile.aoa_buffet.min_freq_hz = Number(e.target.value);
    $("lbl-aoa-freq").textContent = `${state.active_profile.aoa_buffet.min_freq_hz} → ${state.active_profile.aoa_buffet.max_freq_hz} Hz`;
    queueProfileSave();
  });
  $("aoa-max-freq").addEventListener("input", (e) => {
    state.active_profile.aoa_buffet.max_freq_hz = Number(e.target.value);
    $("lbl-aoa-freq").textContent = `${state.active_profile.aoa_buffet.min_freq_hz} → ${state.active_profile.aoa_buffet.max_freq_hz} Hz`;
    queueProfileSave();
  });
  bindProfileSlider("aoa-max-amp", "lbl-aoa-amp", (v) => `${Math.round(v)}°`, (p, v) => (p.aoa_buffet.max_amp_deg = Math.round(v)));
  bindProfileSlider("aoa-asym", "lbl-aoa-asym", (v) => `${Math.round(v * 100)}%`, (p, v) => (p.aoa_buffet.slip_asymmetry_gain = v));
  bindProfileCheckbox("aoa-headroom", (p, v) => (p.aoa_buffet.headroom_protection = v));

  // Wire Roll/Slip
  bindProfileCheckbox("rs-enabled", (p, v) => (p.roll_slip.enabled = v));
  bindProfileSlider("rs-roll-gain", "lbl-rs-rollgain", (v) => `${Math.round(v * 100)}%`, (p, v) => (p.roll_slip.roll_gain = v));
  bindProfileSlider("rs-roll-max", "lbl-rs-rollmax", (v) => `${Math.round(v)}°/s`, (p, v) => (p.roll_slip.roll_max_deg_s = v));
  bindProfileSlider("rs-slip-gain", "lbl-rs-slipgain", (v) => `${Math.round(v * 100)}%`, (p, v) => (p.roll_slip.slip_gain = v));
  bindProfileSlider("rs-smooth", "lbl-rs-smooth", (v) => v.toFixed(2), (p, v) => (p.roll_slip.smoothing = v));
  bindProfileCheckbox("rs-tighten-only", (p, v) => (p.roll_slip.tighten_only = v));
  bindProfileCheckbox("rs-roll-invert", (p, v) => (p.roll_slip.roll_invert = v));
  bindProfileCheckbox("rs-slip-invert", (p, v) => (p.roll_slip.slip_invert = v));

  // Wire Ground & Surge
  bindProfileCheckbox("gnd-enabled", (p, v) => (p.ground.enabled = v));
  bindProfileSlider("gnd-brake-gain", "lbl-gnd-brake", (v) => `${Math.round(v * 100)}%`, (p, v) => (p.ground.braking_gain = v));
  bindProfileSlider("gnd-brake-max", "lbl-gnd-brakemax", (v) => `${v.toFixed(2)} G`, (p, v) => (p.ground.braking_max_g = v));
  bindProfileSlider("gnd-td-gain", "lbl-gnd-td", (v) => `${Math.round(v * 100)}%`, (p, v) => (p.ground.touchdown_gain = v));
  bindProfileCheckbox("gnd-rumble-enabled", (p, v) => (p.ground.runway_rumble_enabled = v));
  bindProfileCheckbox("gnd-brake-invert", (p, v) => (p.ground.braking_invert = v));
  bindProfileSlider("gnd-rumble-amp", "lbl-gnd-rumble-amp", (v) => `${Math.round(v)}°`, (p, v) => (p.ground.runway_rumble_max_amp_deg = Math.round(v)));
  bindProfileCheckbox("air-surge-enabled", (p, v) => (p.air_surge.enabled = v));
  bindProfileCheckbox("air-surge-invert", (p, v) => (p.air_surge.invert = v));
  bindProfileSlider("air-surge-gain", "lbl-air-surge", (v) => `${Math.round(v * 100)}%`, (p, v) => (p.air_surge.gain = v));

  // Wire Weapons & Engine
  bindProfileCheckbox("wpn-gun-enabled", (p, v) => (p.weapons.gunfire_enabled = v));
  bindProfileSlider("wpn-recoil", "lbl-wpn-recoil", (v) => `${Math.round(v * 100)}%`, (p, v) => (p.weapons.gunfire_recoil_gain = v));
  bindProfileSlider("wpn-freq", "lbl-wpn-freq", (v) => `${Math.round(v)} Hz`, (p, v) => (p.weapons.gunfire_freq_hz = Math.round(v)));
  bindProfileSlider("wpn-amp", "lbl-wpn-amp", (v) => `${Math.round(v)}°`, (p, v) => (p.weapons.gunfire_amp_deg = Math.round(v)));
  bindProfileCheckbox("wpn-ord-enabled", (p, v) => (p.weapons.ordnance_thump_enabled = v));
  bindProfileCheckbox("eng-enabled", (p, v) => (p.engine.enabled = v));
  bindProfileCheckbox("eng-gnd-only", (p, v) => (p.engine.ground_only = v));
  bindProfileSlider("eng-amp", "lbl-eng-amp", (v) => `${Math.round(v)}°`, (p, v) => (p.engine.max_amp_deg = Math.round(v)));

  // Profile switching / cloning
  $("sel-profile").addEventListener("change", async (e) => {
    const res = await api("POST", "/api/profiles/select", { profile_id: e.target.value });
    state.active_profile = res.active_profile;
    renderProfileControls();
    showToast(`Switched profile to ${state.active_profile.name}`);
  });

  $("chk-auto-switch").addEventListener("change", async (e) => {
    state.config.auto_switch_profile = e.target.checked;
    await api("PUT", "/api/config/auto_switch", { enabled: e.target.checked });
  });

  $("btn-clone-profile").addEventListener("click", async () => {
    const newName = $("clone-name").value.trim();
    if (!newName) return showToast("Enter a name for the new profile.");
    const patterns = $("clone-patterns").value.split(",").map((s) => s.trim()).filter(Boolean);
    const res = await api("POST", "/api/profiles/clone", {
      source_id: state.active_profile.id,
      new_name: newName,
      auto_match_patterns: patterns,
    });
    state.profiles = res.profiles;
    state.active_profile = res.profile;
    $("clone-name").value = "";
    $("clone-patterns").value = "";
    renderProfileControls();
    showToast(`Created profile "${res.profile.name}"`);
  });

  // --- Hardware Calibration ---
  function renderHardwareControls() {
    const hw = state.config.hardware;
    const sel = $("hw-port");
    sel.innerHTML = "";
    const autoOpt = document.createElement("option");
    autoOpt.value = "";
    autoOpt.textContent = "Auto-detect MAIRA SBT";
    sel.appendChild(autoOpt);
    state.ports.forEach((p) => {
      const opt = document.createElement("option");
      opt.value = p.device;
      opt.textContent = `${p.device} — ${p.description}`;
      if (hw.com_port === p.device) opt.selected = true;
      sel.appendChild(opt);
    });
    if (!hw.com_port) sel.value = "";

    setRange("hw-min", hw.min_deg, "lbl-hw-min", (v) => `${Math.round(v)}°`);
    setRange("hw-neu", hw.neutral_deg, "lbl-hw-neu", (v) => `${Math.round(v)}°`);
    setRange("hw-max", hw.max_deg, "lbl-hw-max", (v) => `${Math.round(v)}°`);
    setRange("hw-speed", hw.max_speed_deg_s, "lbl-hw-speed", (v) => `${Math.round(v)}°/s`);
    $("hw-release").max = Math.round(hw.neutral_deg);
    $("hw-release").value = hw.release_deg ?? 40;
    updateReleaseAngleLabel(hw);
    $("hw-release-mode").value = hw.release_mode || "toggle";
    const modLbl = hw.release_modifier_label || hw.release_modifier || "";
    const trigLbl = hw.release_keybind_label || hw.release_keybind || "";
    $("lbl-release-mod").textContent = modLbl || "None";
    $("lbl-release-trig").textContent = trigLbl || "Not bound";
    const comboLbl = formatCombinedReleaseLabel(hw);
    const badge = $("badge-release-bind");
    badge.className = "pill " + (trigLbl ? "info" : "");
    badge.textContent = trigLbl
      ? `Keybind: ${comboLbl} (${(hw.release_mode || "toggle").toUpperCase()})`
      : modLbl
        ? `Modifier Set (${modLbl}) — Bind Trigger`
        : "Keybind: Not Bound";
    $("pill-mod-held").style.display = modLbl ? "inline-flex" : "none";
    $("hw-inverted").checked = hw.inverted_arms;
    $("hw-autoconnect").checked = hw.auto_connect;
    updateRelaxBtn();
  }

  function formatCombinedReleaseLabel(hw) {
    if (!hw) return "";
    const modLbl = hw.release_modifier_label || hw.release_modifier || "";
    const trigLbl = hw.release_keybind_label || hw.release_keybind || "";
    if (modLbl && trigLbl) return `${modLbl} + ${trigLbl}`;
    return trigLbl || "";
  }

  function updateReleaseAngleLabel(hw) {
    const rel = Math.round(hw.release_deg ?? 40);
    const diff = rel - Math.round(hw.min_deg);
    const note = diff < 0 ? `${Math.abs(diff)}° past flight Min` : diff === 0 ? "at flight Min" : `${diff}° above flight Min`;
    $("lbl-hw-release").textContent = `${rel}° (${note})`;
  }

  function queueHardwareSave() {
    clearTimeout(hwSaveTimer);
    hwSaveTimer = setTimeout(async () => {
      try {
        const res = await api("PUT", "/api/hardware", state.config.hardware);
        state.config.hardware = res.hardware;
        renderHardwareControls();
      } catch (err) {
        showToast("Calibration error: " + err.message);
      }
    }, 150);
  }

  ["hw-min", "hw-neu", "hw-max", "hw-speed", "hw-release"].forEach((id) => {
    $(id).addEventListener("input", () => {
      const hw = state.config.hardware;
      hw.min_deg = Number($("hw-min").value);
      hw.neutral_deg = Number($("hw-neu").value);
      hw.max_deg = Number($("hw-max").value);
      hw.max_speed_deg_s = Number($("hw-speed").value);
      hw.release_deg = Math.min(hw.neutral_deg, Number($("hw-release").value));
      $("hw-release").max = Math.round(hw.neutral_deg);
      $("lbl-hw-min").textContent = `${Math.round(hw.min_deg)}°`;
      $("lbl-hw-neu").textContent = `${Math.round(hw.neutral_deg)}°`;
      $("lbl-hw-max").textContent = `${Math.round(hw.max_deg)}°`;
      $("lbl-hw-speed").textContent = `${Math.round(hw.max_speed_deg_s)}°/s`;
      updateReleaseAngleLabel(hw);
      updateRelaxBtn();
      queueHardwareSave();
    });
  });

  $("hw-release-mode").addEventListener("change", (e) => {
    state.config.hardware.release_mode = e.target.value;
    queueHardwareSave();
  });

  let capturingTarget = null;

  async function startBindCapture(target) {
    const isMod = target === "modifier";
    const btn = isMod ? $("btn-bind-modifier") : $("btn-bind-release");
    const defaultText = isMod ? "Bind Modifier" : "Bind Trigger";
    const hint = $("bind-status-hint");

    if (capturingTarget === target) {
      await api("POST", "/api/hotkeys/cancel");
      return;
    }
    if (capturingTarget !== null) {
      await api("POST", "/api/hotkeys/cancel");
    }

    capturingTarget = target;
    btn.textContent = "Listening... (Esc to cancel)";
    hint.textContent = isMod
      ? "Press the HOTAS button, button-box switch, POV hat, or key you want to HOLD as Modifier..."
      : "Press the Gear-Falcon / HOTAS / keyboard button you want to press as Trigger...";
    try {
      const res = await api("POST", "/api/hotkeys/capture", { target });
      if (res.captured) {
        state.config.hardware = res.hardware;
        renderHardwareControls();
        const lbl = isMod ? res.hardware.release_modifier_label : res.hardware.release_keybind_label;
        showToast(`Bound ${isMod ? "Modifier" : "Trigger"} to ${lbl}`);
        hint.textContent = "Works globally across any controllers in DCS VR. Hold Modifier first, then press Trigger.";
      } else if (res.error) {
        showToast(res.error);
        hint.textContent = res.error;
      } else {
        showToast("Keybind capture cancelled or timed out");
        hint.textContent = "Works globally across any controllers in DCS VR. Hold Modifier first, then press Trigger.";
      }
    } catch (err) {
      showToast("Bind failed: " + err.message);
    } finally {
      if (capturingTarget === target) capturingTarget = null;
      btn.textContent = defaultText;
    }
  }

  $("btn-bind-modifier").addEventListener("click", () => startBindCapture("modifier"));
  $("btn-bind-release").addEventListener("click", () => startBindCapture("trigger"));

  $("btn-clear-modifier").addEventListener("click", async () => {
    const res = await api("POST", "/api/hotkeys/clear", { target: "modifier" });
    state.config.hardware = res.hardware;
    renderHardwareControls();
    showToast("Cleared Modifier (single-button mode)");
  });

  $("btn-clear-release").addEventListener("click", async () => {
    const res = await api("POST", "/api/hotkeys/clear", { target: "trigger" });
    state.config.hardware = res.hardware;
    renderHardwareControls();
    showToast("Cleared Trigger binding");
  });

  $("hw-port").addEventListener("change", (e) => {
    state.config.hardware.com_port = e.target.value;
    queueHardwareSave();
  });
  $("hw-inverted").addEventListener("change", (e) => {
    state.config.hardware.inverted_arms = e.target.checked;
    queueHardwareSave();
  });
  $("hw-autoconnect").addEventListener("change", (e) => {
    state.config.hardware.auto_connect = e.target.checked;
    queueHardwareSave();
  });

  $("btn-refresh-ports").addEventListener("click", async () => {
    const res = await api("GET", "/api/hardware/ports");
    state.ports = res.ports;
    renderHardwareControls();
    showToast(`Found ${res.ports.length} serial port(s)`);
  });

  $("btn-connect").addEventListener("click", async () => {
    showToast("Probing COM ports for MAIRA SBT...");
    const res = await api("POST", "/api/hardware/connect");
    if (res.connected) showToast(`Connected to MAIRA SBT on ${res.port}`);
    else showToast(res.last_error || "Could not connect to MAIRA SBT");
  });

  $("btn-disconnect").addEventListener("click", async () => {
    await api("POST", "/api/hardware/disconnect");
    showToast("Disconnected from MAIRA SBT");
  });

  document.querySelectorAll("[data-test]").forEach((btn) => {
    btn.addEventListener("click", async () => {
      const kind = btn.dataset.test;
      await api("POST", `/api/test/${kind}`);
      showToast(kind === "stop" ? "Stopped bench test" : `Running bench test: ${kind}`);
    });
  });

  // --- Relax & Diagnostics ---
  $("btn-relax").addEventListener("click", async () => {
    const next = !state.config.relaxed_mode;
    const res = await api("POST", "/api/relax", { relaxed: next });
    state.config.relaxed_mode = res.relaxed;
    updateRelaxBtn();
  });

  function updateRelaxBtn() {
    const btn = $("btn-relax");
    const relaxed = !!state.config?.relaxed_mode;
    const hw = state.config?.hardware;
    const relDeg = Math.round(hw?.release_deg ?? 40);
    const bindLbl = formatCombinedReleaseLabel(hw);
    btn.classList.toggle("active", relaxed);
    if (relaxed) {
      btn.textContent = `RELEASED (${relDeg}°)`;
    } else {
      btn.textContent = bindLbl ? `Release Harness [${bindLbl}]` : "Release Harness";
    }
  }

  $("btn-reset-obs").addEventListener("click", async () => {
    await api("POST", "/api/diagnostics/reset");
    showToast("Observed G & AoA ranges reset");
  });

  // --- Sandbox ---
  function renderSandbox() {
    const sb = state.sandbox;
    if (!sb) return;
    $("sb-enabled").checked = sb.enabled;
    setRange("sb-ay", sb.ay_g, "lbl-sb-g", (v) => `${v.toFixed(1)} G`);
    setRange("sb-aoa", sb.aoa_deg, "lbl-sb-aoa", (v) => `${v.toFixed(1)}°`);
    setRange("sb-ias", sb.ias_kts, "lbl-sb-ias", (v) => `${Math.round(v)} kts`);
    setRange("sb-roll", sb.roll_rate_deg_s, "lbl-sb-roll", (v) => `${Math.round(v)}°/s`);
    setRange("sb-slip", sb.slip, "lbl-sb-slip", (v) => v.toFixed(2));
    setRange("sb-ax", sb.ax_g, "lbl-sb-ax", (v) => `${v.toFixed(2)} G`);
    $("sb-ground").checked = sb.on_ground;
  }

  async function pushSandbox() {
    await api("PUT", "/api/sandbox", state.sandbox);
  }

  $("sb-enabled").addEventListener("change", (e) => {
    state.sandbox.enabled = e.target.checked;
    pushSandbox();
  });
  $("sb-ground").addEventListener("change", (e) => {
    state.sandbox.on_ground = e.target.checked;
    pushSandbox();
  });
  [
    ["sb-ay", "lbl-sb-g", (v) => `${v.toFixed(1)} G`, "ay_g"],
    ["sb-aoa", "lbl-sb-aoa", (v) => `${v.toFixed(1)}°`, "aoa_deg"],
    ["sb-ias", "lbl-sb-ias", (v) => `${Math.round(v)} kts`, "ias_kts"],
    ["sb-roll", "lbl-sb-roll", (v) => `${Math.round(v)}°/s`, "roll_rate_deg_s"],
    ["sb-slip", "lbl-sb-slip", (v) => v.toFixed(2), "slip"],
    ["sb-ax", "lbl-sb-ax", (v) => `${v.toFixed(2)} G`, "ax_g"],
  ].forEach(([id, lbl, fmt, key]) => {
    $(id).addEventListener("input", (e) => {
      const v = Number(e.target.value);
      $(lbl).textContent = fmt(v);
      state.sandbox[key] = v;
      pushSandbox();
    });
  });

  const fireBtn = $("btn-sb-fire");
  const setFire = (on) => {
    if (!state.sandbox) return;
    state.sandbox.gunfire = on;
    pushSandbox();
  };
  fireBtn.addEventListener("mousedown", () => setFire(true));
  fireBtn.addEventListener("mouseup", () => setFire(false));
  fireBtn.addEventListener("mouseleave", () => setFire(false));
  fireBtn.addEventListener("touchstart", (e) => { e.preventDefault(); setFire(true); });
  fireBtn.addEventListener("touchend", () => setFire(false));

  $("btn-sb-reset").addEventListener("click", () => {
    Object.assign(state.sandbox, {
      ay_g: 1.0, ax_g: 0.0, az_g: 0.0, aoa_deg: 2.0,
      ias_kts: 220.0, roll_rate_deg_s: 0.0, slip: 0.0, on_ground: false, gunfire: false,
    });
    renderSandbox();
    pushSandbox();
  });

  // --- DCS Installer ---
  async function loadDcsStatus() {
    try {
      const custom = $("dcs-custom-path").value.trim();
      const url = custom ? `/api/dcs/status?custom_path=${encodeURIComponent(custom)}` : "/api/dcs/status";
      const data = await api("GET", url);
      renderDcsTargets(data.targets);
    } catch (err) {
      showToast("DCS scan error: " + err.message);
    }
  }

  function renderDcsTargets(targets) {
    const container = $("dcs-targets");
    container.innerHTML = "";
    targets.forEach((t) => {
      const div = document.createElement("div");
      div.className = "dcs-target";
      const ready = t.script_copied && t.hook_installed;
      div.innerHTML = `
        <div>
          <div style="font-weight:700; margin-bottom:2px;">${t.name} <span class="pill ${ready ? "ok" : "warn"}" style="margin-left:6px; padding:2px 8px;">${ready ? "Hook Installed" : "Not Installed"}</span></div>
          <div class="muted" style="font-family:var(--mono);">${t.path}</div>
        </div>
        <div class="btn-row">
          <button class="btn btn-primary" data-install="${t.path}">${ready ? "Update Hook" : "Install Hook"}</button>
          ${ready ? `<button class="btn btn-danger" data-uninstall="${t.path}">Uninstall</button>` : ""}
        </div>
      `;
      container.appendChild(div);
    });

    container.querySelectorAll("[data-install]").forEach((btn) => {
      btn.addEventListener("click", async () => {
        try {
          const res = await api("POST", "/api/dcs/install", { dcs_dir: btn.dataset.install });
          renderDcsTargets(res.targets);
          showToast("Installed FlightTensioner hook into DCS Export.lua!");
        } catch (err) {
          showToast("Install failed: " + err.message);
        }
      });
    });

    container.querySelectorAll("[data-uninstall]").forEach((btn) => {
      btn.addEventListener("click", async () => {
        try {
          const res = await api("POST", "/api/dcs/uninstall", { dcs_dir: btn.dataset.uninstall });
          renderDcsTargets(res.targets);
          showToast("Removed FlightTensioner hook from Export.lua");
        } catch (err) {
          showToast("Uninstall failed: " + err.message);
        }
      });
    });
  }

  $("btn-refresh-dcs").addEventListener("click", loadDcsStatus);
  $("btn-dcs-custom-install").addEventListener("click", async () => {
    const p = $("dcs-custom-path").value.trim();
    if (!p) return showToast("Enter a DCS Saved Games folder path first.");
    try {
      const res = await api("POST", "/api/dcs/install", { dcs_dir: p });
      renderDcsTargets(res.targets);
      showToast("Installed hook to custom DCS folder!");
    } catch (err) {
      showToast("Install failed: " + err.message);
    }
  });

  // --- Live Telemetry Updates (WebSocket) ---
  function applySnapshot(s) {
    state.snapshot = s;
    const hw = s.hardware;
    const dcs = s.dcs;
    const t = s.telemetry;
    const o = s.output;

    // Hardware pill
    const pillHw = $("pill-hw");
    pillHw.className = "pill " + (hw.connected ? "ok" : "warn");
    $("pill-hw-text").textContent = hw.connected
      ? `SBT: ${hw.port}${hw.mock_mode ? " (MOCK)" : ""}`
      : "SBT: Disconnected";
    $("hw-error").textContent = hw.connected ? "" : (hw.last_error || "");

    // Live Modifier Held indicator
    const modPill = $("pill-mod-held");
    if (hw.release_modifier) {
      modPill.style.display = "inline-flex";
      modPill.className = "pill " + (hw.modifier_held ? "ok" : "");
      $("pill-mod-held-text").textContent = hw.modifier_held ? "MODIFIER HELD" : "Modifier Idle";
    } else {
      modPill.style.display = "none";
    }

    // DCS pill
    const pillDcs = $("pill-dcs");
    const dcsClass = dcs.status === "live" ? "ok" : dcs.status === "sandbox" ? "info" : dcs.status === "paused" ? "warn" : "";
    pillDcs.className = "pill " + dcsClass;
    $("pill-dcs-text").textContent = `DCS: ${dcs.status.toUpperCase()}`;

    // Air / Ground pill
    const pillAir = $("pill-air");
    pillAir.className = "pill " + (dcs.on_ground ? "warn" : "info");
    $("pill-air-text").textContent = dcs.on_ground ? "GROUND" : "AIR";

    // Profile pill & auto-switch sync
    $("pill-profile-text").textContent = s.profile.name;
    if (state.active_profile && s.profile.id !== state.active_profile.id) {
      loadFullState();
    }
    if (state.config && state.config.relaxed_mode !== s.profile.relaxed) {
      state.config.relaxed_mode = s.profile.relaxed;
      updateRelaxBtn();
    }

    // Vertical G bar (-2G to +7G)
    $("val-g").textContent = `${t.ay_g.toFixed(2)} G`;
    const gPct = Math.max(0, Math.min(100, ((t.ay_g - -2.0) / 9.0) * 100));
    const oneGPct = (3.0 / 9.0) * 100;
    const barG = $("bar-g");
    if (t.ay_g >= 1.0) {
      barG.style.left = `${oneGPct}%`;
      barG.style.width = `${Math.max(0, gPct - oneGPct)}%`;
      barG.style.background = t.ay_g > 5.0 ? "var(--red)" : t.ay_g > 3.0 ? "var(--amber)" : "var(--green)";
    } else {
      barG.style.left = `${gPct}%`;
      barG.style.width = `${Math.max(0, oneGPct - gPct)}%`;
      barG.style.background = "var(--cyan)";
    }
    $("range-g").textContent = `Obs: ${s.ranges.min_ay_g.toFixed(1)} / ${s.ranges.max_ay_g.toFixed(1)} G`;

    // AoA bar (0 to 24 deg)
    $("val-aoa").textContent = `${t.aoa_deg.toFixed(1)}°`;
    const aoaPct = Math.max(0, Math.min(100, (t.aoa_deg / 24.0) * 100));
    const barAoa = $("bar-aoa");
    barAoa.style.width = `${aoaPct}%`;
    barAoa.style.background = o.buffet_intensity > 0.65 ? "var(--red)" : o.buffet_intensity > 0 ? "var(--amber)" : "var(--cyan)";
    $("val-ias").textContent = `IAS: ${Math.round(t.ias_kts)} kts`;
    $("val-buffet-pct").textContent = `Buffet: ${Math.round(o.buffet_intensity * 100)}%`;

    // Servo bars (span down to min(min_deg, release_deg) so release slack shows clearly)
    const lowDeg = Math.min(hw.min_deg, hw.release_deg ?? hw.min_deg);
    const span = Math.max(1, hw.max_deg - lowDeg);
    const neuPct = ((hw.neutral_deg - lowDeg) / span) * 100;
    $("marker-l-neu").style.left = `${neuPct}%`;
    $("marker-r-neu").style.left = `${neuPct}%`;
    $("bar-l").style.width = `${Math.max(0, Math.min(100, ((o.left_deg - lowDeg) / span) * 100))}%`;
    $("bar-r").style.width = `${Math.max(0, Math.min(100, ((o.right_deg - lowDeg) / span) * 100))}%`;
    $("val-l-deg").textContent = `${o.left_deg.toFixed(1)}°`;
    $("val-r-deg").textContent = `${o.right_deg.toFixed(1)}°`;

    const vibEl = $("val-vib");
    if (o.left_vib_freq_hz > 0 || o.right_vib_freq_hz > 0) {
      vibEl.className = "pill warn";
      vibEl.textContent = `${o.active_vib_source.toUpperCase()} ${o.left_vib_freq_hz}Hz ${o.left_vib_amp_deg}°/${o.right_vib_amp_deg}°`;
    } else {
      vibEl.className = "pill";
      vibEl.textContent = "Vib: Off";
    }

    // Cue breakdown
    const cb = o.cue_breakdown || {};
    $("cue-vg").textContent = (cb.vertical_g ?? 0).toFixed(2);
    $("cue-rs").textContent = (cb.roll_slip ?? 0).toFixed(2);
    $("cue-surge").textContent = (cb.surge ?? 0).toFixed(2);
    $("cue-td").textContent = ((cb.touchdown ?? 0) + (cb.ordnance ?? 0)).toFixed(2);
    $("cue-gun").textContent = (cb.gunfire ?? 0).toFixed(2);
    $("val-aircraft").textContent = `Aircraft: ${dcs.aircraft || "—"}`;

    // Raw telemetry grid (DCS tab)
    $("val-pkt-count").textContent = `Packets: ${dcs.packet_count}`;
    const rawGrid = $("raw-telemetry-grid");
    if (rawGrid) {
      const entries = [
        ["ax (surge)", `${t.ax_g.toFixed(3)} G`],
        ["ay (vert)", `${t.ay_g.toFixed(3)} G`],
        ["az (lat)", `${t.az_g.toFixed(3)} G`],
        ["AoA", `${t.aoa_deg.toFixed(2)}°`],
        ["IAS", `${t.ias_kts.toFixed(1)} kts`],
        ["TAS", `${t.tas_kts.toFixed(1)} kts`],
        ["Vert Vel", `${t.vv_ms.toFixed(2)} m/s`],
        ["AGL", `${t.agl_m.toFixed(1)} m`],
        ["Pitch", `${t.pitch_deg.toFixed(1)}°`],
        ["Bank", `${t.bank_deg.toFixed(1)}°`],
        ["Roll Rate", `${t.roll_rate_deg_s.toFixed(1)}°/s`],
        ["Slip Ball", t.slip.toFixed(3)],
        ["RPM", `${t.rpm_pct.toFixed(1)}%`],
        ["On Ground", dcs.on_ground ? "YES" : "NO"],
        ["Gunfire", t.gunfire ? "FIRING" : "OFF"],
        ["Max AoA", `${s.ranges.max_aoa_deg.toFixed(1)}°`],
      ];
      rawGrid.innerHTML = entries
        .map(([k, v]) => `<div class="raw-cell"><span class="muted">${k}</span><span>${v}</span></div>`)
        .join("");
    }

    drawGCurve();
  }

  function connectWebSocket() {
    const proto = location.protocol === "https:" ? "wss:" : "ws:";
    const ws = new WebSocket(`${proto}//${location.host}/ws/telemetry`);
    ws.onmessage = (ev) => {
      try {
        applySnapshot(JSON.parse(ev.data));
      } catch (_) {}
    };
    ws.onclose = () => setTimeout(connectWebSocket, 1200);
  }

  async function loadFullState() {
    const data = await api("GET", "/api/state");
    state.config = data.config;
    state.profiles = data.profiles;
    state.active_profile = data.active_profile;
    state.sandbox = data.sandbox;
    state.ports = data.ports;
    renderProfileControls();
    renderHardwareControls();
    renderSandbox();
    updateRelaxBtn();
    if (data.snapshot) applySnapshot(data.snapshot);
  }

  loadFullState().then(() => {
    connectWebSocket();
    loadDcsStatus();
  });
})();
