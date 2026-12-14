/* Career Intel Lite — deterministic in-browser matcher and profile schema bridge (Slice E6.2).
 * Runs 100% client-side with zero network calls and exports/imports the exact
 * WorkspaceProfile JSON schema validated by career_intel.bundle.import_profile_json().
 */
(function (root, factory) {
  if (typeof module === "object" && module.exports) {
    module.exports = factory();
  } else {
    root.CareerIntelLite = factory();
  }
})(typeof globalThis !== "undefined" ? globalThis : this, function () {
  "use strict";

  const PROFILE_SCHEMA_VERSION = "1";
  const VALID_REMOTE_PREFS = new Set([
    "remote_only",
    "remote_first",
    "hybrid_preferred",
    "onsite_preferred",
    "open",
  ]);
  const VALID_RELOCATION_POLICIES = new Set(["avoid", "open", "willing"]);

  const EVERGREEN_PATTERNS = [
    /\bevergreen\s+(?:requisition|position|posting|role)\b/i,
    /\bcontinuous\s+(?:recruitment|hiring)\b/i,
    /\bfuture\s+(?:job\s+)?opportunit(?:y|ies)\b/i,
    /\bgeneral\s+application\b/i,
    /\b(?:candidate|talent)\s+pipeline\b/i,
  ];

  const RELOCATION_REQUIRED_PATTERNS = [
    /\brelocation\s+(?:is\s+)?required\b/i,
    /\bmust\s+relocate\b/i,
  ];

  const PRESET_PROFILES = {
    software_data: {
      schema_version: PROFILE_SCHEMA_VERSION,
      display_name: "Software & Data Starter",
      business_name: "",
      target_role_families: [
        "Staff Platform Engineer",
        "Senior Data Platform Engineer",
        "Distributed Systems Engineer",
      ],
      domains: ["Python", "Go", "PostgreSQL", "Kafka", "Kubernetes", "Distributed Systems", "SQL"],
      dealbreakers: ["24/7 primary on-call"],
      geography: {
        region_label: "Austin Metro",
        home_zones: ["Austin"],
        nearby_zones: ["Round Rock"],
        moderate_zones: [],
        long_zones: [],
        broad_region_zones: [],
        distant_zones: [],
        target_states: ["TX"],
        remote_preference: "remote_first",
        relocation_policy: "avoid",
        relocation_required_signals: [],
        relocation_support_signals: [],
      },
      compensation: {
        currency: "USD",
        w2_baseline: 175000,
        w2_min: 190000,
        w2_target: 225000,
        consulting_hourly_baseline: null,
        consulting_hourly_min: null,
        consulting_hourly_target: null,
      },
      lanes: {
        personal_enabled: true,
        personal_lane_id: "personal_career",
        personal_display_name: "Personal Career",
        consulting_enabled: false,
        consulting_lane_id: "consulting",
        consulting_display_name: "Consulting & Advisory",
        consulting_aliases: [],
      },
    },
    aerospace_rf: {
      schema_version: PROFILE_SCHEMA_VERSION,
      display_name: "Aerospace / RF / Hardware Starter",
      business_name: "",
      target_role_families: [
        "Principal Systems Engineer",
        "Radar Systems Engineer",
        "SATCOM Architect",
      ],
      domains: ["Radar", "Phased-Array", "AESA", "RF", "SATCOM", "MBSE", "MATLAB", "Python"],
      dealbreakers: ["24/7 primary on-call"],
      geography: {
        region_label: "Northern Virginia Metro",
        home_zones: ["Reston"],
        nearby_zones: ["Tysons", "Herndon"],
        moderate_zones: [],
        long_zones: [],
        broad_region_zones: [],
        distant_zones: [],
        target_states: ["VA", "MD"],
        remote_preference: "hybrid_preferred",
        relocation_policy: "avoid",
        relocation_required_signals: [],
        relocation_support_signals: [],
      },
      compensation: {
        currency: "USD",
        w2_baseline: 195000,
        w2_min: 210000,
        w2_target: 245000,
        consulting_hourly_baseline: null,
        consulting_hourly_min: 140,
        consulting_hourly_target: 175,
      },
      lanes: {
        personal_enabled: true,
        personal_lane_id: "personal_career",
        personal_display_name: "Personal Career",
        consulting_enabled: true,
        consulting_lane_id: "consulting",
        consulting_display_name: "Consulting & Advisory",
        consulting_aliases: [],
      },
    },
    healthcare_clinical: {
      schema_version: PROFILE_SCHEMA_VERSION,
      display_name: "Healthcare / Clinical Starter",
      business_name: "",
      target_role_families: ["Clinical Operations Lead", "Quality Improvement Manager"],
      domains: ["Clinical Operations", "EHR", "Patient Safety", "Quality Metrics", "Workflow Design"],
      dealbreakers: [],
      geography: {
        region_label: "Boston Metro",
        home_zones: ["Boston"],
        nearby_zones: ["Cambridge"],
        moderate_zones: [],
        long_zones: [],
        broad_region_zones: [],
        distant_zones: [],
        target_states: ["MA"],
        remote_preference: "hybrid_preferred",
        relocation_policy: "avoid",
        relocation_required_signals: [],
        relocation_support_signals: [],
      },
      compensation: {
        currency: "USD",
        w2_baseline: 130000,
        w2_min: 140000,
        w2_target: 170000,
        consulting_hourly_baseline: null,
        consulting_hourly_min: null,
        consulting_hourly_target: null,
      },
      lanes: {
        personal_enabled: true,
        personal_lane_id: "personal_career",
        personal_display_name: "Personal Career",
        consulting_enabled: false,
        consulting_lane_id: "consulting",
        consulting_display_name: "Consulting & Advisory",
        consulting_aliases: [],
      },
    },
    operations_business: {
      schema_version: PROFILE_SCHEMA_VERSION,
      display_name: "Operations & Business Starter",
      business_name: "",
      target_role_families: ["Director of Operations", "Business Strategy Lead", "Program Manager"],
      domains: ["Operations", "Strategy", "KPI Dashboards", "Vendor Governance", "Program Execution"],
      dealbreakers: [],
      geography: {
        region_label: "Remote US",
        home_zones: [],
        nearby_zones: [],
        moderate_zones: [],
        long_zones: [],
        broad_region_zones: [],
        distant_zones: [],
        target_states: [],
        remote_preference: "remote_only",
        relocation_policy: "avoid",
        relocation_required_signals: [],
        relocation_support_signals: [],
      },
      compensation: {
        currency: "USD",
        w2_baseline: 155000,
        w2_min: 165000,
        w2_target: 195000,
        consulting_hourly_baseline: null,
        consulting_hourly_min: null,
        consulting_hourly_target: null,
      },
      lanes: {
        personal_enabled: true,
        personal_lane_id: "personal_career",
        personal_display_name: "Personal Career",
        consulting_enabled: false,
        consulting_lane_id: "consulting",
        consulting_display_name: "Consulting & Advisory",
        consulting_aliases: [],
      },
    },
    blank: {
      schema_version: PROFILE_SCHEMA_VERSION,
      display_name: "",
      business_name: "",
      target_role_families: [],
      domains: [],
      dealbreakers: [],
      geography: {
        region_label: "",
        home_zones: [],
        nearby_zones: [],
        moderate_zones: [],
        long_zones: [],
        broad_region_zones: [],
        distant_zones: [],
        target_states: [],
        remote_preference: "open",
        relocation_policy: "avoid",
        relocation_required_signals: [],
        relocation_support_signals: [],
      },
      compensation: {
        currency: "USD",
        w2_baseline: null,
        w2_min: null,
        w2_target: null,
        consulting_hourly_baseline: null,
        consulting_hourly_min: null,
        consulting_hourly_target: null,
      },
      lanes: {
        personal_enabled: true,
        personal_lane_id: "personal_career",
        personal_display_name: "Personal Career",
        consulting_enabled: false,
        consulting_lane_id: "consulting",
        consulting_display_name: "Consulting & Advisory",
        consulting_aliases: [],
      },
    },
  };

  function cleanStringList(input) {
    if (!Array.isArray(input)) {
      return [];
    }
    const seen = new Set();
    const out = [];
    for (const raw of input) {
      const text = String(raw == null ? "" : raw).trim();
      if (!text) continue;
      const key = text.toLowerCase();
      if (!seen.has(key)) {
        seen.add(key);
        out.push(text);
      }
    }
    return out;
  }

  function cleanOptionalInt(val) {
    if (val === null || val === undefined || val === "") {
      return null;
    }
    const parsed = Number(val);
    if (!Number.isFinite(parsed) || parsed < 0) {
      return null;
    }
    return Math.round(parsed);
  }

  function createDefaultProfile(presetId) {
    const key = presetId && Object.prototype.hasOwnProperty.call(PRESET_PROFILES, presetId)
      ? presetId
      : "software_data";
    return JSON.parse(JSON.stringify(PRESET_PROFILES[key]));
  }

  function normalizeProfile(raw) {
    const base = createDefaultProfile("blank");
    const src = raw && typeof raw === "object" ? raw : {};
    const geo = src.geography && typeof src.geography === "object" ? src.geography : {};
    const comp = src.compensation && typeof src.compensation === "object" ? src.compensation : {};
    const lanes = src.lanes && typeof src.lanes === "object" ? src.lanes : {};

    let w2Min = cleanOptionalInt(comp.w2_min);
    let w2Target = cleanOptionalInt(comp.w2_target);
    if (w2Min !== null && w2Target !== null && w2Min > w2Target) {
      w2Target = w2Min;
    }
    let hrMin = cleanOptionalInt(comp.consulting_hourly_min);
    let hrTarget = cleanOptionalInt(comp.consulting_hourly_target);
    if (hrMin !== null && hrTarget !== null && hrMin > hrTarget) {
      hrTarget = hrMin;
    }

    const remotePref = VALID_REMOTE_PREFS.has(String(geo.remote_preference || ""))
      ? String(geo.remote_preference)
      : base.geography.remote_preference;
    const relocPolicy = VALID_RELOCATION_POLICIES.has(String(geo.relocation_policy || ""))
      ? String(geo.relocation_policy)
      : base.geography.relocation_policy;

    return {
      schema_version: PROFILE_SCHEMA_VERSION,
      display_name: String(src.display_name || "").trim(),
      business_name: String(src.business_name || "").trim(),
      target_role_families: cleanStringList(src.target_role_families),
      domains: cleanStringList(src.domains),
      dealbreakers: cleanStringList(src.dealbreakers),
      geography: {
        region_label: String(geo.region_label || "").trim(),
        home_zones: cleanStringList(geo.home_zones),
        nearby_zones: cleanStringList(geo.nearby_zones),
        moderate_zones: cleanStringList(geo.moderate_zones),
        long_zones: cleanStringList(geo.long_zones),
        broad_region_zones: cleanStringList(geo.broad_region_zones),
        distant_zones: cleanStringList(geo.distant_zones),
        target_states: cleanStringList(geo.target_states),
        remote_preference: remotePref,
        relocation_policy: relocPolicy,
        relocation_required_signals: cleanStringList(geo.relocation_required_signals),
        relocation_support_signals: cleanStringList(geo.relocation_support_signals),
      },
      compensation: {
        currency: "USD",
        w2_baseline: cleanOptionalInt(comp.w2_baseline),
        w2_min: w2Min,
        w2_target: w2Target,
        consulting_hourly_baseline: cleanOptionalInt(comp.consulting_hourly_baseline),
        consulting_hourly_min: hrMin,
        consulting_hourly_target: hrTarget,
      },
      lanes: {
        personal_enabled: lanes.personal_enabled !== false,
        personal_lane_id: String(lanes.personal_lane_id || "personal_career").trim() || "personal_career",
        personal_display_name: String(lanes.personal_display_name || "Personal Career").trim() || "Personal Career",
        consulting_enabled: Boolean(lanes.consulting_enabled),
        consulting_lane_id: String(lanes.consulting_lane_id || "consulting").trim() || "consulting",
        consulting_display_name:
          String(lanes.consulting_display_name || "Consulting & Advisory").trim() ||
          "Consulting & Advisory",
        consulting_aliases: cleanStringList(lanes.consulting_aliases),
      },
    };
  }

  function containsTerm(haystack, term, allowSuffix = false) {
    const needle = String(term || "").trim().toLowerCase();
    if (!needle) return false;
    const escaped = needle.replace(/[.*+?^${}()|[\]\\]/g, "\\$&").replace(/\s+/g, "\\s+");
    // Role words may take a suffix ("architect" -> "Architecture"); skills may not.
    const suffix = allowSuffix ? "[a-z]*" : "";
    return new RegExp(`(?:^|[^a-z0-9+#])${escaped}${suffix}(?=$|[^a-z0-9+#])`, "i").test(String(haystack || ""));
  }

  function parsePostedPay(compText) {
    const raw = String(compText || "").trim();
    if (!raw || /^(?:unknown|tbd|competitive|not\s+(?:posted|disclosed|provided|available))$/i.test(raw)) {
      return { status: "unknown", unit: "unknown", floor: null, ceiling: null, display: "Pay not posted" };
    }
    // A range is "$A - $B", "$A - B", "USD A-B" or "Ak-Bk"; the second
    // currency marker is optional, and a trailing "k" applies to both ends.
    const NUM = String.raw`([0-9][0-9,]*(?:\.[0-9]+)?)\s*([kK])?`;
    const SEP = String.raw`\s*(?:-|–|—|to)\s*`;
    const CUR = String.raw`(?:\$|USD\s*)`;
    const patterns = [
      new RegExp(`${CUR}\\s*${NUM}${SEP}${CUR}?\\s*${NUM}`, "i"),
      new RegExp(String.raw`\b([0-9]+(?:\.[0-9]+)?)\s*([kK])${SEP}\$?([0-9]+(?:\.[0-9]+)?)\s*([kK])`, "i"),
      new RegExp(`${CUR}\\s*${NUM}`, "i"),
    ];
    let match = null;
    let values = [];
    for (const re of patterns) {
      match = raw.match(re);
      if (!match) continue;
      const parts = [];
      for (let i = 1; i + 1 < match.length; i += 2) {
        if (match[i] === undefined) continue;
        const val = parseFloat(match[i].replace(/,/g, ""));
        if (Number.isFinite(val)) parts.push({ val, k: Boolean(match[i + 1]) });
      }
      if (parts.length === 0) continue;
      const anyK = parts.some((p) => p.k);
      values = parts.map((p) => (p.k || (anyK && p.val < 1000) ? p.val * 1000 : p.val));
      break;
    }

    if (values.length === 0) {
      return { status: "unknown", unit: "unknown", floor: null, ceiling: null, display: "Pay not posted" };
    }
    // The unit is read from the words right after the matched amount, so a
    // salary that mentions an approximate hourly figure later stays annual.
    const after = raw.slice(match.index + match[0].length, match.index + match[0].length + 32);
    const unitAfter = after.match(
      /^\s*(?:USD|US\$)?\s*(?:\/\s*|per\s+|an?\s+)?(hr|hour|hourly|bi-?weekly|mo|month|monthly|wk|week|weekly|day|daily|yr|year|yearly|annual|annually)\b/i,
    );
    let unitWord = unitAfter ? unitAfter[1].toLowerCase() : "";
    if (!unitWord && !/\b(?:year|yearly|annual|annually|yr)\b/i.test(raw)) {
      // No unit right after the amount: look for one stated elsewhere
      // ("Monthly salary: $9,000", "Hourly: $45 - $55").
      const anywhere = raw.match(/\b(hourly|per\s+(?:hour|hr)|bi-?weekly|monthly|per\s+month|weekly|per\s+week|daily|per\s+day)\b/i);
      if (anywhere) unitWord = anywhere[1].toLowerCase().replace(/^per\s+/, "");
      // A large salary that mentions an hourly equivalent stays annual.
      if (/^h/.test(unitWord) && Math.max(...values) >= 1000) unitWord = "";
    }
    if (/^(?:bi-?weekly|mo|month|monthly|wk|week|weekly|day|daily)$/.test(unitWord)) {
      const label = /^bi/.test(unitWord)
        ? "two weeks"
        : /^(?:wk|week)/.test(unitWord)
          ? "week"
          : /^da/.test(unitWord)
            ? "day"
            : "month";
      return {
        status: "unknown",
        unit: "unknown",
        floor: null,
        ceiling: null,
        display: `Pay posted per ${label} (${raw}); not compared`,
      };
    }
    const isHourly = /^h/.test(unitWord);
    const floor = Math.min(...values);
    const ceiling = Math.max(...values);
    if (isHourly) {
      const display =
        floor === ceiling
          ? `$${Math.round(floor)}/hr`
          : `$${Math.round(floor)}–$${Math.round(ceiling)}/hr`;
      return { status: "posted", unit: "hourly", floor, ceiling, display };
    }
    if (ceiling < 1000) {
      return { status: "unknown", unit: "unknown", floor: null, ceiling: null, display: "Pay not posted" };
    }
    const display =
      floor === ceiling
        ? `$${Math.round(floor).toLocaleString("en-US")}`
        : `$${Math.round(floor).toLocaleString("en-US")}–$${Math.round(ceiling).toLocaleString("en-US")}`;
    return { status: "posted", unit: "annual", floor, ceiling, display };
  }

  function evaluatePay(posting, profile) {
    const parsed = parsePostedPay(posting.compensation_text);
    if (parsed.status !== "posted") {
      return {
        score: 50,
        position: "unknown",
        badge: "Pay not posted",
        display: parsed.display,
        stance: "unknown",
        summary: "Pay is not posted; shown as unknown and scored neutrally.",
      };
    }

    const comp = profile.compensation || {};
    const userFloor = parsed.unit === "hourly" ? comp.consulting_hourly_min : comp.w2_min;
    const userTarget = parsed.unit === "hourly" ? comp.consulting_hourly_target : comp.w2_target;

    if (userFloor === null && userTarget === null) {
      return {
        score: 65,
        position: "no_target_configured",
        badge: `Posted: ${parsed.display}`,
        display: parsed.display,
        stance: "strength",
        summary: `Posted ${parsed.unit} range (${parsed.display}); no ${parsed.unit} target set (units are not converted).`,
      };
    }
    if (userFloor !== null && parsed.ceiling < userFloor) {
      return {
        score: 25,
        position: "below_floor",
        badge: `Below floor (${parsed.display})`,
        display: parsed.display,
        stance: "tradeoff",
        summary: `Posted pay (${parsed.display}) falls below your configured ${parsed.unit} floor.`,
      };
    }
    if (userFloor !== null && parsed.floor < userFloor && parsed.ceiling >= userFloor) {
      return {
        score: 60,
        position: "straddles_floor",
        badge: `Straddles floor (${parsed.display})`,
        display: parsed.display,
        stance: "tradeoff",
        summary: `Posted pay (${parsed.display}) straddles your configured ${parsed.unit} floor.`,
      };
    }
    if (userFloor === null && userTarget !== null && parsed.ceiling < userTarget) {
      // Only a target is set: there is no floor to "clear".
      return {
        score: 45,
        position: "below_target",
        badge: `Below target (${parsed.display})`,
        display: parsed.display,
        stance: "tradeoff",
        summary: `Posted pay (${parsed.display}) is below your ${parsed.unit} target.`,
      };
    }
    if (userTarget !== null && parsed.ceiling >= userTarget) {
      return {
        score: 95,
        position: "meets_target",
        badge: `Meets target (${parsed.display})`,
        display: parsed.display,
        stance: "strength",
        summary: `Posted pay (${parsed.display}) meets your ${parsed.unit} target.`,
      };
    }
    return {
      score: 78,
      position: "above_floor",
      badge: `Above floor (${parsed.display})`,
      display: parsed.display,
      stance: "strength",
      summary: `Posted pay (${parsed.display}) clears your configured ${parsed.unit} floor.`,
    };
  }

  function evaluateLocation(posting, profile) {
    const geo = profile.geography || {};
    const pref = geo.remote_preference || "open";
    const workModel = String(posting.work_model || "").trim().toLowerCase();
    const loc = String(posting.location || "").trim();
    const locLower = loc.toLowerCase();
    const text = `${posting.title || ""} ${posting.short_excerpt || ""}`;

    if (
      geo.relocation_policy === "avoid" &&
      RELOCATION_REQUIRED_PATTERNS.some((re) => re.test(text))
    ) {
      return {
        score: 15,
        stance: "tradeoff",
        summary: `Appears to require relocation (${loc || "unspecified"}).`,
      };
    }

    if (workModel === "remote" || locLower.includes("remote")) {
      const score = pref === "remote_only" || pref === "remote_first" ? 100 : 90;
      return { score, stance: "strength", summary: "Matches remote work preference." };
    }

    const homeZones = (geo.home_zones || []).map((z) => z.toLowerCase());
    const nearbyZones = (geo.nearby_zones || []).map((z) => z.toLowerCase());
    const distantZones = (geo.distant_zones || []).map((z) => z.toLowerCase());
    const states = (geo.target_states || []).map((s) => s.toLowerCase());

    if (distantZones.some((z) => z && locLower.includes(z))) {
      return {
        score: 25,
        stance: "tradeoff",
        summary: `Listed location (${loc}) is in your distant zones.`,
      };
    }

    const inHome = homeZones.some((z) => z && locLower.includes(z));
    const inNearby = nearbyZones.some((z) => z && locLower.includes(z));
    if (inHome || inNearby) {
      if (pref === "remote_only") {
        return {
          score: 45,
          stance: "tradeoff",
          summary: `Local (${loc}, ${workModel || "onsite"}), but your profile is set to remote-only.`,
        };
      }
      return {
        score: inHome ? 92 : 84,
        stance: "strength",
        summary: `Local commute match in ${loc} (${workModel || "hybrid/onsite"}).`,
      };
    }

    if (states.some((st) => st && new RegExp(`\\b${st.replace(/[.*+?^${}()|[\]\\]/g, "\\$&")}\\b`, "i").test(loc))) {
      return {
        score: pref === "remote_only" ? 35 : 65,
        stance: "tradeoff",
        summary: `In target state (${loc}), verify commute distance.`,
      };
    }

    if (!loc) {
      return {
        score: 50,
        stance: "unknown",
        summary: "Location is unclear; verify remote or commute details.",
      };
    }

    return {
      score: pref === "remote_only" ? 20 : 40,
      stance: "tradeoff",
      summary: `Outside configured commute zones (${loc}, ${workModel || "onsite"}).`,
    };
  }

  function evaluateSkillsAndRole(posting, profile) {
    const haystack = [
      posting.title || "",
      posting.short_excerpt || "",
      ...(Array.isArray(posting.industry_tags) ? posting.industry_tags : []),
    ]
      .join(" ")
      .toLowerCase();

    const domains = profile.domains || [];
    const roles = profile.target_role_families || [];
    // Whole-term matching: "Go" must not match "algorithms" or "governance",
    // nor "SQL" inside "PostgreSQL".
    const matchedDomains = domains.filter((d) => d && containsTerm(haystack, d));
    const roleTokens = new Set();
    for (const r of roles) {
      for (const tok of String(r).toLowerCase().split(/[^a-z0-9+]+/)) {
        if (tok.length >= 3 && !["and", "the", "for", "with", "lead", "senior", "staff", "principal"].includes(tok)) {
          roleTokens.add(tok);
        }
      }
    }
    const titleLower = String(posting.title || "").toLowerCase();
    const matchedRoleTokens = Array.from(roleTokens).filter((tok) => containsTerm(titleLower, tok, true));

    if (domains.length === 0 && roles.length === 0) {
      return {
        score: 50,
        matched: [],
        stance: "unknown",
        summary: "Add target skills and role families in Setup to personalize skill matching.",
      };
    }

    const domainRatio = domains.length > 0 ? matchedDomains.length / Math.min(domains.length, 4) : 0;
    const roleRatio = roleTokens.size > 0 ? matchedRoleTokens.length / Math.min(roleTokens.size, 2) : 0;
    const score = Math.round(Math.min(100, domainRatio * 75 + roleRatio * 25));

    if (score >= 70) {
      return {
        score,
        matched: matchedDomains,
        stance: "strength",
        summary: `Strong skill alignment (${matchedDomains.slice(0, 4).join(", ") || "role title match"}).`,
      };
    }
    if (score >= 35) {
      return {
        score,
        matched: matchedDomains,
        stance: "tradeoff",
        summary: `Partial skill alignment (${matchedDomains.slice(0, 4).join(", ") || "limited overlap"}).`,
      };
    }
    return {
      score,
      matched: matchedDomains,
      stance: "tradeoff",
      summary: "Low overlap with your configured target skills and role families.",
    };
  }

  function evaluateSignals(posting, profile) {
    const text = `${posting.title || ""} ${posting.short_excerpt || ""}`;
    const textLower = text.toLowerCase();
    const hitDealbreakers = (profile.dealbreakers || []).filter(
      (db) => db && textLower.includes(db.toLowerCase())
    );
    const isEvergreen = EVERGREEN_PATTERNS.some((re) => re.test(text));

    let score = 90;
    const tradeoffs = [];
    let freshnessFlag = null;

    if (isEvergreen) {
      score -= 45;
      freshnessFlag = "Evergreen / talent-pipeline wording detected";
      tradeoffs.push("Evergreen or candidate-pipeline wording; confirm immediate hiring.");
    }
    if (hitDealbreakers.length > 0) {
      score -= 45;
      tradeoffs.push(`Mentions configured dealbreaker: ${hitDealbreakers.join(", ")}.`);
    }

    return {
      score: Math.max(0, score),
      freshnessFlag,
      hitDealbreakers,
      tradeoffs,
    };
  }

  function scorePosting(posting, rawProfile) {
    const profile = normalizeProfile(rawProfile);
    const skills = evaluateSkillsAndRole(posting, profile);
    const location = evaluateLocation(posting, profile);
    const pay = evaluatePay(posting, profile);
    const signals = evaluateSignals(posting, profile);

    const total = Math.round(
      (skills.score * 0.4 + location.score * 0.25 + pay.score * 0.25 + signals.score * 0.1) * 10
    ) / 10;

    const strengths = [];
    const tradeoffs = [];
    const unknowns = [];

    for (const dim of [pay, location, skills]) {
      if (dim.stance === "strength") strengths.push(dim.summary);
      else if (dim.stance === "tradeoff") tradeoffs.push(dim.summary);
      else unknowns.push(dim.summary);
    }
    for (const note of signals.tradeoffs) {
      tradeoffs.push(note);
    }

    const tierLabel = total >= 75 ? "Strong fit" : total >= 55 ? "Possible fit" : "Lower priority";
    const headlineParts = [];
    if (strengths.length > 0) headlineParts.push(strengths[0].replace(/\.$/, ""));
    if (tradeoffs.length > 0) headlineParts.push(tradeoffs[0].replace(/\.$/, ""));
    else if (unknowns.length > 0) headlineParts.push(unknowns[0].replace(/\.$/, ""));

    return {
      posting,
      total_score: total,
      tier_label: tierLabel,
      headline: `${tierLabel} (${total}/100): ${headlineParts.join("; ") || "Review posting details"}.`,
      breakdown: {
        skills: skills.score,
        location: location.score,
        pay: pay.score,
        signals: signals.score,
      },
      matched_skills: skills.matched,
      pay_position: pay.position,
      pay_badge: pay.badge,
      pay_display: pay.display,
      freshness_flag: signals.freshnessFlag,
      strengths,
      tradeoffs,
      unknowns,
    };
  }

  function rankPostings(postings, rawProfile) {
    const profile = normalizeProfile(rawProfile);
    return (Array.isArray(postings) ? postings : [])
      .map((posting) => scorePosting(posting, profile))
      .sort((a, b) => {
        if (b.total_score !== a.total_score) {
          return b.total_score - a.total_score;
        }
        return String(a.posting.posting_id || "").localeCompare(String(b.posting.posting_id || ""));
      });
  }

  function filterCompanies(companies, filters) {
    const f = filters || {};
    const packId = String(f.pack_id || "").trim().toLowerCase();
    const remotePosture = String(f.remote_posture || "").trim().toLowerCase();
    const sizeBand = String(f.size_band || "").trim().toLowerCase();
    const boardOnly = Boolean(f.board_ready_only);
    const query = String(f.query || "").trim().toLowerCase();

    return (Array.isArray(companies) ? companies : []).filter((item) => {
      if (packId && packId !== "all" && String(item.pack_id || "").toLowerCase() !== packId) {
        return false;
      }
      if (
        remotePosture &&
        remotePosture !== "all" &&
        String(item.remote_posture || "").toLowerCase() !== remotePosture
      ) {
        return false;
      }
      if (sizeBand && sizeBand !== "all" && String(item.size_band || "").toLowerCase() !== sizeBand) {
        return false;
      }
      if (boardOnly && !item.board_ready) {
        return false;
      }
      if (query) {
        const hay = [
          item.company,
          item.mission,
          item.pack_label,
          ...(item.industry_tags || []),
          ...(item.hub_metros || []),
        ]
          .join(" ")
          .toLowerCase();
        if (!hay.includes(query)) return false;
      }
      return true;
    });
  }

  return {
    PROFILE_SCHEMA_VERSION,
    PRESET_PROFILES,
    createDefaultProfile,
    normalizeProfile,
    parsePostedPay,
    scorePosting,
    rankPostings,
    filterCompanies,
  };
});
