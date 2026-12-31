/**
 * HA Simulator Lab — Sidebar Panel & Lovelace Studio Card
 *
 * Generic, vendor-agnostic control plane for building and simulating
 * virtual smart homes across 13 native Home Assistant platforms.
 */

const CARD_VERSION = (() => {
  try {
    return new URL(import.meta.url).searchParams.get("v") || "0.1.0-beta.1";
  } catch {
    return "0.1.0-beta.1";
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

async function copyTextToClipboard(text) {
  if (
    navigator.clipboard &&
    typeof navigator.clipboard.writeText === "function" &&
    window.isSecureContext
  ) {
    try {
      await navigator.clipboard.writeText(text);
      return;
    } catch {
      // Fall through to legacy textarea copy.
    }
  }
  const ta = document.createElement("textarea");
  ta.value = text;
  ta.setAttribute("readonly", "");
  ta.style.position = "fixed";
  ta.style.top = "-9999px";
  ta.style.left = "-9999px";
  ta.style.opacity = "0";
  document.body.appendChild(ta);
  try {
    ta.focus();
    ta.select();
    ta.setSelectionRange(0, ta.value.length);
    if (!document.execCommand("copy")) {
      throw new Error("Copy to clipboard failed");
    }
  } finally {
    document.body.removeChild(ta);
  }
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
    this._importText = "";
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
    this._cloneAnonymize = false;
    this._cloneReplace = false;
    this._cloneMaxDevices = 250;
    this._cloneDomains = new Set();
    this._cloneDomainsInit = false;
    this._cloneResult = null;
    this._cloneBusy = false;
    this._uploadFiles = [];
    this._uploadAnonymize = false;
    this._uploadReplace = false;
    this._uploadResult = null;
    this._uploadBusy = false;
    this._dragOver = false;
    this._orch = null;
    this._orchLoading = false;
    this._packSpawn = { pack_id: "", template_id: "", name: "" };
    this._ipamForm = { pack_id: "snmp", vlan: 10, is_guest: false };
    this._ipamPreview = null;
    this._expandedSnmpPorts = new Set();
    this._expandedAvZones = new Set();
    this._snapshotTargetPack = {};
    this._scenarioBusy = "";
    this._stressForm = null;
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
      const toastEl = this.shadowRoot?.querySelector(".toast");
      if (toastEl) toastEl.remove();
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
      if (action === "delete-room") {
        const areaId = btn.getAttribute("data-area-id") || "";
        if (!areaId) return;
        await this._ws("remove_room", { area_id: areaId });
        this._showToast("Removed room", "info");
        await this._loadState(true);
        return;
      }
      if (action === "prune-empty-rooms") {
        const res = await this._ws("prune_empty_rooms");
        this._showToast(
          `Pruned ${num(res.areas_removed)} empty room(s), ${num(res.floors_removed)} empty floor(s)`,
          "success"
        );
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
      if (action === "bat-toggle") {
        const nextEnabled = btn.getAttribute("data-next-enabled") === "true";
        await this._ws("update_battery_sleep", { enabled: nextEnabled });
        await this._loadState(true);
        return;
      }
      if (action === "bat-step") {
        await this._ws("update_battery_sleep", { step_now: true });
        await this._loadState(true);
        return;
      }
      if (action === "bat-device-toggle") {
        const mac = btn.getAttribute("data-mac") || "";
        const asleep = btn.getAttribute("data-next-asleep") === "true";
        await this._ws("update_battery_sleep", { mac, asleep });
        await this._loadState(true);
        return;
      }
      if (action === "mob-toggle") {
        const nextEnabled = btn.getAttribute("data-next-enabled") === "true";
        await this._ws("update_mobile_presence", { enabled: nextEnabled });
        await this._loadState(true);
        return;
      }
      if (action === "mob-step") {
        await this._ws("update_mobile_presence", { step_now: true });
        await this._loadState(true);
        return;
      }
      if (action === "mob-device-toggle") {
        const mac = btn.getAttribute("data-mac") || "";
        const away = btn.getAttribute("data-next-away") === "true";
        await this._ws("update_mobile_presence", { mac, away });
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
          }, 8000);
          this._showToast("Click again within 8s to remove all virtual HA devices", "warn");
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
        await copyTextToClipboard(this._exportText);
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
        const raw = (box?.value ?? this._importText ?? "").trim();
        if (!raw) {
          this._showToast("Paste a profile JSON first", "warn");
          return;
        }
        const profile = JSON.parse(raw);
        const res = await this._ws("import_profile", { profile, replace });
        this._importText = "";
        const rmNote = num(res.areas_removed) > 0 ? `, -${num(res.areas_removed)} old rooms` : "";
        this._showToast(
          `Imported ${num(res.devices_created)} devices (+${num(res.areas_created)} rooms${rmNote})`,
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
      if (action === "copy-text") {
        const text = btn.getAttribute("data-copy") || "";
        const label = btn.getAttribute("data-label") || "value";
        if (!text) return;
        await copyTextToClipboard(text);
        this._showToast(`Copied ${label}`, "success");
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
            max_devices: Math.max(10, Math.min(500, Math.floor(num(this._cloneMaxDevices, 250)))),
          });
          this._cloneResult = res;
          if (!dryRun) {
            this._cloneToken = "";
            const rmNote = num(res.imported?.areas_removed) > 0 ? `, -${num(res.imported.areas_removed)} old rooms` : "";
            this._showToast(
              `Cloned ${num(res.imported?.devices_created)} devices (${res.registry_source}${rmNote})`,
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
            const rmNote = num(res.imported?.areas_removed) > 0 ? `, -${num(res.imported.areas_removed)} old rooms` : "";
            this._showToast(
              `Imported ${devCreated} devices, ${snapCount} protocol snapshots${rmNote}`,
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
      if (action === "load-snapshot") {
        const snapId = btn.getAttribute("data-snapshot-id") || "";
        if (!snapId) return;
        const sel = this.shadowRoot.querySelector(`select[data-snap-pack="${CSS.escape(snapId)}"]`);
        const packId = sel?.value || this._snapshotTargetPack[snapId] || "snmp";
        const res = await this._ws("orchestrator_action", {
          action: "load_snapshot",
          pack_id: packId,
          payload: { snapshot_id: snapId },
        });
        this._showToast(`Loaded ${num(res?.loaded_items)} item(s) into ${packId}`, "success");
        await this._loadOrchestrator();
        return;
      }
      if (action === "orch-refresh") {
        await this._loadOrchestrator();
        return;
      }
      if (action === "orch-reconcile") {
        await this._ws("orchestrator_action", { action: "reconcile" });
        this._showToast("Topology & ICMP responder reconciled", "success");
        await this._loadOrchestrator();
        return;
      }
      if (action === "orch-run-scenario") {
        const scId = btn.getAttribute("data-scenario-id") || "";
        if (!scId) return;
        this._scenarioBusy = scId;
        this._render();
        try {
          await this._ws("orchestrator_action", {
            action: "run_scenario",
            payload: { scenario_id: scId },
          });
          this._showToast(`Executed scenario: ${scId}`, "success");
          await this._loadOrchestrator();
        } finally {
          this._scenarioBusy = "";
          this._render();
        }
        return;
      }
      if (action === "chaos-roam-toggle") {
        const enabled = btn.getAttribute("data-next-enabled") === "true";
        await this._ws("orchestrator_action", { action: "auto_roam", payload: { enabled } });
        await this._loadOrchestrator();
        return;
      }
      if (action === "chaos-roam-trigger") {
        const res = await this._ws("orchestrator_action", {
          action: "auto_roam_trigger",
          payload: { count: 1 },
        });
        this._showToast(`Roamed ${num(res?.roamed?.length)} client(s)`, "info");
        await this._loadOrchestrator();
        return;
      }
      if (action === "chaos-outage-toggle") {
        const enabled = btn.getAttribute("data-next-enabled") === "true";
        await this._ws("orchestrator_action", { action: "auto_outage", payload: { enabled } });
        await this._loadOrchestrator();
        return;
      }
      if (action === "chaos-outage-trigger") {
        const res = await this._ws("orchestrator_action", {
          action: "auto_outage_trigger",
          payload: { count: 1 },
        });
        this._showToast(`Rotated outage (${num(res?.outaged?.length)} offline)`, "warn");
        await this._loadOrchestrator();
        return;
      }
      if (action === "chaos-tel-toggle") {
        const enabled = btn.getAttribute("data-next-enabled") === "true";
        await this._ws("orchestrator_action", { action: "telemetry_sim", payload: { enabled } });
        await this._loadOrchestrator();
        return;
      }
      if (action === "chaos-tel-trigger") {
        const res = await this._ws("orchestrator_action", { action: "telemetry_sim_trigger" });
        this._showToast(`Telemetry drift ticked (${num(res?.updated?.length)} devices)`, "info");
        await this._loadOrchestrator();
        return;
      }
      if (action === "chaos-stress-toggle") {
        const enabled = btn.getAttribute("data-next-enabled") === "true";
        const cfg = this._stressForm || {};
        await this._ws("orchestrator_action", {
          action: "port_stress",
          payload: {
            enabled,
            mode: cfg.mode || "errors",
            if_index: Math.max(1, num(cfg.if_index, 3)),
            error_burst: Math.max(1, num(cfg.error_burst, 25)),
          },
        });
        await this._loadOrchestrator();
        return;
      }
      if (action === "chaos-stress-trigger") {
        await this._ws("orchestrator_action", {
          action: "port_stress_trigger",
          payload: { down_window: 1.5 },
        });
        this._showToast("Port stress pulse executed", "warn");
        await this._loadOrchestrator();
        return;
      }
      if (action === "orch-ipam-preview") {
        const res = await this._ws("orchestrator_action", {
          action: "ipam_preview",
          payload: {
            pack_id: this._ipamForm.pack_id,
            vlan: num(this._ipamForm.vlan, 10),
            is_guest: num(this._ipamForm.vlan, 10) === 20,
          },
        });
        this._ipamPreview = res;
        this._showToast(`Previewed allocation for ${this._ipamForm.pack_id}`, "info");
        this._render();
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
      if (action === "orch-dev-online") {
        const orchDevId = btn.getAttribute("data-device-id") || "";
        const online = btn.getAttribute("data-next-online") === "true";
        await this._ws("orchestrator_action", {
          action: "update_device",
          device_id: orchDevId,
          payload: { online },
        });
        await this._loadOrchestrator();
        return;
      }
      if (action === "orch-dev-reset") {
        const orchDevId = btn.getAttribute("data-device-id") || "";
        await this._ws("orchestrator_action", {
          action: "update_device",
          device_id: orchDevId,
          payload: { reset: true },
        });
        this._showToast("Device reset to initial state", "info");
        await this._loadOrchestrator();
        return;
      }
      if (action === "toggle-snmp-ports") {
        if (this._expandedSnmpPorts.has(devId)) this._expandedSnmpPorts.delete(devId);
        else this._expandedSnmpPorts.add(devId);
        this._render();
        return;
      }
      if (action === "snmp-port-admin") {
        const ifIdx = num(btn.getAttribute("data-if-index"), 1);
        const adminUp = btn.getAttribute("data-next-val") === "true";
        await this._ws("orchestrator_action", {
          action: "update_device",
          device_id: devId,
          payload: { port: { if_index: ifIdx, admin_up: adminUp } },
        });
        await this._loadOrchestrator();
        return;
      }
      if (action === "snmp-port-poe") {
        const ifIdx = num(btn.getAttribute("data-if-index"), 1);
        const poeEnabled = btn.getAttribute("data-next-val") === "true";
        await this._ws("orchestrator_action", {
          action: "update_device",
          device_id: devId,
          payload: { port: { if_index: ifIdx, poe_enabled: poeEnabled } },
        });
        await this._loadOrchestrator();
        return;
      }
      if (action === "snmp-port-errors") {
        const ifIdx = num(btn.getAttribute("data-if-index"), 1);
        await this._ws("orchestrator_action", {
          action: "update_device",
          device_id: devId,
          payload: { port: { if_index: ifIdx, inject_errors: 25 } },
        });
        this._showToast(`Injected +25 errors on port ${ifIdx}`, "warn");
        await this._loadOrchestrator();
        return;
      }
      if (action === "toggle-av-zones") {
        if (this._expandedAvZones.has(devId)) this._expandedAvZones.delete(devId);
        else this._expandedAvZones.add(devId);
        this._render();
        return;
      }
      if (action === "av-power-save") {
        const powerSave = btn.getAttribute("data-next-val") === "true";
        await this._ws("orchestrator_action", {
          action: "update_device",
          device_id: devId,
          payload: { power_save: powerSave },
        });
        await this._loadOrchestrator();
        return;
      }
      if (action === "av-zone-power") {
        const ch = num(btn.getAttribute("data-channel"), 1);
        const pwr = btn.getAttribute("data-next-val") === "true";
        await this._ws("orchestrator_action", {
          action: "update_device",
          device_id: devId,
          payload: { zone: { channel: ch, power: pwr ? "on" : "off" } },
        });
        await this._loadOrchestrator();
        return;
      }
      if (action === "av-zone-mute") {
        const ch = num(btn.getAttribute("data-channel"), 1);
        const muted = btn.getAttribute("data-next-val") === "true";
        await this._ws("orchestrator_action", {
          action: "update_device",
          device_id: devId,
          payload: { zone: { channel: ch, muted } },
        });
        await this._loadOrchestrator();
        return;
      }
      if (action === "unifi-ap-toggle") {
        const mac = btn.getAttribute("data-mac") || "";
        const online = btn.getAttribute("data-next-online") === "true";
        await this._ws("orchestrator_action", {
          action: "update_device",
          device_id: devId,
          payload: { ap_state: { mac, online } },
        });
        await this._loadOrchestrator();
        return;
      }
      if (action === "unifi-client-toggle") {
        const mac = btn.getAttribute("data-mac") || "";
        const online = btn.getAttribute("data-next-online") === "true";
        await this._ws("orchestrator_action", {
          action: "update_device",
          device_id: devId,
          payload: { client_state: { mac, online } },
        });
        await this._loadOrchestrator();
        return;
      }
      if (action === "topo-attach") {
        const nameEl = this.shadowRoot.querySelector(`input[data-attach-name="${CSS.escape(devId)}"]`);
        const kindEl = this.shadowRoot.querySelector(`select[data-attach-kind="${CSS.escape(devId)}"]`);
        const portEl = this.shadowRoot.querySelector(`select[data-attach-port="${CSS.escape(devId)}"]`);
        const vlanEl = this.shadowRoot.querySelector(`select[data-attach-vlan="${CSS.escape(devId)}"]`);
        const ipEl = this.shadowRoot.querySelector(`input[data-attach-ip="${CSS.escape(devId)}"]`);
        const macEl = this.shadowRoot.querySelector(`input[data-attach-mac="${CSS.escape(devId)}"]`);
        const kind = kindEl?.value === "ap" ? "ap" : "wired";
        const name = (nameEl?.value || "").trim() || (kind === "ap" ? `Lab AP P${num(portEl?.value, 1)}` : `Lab Device P${num(portEl?.value, 1)}`);
        const payload = {
          switch_id: devId,
          if_index: Math.max(1, num(portEl?.value, 1)),
          vlan: num(vlanEl?.value, 10),
          kind,
          name,
          add_to_unifi: false,
        };
        if (ipEl?.value?.trim()) payload.ip = ipEl.value.trim();
        if (macEl?.value?.trim()) payload.mac = macEl.value.trim();
        const res = await this._ws("orchestrator_action", {
          action: "topology_attach",
          payload,
        });
        const att = res?.attachment || {};
        this._showToast(`Connected ${kind === "ap" ? "AP" : "wired device"} ${att.name || name} (${att.ip || ""}) to port ${num(payload.if_index)}`, "success");
        await this._loadOrchestrator();
        return;
      }
      if (action === "topo-auto-wire") {
        const res = await this._ws("orchestrator_action", { action: "topology_auto_wire" });
        this._showToast(
          `Auto-wired ${num(res?.links?.length)} switch/gateway LLDP link(s) and AP bindings`,
          "success"
        );
        await this._loadOrchestrator();
        return;
      }
      if (action === "topo-builder-link") {
        const devAEl = this.shadowRoot.querySelector('select[data-role="tb-dev-a"]');
        const portAEl = this.shadowRoot.querySelector('input[data-role="tb-port-a"]');
        const devBEl = this.shadowRoot.querySelector('select[data-role="tb-dev-b"]');
        const portBEl = this.shadowRoot.querySelector('input[data-role="tb-port-b"]');
        const devA = devAEl?.value || "";
        const devB = devBEl?.value || "";
        if (!devA || !devB || devA === devB) {
          this._showToast("Select two distinct SNMP devices to link", "warn");
          return;
        }
        await this._ws("orchestrator_action", {
          action: "topology_link_switches",
          payload: {
            device_a: devA,
            port_a: Math.max(1, num(portAEl?.value, 1)),
            device_b: devB,
            port_b: Math.max(1, num(portBEl?.value, 1)),
          },
        });
        this._showToast("Created bidirectional LLDP + FDB uplink", "success");
        await this._loadOrchestrator();
        return;
      }
      if (action === "topo-generate-wired") {
        const cntEl = this.shadowRoot.querySelector('input[data-role="tb-gen-count"]');
        const swEl = this.shadowRoot.querySelector('select[data-role="tb-gen-switch"]');
        const vlanEl = this.shadowRoot.querySelector('select[data-role="tb-gen-vlan"]');
        const res = await this._ws("orchestrator_action", {
          action: "topology_generate_wired",
          payload: {
            count: Math.max(1, Math.min(24, Math.floor(num(cntEl?.value, 6)))),
            switch_id: swEl?.value || "all",
            vlan_mode: vlanEl?.value || "mixed",
            add_to_unifi: false,
          },
        });
        this._showToast(`Added ${num(res?.count)} random non-WiFi wired device(s) to FDB/ARP`, "success");
        await this._loadOrchestrator();
        return;
      }
      if (action === "topo-clear-wired") {
        const swEl = this.shadowRoot.querySelector('select[data-role="tb-gen-switch"]');
        const res = await this._ws("orchestrator_action", {
          action: "topology_clear_wired",
          payload: { switch_id: swEl?.value || "all" },
        });
        this._showToast(`Removed ${num(res?.removed)} wired/AP attachment(s)`, "info");
        await this._loadOrchestrator();
        return;
      }
      if (action === "topo-detach") {
        const mac = btn.getAttribute("data-mac") || "";
        if (!mac) return;
        await this._ws("orchestrator_action", {
          action: "topology_detach",
          payload: { mac },
        });
        this._showToast(`Disconnected ${mac}`, "info");
        await this._loadOrchestrator();
        return;
      }
      if (action === "topo-link") {
        const locEl = this.shadowRoot.querySelector(`select[data-link-local-port="${CSS.escape(devId)}"]`);
        const peerEl = this.shadowRoot.querySelector(`select[data-link-peer="${CSS.escape(devId)}"]`);
        const pportEl = this.shadowRoot.querySelector(`input[data-link-peer-port="${CSS.escape(devId)}"]`);
        const peerId = peerEl?.value || "";
        if (!peerId) {
          this._showToast("Select a peer SNMP device to link", "warn");
          return;
        }
        await this._ws("orchestrator_action", {
          action: "topology_link_switches",
          payload: {
            device_a: devId,
            port_a: Math.max(1, num(locEl?.value, 1)),
            device_b: peerId,
            port_b: Math.max(1, num(pportEl?.value, 1)),
          },
        });
        this._showToast("Linked SNMP devices via LLDP", "success");
        await this._loadOrchestrator();
        return;
      }
      if (action === "topo-unlink") {
        const linkId = btn.getAttribute("data-link-id") || "";
        if (!linkId) return;
        await this._ws("orchestrator_action", {
          action: "topology_unlink_switches",
          payload: { id: linkId },
        });
        this._showToast("Removed LLDP link", "info");
        await this._loadOrchestrator();
        return;
      }
      if (action === "unifi-add-client") {
        const nameEl = this.shadowRoot.querySelector(`input[data-ucli-name="${CSS.escape(devId)}"]`);
        const modeEl = this.shadowRoot.querySelector(`select[data-ucli-mode="${CSS.escape(devId)}"]`);
        const vlanEl = this.shadowRoot.querySelector(`select[data-ucli-vlan="${CSS.escape(devId)}"]`);
        const targetEl = this.shadowRoot.querySelector(`select[data-ucli-target="${CSS.escape(devId)}"]`);
        const portEl = this.shadowRoot.querySelector(`input[data-ucli-port="${CSS.escape(devId)}"]`);
        const isWired = modeEl?.value === "wired";
        const vlan = num(vlanEl?.value, 10);
        const name = (nameEl?.value || "").trim() || (isWired ? "Lab Wired Client" : "Lab Wi-Fi Client");
        if (isWired && targetEl?.value) {
          await this._ws("orchestrator_action", {
            action: "topology_attach",
            payload: {
              switch_id: targetEl.value,
              if_index: Math.max(1, num(portEl?.value, 1)),
              vlan,
              name,
              add_to_unifi: true,
            },
          });
        } else {
          const preview = await this._ws("orchestrator_action", {
            action: "ipam_preview",
            payload: { pack_id: "unifi_client", vlan, is_guest: vlan === 20 },
          });
          await this._ws("orchestrator_action", {
            action: "update_device",
            device_id: devId,
            payload: {
              add_client: {
                name,
                mac: preview.suggested_mac,
                ip: preview.suggested_host,
                is_wired: false,
                ap_mac: targetEl?.value || undefined,
                vlan,
              },
            },
          });
        }
        this._showToast(`Added ${isWired ? "wired" : "wireless"} client "${name}"`, "success");
        await this._loadOrchestrator();
        return;
      }
      if (action === "unifi-remove-client") {
        const mac = btn.getAttribute("data-mac") || "";
        if (!mac) return;
        await this._ws("orchestrator_action", {
          action: "topology_detach",
          payload: { mac },
        });
        this._showToast(`Removed client ${mac}`, "info");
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
      if (action === "bat-interval") {
        await this._ws("update_battery_sleep", { interval_seconds: num(el.value, 120) });
        await this._loadState(true);
        return;
      }
      if (action === "mob-interval") {
        await this._ws("update_mobile_presence", { interval_seconds: num(el.value, 180) });
        await this._loadState(true);
        return;
      }
      if (action === "snap-pack-select") {
        const snapId = el.getAttribute("data-snap-pack") || "";
        if (snapId) this._snapshotTargetPack[snapId] = el.value;
        return;
      }
      if (action === "chaos-roam-interval") {
        await this._ws("orchestrator_action", {
          action: "auto_roam",
          payload: { interval_minutes: num(el.value, 60) },
        });
        await this._loadOrchestrator();
        return;
      }
      if (action === "chaos-outage-scope") {
        await this._ws("orchestrator_action", {
          action: "auto_outage",
          payload: { scope: el.value },
        });
        await this._loadOrchestrator();
        return;
      }
      if (action === "chaos-tel-interval") {
        await this._ws("orchestrator_action", {
          action: "telemetry_sim",
          payload: { interval_seconds: num(el.value, 30) },
        });
        await this._loadOrchestrator();
        return;
      }
      if (action === "chaos-stress-mode") {
        this._stressForm = { ...(this._stressForm || {}), mode: el.value };
        await this._ws("orchestrator_action", {
          action: "port_stress",
          payload: { mode: el.value },
        });
        await this._loadOrchestrator();
        return;
      }
      if (action === "chaos-stress-port") {
        const portVal = Math.max(1, Math.min(256, Math.floor(num(el.value, 3))));
        this._stressForm = { ...(this._stressForm || {}), if_index: portVal };
        await this._ws("orchestrator_action", {
          action: "port_stress",
          payload: { if_index: portVal },
        });
        await this._loadOrchestrator();
        return;
      }
      if (action === "chaos-stress-burst") {
        const burstVal = Math.max(1, Math.min(5000, Math.floor(num(el.value, 25))));
        this._stressForm = { ...(this._stressForm || {}), error_burst: burstVal };
        await this._ws("orchestrator_action", {
          action: "port_stress",
          payload: { error_burst: burstVal },
        });
        await this._loadOrchestrator();
        return;
      }
      if (action === "ipam-pack") {
        this._ipamForm.pack_id = el.value;
        return;
      }
      if (action === "ipam-vlan") {
        const vlan = num(el.value, 10);
        this._ipamForm.vlan = vlan;
        this._ipamForm.is_guest = vlan === 20;
        return;
      }
      if (action === "av-zone-source") {
        const ch = num(el.getAttribute("data-channel"), 1);
        const src = Math.max(0, Math.floor(num(el.value, 0)));
        await this._ws("orchestrator_action", {
          action: "update_device",
          device_id: devId,
          payload: { zone: { channel: ch, source: src } },
        });
        await this._loadOrchestrator();
        return;
      }
      if (action === "av-zone-vol") {
        const ch = num(el.getAttribute("data-channel"), 1);
        const vol = Math.max(0, Math.min(100, Math.floor(num(el.value, 25))));
        await this._ws("orchestrator_action", {
          action: "update_device",
          device_id: devId,
          payload: { zone: { channel: ch, volume_pct: vol } },
        });
        await this._loadOrchestrator();
        return;
      }
      if (action === "unifi-client-roam") {
        const mac = el.getAttribute("data-mac") || "";
        const apMac = el.value;
        await this._ws("orchestrator_action", {
          action: "update_device",
          device_id: devId,
          payload: { roam: { mac, ap_mac: apMac } },
        });
        this._showToast(`Roamed client ${mac} -> ${apMac}`, "info");
        await this._loadOrchestrator();
        return;
      }
      if (action === "topo-bind-ap") {
        const apMac = el.getAttribute("data-mac") || "";
        const swSel = this.shadowRoot.querySelector(`select[data-ap-sw="${CSS.escape(apMac)}"]`);
        const portInp = this.shadowRoot.querySelector(`input[data-ap-port="${CSS.escape(apMac)}"]`);
        const switchId = swSel?.value || "";
        const ifIndex = Math.max(1, Math.floor(num(portInp?.value, 1)));
        if (!switchId || !apMac) return;
        await this._ws("orchestrator_action", {
          action: "topology_bind_ap",
          payload: { ap_mac: apMac, switch_id: switchId, if_index: ifIndex },
        });
        this._showToast(`Bound AP ${apMac} → port ${ifIndex}`, "success");
        await this._loadOrchestrator();
        return;
      }
      if (action === "ucli-mode-change") {
        const mode = el.value;
        const targetSel = this.shadowRoot.querySelector(`select[data-ucli-target="${CSS.escape(devId)}"]`);
        const portInp = this.shadowRoot.querySelector(`input[data-ucli-port="${CSS.escape(devId)}"]`);
        if (targetSel) {
          const snmpSwitches = (this._orch?.devices || []).filter(
            (x) => x.pack_id === "snmp" && x.template_id !== "network_gateway"
          );
          const unifiDev = (this._orch?.devices || []).find((x) => x.device_id === devId);
          const aps = unifiDev?.state?.devices || [];
          if (mode === "wired") {
            targetSel.innerHTML = snmpSwitches
              .map((sw) => `<option value="${escapeHtml(sw.device_id)}">${escapeHtml(sw.name)}</option>`)
              .join("");
          } else {
            targetSel.innerHTML = aps
              .map((ap) => `<option value="${escapeHtml(ap.mac)}">${escapeHtml(ap.name || ap.mac)}</option>`)
              .join("");
          }
        }
        if (portInp) portInp.style.display = mode === "wired" ? "" : "none";
        return;
      }
      if (action === "clone-max-devices") {
        this._cloneMaxDevices = Math.max(10, Math.min(500, Math.floor(num(el.value, 250))));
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
          const countEl = this.shadowRoot?.querySelector('[data-role="clone-domain-count"]');
          if (countEl) {
            const total = (this._data?.cloneable_domains || []).length;
            countEl.textContent = `Domains (${this._cloneDomains.size}/${total}):`;
          }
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
    } else if (action === "import-json") {
      this._importText = el.value;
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
    const bat = this._data?.battery_sleep || null;
    const mob = this._data?.mobile_presence || null;

    const presenceSection =
      bat || mob
        ? `
      <div class="grid-two" style="margin-top:16px">
        ${
          bat
            ? `<div class="panel">
                <h3>Battery Sleep Simulator</h3>
                <p class="muted">Cycles battery-powered Wi-Fi devices between <code>asleep</code> and <code>awake</code> (synced to UniFi/ARP/ICMP when connected).</p>
                <div class="status-line">
                  <span class="badge ${bat.enabled ? "ok" : ""}">${bat.enabled ? "RUNNING" : "PAUSED"}</span>
                  <span>Sleeping: <strong>${num(bat.sleeping_count)}</strong></span>
                  <span>Cycles: <strong>${num(bat.cycle_count)}</strong></span>
                </div>
                <div class="muted" style="margin:6px 0 10px">${escapeHtml(bat.last_action || "All battery devices awake")}</div>
                <div class="btn-row">
                  <button class="btn sm ${bat.enabled ? "warn" : "ok"}" data-action="bat-toggle" data-next-enabled="${bat.enabled ? "false" : "true"}">${bat.enabled ? "Pause" : "Start"}</button>
                  <button class="btn sm" data-action="bat-step">Step Now</button>
                  <select data-action="bat-interval">
                    ${[60, 120, 300]
                      .map(
                        (s) =>
                          `<option value="${s}" ${num(bat.interval_seconds, 120) === s ? "selected" : ""}>Every ${s}s</option>`
                      )
                      .join("")}
                  </select>
                </div>
                <div class="sub-list">
                  ${(bat.devices || [])
                    .map(
                      (dev) => `
                        <div class="unifi-row">
                          <div><strong>${escapeHtml(dev.name)}</strong> <span class="muted">${num(dev.battery_pct)}%</span></div>
                          <button class="btn sm ${dev.asleep ? "warn" : "ok"}" data-action="bat-device-toggle" data-mac="${escapeHtml(dev.mac)}" data-next-asleep="${dev.asleep ? "false" : "true"}">${dev.asleep ? "Asleep" : "Awake"}</button>
                        </div>`
                    )
                    .join("")}
                </div>
              </div>`
            : ""
        }
        ${
          mob
            ? `<div class="panel">
                <h3>Mobile GPS Presence</h3>
                <p class="muted">Simulates mobile devices leaving to <code>away</code> (cellular / GPS <code>not_home</code>) and returning <code>home</code>.</p>
                <div class="status-line">
                  <span class="badge ${mob.enabled ? "ok" : ""}">${mob.enabled ? "RUNNING" : "PAUSED"}</span>
                  <span>Away: <strong>${num(mob.away_count)}</strong></span>
                  <span>Cycles: <strong>${num(mob.cycle_count)}</strong></span>
                </div>
                <div class="muted" style="margin:6px 0 10px">${escapeHtml(mob.last_action || "All mobile devices Home")}</div>
                <div class="btn-row">
                  <button class="btn sm ${mob.enabled ? "warn" : "ok"}" data-action="mob-toggle" data-next-enabled="${mob.enabled ? "false" : "true"}">${mob.enabled ? "Pause" : "Start"}</button>
                  <button class="btn sm" data-action="mob-step">Step Now</button>
                  <select data-action="mob-interval">
                    ${[60, 180, 300]
                      .map(
                        (s) =>
                          `<option value="${s}" ${num(mob.interval_seconds, 180) === s ? "selected" : ""}>Every ${s}s</option>`
                      )
                      .join("")}
                  </select>
                </div>
                <div class="sub-list">
                  ${(mob.devices || [])
                    .map(
                      (dev) => `
                        <div class="unifi-row">
                          <div><strong>${escapeHtml(dev.name)}</strong> <span class="muted">${escapeHtml(dev.network_type || "wifi")} • ${escapeHtml(dev.wifi_connection || "")}</span></div>
                          <button class="btn sm ${dev.away ? "warn" : "ok"}" data-action="mob-device-toggle" data-mac="${escapeHtml(dev.mac)}" data-next-away="${dev.away ? "false" : "true"}">${dev.away ? "Away" : "Home"}</button>
                        </div>`
                    )
                    .join("")}
                </div>
              </div>`
            : ""
        }
      </div>`
        : "";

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
            <button class="btn sm warn" data-action="prune-empty-rooms" title="Remove rooms and floors with no assigned devices or entities">Prune Empty Rooms</button>
          </div>
          <div class="pill-list">
            ${
              areas.length
                ? areas
                    .map(
                      (a) =>
                        `<span class="pill file-chip">${escapeHtml(a.name)} <button class="chip-x" type="button" data-action="delete-room" data-area-id="${escapeHtml(a.area_id)}" title="Remove room ${escapeHtml(a.name)}">✕</button></span>`
                    )
                    .join("")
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

      ${presenceSection}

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
          ${sum?.truncated ? `<span class="badge warn">TRUNCATED (raise Max Devices)</span>` : ""}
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
            <label><input type="checkbox" data-action="clone-anonymize" ${this._cloneAnonymize ? "checked" : ""} /> Anonymize names & rooms (replaces with Floor 1 / Room 1 / generic labels — for sharing)</label>
            <label><input type="checkbox" data-action="clone-replace" ${this._cloneReplace ? "checked" : ""} /> Replace existing virtual devices &amp; unused rooms</label>
          </div>
          <div class="inline-form" style="margin-top:6px">
            <span class="muted">Secrets, tokens, GPS coordinates &amp; camera URLs are always stripped automatically.</span>
            <label class="inline-num">Max devices <input class="mini-num" type="number" min="10" max="500" value="${num(this._cloneMaxDevices, 250)}" data-action="clone-max-devices" /></label>
          </div>
          <div class="toolbar" style="margin:10px 0 6px">
            <span class="muted" data-role="clone-domain-count">Domains (${this._cloneDomains.size}/${domains.length}):</span>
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
            <label><input type="checkbox" data-action="upload-anonymize" ${this._uploadAnonymize ? "checked" : ""} /> Anonymize names, rooms, IPs, MACs & SSIDs (for sharing)</label>
            <label><input type="checkbox" data-action="upload-replace" ${this._uploadReplace ? "checked" : ""} /> Replace existing virtual devices &amp; unused rooms</label>
          </div>
          <div class="muted" style="margin-top:4px">Secrets, tokens, GPS coordinates &amp; camera URLs are always stripped automatically.</div>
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
                  .map((s) => {
                    const packOptions = ["snmp", "unifi", "av_matrix", "mqtt", "http_rest", "modbus", "mdns_ssdp"];
                    const defaultPack =
                      this._snapshotTargetPack[s.id] ||
                      (packOptions.includes(s.protocol) ? s.protocol : "snmp");
                    const hasOrch = Boolean(this._data?.orchestrator_url);
                    return `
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
                        <div class="inline-form">
                          <select data-action="snap-pack-select" data-snap-pack="${escapeHtml(s.id)}">
                            ${packOptions
                              .map(
                                (pid) =>
                                  `<option value="${escapeHtml(pid)}" ${defaultPack === pid ? "selected" : ""}>${escapeHtml(pid)}</option>`
                              )
                              .join("")}
                          </select>
                          <button class="btn sm primary" data-action="load-snapshot" data-snapshot-id="${escapeHtml(s.id)}" ${hasOrch ? "" : 'disabled title="Connect an Orchestrator URL in options to load snapshots into live packs"'}>Load into Pack</button>
                          <button class="btn sm danger" data-action="remove-snapshot" data-snapshot-id="${escapeHtml(s.id)}">Delete</button>
                        </div>
                      </div>`;
                  })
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
      if (this._orch?.port_stress && !this._stressForm) {
        this._stressForm = {
          mode: this._orch.port_stress.mode || "errors",
          if_index: num(this._orch.port_stress.if_index, 3),
          error_burst: num(this._orch.port_stress.error_burst, 25),
        };
      }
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
    const scenarios = Array.isArray(orch.scenarios) ? orch.scenarios : [];
    const roam = orch.auto_roam || { enabled: false, interval_minutes: 60, roam_count: 0 };
    const outage = orch.auto_outage || { enabled: false, scope: "clients", cycle_count: 0, active_outages: [] };
    const tel = orch.telemetry_sim || { enabled: false, interval_seconds: 30, ticks: 0 };
    const stress = orch.port_stress || { enabled: false, mode: "errors", if_index: 3, error_burst: 25, ticks: 0 };
    const sForm = this._stressForm || {
      mode: stress.mode || "errors",
      if_index: num(stress.if_index, 3),
      error_burst: num(stress.error_burst, 25),
    };
    const ping = orch.ping_responder || { enabled: false, active_count: 0 };
    const ipam = orch.ipam || { allocated_count: 0, next_available_ips: {} };
    const recentEvents = Array.isArray(orch.recent_events) ? orch.recent_events : [];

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

    const copyChip = (label, val) =>
      `<button type="button" class="cred-chip" data-action="copy-text" data-copy="${escapeHtml(val)}" data-label="${escapeHtml(label)}" title="Click to copy ${escapeHtml(label)}"><span>${escapeHtml(label)}:</span> <code>${escapeHtml(val)}</code></button>`;

    const renderCredsBox = (d) => {
      const st = d.state || {};
      if (d.pack_id === "snmp") {
        const hostPort = `${d.host}:${num(d.port, 161)}`;
        const comm = st.community || "public";
        const aliases = Array.isArray(st.v3_aliases) ? st.v3_aliases.join(", ") : "";
        return `
          <div class="conn-box">
            <div class="conn-title">Connection &amp; Credentials (click any value to copy)</div>
            <div class="cred-row">
              ${copyChip("Host", hostPort)}
              ${copyChip("v2c Community", comm)}
              ${st.bridge_mac ? copyChip("Bridge MAC", st.bridge_mac) : ""}
            </div>
            ${
              st.v3_enabled
                ? `<div class="cred-row">
                    <span class="badge ok">SNMPv3 ${escapeHtml(st.v3_security_level || "authPriv")}</span>
                    ${copyChip("User", st.v3_user || "simadmin")}
                    ${copyChip(`Auth (${st.v3_auth_protocol || "SHA"})`, st.v3_auth_key || "simauthpass123")}
                    ${copyChip(`Priv (${st.v3_priv_protocol || "AES"})`, st.v3_priv_key || "simprivpass123")}
                  </div>
                  ${aliases ? `<div class="conn-note">Also accepts users: <code>${escapeHtml(aliases)}</code></div>` : ""}`
                : `<div class="conn-note">SNMPv3 unavailable (PySNMP not installed in orchestrator) — use SNMPv2c community above.</div>`
            }
          </div>`;
      }
      if (d.pack_id === "unifi") {
        const httpsUrl = st.tls_enabled ? `https://${d.host}:${num(st.https_port, 443)}` : "";
        const httpUrl = `http://${d.host}:${num(d.port, 8443)}`;
        return `
          <div class="conn-box">
            <div class="conn-title">UniFi Controller Credentials (click to copy)</div>
            <div class="cred-row">
              ${httpsUrl ? copyChip("HTTPS", httpsUrl) : ""}
              ${copyChip("HTTP", httpUrl)}
              ${copyChip("Site", st.site || "default")}
              ${copyChip("User", st.username || "admin")}
              ${copyChip("Pass", "simpass")}
              <span class="badge warn">Verify SSL: OFF</span>
            </div>
          </div>`;
      }
      if (d.pack_id === "av_matrix") {
        const isEp = st.protocol_family === "episode";
        return `
          <div class="conn-box">
            <div class="conn-title">Connection &amp; Credentials (click to copy)</div>
            <div class="cred-row">
              ${copyChip(isEp ? "TCP" : "UDP", `${d.host}:${num(d.port)}`)}
              ${isEp ? copyChip("User", st.username || "episode") : `<span class="badge">Auth: None</span>`}
              ${isEp ? copyChip("Pass", st.password || "(blank)") : ""}
              ${st.mac_address ? copyChip("MAC", st.mac_address) : ""}
            </div>
          </div>`;
      }
      if (d.pack_id === "mqtt") {
        return `<div class="conn-box"><div class="cred-row">${copyChip("Broker", `${d.host}:${num(d.port, 1883)}`)}<span class="badge">Auth: Anonymous / any</span></div></div>`;
      }
      if (d.pack_id === "modbus") {
        return `<div class="conn-box"><div class="cred-row">${copyChip("TCP", `${d.host}:${num(d.port, 502)}`)}<span class="badge">Unit ID: 1 (any)</span></div></div>`;
      }
      if (d.pack_id === "http_rest") {
        return `<div class="conn-box"><div class="cred-row">${copyChip("URL", `http://${d.host}:${num(d.port)}/api/status`)}<span class="conn-note">Also: /api/sensors, /api/relay</span></div></div>`;
      }
      if (d.pack_id === "mdns_ssdp") {
        return `<div class="conn-box"><div class="cred-row">${copyChip("UDP", `${d.host}:${num(d.port)}`)}${st.ssdp_st ? copyChip("ST", st.ssdp_st) : ""}</div></div>`;
      }
      return "";
    };

    const topology = orch.topology || { attachments: [], ap_bindings: {}, switch_links: [], mac_directory: {} };
    const macDir = topology.mac_directory || {};
    const apBindings = topology.ap_bindings || {};
    const switchLinks = Array.isArray(topology.switch_links) ? topology.switch_links : [];
    const snmpDevices = devices.filter((x) => x.pack_id === "snmp");
    const snmpSwitches = snmpDevices.filter((x) => x.template_id !== "network_gateway");

    const renderEndpointCard = (d) => {
      const st = d.state || {};
      const canReset = ["snmp", "unifi", "av_matrix"].includes(d.pack_id);
      let extraHtml = "";

      if (d.pack_id === "snmp") {
        const ports = Array.isArray(st.ports) ? st.ports : [];
        const isGateway = d.template_id === "network_gateway";
        const expanded = this._expandedSnmpPorts.has(d.device_id);
        const visiblePorts = expanded ? ports : ports.slice(0, 8);
        const peerSnmp = snmpDevices.filter((x) => x.device_id !== d.device_id);
        const myLinks = switchLinks.filter(
          (lk) => lk.device_a === d.device_id || lk.device_b === d.device_id
        );
        extraHtml = `
          <div class="pill-list">
            <span class="pill">CPU ${num(st.cpu_pct).toFixed(1)}%</span>
            <span class="pill">Temp ${num(st.temp_c)}°C</span>
            ${num(st.poe_budget_w) > 0 ? `<span class="pill">PoE ${num(st.poe_used_w)}/${num(st.poe_budget_w)}W</span>` : ""}
            <span class="pill">${num(st.oid_count)} OIDs</span>
            ${st.v3_enabled ? `<span class="badge ok">SNMPv3</span>` : ""}
          </div>
          ${
            !isGateway && ports.length
              ? `<div class="sub-section">
                  <div class="sub-head"><span>+ Connect Wired Device or Standalone AP (FDB / ARP / LLDP / ICMP)</span></div>
                  <div class="attach-form">
                    <input type="text" placeholder="Device name (e.g. Lab NAS or Hallway AP)" data-attach-name="${escapeHtml(d.device_id)}" />
                    <select data-attach-kind="${escapeHtml(d.device_id)}">
                      <option value="wired">Wired (Non-WiFi)</option>
                      <option value="ap">Access Point (LLDP)</option>
                    </select>
                    <select data-attach-port="${escapeHtml(d.device_id)}">
                      ${ports
                        .map(
                          (pt) =>
                            `<option value="${num(pt.if_index)}">P${num(pt.if_index)} (${escapeHtml(pt.name)})</option>`
                        )
                        .join("")}
                    </select>
                    <select data-attach-vlan="${escapeHtml(d.device_id)}">
                      <option value="10">VLAN 10</option>
                      <option value="20">VLAN 20</option>
                    </select>
                    <input type="text" placeholder="IP (Auto)" data-attach-ip="${escapeHtml(d.device_id)}" class="mini-text" />
                    <input type="text" placeholder="MAC (Auto)" data-attach-mac="${escapeHtml(d.device_id)}" class="mini-text" />
                    <button class="btn sm primary" data-action="topo-attach" data-device-id="${escapeHtml(d.device_id)}">Connect</button>
                  </div>
                </div>`
              : ""
          }
          ${
            peerSnmp.length && ports.length
              ? `<div class="sub-section">
                  <div class="sub-head"><span>Switch / Gateway Uplinks (LLDP)</span></div>
                  ${myLinks
                    .map(
                      (lk) => `
                        <div class="unifi-row">
                          <span><strong>${escapeHtml(lk.device_a_name)}</strong> ${escapeHtml(lk.port_a_name)} ↔ <strong>${escapeHtml(lk.device_b_name)}</strong> ${escapeHtml(lk.port_b_name)}</span>
                          <button class="btn sm danger" data-action="topo-unlink" data-link-id="${escapeHtml(lk.id)}">Unlink</button>
                        </div>`
                    )
                    .join("")}
                  <div class="attach-form">
                    <select data-link-local-port="${escapeHtml(d.device_id)}">
                      ${ports
                        .map(
                          (pt) =>
                            `<option value="${num(pt.if_index)}">Local P${num(pt.if_index)} (${escapeHtml(pt.name)})</option>`
                        )
                        .join("")}
                    </select>
                    <select data-link-peer="${escapeHtml(d.device_id)}">
                      ${peerSnmp
                        .map(
                          (pr) =>
                            `<option value="${escapeHtml(pr.device_id)}">${escapeHtml(pr.name)}</option>`
                        )
                        .join("")}
                    </select>
                    <input class="mini-num" type="number" min="1" max="48" value="1" data-link-peer-port="${escapeHtml(d.device_id)}" title="Peer port index" />
                    <button class="btn sm ok" data-action="topo-link" data-device-id="${escapeHtml(d.device_id)}">Link (LLDP)</button>
                  </div>
                </div>`
              : ""
          }
          ${
            ports.length
              ? `<div class="sub-section">
                  <div class="sub-head">
                    <span>Ports (${ports.length})</span>
                    ${ports.length > 8 ? `<button class="btn sm" data-action="toggle-snmp-ports" data-device-id="${escapeHtml(d.device_id)}">${expanded ? "Collapse" : `Show all ${ports.length}`}</button>` : ""}
                  </div>
                  <div class="port-grid">
                    ${visiblePorts
                      .map((pt) => {
                        const macs = Array.isArray(pt.macs) ? pt.macs : [];
                        const nb = pt.lldp_neighbor;
                        const connChips = [
                          ...(nb
                            ? [
                                `<span class="pill lldp">LLDP → ${escapeHtml(nb.sys_name || "")} (${escapeHtml(nb.port_id || "")})</span>`,
                              ]
                            : []),
                          ...macs.map((m) => {
                            const info = macDir[String(m).toLowerCase()];
                            const label = info
                              ? `${info.name}${info.ip ? ` (${info.ip})` : ""}`
                              : m;
                            const detBtn = info?.detachable
                              ? ` <button class="chip-x" type="button" data-action="topo-detach" data-mac="${escapeHtml(m)}" title="Disconnect ${escapeHtml(label)}">✕</button>`
                              : "";
                            return `<span class="pill conn-dev" title="${escapeHtml(m)}">${escapeHtml(label)}${detBtn}</span>`;
                          }),
                        ];
                        return `
                          <div class="port-row">
                            <div class="port-label">
                              <span class="dot ${pt.oper_up ? "up" : "down"}"></span>
                              <strong>${escapeHtml(pt.name || `P${num(pt.if_index)}`)}</strong>
                              ${num(pt.in_errors) > 0 ? `<span class="badge err">${num(pt.in_errors)} err</span>` : ""}
                            </div>
                            <div class="btn-row">
                              <button class="btn sm ${pt.admin_up ? "ok" : "warn"}" data-action="snmp-port-admin" data-device-id="${escapeHtml(d.device_id)}" data-if-index="${num(pt.if_index)}" data-next-val="${pt.admin_up ? "false" : "true"}">${pt.admin_up ? "Link Up" : "Link Down"}</button>
                              ${pt.poe_supported ? `<button class="btn sm ${pt.poe_enabled ? "ok" : ""}" data-action="snmp-port-poe" data-device-id="${escapeHtml(d.device_id)}" data-if-index="${num(pt.if_index)}" data-next-val="${pt.poe_enabled ? "false" : "true"}">PoE ${pt.poe_enabled ? `${(num(pt.poe_mw) / 1000).toFixed(1)}W` : "Off"}</button>` : ""}
                              <button class="btn sm" data-action="snmp-port-errors" data-device-id="${escapeHtml(d.device_id)}" data-if-index="${num(pt.if_index)}">+25 Err</button>
                            </div>
                            ${connChips.length ? `<div class="port-conns">${connChips.join("")}</div>` : ""}
                          </div>`;
                      })
                      .join("")}
                  </div>
                </div>`
              : ""
          }
        `;
      } else if (d.pack_id === "av_matrix") {
        const zonesObj = st.zones && typeof st.zones === "object" ? st.zones : {};
        const zoneEntries = Object.entries(zonesObj).sort((a, b) => num(a[0]) - num(b[0]));
        const expanded = this._expandedAvZones.has(d.device_id);
        const visibleZones = expanded ? zoneEntries : zoneEntries.slice(0, 8);
        const maxSrc = Math.max(1, num(st.zone_count, zoneEntries.length));
        extraHtml = `
          <div class="pill-list">
            <span class="badge">${escapeHtml(st.protocol_family || "av")}</span>
            <span class="pill">${escapeHtml(st.model || d.template_id)}</span>
            <span class="pill">${num(st.active_zones)}/${num(st.zone_count, zoneEntries.length)} active</span>
            <button class="btn sm ${st.power_save ? "warn" : ""}" data-action="av-power-save" data-device-id="${escapeHtml(d.device_id)}" data-next-val="${st.power_save ? "false" : "true"}">${st.power_save ? "Standby" : "Awake"}</button>
          </div>
          ${
            zoneEntries.length
              ? `<div class="sub-section">
                  <div class="sub-head">
                    <span>Zones (${zoneEntries.length})</span>
                    ${zoneEntries.length > 8 ? `<button class="btn sm" data-action="toggle-av-zones" data-device-id="${escapeHtml(d.device_id)}">${expanded ? "Collapse" : `Show all ${zoneEntries.length}`}</button>` : ""}
                  </div>
                  <div class="sub-list">
                    ${visibleZones
                      .map(([chKey, z]) => {
                        const isOn = z.power === "on";
                        return `
                          <div class="zone-row">
                            <span class="zone-name"><strong>${escapeHtml(z.name || `Zone ${chKey}`)}</strong></span>
                            <button class="btn sm ${isOn ? "ok" : ""}" data-action="av-zone-power" data-device-id="${escapeHtml(d.device_id)}" data-channel="${escapeHtml(chKey)}" data-next-val="${isOn ? "false" : "true"}">${isOn ? "ON" : "OFF"}</button>
                            <button class="btn sm ${z.muted ? "warn" : ""}" data-action="av-zone-mute" data-device-id="${escapeHtml(d.device_id)}" data-channel="${escapeHtml(chKey)}" data-next-val="${z.muted ? "false" : "true"}">${z.muted ? "Muted" : "Mute"}</button>
                            <select data-action="av-zone-source" data-device-id="${escapeHtml(d.device_id)}" data-channel="${escapeHtml(chKey)}">
                              <option value="0" ${num(z.source) === 0 ? "selected" : ""}>Off</option>
                              ${Array.from({ length: maxSrc }, (_, i) => i + 1)
                                .map(
                                  (src) =>
                                    `<option value="${src}" ${num(z.source) === src ? "selected" : ""}>In ${src}</option>`
                                )
                                .join("")}
                            </select>
                            <input type="range" min="0" max="100" value="${num(z.volume_pct, 25)}" data-action="av-zone-vol" data-device-id="${escapeHtml(d.device_id)}" data-channel="${escapeHtml(chKey)}" />
                            <span class="muted vol-lbl">${num(z.volume_pct, 25)}%</span>
                          </div>`;
                      })
                      .join("")}
                  </div>
                </div>`
              : ""
          }
        `;
      } else if (d.pack_id === "unifi") {
        const aps = Array.isArray(st.devices) ? st.devices : [];
        const clients = Array.isArray(st.clients) ? st.clients : [];
        extraHtml = `
          <div class="pill-list">
            <span class="pill">APs ${num(st.ap_online_count)}/${num(st.ap_count, aps.length)}</span>
            <span class="pill">Clients ${num(st.client_online_count)}/${num(st.client_count, clients.length)}</span>
            ${st.tls_enabled ? `<span class="badge ok">HTTPS :${num(st.https_port)}</span>` : ""}
          </div>
          ${
            aps.length
              ? `<div class="sub-section">
                  <div class="sub-head"><span>Access Points (${aps.length})</span></div>
                  <div class="sub-list">
                    ${aps
                      .map((ap) => {
                        const isOnline = num(ap.state) === 1;
                        const isMesh = ap.uplink?.type === "wireless";
                        const apMacL = String(ap.mac || "").toLowerCase();
                        const bind = apBindings[apMacL];
                        return `
                          <div class="unifi-row">
                            <div>
                              <strong>${escapeHtml(ap.name || ap.mac)}</strong>
                              <span class="muted">${escapeHtml(ap.model || "")} • ${escapeHtml(ap.ip || "")}</span>
                              <span class="badge ${isMesh ? "warn" : ""}">${isMesh ? "mesh" : "wire"}</span>
                            </div>
                            <div class="btn-row">
                              ${
                                !isMesh && snmpSwitches.length
                                  ? `<select data-action="topo-bind-ap" data-mac="${escapeHtml(ap.mac)}" data-ap-sw="${escapeHtml(apMacL)}" title="Connected SNMP switch">
                                      ${snmpSwitches
                                        .map(
                                          (sw) =>
                                            `<option value="${escapeHtml(sw.device_id)}" ${bind?.switch_id === sw.device_id ? "selected" : ""}>${escapeHtml(sw.name)}</option>`
                                        )
                                        .join("")}
                                    </select>
                                    <input class="mini-num" type="number" min="1" max="48" value="${num(bind?.if_index, 1)}" data-action="topo-bind-ap" data-mac="${escapeHtml(ap.mac)}" data-ap-port="${escapeHtml(apMacL)}" title="Switch port index" />`
                                  : ""
                              }
                              <button class="btn sm ${isOnline ? "ok" : "err"}" data-action="unifi-ap-toggle" data-device-id="${escapeHtml(d.device_id)}" data-mac="${escapeHtml(ap.mac)}" data-next-online="${isOnline ? "false" : "true"}">${isOnline ? "ONLINE" : "OFFLINE"}</button>
                            </div>
                          </div>`;
                      })
                      .join("")}
                  </div>
                </div>`
              : ""
          }
          <div class="sub-section">
            <div class="sub-head"><span>+ Add Client (Wireless or Wired Switch Port)</span></div>
            <div class="attach-form">
              <input type="text" placeholder="Client name" data-ucli-name="${escapeHtml(d.device_id)}" />
              <select data-action="ucli-mode-change" data-device-id="${escapeHtml(d.device_id)}" data-ucli-mode="${escapeHtml(d.device_id)}">
                <option value="wireless">Wireless</option>
                ${snmpSwitches.length ? `<option value="wired">Wired</option>` : ""}
              </select>
              <select data-ucli-target="${escapeHtml(d.device_id)}">
                ${aps
                  .map((ap) => `<option value="${escapeHtml(ap.mac)}">${escapeHtml(ap.name || ap.mac)}</option>`)
                  .join("")}
              </select>
              <input class="mini-num" type="number" min="1" max="48" value="5" data-ucli-port="${escapeHtml(d.device_id)}" style="display:none" title="Switch port index" />
              <select data-ucli-vlan="${escapeHtml(d.device_id)}">
                <option value="10">VLAN 10</option>
                <option value="20">VLAN 20</option>
              </select>
              <button class="btn sm primary" data-action="unifi-add-client" data-device-id="${escapeHtml(d.device_id)}">+ Add Client</button>
            </div>
          </div>
          ${
            clients.length
              ? `<div class="sub-section">
                  <div class="sub-head"><span>Clients (${clients.length})</span></div>
                  <div class="sub-list">
                    ${clients
                      .map((cl) => {
                        const isOnline = Boolean(cl.online);
                        const curAp = String(cl.ap_mac || "").toLowerCase();
                        return `
                          <div class="unifi-row">
                            <div>
                              <strong>${escapeHtml(cl.name || cl.hostname || cl.mac)}</strong>
                              <span class="muted">${escapeHtml(cl.ip || "")}${cl.is_wired ? ` • wired P${num(cl.sw_port, 1)}` : ""}</span>
                            </div>
                            <div class="btn-row">
                              ${
                                !cl.is_wired && aps.length
                                  ? `<select data-action="unifi-client-roam" data-device-id="${escapeHtml(d.device_id)}" data-mac="${escapeHtml(cl.mac)}">
                                      ${aps
                                        .map(
                                          (ap) =>
                                            `<option value="${escapeHtml(ap.mac)}" ${String(ap.mac || "").toLowerCase() === curAp ? "selected" : ""}>${escapeHtml(ap.name || ap.mac)}</option>`
                                        )
                                        .join("")}
                                    </select>`
                                  : ""
                              }
                              <button class="btn sm ${isOnline ? "ok" : "err"}" data-action="unifi-client-toggle" data-device-id="${escapeHtml(d.device_id)}" data-mac="${escapeHtml(cl.mac)}" data-next-online="${isOnline ? "false" : "true"}">${isOnline ? "ONLINE" : "OFFLINE"}</button>
                              <button class="btn sm danger" data-action="unifi-remove-client" data-mac="${escapeHtml(cl.mac)}" title="Remove client">✕</button>
                            </div>
                          </div>`;
                      })
                      .join("")}
                  </div>
                </div>`
              : ""
          }
        `;
      }

      return `
        <div class="dev-card">
          <div class="dev-head">
            <strong>${escapeHtml(d.name)}</strong>
            <div class="btn-row">
              <span class="badge ok">${escapeHtml(d.pack_id)}</span>
              <button class="btn sm ${d.online !== false ? "ok" : "err"}" data-action="orch-dev-online" data-device-id="${escapeHtml(d.device_id)}" data-next-online="${d.online !== false ? "false" : "true"}">${d.online !== false ? "ONLINE" : "OFFLINE"}</button>
            </div>
          </div>
          <div class="dev-meta">
            <code>${escapeHtml(d.protocol)}://${escapeHtml(d.host)}:${num(d.port)}</code>
            <span class="badge">${escapeHtml(d.template_id)}</span>
          </div>
          ${renderCredsBox(d)}
          ${extraHtml}
          <div class="btn-row" style="margin-top:10px">
            ${canReset ? `<button class="btn sm" data-action="orch-dev-reset" data-device-id="${escapeHtml(d.device_id)}">Reset</button>` : ""}
            <button class="btn sm danger" data-action="orch-delete-device" data-device-id="${escapeHtml(d.device_id)}">Remove</button>
          </div>
        </div>`;
    };

    const scenarioClass = (cat) => {
      if (cat === "recovery") return "ok";
      if (cat === "network_fault" || cat === "hardware_stress") return "warn";
      if (cat === "audio") return "primary";
      if (cat === "reset") return "danger";
      return "";
    };

    const openPacks = packs.filter((p) => p.category !== "vendor_opt_in");
    const vendorPacks = packs.filter((p) => p.category === "vendor_opt_in");
    const nextIps = ipam.next_available_ips || {};

    return `
      <div class="toolbar">
        <span class="badge ok">CONNECTED</span>
        <code>${escapeHtml(orch.orchestrator_url || "")}</code>
        <span class="badge">${escapeHtml(orch.network_mode || "port_multiplex")}</span>
        <span class="badge ${ping.enabled ? "ok" : ""}">ICMP Ping: ${ping.enabled ? "ON" : "OFF"} (${num(ping.active_count)} IPs)</span>
        <span class="badge">IPAM: ${num(ipam.allocated_count)} allocated</span>
        <button class="btn sm primary" data-action="orch-reconcile">Reconcile Topology</button>
        <button class="btn sm" data-action="orch-refresh">Refresh Orchestrator</button>
      </div>

      ${
        scenarios.length
          ? `<div class="panel" style="margin-bottom:16px">
              <h3>1-Click Multi-Simulator Scenarios</h3>
              <p class="muted">Trigger coordinated cross-protocol faults, recovery, load spikes, audio scenes, or full lab resets.</p>
              <div class="btn-row" style="margin-top:8px">
                ${scenarios
                  .map(
                    (sc) =>
                      `<button class="btn sm ${scenarioClass(sc.category)}" data-action="orch-run-scenario" data-scenario-id="${escapeHtml(sc.id)}" title="${escapeHtml(sc.description || "")}" ${this._scenarioBusy === sc.id ? "disabled" : ""}>${escapeHtml(sc.name)}</button>`
                  )
                  .join("")}
              </div>
            </div>`
          : ""
      }

      <div class="chaos-grid" style="margin-bottom:16px">
        <div class="panel">
          <div class="dev-head">
            <h3>Auto-Roam</h3>
            <span class="badge ${roam.enabled ? "ok" : ""}">${roam.enabled ? "RUNNING" : "PAUSED"}</span>
          </div>
          <div class="muted">Roams: <strong>${num(roam.roam_count)}</strong>${roam.last_roam?.client_name ? ` • ${escapeHtml(roam.last_roam.client_name)} → ${escapeHtml(roam.last_roam.to_ap_name || "")}` : ""}</div>
          <div class="btn-row" style="margin-top:8px">
            <button class="btn sm ${roam.enabled ? "warn" : "ok"}" data-action="chaos-roam-toggle" data-next-enabled="${roam.enabled ? "false" : "true"}">${roam.enabled ? "Pause" : "Start"}</button>
            <button class="btn sm" data-action="chaos-roam-trigger">Roam Now</button>
            <select data-action="chaos-roam-interval">
              ${[15, 30, 60]
                .map(
                  (m) =>
                    `<option value="${m}" ${num(roam.interval_minutes, 60) === m ? "selected" : ""}>${m}m</option>`
                )
                .join("")}
            </select>
          </div>
        </div>

        <div class="panel">
          <div class="dev-head">
            <h3>Auto-Outage</h3>
            <span class="badge ${outage.enabled ? "ok" : ""}">${outage.enabled ? "RUNNING" : "PAUSED"}</span>
          </div>
          <div class="muted">Active: <strong>${num(outage.active_outages?.length)}</strong> • Cycles: <strong>${num(outage.cycle_count)}</strong></div>
          <div class="btn-row" style="margin-top:8px">
            <button class="btn sm ${outage.enabled ? "warn" : "ok"}" data-action="chaos-outage-toggle" data-next-enabled="${outage.enabled ? "false" : "true"}">${outage.enabled ? "Pause" : "Start"}</button>
            <button class="btn sm" data-action="chaos-outage-trigger">Rotate Now</button>
            <select data-action="chaos-outage-scope">
              ${["clients", "aps", "switch_ports", "all"]
                .map(
                  (sc) =>
                    `<option value="${sc}" ${outage.scope === sc ? "selected" : ""}>${sc}</option>`
                )
                .join("")}
            </select>
          </div>
        </div>

        <div class="panel">
          <div class="dev-head">
            <h3>Telemetry Drift</h3>
            <span class="badge ${tel.enabled ? "ok" : ""}">${tel.enabled ? "RUNNING" : "PAUSED"}</span>
          </div>
          <div class="muted">Ticks: <strong>${num(tel.ticks)}</strong> (CPU &amp; temp drift)</div>
          <div class="btn-row" style="margin-top:8px">
            <button class="btn sm ${tel.enabled ? "warn" : "ok"}" data-action="chaos-tel-toggle" data-next-enabled="${tel.enabled ? "false" : "true"}">${tel.enabled ? "Pause" : "Start"}</button>
            <button class="btn sm" data-action="chaos-tel-trigger">Tick Now</button>
            <select data-action="chaos-tel-interval">
              ${[15, 30, 60]
                .map(
                  (s) =>
                    `<option value="${s}" ${num(tel.interval_seconds, 30) === s ? "selected" : ""}>${s}s</option>`
                )
                .join("")}
            </select>
          </div>
        </div>

        <div class="panel">
          <div class="dev-head">
            <h3>Port Error / Flap Stress</h3>
            <span class="badge ${stress.port_currently_down ? "err" : stress.enabled ? "ok" : ""}">${stress.port_currently_down ? "DOWN" : stress.enabled ? "RUNNING" : "PAUSED"}</span>
          </div>
          <div class="muted">Ticks: <strong>${num(stress.ticks)}</strong></div>
          <div class="btn-row" style="margin-top:8px">
            <button class="btn sm ${stress.enabled ? "warn" : "ok"}" data-action="chaos-stress-toggle" data-next-enabled="${stress.enabled ? "false" : "true"}">${stress.enabled ? "Pause" : "Start"}</button>
            <button class="btn sm" data-action="chaos-stress-trigger">Pulse Now</button>
            <select data-action="chaos-stress-mode">
              ${["errors", "flap", "both"]
                .map((m) => `<option value="${m}" ${sForm.mode === m ? "selected" : ""}>${m}</option>`)
                .join("")}
            </select>
            <input class="mini-num" type="number" min="1" max="256" value="${num(sForm.if_index, 3)}" data-action="chaos-stress-port" title="Switch port index" />
            <input class="mini-num" type="number" min="1" max="5000" value="${num(sForm.error_burst, 25)}" data-action="chaos-stress-burst" title="Error burst size" />
          </div>
        </div>
      </div>

      <div class="panel" style="margin-bottom:16px">
        <h3>Smart IPAM Preview</h3>
        <div class="inline-form">
          <select data-action="ipam-pack">
            ${["snmp", "unifi_ap", "unifi_client", "av_matrix", "mqtt", "http_rest", "modbus", "mdns_ssdp"]
              .map(
                (p) => `<option value="${p}" ${this._ipamForm.pack_id === p ? "selected" : ""}>${p}</option>`
              )
              .join("")}
          </select>
          <select data-action="ipam-vlan">
            <option value="10" ${num(this._ipamForm.vlan, 10) === 10 ? "selected" : ""}>VLAN 10 (Main LAN)</option>
            <option value="20" ${num(this._ipamForm.vlan, 10) === 20 ? "selected" : ""}>VLAN 20 (IoT / Guest)</option>
          </select>
          <button class="btn sm primary" data-action="orch-ipam-preview">Preview Allocation</button>
        </div>
        ${
          this._ipamPreview
            ? `<div class="pill-list">
                <span class="badge ok">${escapeHtml(this._ipamPreview.pack_id)}</span>
                <span class="pill">Host: <code>${escapeHtml(this._ipamPreview.suggested_host || "—")}</code></span>
                ${this._ipamPreview.suggested_port !== null && this._ipamPreview.suggested_port !== undefined ? `<span class="pill">Port: <code>${num(this._ipamPreview.suggested_port)}</code></span>` : ""}
                <span class="pill">MAC: <code>${escapeHtml(this._ipamPreview.suggested_mac || "—")}</code></span>
                ${this._ipamPreview.subnet ? `<span class="pill">Subnet: <code>${escapeHtml(this._ipamPreview.subnet)}</code></span>` : ""}
                <span class="pill">Allocated: ${num(this._ipamPreview.allocated_count)}</span>
              </div>`
            : `<div class="pill-list">
                ${Object.entries(nextIps)
                  .map(([k, v]) => `<span class="pill">${escapeHtml(k)}: <code>${escapeHtml(v || "—")}</code></span>`)
                  .join("")}
              </div>`
        }
      </div>

      ${
        snmpDevices.length
          ? (() => {
              const attachments = Array.isArray(topology.attachments) ? topology.attachments : [];
              const swNameMap = Object.fromEntries(snmpDevices.map((x) => [x.device_id, x.name]));
              return `
                <div class="panel" style="margin-bottom:16px">
                  <div class="dev-head">
                    <h3>Network Topology Builder (FDB / MAC / ARP / LLDP)</h3>
                    <div class="btn-row">
                      <button class="btn sm primary" data-action="topo-auto-wire">Auto-Wire Switches, Gateway &amp; APs</button>
                      <button class="btn sm" data-action="orch-reconcile">Reconcile MIBs</button>
                    </div>
                  </div>
                  <p class="muted">Populates standard <code>IF-MIB</code>, <code>IP-MIB</code> (ARP + <code>ipForwarding</code>), <code>BRIDGE-MIB</code>/<code>Q-BRIDGE-MIB</code> (FDB), and <code>LLDP-MIB</code> (including WLAN AP capabilities) for <strong>SNMP Network Manager</strong>.</p>
                  ${
                    snmpDevices.length >= 2
                      ? `<div class="sub-section">
                          <div class="sub-head"><span>Switches &amp; Gateways Uplinks (${switchLinks.length} active)</span></div>
                          <div class="sub-list">
                            ${switchLinks
                              .map(
                                (lk) => `
                                  <div class="unifi-row">
                                    <span><strong>${escapeHtml(lk.device_a_name)}</strong> ${escapeHtml(lk.port_a_name)} ↔ <strong>${escapeHtml(lk.device_b_name)}</strong> ${escapeHtml(lk.port_b_name)}</span>
                                    <button class="btn sm danger" data-action="topo-unlink" data-link-id="${escapeHtml(lk.id)}">Unlink</button>
                                  </div>`
                              )
                              .join("")}
                          </div>
                          <div class="attach-form" style="margin-top:8px">
                            <select data-role="tb-dev-a">
                              ${snmpDevices.map((s, i) => `<option value="${escapeHtml(s.device_id)}" ${i === 0 ? "selected" : ""}>${escapeHtml(s.name)}</option>`).join("")}
                            </select>
                            <input class="mini-num" type="number" min="1" max="48" value="48" data-role="tb-port-a" title="Device A port" />
                            <span class="muted">↔</span>
                            <select data-role="tb-dev-b">
                              ${snmpDevices.map((s, i) => `<option value="${escapeHtml(s.device_id)}" ${i === 1 ? "selected" : ""}>${escapeHtml(s.name)}</option>`).join("")}
                            </select>
                            <input class="mini-num" type="number" min="1" max="48" value="1" data-role="tb-port-b" title="Device B port" />
                            <button class="btn sm ok" data-action="topo-builder-link">Link (LLDP + FDB)</button>
                          </div>
                        </div>`
                      : ""
                  }
                  ${
                    snmpSwitches.length
                      ? `<div class="sub-section">
                          <div class="sub-head"><span>Random Non-WiFi Wired Devices &amp; Attachments (${attachments.length})</span></div>
                          <div class="attach-form">
                            <label class="muted">Count <input class="mini-num" type="number" min="1" max="24" value="6" data-role="tb-gen-count" /></label>
                            <select data-role="tb-gen-switch">
                              <option value="all">All Switches</option>
                              ${snmpSwitches.map((s) => `<option value="${escapeHtml(s.device_id)}">${escapeHtml(s.name)}</option>`).join("")}
                            </select>
                            <select data-role="tb-gen-vlan">
                              <option value="mixed">Mixed VLAN 10 / 20</option>
                              <option value="10">VLAN 10 (Main LAN)</option>
                              <option value="20">VLAN 20 (IoT / Security)</option>
                            </select>
                            <button class="btn sm primary" data-action="topo-generate-wired">Generate Random Wired Devices</button>
                            ${attachments.length ? `<button class="btn sm danger" data-action="topo-clear-wired">Clear All</button>` : ""}
                          </div>
                          ${
                            attachments.length
                              ? `<div class="pill-list" style="margin-top:8px">
                                  ${attachments
                                    .map(
                                      (att) =>
                                        `<span class="pill ${att.kind === "ap" ? "lldp" : "conn-dev"}" title="${escapeHtml(att.mac || "")}">
                                          <strong>${escapeHtml(att.name)}</strong>
                                          <span class="muted">${escapeHtml(att.ip || "")} • ${escapeHtml(swNameMap[att.switch_id] || att.switch_id)} P${num(att.if_index)}</span>
                                          <span class="badge ${att.online ? "ok" : "err"}">${att.kind === "ap" ? "AP" : "wired"}</span>
                                          <button class="chip-x" type="button" data-action="topo-detach" data-mac="${escapeHtml(att.mac)}" title="Disconnect">✕</button>
                                        </span>`
                                    )
                                    .join("")}
                                </div>`
                              : ""
                          }
                        </div>`
                      : ""
                  }
                </div>`;
            })()
          : ""
      }

      <h3>Open-Standard Packs</h3>
      <div class="device-grid" style="margin:8px 0 16px">${openPacks.map(renderPackCard).join("")}</div>
      <h3>Opt-In Vendor Packs (Off by Default)</h3>
      <div class="device-grid" style="margin:8px 0 16px">${vendorPacks.map(renderPackCard).join("")}</div>
      <div class="panel">
        <h3>Live Simulated Protocol Endpoints (${devices.length})</h3>
        ${
          devices.length === 0
            ? `<div class="empty-box" style="margin-top:8px">No protocol devices spawned yet. Enable a pack and click + Spawn above.</div>`
            : `<div class="endpoint-grid" style="margin-top:10px">${devices.map(renderEndpointCard).join("")}</div>`
        }
      </div>
      ${
        recentEvents.length
          ? `<div class="panel" style="margin-top:16px">
              <h3>Recent Cross-Simulator Events</h3>
              <div class="event-list">
                ${recentEvents
                  .slice(0, 6)
                  .map(
                    (ev) =>
                      `<div class="event-row"><span class="badge">${escapeHtml(ev.kind || "event")}</span> <span>${escapeHtml(
                        ev.scenario_id ||
                          (ev.if_index !== undefined ? `port ${ev.if_index} effective_up=${ev.effective_up}` : "") ||
                          ev.client_name ||
                          ev.action ||
                          ev.device_id ||
                          ""
                      )}</span></div>`
                  )
                  .join("")}
              </div>
            </div>`
          : ""
      }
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
          <textarea class="json-box" data-role="import-json" data-action="import-json" placeholder='{"schema_version": 1, "floors": [], "areas": [], "devices": []}'>${escapeHtml(this._importText)}</textarea>
          <div class="btn-row" style="margin-top:10px">
            <button class="btn ok" data-action="import-profile" data-replace="false">Merge Import</button>
            <button class="btn warn" data-action="import-profile" data-replace="true">Replace All & Import</button>
            <button class="btn danger" data-action="reset-devices">${this._confirmReset ? "Confirm Reset Virtual Devices?" : "Reset Virtual HA Devices"}</button>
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
        .badge.warn { background: rgba(245,158,11,0.22); color: #fde68a; }
        .badge.err { background: rgba(239,68,68,0.24); color: #fecaca; }
        .chaos-grid { display: grid; grid-template-columns: repeat(auto-fit, minmax(240px, 1fr)); gap: 12px; }
        .sub-section { margin-top: 10px; padding-top: 8px; border-top: 1px solid var(--border); }
        .sub-head { display: flex; justify-content: space-between; align-items: center; font-size: 11px; font-weight: 600; color: #cbd5e1; margin-bottom: 6px; }
        .sub-list, .port-grid, .event-list { display: flex; flex-direction: column; gap: 6px; }
        .panel > .sub-list { margin-top: 10px; }
        .endpoint-grid { display: grid; grid-template-columns: repeat(auto-fill, minmax(460px, 1fr)); gap: 12px; }
        .port-row, .unifi-row, .event-row { display: flex; flex-wrap: wrap; justify-content: space-between; align-items: center; gap: 6px; background: var(--card); border: 1px solid var(--border); border-radius: 8px; padding: 6px 8px; font-size: 11px; }
        .port-label { display: inline-flex; align-items: center; gap: 6px; }
        .dot { width: 8px; height: 8px; border-radius: 50%; display: inline-block; background: #64748b; }
        .dot.up { background: #22c55e; }
        .dot.down { background: #ef4444; }
        .zone-row { display: grid; grid-template-columns: minmax(70px, 1.1fr) auto auto auto minmax(60px, 1fr) 34px; align-items: center; gap: 6px; background: var(--card); border: 1px solid var(--border); border-radius: 8px; padding: 5px 8px; font-size: 11px; }
        .zone-name { overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
        .vol-lbl { text-align: right; font-variant-numeric: tabular-nums; }
        .btn.err { background: rgba(239,68,68,0.22); border-color: rgba(239,68,68,0.55); color: #fecaca; }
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
        .mini-text { width: 110px; }
        .inline-num { display: inline-flex; align-items: center; gap: 6px; font-size: 12px; color: #cbd5e1; margin-left: auto; }
        .conn-box { margin-top: 8px; padding: 8px 10px; border-radius: 9px; background: rgba(2,6,23,0.6); border: 1px solid rgba(56,189,248,0.28); display: flex; flex-direction: column; gap: 5px; }
        .conn-title { font-size: 10px; font-weight: 700; text-transform: uppercase; letter-spacing: 0.04em; color: #7dd3fc; }
        .cred-row { display: flex; flex-wrap: wrap; align-items: center; gap: 6px; }
        .cred-chip { background: var(--card); border: 1px solid var(--border); border-radius: 6px; color: #e2e8f0; padding: 3px 7px; font-size: 11px; cursor: pointer; display: inline-flex; align-items: center; gap: 4px; }
        .cred-chip:hover { border-color: var(--accent); background: rgba(56,189,248,0.14); }
        .cred-chip span { color: #94a3b8; }
        .cred-chip code { color: #f8fafc; font-weight: 600; }
        .conn-note { font-size: 10px; color: #94a3b8; }
        .attach-form { display: flex; flex-wrap: wrap; align-items: center; gap: 6px; margin-top: 4px; }
        .attach-form input[type="text"] { min-width: 90px; flex: 1 1 120px; }
        .port-conns { width: 100%; display: flex; flex-wrap: wrap; gap: 5px; margin-top: 2px; }
        .pill.lldp { border-color: rgba(56,189,248,0.45); color: #bae6fd; background: rgba(56,189,248,0.12); }
        .pill.conn-dev { display: inline-flex; align-items: center; gap: 4px; border-color: rgba(34,197,94,0.35); color: #bbf7d0; background: rgba(34,197,94,0.1); }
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
