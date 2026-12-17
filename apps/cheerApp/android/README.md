# CheerApp Android

Native Kotlin + Jetpack Compose fan client, against the same backend and
`shared/play.schema.json` as `web/` and `ios/`. Same join flow as
`web/src/main.js`: event → clock sync → zone check-in → wait for a
the event's program (every scheduled play) → pre-fetch assets → one cue engine
per scheduled run, re-fetching the program every 30s. Join links may carry
`&userType=fans|supporters|public_crowd`.

## What it does

- **Join**: scan the zone's QR code (Google code scanner, no camera
  permission), deep link `cheerapp://join?event=<id>&qr=<token>`, or type /
  paste an event id or the web join link the admin screen hands out.
- **Clock sync** (`sync/TimeSync.kt`): same SNTP-style algorithm as
  `web/src/timeSync.js` (8 samples, best 75% by delay, true median), resync
  every 60s.
- **Cue engine** (`engine/CueEngine.kt`): coroutine `delay()` while far out,
  short sleep + spin for the last ~3ms, re-reading synced server time on
  every wake; same 1.5s catch-up/drop window as web.
- **Effects** (`engine/Renderers.kt`): `flash` drives the **real camera LED**
  (`CameraManager.setTorchMode`, no permission needed), falling back to a
  screen strobe on phones without one; `screen_paint`/`photo` on a full-screen
  stage; `video`/`audio` via ExoPlayer instances prepared before showtime.
- **Asset pre-fetch** (`assets/AssetStore.kt`): download, sha256-verify,
  decode/prepare every asset before the engine starts; any failure aborts
  the join (same contract as `web/src/assetStore.js`).
- **Location** (`location/LocationReporter.kt`): every 10s reports the zone
  QR token, BLE iBeacons (platform `BluetoothLeScanner`, 10s RSSI window) and
  fused GPS to `/location`, and adopts the server's fused zone; cues are
  zone-checked at fire time so moving fans follow along. Location/Bluetooth
  permissions are requested on joining and are optional.
- **My seat**: gate/section/row/seat dialog, or a seat link/QR
  (`cheerapp://join?event=…&section=A&row=3&seat=7`); outranks every other
  location signal.
- **Presence**: holds a `?role=fan` WebSocket so the web admin screen's
  "devices connected" counts Android phones too.
- Screen stays on during the show; a warning shows after returning from the
  background. English/Hebrew (RTL) via the EN/עב switch or Android's
  per-app language setting.

## Build & run

```
cd android
echo "sdk.dir=$HOME/Library/Android/sdk" > local.properties   # not committed
./gradlew -Dorg.gradle.java.home="/Applications/Android Studio.app/Contents/jbr/Contents/Home" \
  :app:testDevDebugUnitTest :app:assembleDevDebug
```

(Use Android Studio's bundled JBR — see `../../classX/android/README.md` for
why a brew JDK fails.) Or just open `android/` in Android Studio.

Flavors: `dev` (app id `com.refereex.cheerapp.dev`) and `prod`
(`com.refereex.cheerapp`). Both default to `http://10.0.2.2:5100` (the
emulator's alias for your Mac) until a real backend is deployed. Change the
server at runtime under **Server settings** on the join screen — e.g. your
Mac's LAN IP for a physical phone.

**Emulator with a VPN active** (shield icon in the status bar): app traffic
to `10.0.2.2` is routed into the VPN and fails. Use
`adb reverse tcp:5100 tcp:5100` and set the server to
`http://localhost:5100`.

Asset URLs published as `http://localhost:5100/...` are rewritten to the
app's configured server, so dev shows work on devices unchanged.

## Not yet

- Release keystore / Play Console listing (release builds are debug-signed).
- Sample-accurate audio scheduling and per-device output latency
  compensation (`docs/SYNC_DESIGN.md` §5), same gap as web.
- HTTPS-only networking (cleartext is allowed while there's no deployed host).
