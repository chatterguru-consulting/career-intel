# Career Intel Lite (Static In-Browser Web Tier)

**Career Intel Lite** is the zero-backend static web tier designed for hosting on `chatterguru.com` (Slice E6.2).

## Privacy & Architecture Guarantees
- **Zero backend, zero telemetry, zero external requests:** All HTML, CSS, JavaScript, and JSON assets are served strictly from the same origin.
- **Browser-only persistence:** User criteria and saved company watchlists stay solely in `localStorage`.
- **Desktop continuity:** Exported `career-intel-profile.json` uses the exact versioned `WorkspaceProfile` schema accepted by `career_intel.bundle.import_profile_json()` (Slice E1.4).

## Local Preview
From the repository root:

```bash
python tools/build_lite_assets.py
python -m http.server 8080 --directory web/career_intel_lite
```

Then open `http://127.0.0.1:8080/` in your browser.
