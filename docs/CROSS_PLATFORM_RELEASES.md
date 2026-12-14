# Cross-Platform Desktop Releases (Windows, macOS & Linux)

Companion guide to [DESKTOP_PACKAGING.md](DESKTOP_PACKAGING.md) covering multi-OS builds, signing/notarization, SHA-256 verification, and clean-machine smoke tests (Slice E6.4).

## Supported Release Targets

| Platform | Package Formats (manifest `package_format`) | Architectures | User Data Directory | Signing / Trust Requirement |
| --- | --- | --- | --- | --- |
| **Windows 10/11** | PyInstaller `--onedir` Portable ZIP (`.zip`), Installer (`.exe`), Installer (`.msi`) | x64, x86, arm64 | `%LOCALAPPDATA%\CareerIntel\` | Authenticode code-signing certificate + published SHA-256 |
| **macOS 13+** | `.app` bundle inside `.dmg` (DMG), `.pkg` (PKG), or zipped `.app` (ZIP (.app)) | arm64, x64, universal | `~/Library/Application Support/CareerIntel/` | Apple Developer ID signing + Apple `notarytool` notarization + stapled ticket |
| **Linux** | `.AppImage` (AppImage), `.tar.gz` (tar.gz), `.zip` (ZIP) | x64, arm64 | `$XDG_DATA_HOME/career-intel/` (default `~/.local/share/career-intel/`) | Published SHA-256 checksums + optional GPG signature |

The Linux download card label lists the architectures and formats actually shipped
(for example `Linux (arm64 AppImage, x64 AppImage)`).

## Private-Data Gate (Mandatory — FR-0.2)

The gate runs at two points, and both are required.

**1. Before packaging**, run the E0.3 private-data release gate against the staged build
inputs. This is the only scan that covers what goes into installers (`.exe`, `.msi`,
`.dmg`, `.pkg`, `.AppImage`) and `.tar.gz` files, because their contents are compressed
and the gate cannot read inside them:

```bash
python tools/check_public_safe.py --private-list /path/to/private_terms.txt src/ examples/ directories/
```

The build **must fail closed** if any match is reported.

**2. When building the manifest**, `build` refuses to run without a private list
(`--private-list PATH`, or the gate's `CAREER_INTEL_PRIVATE_STRINGS` environment
variable) and scans every artifact with `tools/check_public_safe.py` before writing any
output. What that scan actually reads:

- **ZIP artifacts:** each member is opened and scanned, and nested ZIPs are opened too.
  Only plain-text and other uncompressed members are really read. Before scanning, `build`
  lists every member (nested ZIPs included); a ZIP holding an installer, app image or
  opaque payload (`.exe`, `.msi`, `.dmg`, `.pkg`, `.AppImage`, `.pyz`, `.bin`, any case)
  is refused unless acknowledged, because the gate would only see compressed bytes.
  Names are normalised first (NFKC, zero-width characters and a `::$DATA` suffix removed,
  trailing spaces and dots stripped, case ignored). Members are also checked by content,
  read in bounded chunks: anything holding PyInstaller's archive cookie, any program with
  a PE (`MZ`), ELF or Mach-O header (such as the extension-less Linux main program or
  `.app/Contents/MacOS/` binary of a PyInstaller onedir build), ZIP data hidden behind a
  prefix, and directory entries that carry data all count as unreadable. Shared libraries
  (`.so`, `.dll`, `.dylib`, `.pyd`) count only when they hold the PyInstaller cookie, so
  their compressed contents are not checked. A member in a format the gate itself flags (a
  PDF, a nested `.gz`, ...) fails the scan. Any single member over 256 MiB is refused,
  even in an acknowledged ZIP.
- **Installers and `.tar.gz`:** the gate cannot read inside them, so `build` refuses each
  one unless you name it with `--allow-unscanned FILENAME` after step 1 has passed for its
  build inputs. An acknowledged file still gets the gate's raw-byte scan, which only
  catches text stored uncompressed.
- **Size:** the scan runs in-process with release-sized limits (2 GiB decompressed and
  100,000 members per archive), not the gate's 50 MiB command-line default, so real app
  bundles are scanned rather than refused.
- `--allow-unscanned FILENAME` is per file and repeatable. It must be the bare file name
  of an artifact (no path separators), and it is refused without a private list. Named on
  a ZIP, it tolerates only that ZIP's unreadable members; its readable members are still
  scanned, and every other artifact and ZIP member is scanned strictly.

`--no-private-scan` skips the scan for local dry runs only; it cannot be combined with
`--private-list` or `--allow-unscanned`. The manifest's `private_scan` field records the
outcome (`ran`, `result`, and the `unscanned_allowed` file names; never the private
strings), so a dry-run manifest is visible as `"ran": false`.

## Generating Release Manifests & Download Cards

Once platform artifacts are placed in `dist/release/`:

```bash
python tools/build_release_manifest.py build \
  --version v0.1.0 \
  --base-url https://github.com/<org>/<public-repo>/releases/download/v0.1.0 \
  --output-dir dist/release \
  --private-list /path/to/private_terms.txt \
  --allow-unscanned career-intel-macos-arm64.dmg \
  --allow-unscanned career-intel-linux-x64.AppImage \
  --signed career-intel-windows-x64.zip \
  --signed career-intel-macos-arm64.dmg \
  --notarized career-intel-macos-arm64.dmg \
  dist/release/career-intel-windows-x64.zip \
  dist/release/career-intel-macos-arm64.dmg \
  dist/release/career-intel-linux-x64.AppImage
