# Desktop Packaging & Release Guide (Windows First)

This guide covers building, gating, signing, and smoke-testing the downloadable
**Chatterguru Career Intel** desktop app (`Slice E6.3`, `FR-7.2`).

## Architecture Guarantees

- **Loopback-only server:** `career_intel.desktop_launcher` always binds Streamlit
  to `127.0.0.1` on an automatic free port (`--browser.gatherUsageStats=false`,
  `--theme.base=light`).
- **OS-native user data:** Workspaces stay outside the installation folder:
  - **Windows:** `%LOCALAPPDATA%\ChatterguruCareerIntel\workspaces`
  - **macOS:** `~/Library/Application Support/ChatterguruCareerIntel/workspaces`
  - **Linux:** `~/.local/share/chatterguru-career-intel/workspaces`
  - Override for portable/testing runs with `CAREER_INTEL_DATA_DIR`.
- **Fail-closed privacy gate (`E0.3`):** `tools/build_desktop_bundle.py` stages
  only allowlisted public files (never owner `PROFILE.md`, `resumes/source/*`, or
  personal `config/*.yaml`) and runs `tools/check_public_safe.py` against the
  owner's external `CAREER_INTEL_PRIVATE_STRINGS` list **before and after**
  building.

## Current status (2026-12-04)

- **A public build is blocked until E0.2 (#112).** The gate fails on the staged
  tree: the built-in defaults in `score.py`, `career_preferences.py`,
  `discovery_relevance.py`, `discovery_workspace.py` and `resume_docx_export.py`
  still carry the owner's details. That is the gate doing its job; remove them in
  E0.2, then build.
- **No PyInstaller build has been run yet.** The launcher has been run the way a
  build runs it (Streamlit inside the app process, resources from `_MEIPASS`):
  it served the first-run screen on `127.0.0.1` only. The first real build must
  still go through the smoke test below.
- **How the built app starts:** in a build, `sys.executable` is the app itself,
  so the launcher runs Streamlit in-process with `--global.developmentMode false`
  rather than `python -m streamlit`. Starter packs and company directories are
  found under `_MEIPASS` through `career_intel.resources.resource_root()`.

## 1. Local Stage & Gate Verification (No PyInstaller Needed)

```powershell
$env:CAREER_INTEL_PRIVATE_STRINGS = "C:\path\outside\repo\private_strings.txt"
python tools\build_desktop_bundle.py --stage-only --output-dir dist\desktop
```

## 2. Windows `--onedir` Desktop Build

Install build dependencies in an isolated virtual environment:

```powershell
python -m pip install -e ".[ui]" pyinstaller
$env:CAREER_INTEL_PRIVATE_STRINGS = "C:\path\outside\repo\private_strings.txt"
python tools\build_desktop_bundle.py --output-dir dist\desktop
```

Outputs:
- `dist\desktop\ChatterguruCareerIntel-<os>-<cpu>.zip`, named for the machine
  that built it (`windows-x64`, `macos-arm64`, `linux-x64`, ...). PyInstaller does
  not cross-compile: build each platform on that platform.
- `dist\desktop\SHA256SUMS.txt`

## 3. Windows Code Signing (Authenticode)

Before publishing to GitHub Releases / `chatterguru.com`, sign
`ChatterguruCareerIntel.exe` (and installer `.exe` / `.msi` if wrapped with
Inno Setup) using a code-signing certificate (e.g., Azure Trusted Signing or OV
Authenticode certificate) and regenerate `SHA256SUMS.txt`.

## 4. Clean-Machine 15-Minute Setup Smoke Test Checklist

Run on a fresh Windows VM or sandbox with **no Python installed**:

- [ ] Verify ZIP SHA-256 against `SHA256SUMS.txt`.
- [ ] Extract ZIP and double-click `ChatterguruCareerIntel.exe`.
- [ ] Confirm browser opens `http://127.0.0.1:<port>` cleanly with zero console errors.
- [ ] Confirm first-run welcome screen appears and writes nothing before confirmation.
- [ ] Complete the 5-minute Setup Wizard (pick starter pack, region, pay floor/target, confirm save).
- [ ] Verify opportunities rank immediately, Company Explorer filters offline, and Resume Studio exports a valid `.docx`.
- [ ] Close the app and confirm the loopback server terminates cleanly with no orphaned process.
