/* Career Intel Lite — Client-side controller (same-origin JSON + localStorage only). */
(function () {
  "use strict";

  const PROFILE_KEY = "career_intel_lite_profile_v1";
  const WATCHLIST_KEY = "career_intel_lite_watchlist_v1";
  const Lite = window.CareerIntelLite;

  const state = {
    profile: loadStoredProfile(),
    watchlist: loadStoredWatchlist(),
    postings: [],
    companies: [],
    packs: [],
  };

  function loadStoredProfile() {
    try {
      const raw = window.localStorage.getItem(PROFILE_KEY);
      if (raw) {
        return Lite.normalizeProfile(JSON.parse(raw));
      }
    } catch (_) {
      // Fall back safely to starter preset if localStorage is unavailable or invalid.
    }
    return Lite.createDefaultProfile("software_data");
  }

  function safeStorageHas(key) {
    try {
      return window.localStorage.getItem(key) !== null;
    } catch (_) {
      return false;
    }
  }

  function saveStoredProfile(profile) {
    state.profile = Lite.normalizeProfile(profile);
    try {
      window.localStorage.setItem(PROFILE_KEY, JSON.stringify(state.profile));
    } catch (_) {
      // Ignore storage quota errors in restricted browsing modes.
    }
  }

  function loadStoredWatchlist() {
    try {
      const raw = window.localStorage.getItem(WATCHLIST_KEY);
      const parsed = raw ? JSON.parse(raw) : [];
      return new Set(Array.isArray(parsed) ? parsed.map(String) : []);
    } catch (_) {
      return new Set();
    }
  }

  function saveStoredWatchlist() {
    try {
      window.localStorage.setItem(WATCHLIST_KEY, JSON.stringify(Array.from(state.watchlist).sort()));
    } catch (_) {
      // Ignore storage quota errors.
    }
  }

  function setStatus(message) {
    const bar = document.getElementById("status-bar");
    if (bar) bar.textContent = message;
  }

  function splitCsv(value) {
    return String(value || "")
      .split(",")
      .map((s) => s.trim())
      .filter(Boolean);
  }

  function syncFormFromProfile() {
    const p = state.profile;
    document.getElementById("display-name").value = p.display_name || "";
    document.getElementById("remote-pref").value = p.geography.remote_preference || "open";
    document.getElementById("role-families").value = (p.target_role_families || []).join(", ");
    document.getElementById("domains").value = (p.domains || []).join(", ");
    document.getElementById("home-zones").value = (p.geography.home_zones || []).join(", ");
    document.getElementById("dealbreakers").value = (p.dealbreakers || []).join(", ");
    document.getElementById("w2-min").value = p.compensation.w2_min ?? "";
    document.getElementById("w2-target").value = p.compensation.w2_target ?? "";
  }

  function readProfileFromForm() {
    const minRaw = document.getElementById("w2-min").value;
    const targetRaw = document.getElementById("w2-target").value;
    return Lite.normalizeProfile({
      ...state.profile,
      display_name: document.getElementById("display-name").value,
      target_role_families: splitCsv(document.getElementById("role-families").value),
      domains: splitCsv(document.getElementById("domains").value),
      dealbreakers: splitCsv(document.getElementById("dealbreakers").value),
      geography: {
        ...state.profile.geography,
        home_zones: splitCsv(document.getElementById("home-zones").value),
        remote_preference: document.getElementById("remote-pref").value,
      },
      compensation: {
        ...state.profile.compensation,
        w2_min: minRaw === "" ? null : Number(minRaw),
        w2_target: targetRaw === "" ? null : Number(targetRaw),
      },
    });
  }

  function selectTab(tabId) {
    const pairs = [
      ["tab-setup", "panel-setup"],
      ["tab-jobs", "panel-jobs"],
      ["tab-companies", "panel-companies"],
    ];
    for (const [btnId, panelId] of pairs) {
      const active = btnId === tabId;
      document.getElementById(btnId).setAttribute("aria-selected", active ? "true" : "false");
      document.getElementById(panelId).hidden = !active;
    }
  }

  function createEl(tag, className, text) {
    const el = document.createElement(tag);
    if (className) el.className = className;
    if (text !== undefined && text !== null) el.textContent = String(text);
    return el;
  }

  function isSafeHttpUrl(rawUrl) {
    try {
      const parsed = new URL(String(rawUrl || ""));
      return parsed.protocol === "https:" || parsed.protocol === "http:";
    } catch (_) {
      return false;
    }
  }

  function renderJobs() {
    const container = document.getElementById("jobs-list");
    container.textContent = "";

    const query = String(document.getElementById("job-search").value || "").trim().toLowerCase();
    const workModel = document.getElementById("job-work-model").value;
    const payFilter = document.getElementById("job-pay-filter").value;

    const ranked = Lite.rankPostings(state.postings, state.profile).filter((item) => {
      const p = item.posting;
      if (workModel !== "all" && String(p.work_model || "").toLowerCase() !== workModel) {
        return false;
      }
      if (payFilter === "posted_only" && item.pay_position === "unknown") {
        return false;
      }
      if (query) {
        const hay = `${p.title} ${p.company} ${p.location} ${p.short_excerpt} ${(p.industry_tags || []).join(" ")}`.toLowerCase();
        if (!hay.includes(query)) return false;
      }
      return true;
    });

    if (ranked.length === 0) {
      container.appendChild(createEl("p", "help-text", "No postings match your current filters."));
      return;
    }

    for (const item of ranked) {
      const p = item.posting;
      const card = createEl("article", "card");
      const header = createEl("div", "card-header");
      const titleWrap = createEl("div");
      titleWrap.appendChild(createEl("h3", "card-title", `${p.title} — ${p.company}`));
      titleWrap.appendChild(
        createEl("p", "card-meta", `${p.location || "Unspecified"} · ${p.work_model || "unknown"} · Source: ${p.provider}`)
      );

      const scoreBadgeClass =
        item.total_score >= 75 ? "badge badge-strong" : item.total_score >= 55 ? "badge badge-warn" : "badge";
      header.appendChild(titleWrap);
      header.appendChild(createEl("span", scoreBadgeClass, `${item.tier_label} (${item.total_score}/100)`));
      card.appendChild(header);

      const badges = createEl("div", "badge-row");
      const payClass =
        item.pay_position === "meets_target" || item.pay_position === "above_floor"
          ? "badge badge-strong"
          : item.pay_position === "below_floor"
            ? "badge badge-risk"
            : item.pay_position === "below_target" || item.pay_position === "straddles_floor"
              ? "badge badge-warn"
              : "badge";
      badges.appendChild(createEl("span", payClass, item.pay_badge));
      if (item.freshness_flag) {
        badges.appendChild(createEl("span", "badge badge-risk", item.freshness_flag));
      }
      card.appendChild(badges);

      card.appendChild(createEl("p", "", item.headline));

      const ul = createEl("ul", "explain-list");
      for (const note of [...item.strengths, ...item.tradeoffs, ...item.unknowns]) {
        ul.appendChild(createEl("li", "", note));
      }
      card.appendChild(ul);

      if (isSafeHttpUrl(p.canonical_url)) {
        const actions = createEl("div", "btn-row");
        const link = createEl("a", "btn", "Open Official Posting");
        link.href = p.canonical_url;
        link.target = "_blank";
        link.rel = "noopener noreferrer";
        actions.appendChild(link);
        card.appendChild(actions);
      }

      container.appendChild(card);
    }
  }

  function renderCompanies() {
    const container = document.getElementById("companies-list");
    container.textContent = "";

    const filtered = Lite.filterCompanies(state.companies, {
      query: document.getElementById("company-search").value,
      pack_id: document.getElementById("company-pack").value,
      remote_posture: document.getElementById("company-remote").value,
    });

    if (filtered.length === 0) {
      container.appendChild(createEl("p", "help-text", "No curated employers match your current filters."));
      return;
    }

    for (const company of filtered) {
      const card = createEl("article", "card");
      const header = createEl("div", "card-header");
      const titleWrap = createEl("div");
      titleWrap.appendChild(createEl("h3", "card-title", company.company));
      titleWrap.appendChild(
        createEl(
          "p",
          "card-meta",
          `${company.pack_label} · ${company.size_band} · ${company.remote_posture} · Hubs: ${(company.hub_metros || []).join(", ") || "Distributed"}`
        )
      );
      header.appendChild(titleWrap);

      const saved = state.watchlist.has(company.company);
      const watchBtn = createEl("button", saved ? "btn btn-primary" : "btn", saved ? "In Watchlist" : "+ Add to Watchlist");
      watchBtn.type = "button";
      watchBtn.addEventListener("click", () => {
        if (state.watchlist.has(company.company)) {
          state.watchlist.delete(company.company);
        } else {
          state.watchlist.add(company.company);
        }
        saveStoredWatchlist();
        renderCompanies();
      });
      header.appendChild(watchBtn);
      card.appendChild(header);

      card.appendChild(createEl("p", "", company.mission));

      const badges = createEl("div", "badge-row");
      badges.appendChild(
        createEl(
          "span",
          company.board_ready ? "badge badge-strong" : "badge",
          company.board_ready ? `Public board: ${company.board_provider}` : "Official careers page"
        )
      );
      for (const tag of (company.industry_tags || []).slice(0, 4)) {
        badges.appendChild(createEl("span", "badge", tag));
      }
      card.appendChild(badges);

      if (isSafeHttpUrl(company.careers_url)) {
        const actions = createEl("div", "btn-row");
        const link = createEl("a", "btn", "Visit Official Careers Page");
        link.href = company.careers_url;
        link.target = "_blank";
        link.rel = "noopener noreferrer";
        actions.appendChild(link);
        card.appendChild(actions);
      }

      container.appendChild(card);
    }
  }

  function populatePackFilter() {
    const select = document.getElementById("company-pack");
    for (const pack of state.packs) {
      const opt = document.createElement("option");
      opt.value = pack.pack_id;
      opt.textContent = pack.label;
      select.appendChild(opt);
    }
  }

  function bindEvents() {
    document.getElementById("tab-setup").addEventListener("click", () => selectTab("tab-setup"));
    document.getElementById("tab-jobs").addEventListener("click", () => {
      selectTab("tab-jobs");
      renderJobs();
    });
    document.getElementById("tab-companies").addEventListener("click", () => {
      selectTab("tab-companies");
      renderCompanies();
    });

    const presetSelect = document.getElementById("preset-select");
    let lastPreset = presetSelect.value;
    presetSelect.addEventListener("focus", () => {
      lastPreset = presetSelect.value;
    });
    presetSelect.addEventListener("change", (ev) => {
      if (
        safeStorageHas(PROFILE_KEY) &&
        !window.confirm("Replace your saved criteria with this starter template?")
      ) {
        // Show the template that is actually loaded, so picking it again fires.
        ev.target.value = lastPreset;
        return;
      }
      lastPreset = ev.target.value;
      saveStoredProfile(Lite.createDefaultProfile(ev.target.value));
      syncFormFromProfile();
      renderJobs();
      setStatus("Loaded starter template into your browser profile.");
    });

    document.getElementById("profile-form").addEventListener("submit", (ev) => {
      ev.preventDefault();
      saveStoredProfile(readProfileFromForm());
      renderJobs();
      selectTab("tab-jobs");
      setStatus("Saved criteria locally in your browser and refreshed rankings.");
    });

    document.getElementById("export-profile-btn").addEventListener("click", () => {
      const profile = readProfileFromForm();
      saveStoredProfile(profile);
      const blob = new Blob([JSON.stringify(profile, null, 2) + "\n"], { type: "application/json" });
      const url = URL.createObjectURL(blob);
      const a = document.createElement("a");
      a.href = url;
      a.download = "career-intel-profile.json";
      document.body.appendChild(a);
      a.click();
      a.remove();
      // Revoking immediately can cancel the download in some browsers.
      setTimeout(() => URL.revokeObjectURL(url), 0);
      setStatus("Exported profile.json (compatible with Career Intel Desktop App).");
    });

    document.getElementById("import-profile-btn").addEventListener("click", () => {
      document.getElementById("import-profile-input").click();
    });

    document.getElementById("import-profile-input").addEventListener("change", (ev) => {
      const input = ev.target;
      const file = input.files && input.files[0];
      if (!file) return;
      const reader = new FileReader();
      reader.onload = () => {
        // Allow importing the same file again after a fix.
        input.value = "";
        try {
          const parsed = JSON.parse(String(reader.result || "{}"));
          if (!parsed || typeof parsed !== "object" || Array.isArray(parsed) || String(parsed.schema_version) !== "1") {
            setStatus("Not imported: the file is not a Career Intel profile (schema_version \"1\"). Your criteria are unchanged.");
            return;
          }
          saveStoredProfile(parsed);
          syncFormFromProfile();
          renderJobs();
          setStatus("Imported profile JSON into browser storage.");
        } catch (_) {
          setStatus("Could not import profile JSON: file was not valid JSON.");
        }
      };
      reader.readAsText(file);
    });

    document.getElementById("reset-profile-btn").addEventListener("click", () => {
      try {
        window.localStorage.removeItem(PROFILE_KEY);
        window.localStorage.removeItem(WATCHLIST_KEY);
      } catch (_) {}
      state.watchlist = new Set();
      saveStoredProfile(Lite.createDefaultProfile("software_data"));
      syncFormFromProfile();
      renderJobs();
      renderCompanies();
      setStatus("Cleared local browser profile and watchlist.");
    });

    for (const id of ["job-search", "job-work-model", "job-pay-filter"]) {
      document.getElementById(id).addEventListener("input", renderJobs);
      document.getElementById(id).addEventListener("change", renderJobs);
    }
    for (const id of ["company-search", "company-pack", "company-remote"]) {
      document.getElementById(id).addEventListener("input", renderCompanies);
      document.getElementById(id).addEventListener("change", renderCompanies);
    }
  }

  async function init() {
    syncFormFromProfile();
    bindEvents();
    try {
      const [indexResp, companiesResp] = await Promise.all([
        fetch("./demo-index.json"),
        fetch("./demo-companies.json"),
      ]);
      const indexData = await indexResp.json();
      const companiesData = await companiesResp.json();
      state.postings = Array.isArray(indexData.postings) ? indexData.postings : [];
      state.companies = Array.isArray(companiesData.companies) ? companiesData.companies : [];
      state.packs = Array.isArray(companiesData.packs) ? companiesData.packs : [];
      populatePackFilter();
      renderJobs();
      renderCompanies();
      setStatus(
        `Ready — ${state.postings.length} demo postings and ${state.companies.length} curated employers loaded locally from this site.`
      );
    } catch (_) {
      setStatus("Static data files could not be loaded. Serve this folder over HTTP (e.g., python -m http.server).");
    }
  }

  init();
})();