```

- `--signed FILENAME` / `--notarized FILENAME` (repeatable) set the `signed` / `notarized`
  flags in the manifest and download cards. Each must be the bare file name of an artifact
  (no path separators), and only macOS artifacts can be notarized. Pass them only after
  signing/notarization has actually been done and checked.
- Architecture comes from the file name: `arm64`/`aarch64` is arm64; `universal`/
  `universal2` is universal; `x86`/`i386`/`i486`/`i586`/`i686`/`ia32` is x86; and
  `x64`/`x86_64`/`x86-64`/`amd64`/`win64` is x64. A name with none of these is x64, and a
  name with two different architectures is refused. `win32` is a platform tag, not an
  architecture (so `win32-x64` is x64 Windows and `win32-ia32` is x86).
- ZIP files must name their platform (`windows`/`win`/`win32`/`win64`,
  `macos`/`mac`/`darwin`/`osx`, or `linux`); an unlabelled ZIP is refused. File names must
  be unique ignoring case.

Outputs written atomically:
- `release_manifest.json` — machine-readable artifact inventory (platform, architecture, size, SHA-256, signed/notarized flags, private-scan record).
- `SHA256SUMS.txt` — standard `sha256sum -c` / `Get-FileHash` verification file.
- `download_cards.json` — showcase-page download card metadata grouped by OS.

## Verifying a Release Folder

```bash
python tools/build_release_manifest.py verify --manifest dist/release/release_manifest.json
```

`verify` checks the folder (default: the manifest's folder; override with
`--artifacts-dir`) holds exactly the manifest's artifacts plus the three generated
outputs: any extra or missing file, a wrong `artifact_count`, a duplicate name, or a
size or SHA-256 mismatch fails the check. `SHA256SUMS.txt` and `download_cards.json`
must sit beside the manifest and agree with it. The manifest must also record a passed
private-data scan (`private_scan.ran` is `true` and `result` is `"passed"`); a dry-run
manifest built with `--no-private-scan` fails unless you pass `--allow-dry-run`, which is
for local checks only, never for publishing.

## Clean-Machine Smoke-Test Checklist (Every Release)

Run on a clean VM or machine **without Python installed** for each target OS:

- [ ] Verify SHA-256 matches `SHA256SUMS.txt` before extracting/installing.
- [ ] Launch the desktop app; confirm it binds strictly to `127.0.0.1` on an ephemeral port and opens the browser.
- [ ] Complete the 5-minute Setup Wizard with a starter pack; confirm files write inside the OS user-data folder.
- [ ] Browse Discover Companies offline; confirm zero unexpected outbound requests.
- [ ] Generate a Resume Studio draft and export DOCX + PDF; confirm both open cleanly.
- [ ] Export a `.careerbundle.zip` and verify re-import into a fresh workspace.
- [ ] Close the app cleanly and verify no stray background Python/Streamlit process remains.
