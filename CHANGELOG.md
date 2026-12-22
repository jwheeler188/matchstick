# Changelog

## Planned

- ADB recovery (on hold: only if hangs come back): a small companion app on the Fire TV,
  installed when pairing, that restarts its ADB service when it hangs, so the Fire TV comes back
  without a restart or the ADB toggle. 1.4.1 stops the usual cause of the hang: since then the
  Fire TV has refused connections only during long Wi-Fi drops, and came back by itself each time
  without the ADB toggle. With the Fire TV off a 5 GHz DFS channel, those drops have stopped.
  - Pairing grants it permission to change secure settings; it switches ADB off and on itself,
    the same as the toggle in Developer Options. "Always allow" survives, so the bridge reconnects.
  - It runs from boot, outside ADB, so it keeps running when ADB stops. It acts when it finds ADB
    hung itself or when the bridge asks it to.
  - Ruled out: the remote's Select + Play/Pause restart can't be sent. The remote is Bluetooth,
    the stick has no IR receiver, HDMI-CEC sends one key at a time, and Matchstick's own key
    sending goes through ADB. Nothing else the stick has on the network (casting on port 8009)
    can restart it.
  - Until then, the fallback without touching the Fire TV is a Savant-controlled power outlet
    or relay on its power supply.
- Vega OS support: Fire TVs running Amazon's Vega OS (Linux-based, not Android) instead of Fire
  OS, such as the Fire TV Stick 4K Select. They don't use Android's ADB or key handling, so they
  need their own way to connect, send keys and launch apps. Researching that comes first.

## 1.9.0-beta1 (unreleased): NVIDIA SHIELD test profiles

Test release. The SHIELD profiles have been run against a simulated SHIELD (every action, through
the real bridge), not yet a real one. Profiles are version 1.9.

- New profiles **NVIDIA SHIELD TV (Matchstick)** and **(Matchstick Keyboard)**, with their own icon:
  the Fire TV profiles' actions and states worded for a SHIELD, plus PLATFORM. A double press of
  Home does nothing extra unless Double Home Action is set. Setup and a test list are in manual
  section 15.
- Android TV devices other than Sony press keys through the key helper first, like a Fire TV.
  Writing to the remote's input device first was for Sony's tuner app, and a SHIELD's remote is a
  Bluetooth device that comes and goes.
- The peacock shortcut also opens the newer Fire TV app (com.peacock.peacockfiretv, seen on a Fire
  TV Stick 4K Max).
