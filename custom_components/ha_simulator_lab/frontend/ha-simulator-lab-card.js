/**
 * HA Simulator Lab — Sidebar Panel & Lovelace Studio Card
 *
 * Generic, vendor-agnostic control plane for building and simulating
 * virtual smart homes across 13 native Home Assistant platforms.
 */

const CARD_VERSION = (() => {
  try {
    return new URL(import.meta.url).searchParams.get("v") || "0.1.0";
  } catch {
    return "0.1.0";
  }
})();
const DOMAIN = "ha_simulator_lab";

function escapeHtml(val) {
  if (val === undefined || val === null) return "";
  return String(val)
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;")
    .replace(/'/g, "&#039;");
}

function num(val, fallback = 0) {
  const n = Number(val);
  return Number.isFinite(n) ? n : fallback;
}

class HaSimulatorLabStudio extends HTMLElement {
  constructor() {
    super();
    this.attachShadow({ mode: "open" });
    this._hass = null;
    this._config = {};
    this._isPanel = false;
    this._narrow = false;
    this._activeTab = "builder";
    this._data = null;
    this._loading = false;
    this._error = "";
    this._toast = null;
    this._toastTimer = null;
    this._filterRoom = "";
    this._filterPlatform = "";
    this._filterQuery = "";
    this._camRev = 0;
    this._exportText = "";
    this._confirmReset = false;
    this._confirmResetTimer = null;
    this._addModalOpen = false;
    this._addForm = { template_id: "light", name: "", area_id: "" };
    this._genCounts = {
      light: 4,
      motion_sensor: 2,
      switch: 2,
      camera: 1,
      climate: 1,
    };
    this._genDist = "even";
    this._genSeed = "";
    this._cloneUrl = "";
    this._cloneToken = "";
    this._cloneAnonymize = true;
    this._cloneReplace = false;
    this._cloneDomains = new Set();
    this._cloneDomainsInit = false;
    this._cloneResult = null;
    this._cloneBusy = false;
    this._uploadFiles = [];
    this._uploadAnonymize = true;
    this._uploadReplace = false;
    this._uploadResult = null;
    this._uploadBusy = false;
    this._dragOver = false;
    this._orch = null;
    this._orchLoading = false;
    this._packSpawn = { pack_id: "", template_id: "", name: "" };
    this._eventsBound = false;
  }

  setConfig(config) {
    this._config = config || {};
  }

  set narrow(val) {
    const next = Boolean(val);
    if (next !== this._narrow) {
      this._narrow = next;
      this._render();
    }
  }

  set hass(hass) {
    this._hass = hass;
    if (!this._eventsBound && this.shadowRoot) {
      this._eventsBound = true;
      this.shadowRoot.addEventListener("click", (e) => this._onClick(e));
      this.shadowRoot.addEventListener("change", (e) => this._onChange(e));
      this.shadowRoot.addEventListener("input", (e) => this._onInput(e));
      this.shadowRoot.addEventListener("keydown", (e) => this._onKeyDown(e));
      this.shadowRoot.addEventListener("dragenter", (e) => this._onDragOver(e));
      this.shadowRoot.addEventListener("dragover", (e) => this._onDragOver(e));
      this.shadowRoot.addEventListener("dragleave", (e) => this._onDragLeave(e));
      this.shadowRoot.addEventListener("drop", (e) => this._onDrop(e));
    }
    if (!this._data && !this._loading) {
      this._loadState();
    }
  }

  getCardSize() {
    return 6;
  }

  _showToast(msg, kind = "info") {
    this._toast = { msg, kind };
    clearTimeout(this._toastTimer);
    this._toastTimer = setTimeout(() => {
      this._toast = null;
      this._render();
    }, 3500);
    this._render();
  }

  async _ws(cmd, payload = {}) {
    if (!this._hass) throw new Error("Home Assistant connection not ready");
    return this._hass.callWS({ type: `${DOMAIN}/${cmd}`, ...payload });
  }

  async _loadState(silent = false) {
    if (!silent) {
      this._loading = true;
      this._error = "";
      this._render();
    }
    try {
      this._data = await this._ws("get_state");
      if (!this._cloneDomainsInit && Array.isArray(this._data?.cloneable_domains)) {
        this._cloneDomains = new Set(this._data.cloneable_domains);
        this._cloneDomainsInit = true;
      }
    } catch (err) {
      this._error = err?.message || String(err);
    } finally {
      this._loading = false;
      this._render();
    }
  }

  async _onClick(e) {
    const btn = e.target.closest("[data-action]");
    if (!btn) return;
    const action = btn.getAttribute("data-action");
    const devId = btn.getAttribute("data-device-id") || "";

    try {
      if (action === "tab") {
        this._activeTab = btn.getAttribute("data-tab") || "builder";
        if (this._activeTab === "packs" && !this._orch && !this._orchLoading) {
          await this._loadOrchestrator();
        }
        this._render();
        return;
      }
      if (action === "refresh") {
        this._camRev += 1;
        await this._loadState();
        if (this._activeTab === "packs") {
          await this._loadOrchestrator();
        }
        return;
      }
      if (action === "apply-preset") {
        const pid = btn.getAttribute("data-preset-id");
        const res = await this._ws("apply_preset", { preset_id: pid });
        this._showToast(
          `Applied preset: +${num(res.floors_created)} floors, +${num(res.areas_created)} rooms`,
          "success"
        );
        await this._loadState(true);
        return;
      }
      if (action === "create-room") {
        const nameEl = this.shadowRoot.querySelector('input[data-role="room-name"]');
        const floorEl = this.shadowRoot.querySelector('select[data-role="room-floor"]');
        const name = (nameEl?.value || "").trim();
        if (!name) {
          this._showToast("Enter a room name first", "warn");
          return;
        }
        await this._ws("create_room", { name, floor_id: floorEl?.value || null });
        if (nameEl) nameEl.value = "";
        this._showToast(`Added room "${name}"`, "success");
        await this._loadState(true);
        return;
      }
      if (action === "generate-devices") {
        const counts = {};
        for (const [tid, qty] of Object.entries(this._genCounts)) {
          if (num(qty, 0) > 0) counts[tid] = Math.floor(num(qty, 0));
        }
        const seedVal = this._genSeed.trim() === "" ? null : Math.floor(num(this._genSeed, 0));
        const res = await this._ws("generate_devices", {
          counts,
          distribution: this._genDist,
          seed: seedVal,
        });
        this._showToast(`Generated ${num(res.created_count)} virtual devices`, "success");
        await this._loadState(true);
        return;
      }
      if (action === "hh-toggle") {
        const nextEnabled = btn.getAttribute("data-next-enabled") === "true";
        await this._ws("update_household_sim", { enabled: nextEnabled });
        await this._loadState(true);
        return;
      }
      if (action === "hh-step") {
        this._camRev += 1;
        await this._ws("update_household_sim", { step_now: true });
        await this._loadState(true);
        return;
      }
      if (action === "open-add-modal") {
        this._addModalOpen = true;
        this._render();
        return;
      }
      if (action === "close-add-modal") {
        this._addModalOpen = false;
        this._render();
        return;
      }
      if (action === "modal-backdrop") {
        if (e.target.classList?.contains("modal-backdrop")) {
          this._addModalOpen = false;
          this._render();
        }
        return;
      }
      if (action === "submit-add-device") {
        const name = (this._addForm.name || "").trim();
        if (!name) {
          this._showToast("Enter a device name", "warn");
          return;
        }
        await this._ws("add_device", {
          template_id: this._addForm.template_id,
          name,
          area_id: this._addForm.area_id || null,
        });
        this._camRev += 1;
        this._addModalOpen = false;
        this._addForm = { ...this._addForm, name: "" };
        this._showToast(`Created "${name}"`, "success");
        await this._loadState(true);
        return;
      }
      if (action === "delete-device") {
        await this._ws("remove_device", { device_id: devId });
        this._showToast("Removed virtual device", "info");
        await this._loadState(true);
        return;
      }
      if (action === "reset-devices") {
        if (!this._confirmReset) {
          this._confirmReset = true;
          clearTimeout(this._confirmResetTimer);
          this._confirmResetTimer = setTimeout(() => {
            this._confirmReset = false;
            this._render();
          }, 4000);
          this._showToast("Click again within 4s to remove all virtual devices", "warn");
          return;
        }
        this._confirmReset = false;
        clearTimeout(this._confirmResetTimer);
        const res = await this._ws("reset_devices");
        this._showToast(`Removed ${num(res.removed)} virtual devices`, "info");
        await this._loadState(true);
        return;
      }
      if (action === "dev-toggle") {
        const field = btn.getAttribute("data-field") || "is_on";
        const nextVal = btn.getAttribute("data-next-val") === "true";
        this._camRev += 1;
        await this._ws("update_device", { device_id: devId, payload: { state: { [field]: nextVal } } });
        await this._loadState(true);
        return;
      }
      if (action === "dev-set-state") {
        const field = btn.getAttribute("data-field");
        const val = btn.getAttribute("data-val");
        this._camRev += 1;
        await this._ws("update_device", { device_id: devId, payload: { state: { [field]: val } } });
        await this._loadState(true);
        return;
      }
      if (action === "dev-apply-num") {
        const field = btn.getAttribute("data-field") || "value";
        const inp = this.shadowRoot.querySelector(
          `input[data-num-for="${CSS.escape(devId)}"][data-field="${CSS.escape(field)}"]`
        );
        if (inp) {
          await this._ws("update_device", {
            device_id: devId,
            payload: { state: { [field]: num(inp.value, 0) } },
          });
          await this._loadState(true);
        }
        return;
      }
      if (action === "export-profile") {
        const profile = await this._ws("export_profile", { name: "HA Simulator Lab Profile" });
        this._exportText = JSON.stringify(profile, null, 2);
        this._showToast("Profile exported below", "success");
        this._render();
        return;
      }
      if (action === "copy-export") {
        if (!this._exportText) return;
        await navigator.clipboard.writeText(this._exportText);
        this._showToast("Profile JSON copied to clipboard", "success");
        return;
      }
      if (action === "download-export") {
        if (!this._exportText) return;
        const blob = new Blob([this._exportText], { type: "application/json" });
        const url = URL.createObjectURL(blob);
        const link = document.createElement("a");
        link.href = url;
        link.download = "ha-simulator-lab-profile.json";
        link.click();
        setTimeout(() => URL.revokeObjectURL(url), 1000);
        this._showToast("Downloaded ha-simulator-lab-profile.json", "success");
        return;
      }
      if (action === "import-profile") {
        const replace = btn.getAttribute("data-replace") === "true";
        const box = this.shadowRoot.querySelector('textarea[data-role="import-json"]');
        const raw = (box?.value || "").trim();
        if (!raw) {
          this._showToast("Paste a profile JSON first", "warn");
          return;
        }
        const profile = JSON.parse(raw);
        const res = await this._ws("import_profile", { profile, replace });
        this._showToast(
          `Imported ${num(res.devices_created)} devices (+${num(res.areas_created)} rooms)`,
          "success"
        );
        await this._loadState(true);
        return;
      }
      if (action === "clone-domains-all") {
        this._cloneDomains = new Set(this._data?.cloneable_domains || []);
        this._render();
        return;
      }
      if (action === "clone-domains-none") {
        this._cloneDomains = new Set();
        this._render();
        return;
      }
      if (action === "run-clone") {
        const dryRun = btn.getAttribute("data-dry-run") === "true";
        const haUrl = this._cloneUrl.trim();
        const token = this._cloneToken.trim();
        if (!haUrl || !token) {
          this._showToast("Enter both Home Assistant URL and access token", "warn");
          return;
        }
        this._cloneBusy = true;
        this._render();
        try {
          const res = await this._ws("clone_live_ha", {
            ha_url: haUrl,
            token,
            domains: [...this._cloneDomains],
            anonymize: this._cloneAnonymize,
            replace: this._cloneReplace,
            dry_run: dryRun,
          });
          this._cloneResult = res;
          if (!dryRun) {
            this._cloneToken = "";
            this._showToast(
              `Cloned ${num(res.imported?.devices_created)} devices (${res.registry_source})`,
              "success"
            );
            await this._loadState(true);
          } else {
            this._showToast(
              `Preview ready: ${num(res.summary?.devices)} devices found`,
              "info"
            );
          }
        } finally {
          this._cloneBusy = false;
          this._render();
        }
        return;
      }
      if (action === "browse-files") {
        const inp = this.shadowRoot.querySelector('input[data-action="upload-files"]');
        if (inp) inp.click();
        return;
      }
      if (action === "remove-upload-file") {
        const fname = btn.getAttribute("data-filename") || "";
        this._uploadFiles = this._uploadFiles.filter((f) => f.filename !== fname);
        this._uploadResult = null;
        this._render();
        return;
      }
      if (action === "clear-upload-files") {
        this._uploadFiles = [];
        this._uploadResult = null;
        this._render();
        return;
      }
      if (action === "run-file-import") {
        const dryRun = btn.getAttribute("data-dry-run") === "true";
        if (!this._uploadFiles.length) {
          this._showToast("Select one or more JSON files first", "warn");
          return;
        }
        this._uploadBusy = true;
        this._render();
        try {
          const res = await this._ws("import_files", {
            files: this._uploadFiles.map(({ filename, content }) => ({ filename, content })),
            domains: [...this._cloneDomains],
            anonymize: this._uploadAnonymize,
            replace: this._uploadReplace,
            dry_run: dryRun,
          });
          this._uploadResult = res;
          if (dryRun) {
            this._showToast(
              `Preview ready: ${num(res.detected_files?.length)} files analyzed`,
              "info"
            );
          } else {
            const devCreated = num(res.imported?.devices_created);
            const snapCount = num(res.saved_snapshots?.length);
            this._showToast(
              `Imported ${devCreated} devices, ${snapCount} protocol snapshots`,
              "success"
            );
            await this._loadState(true);
          }
        } finally {
          this._uploadBusy = false;
          this._render();
        }
        return;
      }
      if (action === "remove-snapshot") {
        const snapId = btn.getAttribute("data-snapshot-id") || "";
        if (!snapId) return;
        await this._ws("remove_snapshot", { snapshot_id: snapId });
        this._showToast("Removed protocol snapshot", "info");
        await this._loadState(true);
        return;
      }
      if (action === "orch-refresh") {
        await this._loadOrchestrator();
        return;
      }
      if (action === "orch-toggle-pack") {
        const packId = btn.getAttribute("data-pack-id") || "";
        const enable = btn.getAttribute("data-enable") === "true";
        await this._ws("orchestrator_action", {
          action: enable ? "enable_pack" : "disable_pack",
          pack_id: packId,
        });
        this._showToast(`${enable ? "Enabled" : "Disabled"} ${packId} pack`, "success");
        await this._loadOrchestrator();
        return;
      }
      if (action === "orch-spawn") {
        const packId = btn.getAttribute("data-pack-id") || "";
        const tmplEl = this.shadowRoot.querySelector(`select[data-spawn-tmpl="${CSS.escape(packId)}"]`);
        const nameEl = this.shadowRoot.querySelector(`input[data-spawn-name="${CSS.escape(packId)}"]`);
        const templateId = tmplEl?.value || "";
        const name = (nameEl?.value || "").trim();
        await this._ws("orchestrator_action", {
          action: "spawn_device",
          pack_id: packId,
          template_id: templateId,
          name,
        });
        if (nameEl) nameEl.value = "";
        this._showToast(`Spawned simulated ${packId} device`, "success");
        await this._loadOrchestrator();
        return;
      }
      if (action === "orch-delete-device") {
        const orchDevId = btn.getAttribute("data-device-id") || "";
        await this._ws("orchestrator_action", { action: "remove_device", device_id: orchDevId });
        this._showToast("Removed simulated endpoint", "info");
        await this._loadOrchestrator();
        return;
      }
    } catch (err) {
      this._showToast(err?.message || String(err), "error");
    }
  }

  async _onChange(e) {
    const el = e.target;
    const action = el.getAttribute("data-action");
    const devId = el.getAttribute("data-device-id") || "";

    try {
      if (action === "filter-room") {
        this._filterRoom = el.value;
        this._render();
        return;
      }
      if (action === "filter-platform") {
        this._filterPlatform = el.value;
        this._render();
        return;
      }
      if (action === "gen-dist") {
        this._genDist = el.value;
        return;
      }
      if (action === "gen-count") {
        const tid = el.getAttribute("data-template-id");
        this._genCounts[tid] = Math.max(0, Math.floor(num(el.value, 0)));
        return;
      }
      if (action === "add-field") {
        const field = el.getAttribute("data-field");
        this._addForm[field] = el.value;
        return;
      }
      if (action === "dev-select") {
        const field = el.getAttribute("data-field");
        this._camRev += 1;
        await this._ws("update_device", {
          device_id: devId,
          payload: { state: { [field]: el.value } },
        });
        await this._loadState(true);
        return;
      }
      if (action === "dev-range") {
        const field = el.getAttribute("data-field");
        const val = num(el.value, 0);
        const state = { [field]: field === "volume_level" ? Number((val / 100).toFixed(2)) : val };
        if (field === "brightness" || field === "percentage") state.is_on = val > 0;
        if (field === "position") state.is_closed = val === 0;
        await this._ws("update_device", { device_id: devId, payload: { state } });
        await this._loadState(true);
        return;
      }
      if (action === "hh-interval") {
        await this._ws("update_household_sim", { interval_seconds: num(el.value, 45) });
        await this._loadState(true);
        return;
      }
      if (action === "clone-anonymize") {
        this._cloneAnonymize = Boolean(el.checked);
        return;
      }
      if (action === "clone-replace") {
        this._cloneReplace = Boolean(el.checked);
        return;
      }
      if (action === "clone-domain") {
        const dom = el.getAttribute("data-domain");
        if (dom) {
          if (el.checked) this._cloneDomains.add(dom);
          else this._cloneDomains.delete(dom);
        }
        return;
      }
      if (action === "upload-anonymize") {
        this._uploadAnonymize = Boolean(el.checked);
        return;
      }
      if (action === "upload-replace") {
        this._uploadReplace = Boolean(el.checked);
        return;
      }
      if (action === "upload-files") {
        await this._ingestFiles(el.files);
        el.value = "";
        this._render();
        return;
      }
    } catch (err) {
      this._showToast(err?.message || String(err), "error");
    }
  }

  async _ingestFiles(fileList) {
    const files = Array.from(fileList || []);
    if (!files.length) return;
    const byName = new Map(this._uploadFiles.map((f) => [f.filename, f]));
    let added = 0;
    for (const f of files) {
      const text = await f.text();
      byName.set(f.name, { filename: f.name, content: text, size: num(f.size, text.length) });
      added += 1;
    }
    this._uploadFiles = [...byName.values()];
    this._uploadResult = null;
    this._showToast(
      `Loaded ${added} file${added === 1 ? "" : "s"}: ${files.map((f) => f.name).join(", ")}`,
      "info"
    );
  }

  _onDragOver(e) {
    const dz = e.target.closest?.('[data-dropzone="upload"]');
    if (!dz) return;
    e.preventDefault();
    e.stopPropagation();
    if (e.dataTransfer) e.dataTransfer.dropEffect = "copy";
    this._dragOver = true;
    dz.classList.add("drag-over");
  }

  _onDragLeave(e) {
    const dz = e.target.closest?.('[data-dropzone="upload"]');
    if (!dz) return;
    if (e.relatedTarget && dz.contains(e.relatedTarget)) return;
    e.preventDefault();
    this._dragOver = false;
    dz.classList.remove("drag-over");
  }

  async _onDrop(e) {
    const dz = e.target.closest?.('[data-dropzone="upload"]');
    if (!dz) return;
    e.preventDefault();
    e.stopPropagation();
    this._dragOver = false;
    dz.classList.remove("drag-over");
    try {
      const files = e.dataTransfer?.files;
      if (!files || !files.length) {
        this._showToast("No files found in drop", "warn");
        return;
      }
      await this._ingestFiles(files);
      this._render();
    } catch (err) {
      this._showToast(err?.message || String(err), "error");
    }
  }

  _onInput(e) {
    const el = e.target;
    const action = el.getAttribute("data-action");
    if (action === "add-field-input") {
      this._addForm[el.getAttribute("data-field")] = el.value;
    } else if (action === "gen-seed") {
      this._genSeed = el.value;
    } else if (action === "clone-url") {
      this._cloneUrl = el.value;
    } else if (action === "clone-token") {
      this._cloneToken = el.value;
    } else if (action === "filter-query") {
      const selStart = el.selectionStart;
      const selEnd = el.selectionEnd;
      this._filterQuery = el.value;
      this._render();
      const restored = this.shadowRoot.querySelector('input[data-action="filter-query"]');
      if (restored) {
        restored.focus();
        if (selStart !== null && selEnd !== null) {
          try {
            restored.setSelectionRange(selStart, selEnd);
          } catch {
            // search inputs on some engines may throw
          }
        }
      }
    }
  }

  _onKeyDown(e) {
    if (e.key === "Escape" && this._addModalOpen) {
      e.preventDefault();
      this._addModalOpen = false;
      this._render();
      return;
    }
    if (e.key === "Enter") {
      const target = e.target;
      if (target?.getAttribute?.("data-role") === "room-name") {
        e.preventDefault();
        this.shadowRoot.querySelector('button[data-action="create-room"]')?.click();
      } else if (this._addModalOpen && target?.closest?.(".modal-card") && target.tagName === "INPUT") {
        e.preventDefault();
        this.shadowRoot.querySelector('button[data-action="submit-add-device"]')?.click();
      }
    }
  }

  _renderBuilderTab() {
    const presets = this._data?.presets || {};
    const floors = this._data?.floors || [];
    const areas = this._data?.areas || [];
    const templates = this._data?.templates || {};
    const hh = this._data?.household_sim || {};

    return `
      <div class="grid-two">
        <div class="panel">
          <h3>Home Presets & Rooms</h3>
          <p class="muted">Create floors and rooms live in Home Assistant registries with zero YAML.</p>
          <div class="btn-row">
            ${Object.entries(presets)
              .map(
                ([pid, p]) =>
                  `<button class="btn primary" data-action="apply-preset" data-preset-id="${escapeHtml(pid)}">${escapeHtml(p.label)}</button>`
              )
              .join("")}
          </div>
          <div class="inline-form">
            <input type="text" placeholder="New room name (e.g. Sunroom)" data-role="room-name" />
            <select data-role="room-floor">
              <option value="">No Floor</option>
              ${floors
                .map(
                  (f) => `<option value="${escapeHtml(f.floor_id)}">${escapeHtml(f.name)}</option>`
                )
                .join("")}
            </select>
            <button class="btn" data-action="create-room">+ Add Room</button>
          </div>
          <div class="pill-list">
            ${
              areas.length
                ? areas.map((a) => `<span class="pill">${escapeHtml(a.name)}</span>`).join("")
                : `<span class="muted">No rooms yet — apply a preset or add one above.</span>`
            }
          </div>
        </div>

        <div class="panel">
          <h3>Household Activity Simulator</h3>
          <p class="muted">Walks room-to-room activating motion sensors, lights, and camera person overlays.</p>
          <div class="status-line">
            <span class="badge ${hh.enabled ? "ok" : ""}">${hh.enabled ? "RUNNING" : "PAUSED"}</span>
            <span>Steps: <strong>${num(hh.step_count)}</strong></span>
            <span>Room: <strong>${escapeHtml(hh.current_room || "—")}</strong></span>
          </div>
          <div class="muted" style="margin:6px 0 12px">${escapeHtml(hh.last_action || "Idle")}</div>
          <div class="btn-row">
            <button class="btn ${hh.enabled ? "warn" : "ok"}" data-action="hh-toggle" data-next-enabled="${hh.enabled ? "false" : "true"}">${hh.enabled ? "Pause" : "Start"}</button>
            <button class="btn" data-action="hh-step">Step Now</button>
            <select data-action="hh-interval">
              ${[15, 30, 45, 60, 120]
                .map(
                  (s) =>
                    `<option value="${s}" ${num(hh.interval_seconds, 45) === s ? "selected" : ""}>Every ${s}s</option>`
                )
                .join("")}
            </select>
          </div>
        </div>
      </div>

      <div class="panel" style="margin-top:16px">
        <h3>Bulk Procedural Device Generator</h3>
        <p class="muted">Spawn multiple virtual devices spread evenly or randomly across your rooms with context-aware names.</p>
        <div class="gen-grid">
          ${Object.entries(templates)
            .map(
              ([tid, t]) => `
                <label class="gen-item">
                  <span>${escapeHtml(t.label)}</span>
                  <input type="number" min="0" max="50" value="${num(this._genCounts[tid], 0)}" data-action="gen-count" data-template-id="${escapeHtml(tid)}" />
                </label>`
            )
            .join("")}
        </div>
        <div class="inline-form" style="margin-top:12px">
          <select data-action="gen-dist">
            <option value="even" ${this._genDist === "even" ? "selected" : ""}>Distribute Evenly (Round-Robin)</option>
            <option value="random" ${this._genDist === "random" ? "selected" : ""}>Distribute Randomly</option>
          </select>
          <input type="number" placeholder="Optional seed (reproducible)" value="${escapeHtml(this._genSeed)}" data-action="gen-seed" />
          <button class="btn primary" data-action="generate-devices">Generate Devices</button>
        </div>
      </div>
    `;
  }

  _renderDeviceControls(d) {
    const plat = d.platform;
    const st = d.state || {};
    const scenes = this._data?.camera_scenes || ["normal", "motion", "person", "pet", "package", "vehicle", "night"];

    if (plat === "light") {
      return `
        <button class="btn sm ${st.is_on ? "ok" : ""}" data-action="dev-toggle" data-device-id="${escapeHtml(d.id)}" data-field="is_on" data-next-val="${st.is_on ? "false" : "true"}">${st.is_on ? "ON" : "OFF"}</button>
        <input type="range" min="0" max="255" value="${num(st.brightness, 200)}" data-action="dev-range" data-device-id="${escapeHtml(d.id)}" data-field="brightness" />
      `;
    }
    if (plat === "switch" || plat === "binary_sensor") {
      return `<button class="btn sm ${st.is_on ? "ok" : ""}" data-action="dev-toggle" data-device-id="${escapeHtml(d.id)}" data-field="is_on" data-next-val="${st.is_on ? "false" : "true"}">${st.is_on ? "ON" : "OFF"}</button>`;
    }
    if (plat === "lock") {
      return `<button class="btn sm ${st.is_locked ? "ok" : "warn"}" data-action="dev-toggle" data-device-id="${escapeHtml(d.id)}" data-field="is_locked" data-next-val="${st.is_locked ? "false" : "true"}">${st.is_locked ? "Locked" : "Unlocked"}</button>`;
    }
    if (plat === "sensor") {
      return `
        <input class="mini-num" type="number" step="0.5" value="${num(st.value, 0)}" data-num-for="${escapeHtml(d.id)}" data-field="value" />
        <button class="btn sm primary" data-action="dev-apply-num" data-device-id="${escapeHtml(d.id)}" data-field="value">Set ${escapeHtml(d.unit || "")}</button>
      `;
    }
    if (plat === "cover") {
      return `<input type="range" min="0" max="100" value="${num(st.position, 100)}" data-action="dev-range" data-device-id="${escapeHtml(d.id)}" data-field="position" /> <span>${num(st.position, 100)}%</span>`;
    }
    if (plat === "fan") {
      return `
        <button class="btn sm ${st.is_on ? "ok" : ""}" data-action="dev-toggle" data-device-id="${escapeHtml(d.id)}" data-field="is_on" data-next-val="${st.is_on ? "false" : "true"}">${st.is_on ? "ON" : "OFF"}</button>
        <input type="range" min="0" max="100" value="${num(st.percentage, 50)}" data-action="dev-range" data-device-id="${escapeHtml(d.id)}" data-field="percentage" />
      `;
    }
    if (plat === "media_player") {
      const playing = st.playback_state === "playing";
      return `
        <button class="btn sm ${playing ? "ok" : ""}" data-action="dev-set-state" data-device-id="${escapeHtml(d.id)}" data-field="playback_state" data-val="${playing ? "paused" : "playing"}">${playing ? "Pause" : "Play"}</button>
        <button class="btn sm" data-action="dev-set-state" data-device-id="${escapeHtml(d.id)}" data-field="playback_state" data-val="idle">Idle</button>
        <input type="range" min="0" max="100" value="${Math.round(num(st.volume_level, 0.65) * 100)}" data-action="dev-range" data-device-id="${escapeHtml(d.id)}" data-field="volume_level" />
      `;
    }
    if (plat === "camera") {
      return `
        <button class="btn sm ${st.is_on !== false ? "ok" : ""}" data-action="dev-toggle" data-device-id="${escapeHtml(d.id)}" data-field="is_on" data-next-val="${st.is_on !== false ? "false" : "true"}">${st.is_on !== false ? "ON" : "OFF"}</button>
        <button class="btn sm ${st.is_recording ? "warn" : ""}" data-action="dev-toggle" data-device-id="${escapeHtml(d.id)}" data-field="is_recording" data-next-val="${st.is_recording ? "false" : "true"}">${st.is_recording ? "REC" : "Idle"}</button>
        <select data-action="dev-select" data-device-id="${escapeHtml(d.id)}" data-field="scene">
          ${scenes.map((sc) => `<option value="${escapeHtml(sc)}" ${st.scene === sc ? "selected" : ""}>${escapeHtml(sc)}</option>`).join("")}
        </select>
      `;
    }
    if (plat === "climate") {
      return `
        <select data-action="dev-select" data-device-id="${escapeHtml(d.id)}" data-field="hvac_mode">
          ${["off", "heat", "cool", "heat_cool"].map((m) => `<option value="${m}" ${st.hvac_mode === m ? "selected" : ""}>${m}</option>`).join("")}
        </select>
        <input class="mini-num" type="number" step="0.5" value="${num(st.target_temperature, 71)}" data-num-for="${escapeHtml(d.id)}" data-field="target_temperature" />
        <button class="btn sm primary" data-action="dev-apply-num" data-device-id="${escapeHtml(d.id)}" data-field="target_temperature">Set °F</button>
      `;
    }
    if (plat === "vacuum") {
      return `
        <button class="btn sm ${st.activity === "cleaning" ? "ok" : ""}" data-action="dev-set-state" data-device-id="${escapeHtml(d.id)}" data-field="activity" data-val="cleaning">Start</button>
        <button class="btn sm" data-action="dev-set-state" data-device-id="${escapeHtml(d.id)}" data-field="activity" data-val="paused">Pause</button>
        <button class="btn sm" data-action="dev-set-state" data-device-id="${escapeHtml(d.id)}" data-field="activity" data-val="docked">Dock</button>
      `;
    }
    if (plat === "alarm_control_panel") {
      return `
        <select data-action="dev-select" data-device-id="${escapeHtml(d.id)}" data-field="alarm_state">
          ${["disarmed", "armed_home", "armed_away", "armed_night", "triggered"].map((s) => `<option value="${s}" ${st.alarm_state === s ? "selected" : ""}>${s}</option>`).join("")}
        </select>
      `;
    }
    if (plat === "device_tracker") {
      return `<button class="btn sm ${st.away ? "warn" : "ok"}" data-action="dev-toggle" data-device-id="${escapeHtml(d.id)}" data-field="away" data-next-val="${st.away ? "false" : "true"}">${st.away ? "Away" : "Home"}</button>`;
    }
    return "";
  }

  _renderDevicesTab() {
    const devices = this._data?.devices || [];
    const areas = this._data?.areas || [];
    const areaMap = Object.fromEntries(areas.map((a) => [a.area_id, a.name]));
    const platforms = [...new Set(devices.map((d) => d.platform))].sort();
    const q = this._filterQuery.trim().toLowerCase();
    const filtered = devices.filter((d) => {
      if (this._filterRoom && d.area_id !== this._filterRoom) return false;
      if (this._filterPlatform && d.platform !== this._filterPlatform) return false;
      if (q) {
        const hay = `${d.name || ""} ${d.entity_id || ""} ${d.platform || ""} ${areaMap[d.area_id] || ""}`.toLowerCase();
        if (!hay.includes(q)) return false;
      }
      return true;
    });

    return `
      <div class="toolbar">
        <input type="search" placeholder="Search devices..." value="${escapeHtml(this._filterQuery)}" data-action="filter-query" />
        <select data-action="filter-room">
          <option value="">All Rooms</option>
          ${areas.map((a) => `<option value="${escapeHtml(a.area_id)}" ${this._filterRoom === a.area_id ? "selected" : ""}>${escapeHtml(a.name)}</option>`).join("")}
        </select>
        <select data-action="filter-platform">
          <option value="">All Platforms</option>
          ${platforms.map((p) => `<option value="${escapeHtml(p)}" ${this._filterPlatform === p ? "selected" : ""}>${escapeHtml(p)}</option>`).join("")}
        </select>
        <button class="btn primary" data-action="open-add-modal">+ Add Single Device</button>
        <span class="muted">${filtered.length} of ${devices.length} devices</span>
      </div>
      ${
        filtered.length === 0
          ? `<div class="empty-box">No virtual devices match. Use the Home Builder tab to bulk-generate devices or click "+ Add Single Device".</div>`
          : `<div class="device-grid">
              ${filtered
                .map((d) => {
                  let camHtml = "";
                  if (d.platform === "camera") {
                    const stObj = d.entity_id && this._hass?.states ? this._hass.states[d.entity_id] : null;
                    const rawPic = stObj?.attributes?.entity_picture || "";
                    const safePic =
                      typeof rawPic === "string" && rawPic.startsWith("/api/camera_proxy/")
                        ? `${rawPic}${rawPic.includes("?") ? "&" : "?"}rev=${this._camRev}`
                        : "";
                    if (safePic) {
                      camHtml = `<div class="cam-frame"><img class="cam-preview" src="${escapeHtml(safePic)}" alt="${escapeHtml(d.name)}" loading="lazy" /></div>`;
                    }
                  }
                  return `
                    <div class="dev-card">
                      <div class="dev-head">
                        <strong>${escapeHtml(d.name)}</strong>
                        <span class="badge">${escapeHtml(d.platform)}</span>
                      </div>
                      <div class="dev-meta">
                        <code>${escapeHtml(d.entity_id || d.id)}</code>
                        ${d.area_id ? `<span>${escapeHtml(areaMap[d.area_id] || d.area_id)}</span>` : ""}
                      </div>
                      ${camHtml}
                      <div class="btn-row" style="margin-top:10px">
                        ${this._renderDeviceControls(d)}
                        <button class="btn sm danger" data-action="delete-device" data-device-id="${escapeHtml(d.id)}">Delete</button>
                      </div>
                    </div>`;
                })
                .join("")}
            </div>`
      }
    `;
  }

  _renderSummaryBox(res, isClone = false) {
    if (!res) return "";
    const sum = isClone ? res.summary : res.profile_summary;
    const warnings = Array.isArray(res.warnings) ? res.warnings : [];
    const detected = Array.isArray(res.detected_files) ? res.detected_files : [];
    const byPlat = sum?.by_platform ? Object.entries(sum.by_platform) : [];
    return `
      <div class="summary-box">
        <div class="status-line">
          <span class="badge ok">${res.dry_run ? "PREVIEW" : "IMPORTED"}</span>
          ${isClone && res.registry_source ? `<span class="badge">${escapeHtml(res.registry_source)}</span>` : ""}
          ${sum ? `<span><strong>${num(sum.devices)}</strong> devices • <strong>${num(sum.areas)}</strong> areas • <strong>${num(sum.floors)}</strong> floors • ${num(sum.skipped)} skipped</span>` : ""}
          ${!isClone ? `<span><strong>${num(res.snapshots_count)}</strong> protocol snapshots</span>` : ""}
        </div>
        ${
          byPlat.length
            ? `<div class="pill-list">${byPlat
                .map(([p, c]) => `<span class="pill">${escapeHtml(p)}: ${num(c)}</span>`)
                .join("")}</div>`
            : ""
        }
        ${
          detected.length
            ? `<div class="pill-list">${detected
                .map(
                  (f) =>
                    `<span class="pill">${escapeHtml(f.filename)} → ${escapeHtml(f.protocol || f.kind)}${f.count !== undefined ? ` (${num(f.count)})` : ""}</span>`
                )
                .join("")}</div>`
            : ""
        }
        ${
          warnings.length
            ? `<div class="muted warn-text" style="margin-top:6px">${warnings.map((w) => escapeHtml(w)).join(" • ")}</div>`
            : ""
        }
      </div>
    `;
  }

  _renderImportTab() {
    const domains = this._data?.cloneable_domains || [];
    const snapshots = this._data?.snapshots || [];

    return `
      <div class="grid-two">
        <div class="panel">
          <h3>Live HA API Cloner</h3>
          <p class="muted">Clone floors, areas, and devices from another Home Assistant instance. Your Long-Lived Access Token is kept strictly in memory and never saved.</p>
          <div class="stack-form">
            <label class="field">
              <span>Home Assistant URL</span>
              <input type="url" placeholder="http://homeassistant.local:8123" value="${escapeHtml(this._cloneUrl)}" data-action="clone-url" />
            </label>
            <label class="field">
              <span>Ephemeral Long-Lived Access Token</span>
              <input type="password" autocomplete="off" placeholder="Paste token (cleared after clone)" value="${escapeHtml(this._cloneToken)}" data-action="clone-token" />
            </label>
          </div>
          <div class="check-row">
            <label><input type="checkbox" data-action="clone-anonymize" ${this._cloneAnonymize ? "checked" : ""} /> Anonymize names, rooms & media</label>
            <label><input type="checkbox" data-action="clone-replace" ${this._cloneReplace ? "checked" : ""} /> Replace existing virtual devices</label>
          </div>
          <div class="toolbar" style="margin:10px 0 6px">
            <span class="muted">Domains (${this._cloneDomains.size}/${domains.length}):</span>
            <button class="btn sm" data-action="clone-domains-all">All</button>
            <button class="btn sm" data-action="clone-domains-none">None</button>
          </div>
          <div class="domain-grid">
            ${domains
              .map(
                (dom) =>
                  `<label class="dom-item"><input type="checkbox" data-action="clone-domain" data-domain="${escapeHtml(dom)}" ${this._cloneDomains.has(dom) ? "checked" : ""} /> ${escapeHtml(dom)}</label>`
              )
              .join("")}
          </div>
          <div class="btn-row" style="margin-top:12px">
            <button class="btn" data-action="run-clone" data-dry-run="true" ${this._cloneBusy ? "disabled" : ""}>${this._cloneBusy ? "Working..." : "Preview Clone"}</button>
            <button class="btn primary" data-action="run-clone" data-dry-run="false" ${this._cloneBusy ? "disabled" : ""}>Clone Now</button>
          </div>
          ${this._renderSummaryBox(this._cloneResult, true)}
        </div>

        <div class="panel">
          <h3>File Importer (Registries & Snapshots)</h3>
          <p class="muted">Upload HA <code>.storage/core.*_registry</code> JSONs, <code>states.json</code>, Simulator Lab profiles, or protocol snapshots (<code>snmp</code>, <code>unifi</code>, <code>mqtt</code>, <code>modbus</code>, <code>av_matrix</code>).</p>
          <input type="file" multiple accept=".json,application/json" data-action="upload-files" style="display:none" />
          <div class="dropzone ${this._dragOver ? "drag-over" : ""}" data-dropzone="upload" data-action="browse-files">
            <strong>Drop JSON files here or click to browse</strong>
            <span class="muted">Supports HA .storage/core.*_registry, states.json, Simulator Lab profiles, and protocol snapshots</span>
          </div>
          <div class="pill-list">
            ${
              this._uploadFiles.length
                ? this._uploadFiles
                    .map(
                      (f) =>
                        `<span class="pill file-chip">${escapeHtml(f.filename)} <span class="muted">(${Math.max(0.1, num(f.size, (f.content || "").length) / 1024).toFixed(1)} KB)</span> <button class="chip-x" type="button" data-action="remove-upload-file" data-filename="${escapeHtml(f.filename)}" title="Remove file">✕</button></span>`
                    )
                    .join("") +
                  `<button class="btn sm" type="button" data-action="clear-upload-files">Clear</button>`
                : `<span class="muted">No files selected yet.</span>`
            }
          </div>
          <div class="check-row" style="margin-top:10px">
            <label><input type="checkbox" data-action="upload-anonymize" ${this._uploadAnonymize ? "checked" : ""} /> Anonymize IPs, MACs, SSIDs & names</label>
            <label><input type="checkbox" data-action="upload-replace" ${this._uploadReplace ? "checked" : ""} /> Replace existing virtual devices</label>
          </div>
          <div class="btn-row" style="margin-top:12px">
            <button class="btn" data-action="run-file-import" data-dry-run="true" ${this._uploadBusy ? "disabled" : ""}>${this._uploadBusy ? "Working..." : "Preview Files"}</button>
            <button class="btn ok" data-action="run-file-import" data-dry-run="false" ${this._uploadBusy ? "disabled" : ""}>Import Files</button>
          </div>
          ${this._renderSummaryBox(this._uploadResult, false)}
        </div>
      </div>

      <div class="panel" style="margin-top:16px">
        <h3>Saved Protocol Snapshots (${snapshots.length})</h3>
        <p class="muted">Scrubbed protocol captures stored locally for simulator packs.</p>
        ${
          snapshots.length === 0
            ? `<div class="empty-box" style="margin-top:8px">No protocol snapshots imported yet.</div>`
            : `<div class="device-grid" style="margin-top:10px">
                ${snapshots
                  .map(
                    (s) => `
                      <div class="dev-card">
                        <div class="dev-head">
                          <strong>${escapeHtml(s.name)}</strong>
                          <span class="badge ok">${escapeHtml(s.protocol)}</span>
                        </div>
                        <div class="dev-meta">
                          <code>${escapeHtml(s.source_filename)}</code>
                          <span>${num(s.item_count)} items</span>
                          ${s.anonymized ? `<span class="badge">anonymized</span>` : ""}
                        </div>
                        <div class="btn-row" style="margin-top:10px">
                          <button class="btn sm danger" data-action="remove-snapshot" data-snapshot-id="${escapeHtml(s.id)}">Delete</button>
                        </div>
                      </div>`
                  )
                  .join("")}
              </div>`
        }
      </div>
    `;
  }

  async _loadOrchestrator() {
    this._orchLoading = true;
    this._render();
    try {
      this._orch = await this._ws("orchestrator_status");
    } catch (err) {
      this._orch = { connected: false, standalone: false, error: err?.message || String(err) };
    } finally {
      this._orchLoading = false;
      this._render();
    }
  }

  _renderPacksTab() {
    if (this._orchLoading && !this._orch) {
      return `<div class="empty-box">Connecting to Protocol Orchestrator...</div>`;
    }
    const orch = this._orch || { connected: false, standalone: !this._data?.orchestrator_url };
    if (!orch.connected) {
      return `
        <div class="panel">
          <h3>Protocol Simulator Packs</h3>
          <p class="muted">${
            orch.standalone
              ? "Running in standalone mode (no Orchestrator URL configured). Native virtual smart-home devices work with zero external services."
              : `Could not reach orchestrator at <code>${escapeHtml(orch.orchestrator_url || "")}</code>: ${escapeHtml(orch.error || "unreachable")}`
          }</p>
          <p class="muted" style="margin-top:8px">To enable live protocol emulators (<code>mqtt</code>, <code>http_rest</code>, <code>mdns_ssdp</code>, <code>modbus</code>, <code>snmp</code>, plus opt-in <code>unifi</code> and <code>av_matrix</code>), start the <strong>HA Simulator Lab Orchestrator</strong> add-on or <code>docker compose</code> stack and set the Orchestrator URL in integration options.</p>
          <div class="btn-row" style="margin-top:10px">
            <button class="btn primary" data-action="orch-refresh">Retry Connection</button>
          </div>
        </div>
      `;
    }

    const packs = Array.isArray(orch.packs) ? orch.packs : [];
    const devices = Array.isArray(orch.devices) ? orch.devices : [];
    const renderPackCard = (p) => {
      const tmplEntries = Object.entries(p.templates || {});
      return `
        <div class="dev-card">
          <div class="dev-head">
            <strong>${escapeHtml(p.display_name || p.pack_id)}</strong>
            <span class="badge ${p.running ? "ok" : ""}">${p.running ? "RUNNING" : "OFF"}</span>
          </div>
          <div class="muted" style="margin:6px 0">${escapeHtml(p.description || "")}</div>
          <div class="dev-meta">
            <span>${p.category === "vendor_opt_in" ? "Opt-In Vendor Pack" : "Open Standard"}</span>
            <span>${num(p.device_count)} active</span>
          </div>
          <div class="btn-row" style="margin-top:10px">
            <button class="btn sm ${p.running ? "warn" : "ok"}" data-action="orch-toggle-pack" data-pack-id="${escapeHtml(p.pack_id)}" data-enable="${p.running ? "false" : "true"}">${p.running ? "Disable" : "Enable"}</button>
          </div>
          ${
            p.running && tmplEntries.length
              ? `<div class="inline-form">
                  <select data-spawn-tmpl="${escapeHtml(p.pack_id)}">
                    ${tmplEntries.map(([tid, t]) => `<option value="${escapeHtml(tid)}">${escapeHtml(t.label || tid)}</option>`).join("")}
                  </select>
                  <input type="text" placeholder="Device name" data-spawn-name="${escapeHtml(p.pack_id)}" />
                  <button class="btn sm primary" data-action="orch-spawn" data-pack-id="${escapeHtml(p.pack_id)}">+ Spawn</button>
                </div>`
              : ""
          }
        </div>
      `;
    };

    const openPacks = packs.filter((p) => p.category !== "vendor_opt_in");
    const vendorPacks = packs.filter((p) => p.category === "vendor_opt_in");

    return `
      <div class="toolbar">
        <span class="badge ok">CONNECTED</span>
        <code>${escapeHtml(orch.orchestrator_url || "")}</code>
        <span class="badge">${escapeHtml(orch.network_mode || "port_multiplex")}</span>
        <button class="btn sm" data-action="orch-refresh">Refresh Orchestrator</button>
      </div>
      <h3>Open-Standard Packs</h3>
      <div class="device-grid" style="margin:8px 0 16px">${openPacks.map(renderPackCard).join("")}</div>
      <h3>Opt-In Vendor Packs (Off by Default)</h3>
      <div class="device-grid" style="margin:8px 0 16px">${vendorPacks.map(renderPackCard).join("")}</div>
      <div class="panel">
        <h3>Live Simulated Protocol Endpoints (${devices.length})</h3>
        ${
          devices.length === 0
            ? `<div class="empty-box" style="margin-top:8px">No protocol devices spawned yet. Enable a pack and click + Spawn above.</div>`
            : `<div class="device-grid" style="margin-top:10px">
                ${devices
                  .map(
                    (d) => `
                      <div class="dev-card">
                        <div class="dev-head">
                          <strong>${escapeHtml(d.name)}</strong>
                          <span class="badge ok">${escapeHtml(d.pack_id)}</span>
                        </div>
                        <div class="dev-meta">
                          <code>${escapeHtml(d.protocol)}://${escapeHtml(d.host)}:${num(d.port)}</code>
                          <span class="badge">${escapeHtml(d.template_id)}</span>
                        </div>
                        <div class="btn-row" style="margin-top:10px">
                          <button class="btn sm danger" data-action="orch-delete-device" data-device-id="${escapeHtml(d.device_id)}">Remove</button>
                        </div>
                      </div>`
                  )
                  .join("")}
              </div>`
        }
      </div>
    `;
  }

  _renderProfilesTab() {
    return `
      <div class="grid-two">
        <div class="panel">
          <h3>Export Portable Profile</h3>
          <p class="muted">Save your floors, rooms, SSID setting, and all virtual devices as clean shareable JSON.</p>
          <div class="btn-row" style="margin-top:8px">
            <button class="btn primary" data-action="export-profile">Generate Export JSON</button>
            <button class="btn" data-action="copy-export" ${this._exportText ? "" : "disabled"}>Copy JSON</button>
            <button class="btn" data-action="download-export" ${this._exportText ? "" : "disabled"}>Download .json</button>
          </div>
          <textarea class="json-box" readonly placeholder="Click Generate Export JSON...">${escapeHtml(this._exportText)}</textarea>
        </div>
        <div class="panel">
          <h3>Import Profile JSON</h3>
          <p class="muted">Paste any exported profile JSON to merge into or replace your current virtual devices.</p>
          <textarea class="json-box" data-role="import-json" placeholder='{"schema_version": 1, "floors": [], "areas": [], "devices": []}'></textarea>
          <div class="btn-row" style="margin-top:10px">
            <button class="btn ok" data-action="import-profile" data-replace="false">Merge Import</button>
            <button class="btn warn" data-action="import-profile" data-replace="true">Replace All & Import</button>
            <button class="btn danger" data-action="reset-devices">${this._confirmReset ? "Confirm Reset All?" : "Reset All Devices"}</button>
          </div>
        </div>
      </div>
    `;
  }

  _renderAddModal() {
    if (!this._addModalOpen) return "";
    const templates = this._data?.templates || {};
    const areas = this._data?.areas || [];
    return `
      <div class="modal-backdrop" data-action="modal-backdrop">
        <div class="modal-card">
          <div class="modal-head">
            <h3>Add Virtual Device</h3>
            <button class="btn sm" data-action="close-add-modal">✕</button>
          </div>
          <div class="modal-body">
            <label class="field">
              <span>Template</span>
              <select data-action="add-field" data-field="template_id">
                ${Object.entries(templates)
                  .map(
                    ([tid, t]) =>
                      `<option value="${escapeHtml(tid)}" ${this._addForm.template_id === tid ? "selected" : ""}>${escapeHtml(t.label)} (${escapeHtml(t.platform)})</option>`
                  )
                  .join("")}
              </select>
            </label>
            <label class="field">
              <span>Device Name</span>
              <input type="text" placeholder="e.g. Kitchen Ceiling Light" value="${escapeHtml(this._addForm.name)}" data-action="add-field-input" data-field="name" />
            </label>
            <label class="field">
              <span>Room / Area</span>
              <select data-action="add-field" data-field="area_id">
                <option value="">Unassigned</option>
                ${areas.map((a) => `<option value="${escapeHtml(a.area_id)}" ${this._addForm.area_id === a.area_id ? "selected" : ""}>${escapeHtml(a.name)}</option>`).join("")}
              </select>
            </label>
          </div>
          <div class="modal-foot">
            <button class="btn" data-action="close-add-modal">Cancel</button>
            <button class="btn primary" data-action="submit-add-device">Create</button>
          </div>
        </div>
      </div>
    `;
  }

  _render() {
    const devCount = (this._data?.devices || []).length;
    const areaCount = (this._data?.areas || []).length;
    const modeLabel = this._data?.orchestrator_url ? "Connected Orchestrator" : "Standalone Mode";

    let body = "";
    if (this._loading && !this._data) {
      body = `<div class="empty-box">Loading HA Simulator Lab...</div>`;
    } else if (this._error && !this._data) {
      body = `<div class="empty-box err">Error: ${escapeHtml(this._error)}</div>`;
    } else if (this._activeTab === "builder") {
      body = this._renderBuilderTab();
    } else if (this._activeTab === "devices") {
      body = this._renderDevicesTab();
    } else if (this._activeTab === "import") {
      body = this._renderImportTab();
    } else if (this._activeTab === "packs") {
      body = this._renderPacksTab();
    } else {
      body = this._renderProfilesTab();
    }

    this.shadowRoot.innerHTML = `
      <style>
        :host {
          display: block;
          font-family: var(--paper-font-body1_-_font-family, system-ui, -apple-system, sans-serif);
          color: #e2e8f0;
          --bg: #0b1120;
          --panel: rgba(15, 23, 42, 0.88);
          --card: rgba(30, 41, 59, 0.72);
          --border: rgba(148, 163, 184, 0.2);
          --accent: #38bdf8;
          --ok: #22c55e;
          --warn: #f59e0b;
          --err: #ef4444;
        }
        .wrap { min-height: ${this._isPanel ? "100vh" : "auto"}; background: radial-gradient(circle at top right, rgba(56,189,248,0.12), transparent 45%), var(--bg); padding: 20px; box-sizing: border-box; border-radius: ${this._isPanel ? "0" : "14px"}; }
        .top { display: flex; flex-wrap: wrap; justify-content: space-between; align-items: center; gap: 12px; margin-bottom: 16px; }
        .title-row { display: flex; align-items: center; gap: 8px; }
        .menu-btn { color: #e2e8f0; }
        h1 { margin: 0; font-size: 20px; color: #f8fafc; }
        h3 { margin: 0 0 6px; font-size: 15px; color: #f1f5f9; }
        .sub, .muted { font-size: 12px; color: #94a3b8; }
        .tabs { display: flex; flex-wrap: wrap; gap: 8px; margin-bottom: 16px; border-bottom: 1px solid var(--border); padding-bottom: 10px; }
        .tab-btn { background: transparent; border: 1px solid transparent; color: #94a3b8; padding: 8px 14px; border-radius: 9px; font-size: 13px; font-weight: 600; cursor: pointer; }
        .tab-btn.active { background: rgba(56,189,248,0.16); border-color: rgba(56,189,248,0.45); color: #e0f2fe; }
        .grid-two { display: grid; grid-template-columns: repeat(auto-fit, minmax(300px, 1fr)); gap: 16px; }
        .panel, .dev-card { background: var(--panel); border: 1px solid var(--border); border-radius: 12px; padding: 14px; }
        .device-grid { display: grid; grid-template-columns: repeat(auto-fill, minmax(290px, 1fr)); gap: 12px; }
        .dev-head { display: flex; justify-content: space-between; align-items: center; gap: 8px; }
        .dev-meta { display: flex; flex-wrap: wrap; gap: 8px; font-size: 11px; color: #94a3b8; margin-top: 4px; }
        .badge { font-size: 10px; text-transform: uppercase; padding: 2px 7px; border-radius: 999px; background: rgba(148,163,184,0.18); color: #cbd5e1; }
        .badge.ok { background: rgba(34,197,94,0.2); color: #86efac; }
        .btn-row, .inline-form, .toolbar, .status-line { display: flex; flex-wrap: wrap; align-items: center; gap: 8px; }
        .inline-form { margin-top: 10px; }
        .inline-form input[type="text"] { min-width: 0; flex: 1 1 120px; }
        .toolbar { margin-bottom: 12px; }
        .cam-frame { margin-top: 8px; border-radius: 8px; overflow: hidden; border: 1px solid var(--border); background: #020617; aspect-ratio: 16 / 9; }
        .cam-preview { width: 100%; height: 100%; object-fit: cover; display: block; }
        .btn { background: #1e293b; border: 1px solid var(--border); color: #e2e8f0; padding: 7px 12px; border-radius: 8px; font-size: 12px; font-weight: 600; cursor: pointer; }
        .btn.sm { padding: 5px 9px; font-size: 11px; }
        .btn.primary { background: rgba(56,189,248,0.22); border-color: rgba(56,189,248,0.55); color: #e0f2fe; }
        .btn.ok { background: rgba(34,197,94,0.22); border-color: rgba(34,197,94,0.55); color: #dcfce7; }
        .btn.warn { background: rgba(245,158,11,0.22); border-color: rgba(245,158,11,0.55); color: #fef3c7; }
        .btn.danger { background: rgba(239,68,68,0.2); border-color: rgba(239,68,68,0.5); color: #fecaca; }
        input, select, textarea { background: #0f172a; border: 1px solid var(--border); color: #f8fafc; border-radius: 8px; padding: 6px 9px; font-size: 12px; }
        .mini-num { width: 70px; }
        .pill-list { display: flex; flex-wrap: wrap; align-items: center; gap: 6px; margin-top: 10px; }
        .pill { font-size: 11px; padding: 3px 9px; border-radius: 999px; background: var(--card); border: 1px solid var(--border); }
        .file-chip { display: inline-flex; align-items: center; gap: 5px; }
        .chip-x { background: transparent; border: none; color: #94a3b8; cursor: pointer; font-size: 11px; padding: 0 2px; line-height: 1; }
        .chip-x:hover { color: #fca5a5; }
        .dropzone { margin-top: 10px; padding: 18px 14px; border: 2px dashed rgba(56,189,248,0.4); border-radius: 12px; background: rgba(15,23,42,0.55); display: flex; flex-direction: column; align-items: center; justify-content: center; gap: 4px; text-align: center; cursor: pointer; transition: border-color 0.15s, background 0.15s; font-size: 13px; color: #e2e8f0; }
        .dropzone > * { pointer-events: none; }
        .dropzone:hover, .dropzone.drag-over { border-color: #38bdf8; background: rgba(56,189,248,0.14); }
        .gen-grid { display: grid; grid-template-columns: repeat(auto-fill, minmax(220px, 1fr)); gap: 8px; margin-top: 10px; }
        .gen-item { display: flex; justify-content: space-between; align-items: center; gap: 8px; background: var(--card); border: 1px solid var(--border); border-radius: 8px; padding: 6px 10px; font-size: 12px; }
        .gen-item input { width: 56px; }
        .stack-form { display: flex; flex-direction: column; gap: 10px; margin-top: 8px; }
        .check-row { display: flex; flex-wrap: wrap; gap: 14px; font-size: 12px; color: #cbd5e1; margin-top: 10px; }
        .check-row label, .dom-item { display: inline-flex; align-items: center; gap: 6px; cursor: pointer; }
        .domain-grid { display: grid; grid-template-columns: repeat(auto-fill, minmax(145px, 1fr)); gap: 6px; font-size: 11px; color: #cbd5e1; }
        .dom-item { background: var(--card); border: 1px solid var(--border); border-radius: 7px; padding: 5px 8px; }
        .summary-box { margin-top: 12px; padding: 10px 12px; border-radius: 10px; background: var(--card); border: 1px solid rgba(56,189,248,0.3); font-size: 12px; }
        .warn-text { color: #fcd34d; }
        .json-box { width: 100%; height: 220px; box-sizing: border-box; margin-top: 10px; font-family: monospace; font-size: 11px; }
        .empty-box { padding: 24px; text-align: center; background: var(--panel); border: 1px dashed var(--border); border-radius: 12px; color: #94a3b8; }
        .empty-box.err { color: #fca5a5; border-color: rgba(239,68,68,0.5); }
        .toast { position: fixed; bottom: 20px; right: 20px; z-index: 9999; padding: 10px 16px; border-radius: 10px; font-size: 13px; font-weight: 600; background: #0f172a; border: 1px solid var(--accent); color: #f8fafc; }
        .toast.success { border-color: var(--ok); }
        .toast.error { border-color: var(--err); color: #fecaca; }
        .modal-backdrop { position: fixed; inset: 0; z-index: 9998; background: rgba(2,6,23,0.78); display: flex; justify-content: center; align-items: center; padding: 16px; }
        .modal-card { width: 100%; max-width: 460px; background: #0f172a; border: 1px solid rgba(56,189,248,0.35); border-radius: 14px; overflow: hidden; }
        .modal-head, .modal-foot { display: flex; justify-content: space-between; align-items: center; padding: 12px 16px; border-bottom: 1px solid var(--border); }
        .modal-foot { border-bottom: none; border-top: 1px solid var(--border); justify-content: flex-end; gap: 8px; }
        .modal-body { padding: 16px; display: flex; flex-direction: column; gap: 12px; }
        .field { display: flex; flex-direction: column; gap: 4px; font-size: 12px; color: #cbd5e1; }
      </style>
      <div class="wrap">
        <div class="top">
          <div class="title-row">
            ${this._isPanel && this._narrow ? '<ha-menu-button class="menu-btn"></ha-menu-button>' : ""}
            <div>
              <h1>HA Simulator Lab</h1>
              <div class="sub">v${escapeHtml(CARD_VERSION)} • ${escapeHtml(modeLabel)} • ${areaCount} rooms • ${devCount} devices</div>
            </div>
          </div>
          <div class="btn-row">
            <button class="btn" data-action="refresh">Refresh</button>
            <button class="btn primary" data-action="open-add-modal">+ Add Device</button>
          </div>
        </div>
        <div class="tabs">
          <button class="tab-btn ${this._activeTab === "builder" ? "active" : ""}" data-action="tab" data-tab="builder">Home Builder</button>
          <button class="tab-btn ${this._activeTab === "devices" ? "active" : ""}" data-action="tab" data-tab="devices">Virtual Devices</button>
          <button class="tab-btn ${this._activeTab === "import" ? "active" : ""}" data-action="tab" data-tab="import">Clone & Import</button>
          <button class="tab-btn ${this._activeTab === "packs" ? "active" : ""}" data-action="tab" data-tab="packs">Protocol Packs</button>
          <button class="tab-btn ${this._activeTab === "profiles" ? "active" : ""}" data-action="tab" data-tab="profiles">Profiles</button>
        </div>
        ${body}
        ${this._renderAddModal()}
        ${this._toast ? `<div class="toast ${escapeHtml(this._toast.kind)}">${escapeHtml(this._toast.msg)}</div>` : ""}
      </div>
    `;
    if (this._isPanel && this._narrow) {
      const menuBtn = this.shadowRoot.querySelector("ha-menu-button");
      if (menuBtn) {
        menuBtn.hass = this._hass;
        menuBtn.narrow = this._narrow;
      }
    }
  }
}

class HaSimulatorLabCard extends HaSimulatorLabStudio {}
class HaSimulatorLabPanel extends HaSimulatorLabStudio {
  constructor() {
    super();
    this._isPanel = true;
  }
}

if (!customElements.get("ha-simulator-lab-card")) {
  customElements.define("ha-simulator-lab-card", HaSimulatorLabCard);
}
if (!customElements.get("ha-simulator-lab-panel")) {
  customElements.define("ha-simulator-lab-panel", HaSimulatorLabPanel);
}

window.customCards = window.customCards || [];
if (!window.customCards.some((c) => c.type === "ha-simulator-lab-card")) {
  window.customCards.push({
    type: "ha-simulator-lab-card",
    name: "HA Simulator Lab",
    description: "Generic virtual smart-home builder across 13 native Home Assistant platforms.",
  });
}
