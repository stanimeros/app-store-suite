# app-store-suite

Store-asset and release automation for Flutter apps, as a single CLI:

- **Capture** — unattended screenshots of every screen, driven by deep links.
- **Compose** — device-framed, titled, store-ready marketing images.
- **Assets** — Play Store app icon and feature graphic.
- **Copy** — draft App Store / Play Store listing text via the `claude` CLI.
- **Push** — upload metadata, screenshots and images; ship builds via fastlane.

It holds no per-app state. Each app's config lives in that app's own repo, the
same way `pubspec.yaml` and `l10n.yaml` do.

Example output for [Fire Message](https://github.com/stanimeros/fire-message):

<img src="https://raw.githubusercontent.com/stanimeros/fire-message/main/fastlane/appstoresuite/contact_sheet_en.png" alt="Composed store screenshots" width="720">

## Requirements

- Python 3.10+ and [pipx](https://pipx.pypa.io)
- Flutter, Xcode (iOS), Android SDK (Android)
- Ruby + [fastlane](https://fastlane.tools) for `push` / `ship-*`
- `OPENAI_API_KEY` for AI backgrounds, `claude` CLI for listing copy

## Install

```bash
git clone https://github.com/stanimeros/app-store-suite && cd app-store-suite
pipx install --editable .
```

`--editable` means a `git pull` takes effect immediately.

## Quick start

```bash
cd /path/to/your-flutter-app

# 1. Scaffold config + fastlane skeleton + debug screenshot router.
appstoresuite init

# 2. Fill in app_store_suite.yaml (devices, shots, deep_link_scheme), then:
appstoresuite setup      --config app_store_suite.yaml   # AVDs, device frames, fastlane patches
appstoresuite auto-capture --config app_store_suite.yaml # raw screenshots
appstoresuite generate-bgs --config app_store_suite.yaml # AI backgrounds
appstoresuite bg-pick    --config app_store_suite.yaml --shot home --set 1
appstoresuite compose    --config app_store_suite.yaml   # framed store images

# 3. Store assets and copy.
appstoresuite store-icon      --config app_store_suite.yaml
appstoresuite feature-graphic --config app_store_suite.yaml --headline "Plan every trip"
appstoresuite store-listing   --config app_store_suite.yaml

# 4. Review `git diff`, then upload.
appstoresuite push --config app_store_suite.yaml
```

Every asset command takes `--config`. Shipping commands take `--project-dir`
instead (or `--config`, or nothing when run from inside the Flutter project).

## Commands

| Command | What it does |
| --- | --- |
| `init` | Scaffold config, `l10n.yaml`, `.env.example`, fastlane skeleton, debug router |
| `setup` | Create missing AVDs, cache device frames, patch fastlane (see [reference](docs/reference.md#fastlane-patches)) |
| `auto-capture` | Each device once: prepare it (permissions, location, status bar), take every variant (e.g. dark/light) and language, wait for each screen to settle, accept Android system dialogs, pause, next device |
| `ab-test` | App Store A/B test (Product Page Optimization) with another screenshot set as the treatment; `--start` once the version is live |
| `compose` | Frame + brand raw captures into the real fastlane output paths |
| `generate-bgs` / `bg-pick` | Generate and pin AI screenshot backgrounds |
| `store-icon` | 512×512 Play Store icon from `app.icon_source` |
| `feature-graphic` | 1024×500 Play Store feature graphic |
| `generate-fg-bg` / `fg-bg-pick` | Generate and pin the feature graphic background |
| `store-listing` | Draft listing copy (name, descriptions, keywords) via `claude` |
| `fetch-listing` | Pull the currently-live listing copy down as a git baseline |
| `translate-titles` | Translate shot titles/subtitles into another language |
| `validate` | Flag over-limit and near-duplicate listing fields |
| `push` | Upload metadata / screenshots / Play images — never a binary |
| `bump-version` | Bump `pubspec.yaml`'s PATCH and +BUILD together |
| `ship-ios` / `ship-android` | Build and upload to TestFlight / Play internal testing |
| `translate-arb` | Translate missing Flutter ARB strings, regenerate l10n classes |

Run `appstoresuite <command> --help` for every flag.

## More

Config, style, overlays, auto-capture requirements, file layout, backgrounds, store images, shipping quirks and device
frames: [`docs/reference.md`](docs/reference.md).

## License

MIT — see [LICENSE](LICENSE).

Third-party components keep their own licenses:

- [`vendor/arb_translate`](vendor/arb_translate) — a fork of
  [arb_translate](https://github.com/leancodepl/arb_translate) (Apache-2.0),
  used by `translate-arb` and activated automatically on first use. Pass
  `--activate-source` to use a different fork.
- Bundled fonts (Inter, Poppins, Noto Sans, Playpen Sans, Arima, Source Serif 4)
  — SIL Open Font License, see
  [`app_store_suite/fonts/OFL.txt`](app_store_suite/fonts/OFL.txt).
- Device frames from
  [fastlane/frameit-frames](https://github.com/fastlane/frameit-frames) (MIT),
  fetched at runtime rather than vendored.