- Stopping the bridge no longer fails with ProcessLookupError when the key helper has just exited
  (seen in a Savant Smart Host's log).
- Device check kit: tests the HDMI audio modes (and puts the setting back), and expects text to be
  typed without being submitted.

## 1.8.1 (unreleased): text entry without submit

Bridge only; the profiles stay version 1.8 (only the SendText note and the Documentation tab
changed, so there's no need to re-import them).

- SENDTEXT (the Pro app's text pop-up) types the text but no longer submits it. Apps lay out
  their search and text screens differently, so a fixed submit sequence went wrong. The client
  picks the result or the app's Search/Done button with the remote; ENTER still submits for a
  button that wants it. On Android TV, Google's home screen and search still get the text as a
  Google search, since they have no text box to type into.
- Fire OS 8 search opened with the remote: SENDTEXT still moves focus onto the keyboard first.
  From the menu's search icon, typed keys are ignored and the Deletes that clear the box act as
  Back (to Home).

## 1.8.0 (unreleased): HDMI audio mode, shared Fire TVs

Tested on a Fire TV Stick 4K Max (AFTKM, Fire OS 8.1.8.5) through an AVR and a Savant audio
matrix, with Matchstick on a Savant Smart Host. Profiles are version 1.8 (re-import them).
1.7.0 was an on-site build only.

- Profiles: PowerOn and PowerOff are universal component actions, as in Savant's own Apple TV
  (atv-bridge) and DirecTV profiles. As resource actions, Savant's generated service changes
  sent PowerOff to the Fire TV whenever a zone switched away from it (for example to DirecTV),
  even while another zone was still watching it, so that zone lost its picture. Savant skips a
  universal PowerOff while the source is still in use elsewhere.

- New AUDIO command and AudioStereo / AudioSurround actions: AUDIO <ip> stereo sends 2-channel
  PCM only (16-bit, 48 kHz, checked on the Fire TV's HDMI output), for an audio matrix or an
  AVR's other zones; AUDIO <ip> surround goes back to Best Available (Dolby when the AVR takes
  it). They write the settings Fire OS's Surround Sound menu writes (encoded_surround_output plus
  two Amazon settings), so the menu shows the change, and the Fire TV applies it within a second.
  On Android TV only Android's encoded_surround_output is set.
- New AUDIO state: STEREO or SURROUND, read on connect and after each AUDIO.
- Fire OS 8: SENDTEXT now searches when search was opened with the remote. Focus was still on the
  menu's search icon, so the Rights that reach the first suggestion walked along the menu
  (Movies, TV) instead. SENDTEXT now moves focus to the keyboard first, as SEARCH does.

## 1.6.0 (unreleased): Sony TVs and Android TV

Matchstick now controls Android TV (Google) devices as well as Fire TVs, and Sony TVs as a whole
display. Tested on a Sony XBR-75X850C (Android 8.0) and the Fire TV Stick 4K (Fire OS 6).
New profile **Sony Android TV (Matchstick)** (`sony_android tv (matchstick).xml`, with its own
icon); the Fire TV profiles are version 1.6 with no changes to their actions.

**Android TV**
- Matchstick tells a Fire TV from Android TV by the manufacturer (PLATFORM = Fire TV or Android
  TV), not by the Android version, so an NVIDIA Shield on Android 11 doesn't get the Fire OS 8
  search walk. FIREOS shows the Android version on Android TV.
- App shortcuts open whichever version is installed: youtube, primevideo, hulu, appletv and
  youtubetv list both the Fire TV and the Google TV package.
- SEARCH opens Google's search with its keyboard (the assist request with search_type 2, as the
  home screen's keyboard icon sends), not the voice prompt the Search key opens. SENDTEXT from
  the home screen or search goes straight to Google's results.
- SETTINGS opens Settings with its intent (the Sony has no Settings key).
- LIVETV opens the TV's tuner.
- The key helper also types text (TEXT), so typing doesn't start Java each time (1.5 to 3 s on
  a Sony; long enough before that it tripped the "not answering" check).
- Status reads run beside the commands rather than in their queue. On a Sony short of memory a
  status read takes 2 to 14 s, and commands (Settings, once) waited 20 s behind them.
- Digits, the dot, channel up and down, Guide, Info and Captions go to the remote's input device
  first, as arrows and playback keys already could. The other ways wait for the app to take
  each key, and the Sony's Live TV app held them for 20 s or more.
- When the TV doesn't take typed keys (search still opening), TEXT reports it in LAST_ERROR
  rather than retrying with `input text`, which waited 40 s on the same app and could have
  typed the start of the text twice.

**Sony TVs**
- Simple IP Control (port 20060) for power (wakes the TV from standby, before ADB is up),
  inputs (INPUT hdmi1-hdmi4, video1, video2, component, tv), SETVOLUME, MUTEON and MUTEOFF, and
  the VOLUME, MUTE and INPUT states. Setting `sony_ip_control` to false in config.json turns it off.
- CHANNEL <ip> 13.1 tunes a channel: the digits, the dot and the centre button together, so the
  TV tunes in about a second instead of waiting 3 s for more digits. Keys NUM0-NUM9, DASH (the
  subchannel dot), NUMBERENTER, CHUP, CHDOWN, LASTCHANNEL, GUIDE, INFO and CAPTIONS.
- CHANNEL, CHANNEL_NAME and PROGRAM follow the TV within about a second of any channel change,
  whichever remote made it. They come from the tuner's log: the tune names the channel's record,
  and the channel list the TV logs maps records to numbers (13.1 never logs its full number).
  The channel banner is read when a record isn't known yet.
- Sony PowerOn waits until the TV has been off 5 s, so it isn't woken while still shutting down.
- Sony PowerOn asks the TV first and sends nothing when it's already on, like Sony's own Savant
  profile. Savant sends PowerOn with every source change, and a TV that was on lost its HDMI
  picture after one of these (power on, then HDMI 4 from the home screen) until restarted.
- Answers to Simple IP Control commands are no longer read as the TV's state (the TV answers
  0 for done, which showed POWER briefly OFF, INPUT TV and MUTE OFF after each command).
- Simple IP Control retries once on a fresh connection when the TV doesn't answer (a MUTEOFF
  was lost after the TV restarted).
- INPUT is read with each status refresh, not only when Matchstick changes it: HDMI 1-4 and so
  on, TV on the tuner, Android TV in an app. Channel digits do nothing on an HDMI input.
- CHANNEL, CHANNEL_NAME and PROGRAM are blank unless INPUT is TV (on HDMI or an app there is
  no channel), and APP_PACKAGE and APP_NAME are blank on HDMI and the other external inputs
  (the Sony's Live TV app shows HDMI too, so it read as Live TV). They come back when the TV
  returns to the tuner or an app.

**Bridge**
- Repeated status refreshes no longer queue up ahead of commands on a slow TV.
- `allowed_devices` was missing from the default settings (it had slipped into a comment).
- A dropped connection whose adb process had already exited no longer raises an error in the
  service log (ProcessLookupError, seen with the Fire TV on 1.5.2).
- PowerToggle works. Fire OS ignores the power key it sent (Android's KEYCODE_POWER), so the
  toggle did nothing. Matchstick now reads whether the Fire TV is awake and sends the same sleep
  or wake key as PowerOff and PowerOn. Found by the device check kit on Fire OS 6 (Fire TV Stick
  4K, AFTMM).

**Tools**
- `tools/device_check.py` and `tools/build_devicecheck.sh`: a kit to send to someone testing
  Matchstick on another Android TV device (such as an NVIDIA Shield). It runs a private copy of
  the bridge against their device, tries each feature both Matchstick's way and the plain
  Android way, checks the result automatically where the device can tell, takes a screenshot
  per step, and packs a report to send back. See `tools/devicecheck/README.txt`.

## 1.5.1 (2026-10-28): Fire OS 8 status

First test on Fire OS 8 (Fire TV Stick AFTKM, Fire OS 8.1.8.5, Android 11): connecting, keys,
the key helper, app launch and sleep/wake all work. Fixes for status and search came out of it.
Bridge only: profiles unchanged (still version 1.5).

**Bridge**
- APP_NAME and APP_PACKAGE now work on Fire OS 8. They were never set there, because
  `dumpsys window windows` prints nothing on Android 11; Matchstick now falls back to
  `dumpsys window`. The same fix applies to spotting the Fire TV search screen.
- PLAYBACK only counts the active media player. Apps leave inactive players behind that still
  say "playing" (YouTube on Fire OS 8), which made PLAYBACK flip between PLAYING and STOPPED,
  even while the Fire TV was asleep.

- Search and the Pro app keyboard work on Fire OS 8. There the Search key does nothing and the
  search screen can't be opened directly (it needs a system permission), so SEARCH moves to the
  Search tab the way the remote does (Home, Up, Up, Left, Down into its keyboard) and sets
  KeyboardFocused. SENDTEXT and ENTER then submit from the first suggestion, which opens the
  results; CLEARTEXT empties the box. Tested: "stargate" from the Pro app path opened the
  Stargate results page.
- KeyboardFocused on Fire OS 8 follows the search keyboard however search was opened, the Fire
  TV remote included: the home screen logs each time its search keyboard shows or hides, and
  Matchstick follows that log line while connected. SENDTEXT, ENTER and CLEARTEXT read the
  current state first, so a bridge that has just started doesn't press Enter on the keyboard
  (which types the focused letter, e.g. "stargatea").

**Docs**
- Corrected: the "not answering" spells are caused by the Wi-Fi network, not the Fire TV. The
  1.4.1 notes and earlier manuals said a Fire TV goes quiet on Wi-Fi every few minutes with the
  TV off; it doesn't. In testing, a Fire TV Stick 4K Max on a 5 GHz DFS channel (channel 100)
  had 2 to 6 spells an hour while staying awake and joined to its access point. On a 2.4 GHz
  network on the same access point it had one 6-second spell in 15 hours. A wake lock and
  turning off Wi-Fi power saving on the Fire TV made no difference.
- Manual: new **Wi-Fi** notes in Troubleshooting and a setup step: use Ethernet, 2.4 GHz, or a
  non-DFS 5 GHz channel (36 to 48 or 149 to 165). The relay from 1.4.1 is still what keeps
  Matchstick connected through any spell that does happen.

## 1.5.0 (2026-10-27): manual in Blueprint

Profile version 1.5: import the profiles again and refresh existing components (Blueprint only
updates a component when the profile version goes up). The bridge is unchanged from 1.4.1 apart
from its version number.

**Profiles**
- The installer manual now shows on each component's **Documentation** tab in Blueprint, and
  the icon comes in with the profile. On import, Blueprint takes `<name>.htm` (the manual) and
  `<name>.icns` (the icon) from the same folder as `<name>.xml` and files them into its library
  itself; subfolders beside the XML are ignored. So the profiles now ship flat in
  `profile/blueprint-import/`, each with its `.htm` and `.icns`. Import from there.
- Clearer Notes tab: only send the Fire TV commands from workflows and scenes when ONLINE is 1,
  and check LAST_ERROR first when troubleshooting. The Notes tab points to the Documentation tab.
- `generate_profile.py` writes `blueprint-import/` and builds the Documentation tab pages from
  `docs/MANUAL.md`, screenshots embedded, so the tab and the manual always match.

**Manual**
- Section 8 shows what working state feedback looks like in Savant's State Values window, for
  the standard and Keyboard profiles, and how to use the states in buttons and workflows.
- Section 6 covers importing from `blueprint-import`; troubleshooting covers a greyed-out
  Documentation tab and a "?" icon.

## 1.4.1 (2026-10-27): ADB stays connected

Fixes the Fire TV getting stuck as **OFFLINE** until ADB debugging was turned off and on. No
profile changes (profile version stays 1.4), so Blueprint needs nothing.

**What was happening**
- With the TV off, a Fire TV goes quiet on Wi-Fi for a few seconds every few minutes (2 to 40 s
  in testing). Matchstick took each one as a lost connection and reconnected. (Corrected later:
  the spells came from the Wi-Fi network, a 5 GHz DFS channel, not the Fire TV. See 1.5.1.)
- The adb server on the host also drops a network device after about 10 s of silence, without
  telling the Fire TV.
- The Fire TV allows one ADB connection at a time and kept holding the dropped one, refusing
  every new connection until it timed the old one out (up to an hour) or ADB was toggled.

**Bridge**
- Each Fire TV now gets a small relay on the host (`127.0.0.1`, ports from 20000). adb connects
  through it, so adb's 10-second timeout only ever sees the host itself, and the relay holds the
  Fire TV's one connection through quiet spells. `firetvctl status` shows the relay next to the IP.
- When a Fire TV stops answering, Matchstick waits for it (up to `stall_hold_seconds`, 600)
  instead of reconnecting, and carries on when it answers. Savant shows LAST_ERROR "Fire TV not
  answering (asleep or off Wi-Fi?) - waiting for it" meanwhile; commands sent then are dropped,
  not replayed late.
- If a Fire TV still refuses connections because it's holding an old one, the relay tries to
  clear it by reconnecting from the old connection's port, which makes the Fire TV drop it.
  LAST_ERROR says so while it does.
- New settings: `stall_hold_seconds` (600) and `relay_base_port` (20000).
- `firetvctl pair` and `apps`, and `tools/adb_test.sh`, go through the relay when the service
  is running.

**Tested** on a Fire TV Stick 4K (Fire OS 6.7.1.1): a 12-hour overnight run with the TV off
held 42 quiet spells of up to 19 s with no reconnects and no time OFFLINE, and blocking the
Fire TV's traffic on the host for 2 minutes recovered by itself within seconds of unblocking.

## 1.4.0 (2026-10-26): first release

**Profiles**
- New **Amazon Fire TV (Matchstick Keyboard)** profile: the Savant Pro app's text pop-up and
  pairing (Settings → Devices) work for a Fire TV. Built on Savant's Apple TV service; rebrand it
  with Brand to Display and a service alias.
- Keyboard profile: the app's TV button double-pressed opens Live TV, configurable per component
  with the **Double Home Action** state variable (`livetv`, `off`, an app, or `key:<code>`).
- New **LiveTV** custom action in both profiles (Live TV channel guide).
- Both profiles have the Fire TV icon in Blueprint (`profile/images/`).
- Profile files are named the way Blueprint finds them (`amazon_fire tv (...).xml`), fixing
  "Component not found" when dragging them into a design.

**Bridge**
- Key presses about 20 times faster (about 0.05 s): a small key helper stays running on each
  Fire TV, with fallbacks to the remote's input device and Android's `input` command.
- Runs as a system service (LaunchDaemon) so macOS 15 Local Network privacy can't block it;
  always restarts if it stops.
- Commands Savant sends are logged, with the sender's port.
- Savant's Unpair is ignored, so a stray tap in the Pro app can't cut off control.
- Fixed a crash when several requests reached the same Fire TV at once.
- Text entry: SENDTEXT (replace and submit), CLEARTEXT (only when a text box is up), and the
  Fire TV search screen's Enter opens the results.
- Settings opens on Fire OS 6; app names for AvailableApps and APP_NAME improved.

**Tools and docs**
- `tools/` test scripts; they use the installed service when it's running.
- Installer manual in `docs/MANUAL.md`.
- `install.sh` asks for the password once, for the service and the `firetvctl` shortcut.

**Known issues**
- Now and then a Fire TV's ADB service hangs: it accepts connections and drops them at once, and
  the Fire TV shows as OFFLINE. It often clears on its own (within about an hour in testing) and
  Matchstick reconnects by itself. To clear it straight away, turn ADB debugging off and on, or
  restart the Fire TV (manual, section 11). Cause not yet known.
