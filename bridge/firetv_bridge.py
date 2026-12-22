#!/usr/bin/env python3
"""
Matchstick
==========
Fire TV bridge for Savant: lets a Savant system control Amazon Fire TV devices (Fire OS) over IP,
and Android TV (Google) devices such as Sony TVs and the NVIDIA Shield.

Savant  --TCP 2360-->  this bridge  --ADB (TCP 5555)-->  Fire TV

Savant profiles can't speak ADB (it needs RSA keys and an on-screen approval),
so this service holds the ADB connection and exposes a plain-text line protocol.

Protocol (one command per line; CR, LF, CRLF or a short pause all end a line):

    <COMMAND> <fire-tv-ip> [argument]

    Navigation   UP DOWN LEFT RIGHT SELECT BACK HOME MENU
    Transport    PLAYPAUSE PLAY PAUSE STOP FF REW NEXT PREV
    Volume       VOLUP VOLDOWN MUTE        (sent to the TV/AVR over HDMI-CEC)
    Power        POWERON POWEROFF POWERTOGGLE
    Other        SEARCH SETTINGS
    TV           CHANNEL <ip> <13.1>       tune a channel (digits, dot, centre button at once)
                 NUM0-NUM9 DASH DOT NUMBERENTER CHUP CHDOWN LASTCHANNEL GUIDE INFO CAPTIONS
                 INPUT <ip> <name>         Sony: hdmi1-hdmi4, video1, video2, component,
                                           mirroring (Simple IP Control); tv = the tuner
                 SETVOLUME <ip> <0-100>  MUTEON  MUTEOFF     Sony (Simple IP Control)
    Audio        AUDIO <ip> stereo|surround  HDMI audio: 2-channel PCM only, or Dolby when the
                                           AVR takes it (Fire TV's Surround Sound setting)
                 ENTER <ip>                submit typed text (send after TEXT); on the Fire TV
                                           search screen this opens results for the top suggestion
                 HOLD <ip> <KEY>           long-press a key (e.g. HOLD ... HOME)
                 LIVETV <ip>               open Live TV (config live_tv). Two HOMEs within
                                           home_double_press_seconds also do this, so the
                                           Savant app's TV button double-pressed opens Live TV
                 HOME <ip> [double]        Home; [double] overrides what a quick second press
                                           does: livetv (default), off, an app, or key:<code>
                 LAUNCH <ip> <app>         alias from config (netflix) or package name
                 TEXT <ip> <text>          type into the focused search box
                 POLL <ip>                 refresh + subscribe this connection to status
                 STATUS <ip>               resend every status value
    Keyboard     SENDTEXT <ip> <text>      replace the text box contents (not submitted: pick the
                                           result or Search button with the remote, or send ENTER)
                 CLEARTEXT <ip>            empty the focused text box
    Pairing      PAIRSTART <ip>            show 'Allow USB debugging?' on the TV and wait for it
                 PAIRPIN <ip> <pin>        Fire OS has no PIN; re-checks the approval
                 UNPAIR <ip>               ignored (logged): the Fire TV stays connected. The Savant
                                           app's Unpair is easy to tap by mistake; to really
                                           disconnect, remove the Fire TV from Savant
                 DISCOVER <ip>             check the Fire TV is reachable now
                 LISTAPPS <ip>             publish AvailableApps
    Bridge       PING                      -> PONG

Status lines pushed back to every connection that has sent a command for that IP:

    ONLINE=1|0  ADB=CONNECTED|UNAUTHORIZED|OFFLINE  POWER=ON|OFF
    APP_PACKAGE=com.netflix.ninja  APP_NAME=Netflix  PLAYBACK=PLAYING|PAUSED|STOPPED
    MODEL=...  FIREOS=...  LAST_ERROR=...  BRIDGE_VERSION=...
    PLATFORM=Fire TV|Android TV  (FIREOS holds "Android 8.0" on Android TV)
    CHANNEL=13.1  CHANNEL_NAME=KTRK-HD  PROGRAM=...    Android TV Live TV (from the tuner's log)
    VOLUME=0-100  MUTE=ON|OFF  INPUT=HDMI 1           Sony (Simple IP Control)
    AUDIO=STEREO|SURROUND                            HDMI audio mode (read on connect and after AUDIO)

Plus the states Savant's own Apple TV service (atv-bridge) publishes, with the same names
and values, so the Savant Pro app's keyboard and pairing pop-ups can drive a Fire TV:

    KeyboardFocused=true|false  Discovered=true|false
    PairingState=unpaired|awaiting_pin|paired  PairingError=...
    AvailableApps=[{"name": "Netflix", "identifier": "com.netflix.ninja"}, ...]

Python 3.6+ standard library only (Savant Mac mini host ships Python 3.9).
Requires Android platform-tools `adb` (the installer puts it next to this file).
"""
import asyncio
import html
import ipaddress
import json
import logging
import logging.handlers
import os
import re
import resource
import shlex
import shutil
import signal
import socket
import struct
import sys
import time

VERSION = "1.9.0-beta1"

HERE = os.path.dirname(os.path.abspath(__file__))
DEFAULT_CONFIG = os.path.join(HERE, "config.json")
RELAYS_FILE = os.path.join(HERE, "relays.json")   # Fire TV IP -> relay serial and recent ports

DEFAULTS = {
    "listen_host": "0.0.0.0",
    "listen_port": 2360,
    "adb_path": "",                 # blank = ./platform-tools/adb, then PATH
    "adb_port": 5555,
    "poll_seconds": 5,              # status refresh while a Savant component is connected
    "idle_disconnect_minutes": 30,  # drop ADB to a Fire TV nobody has polled in this long
    "stall_hold_seconds": 600,      # a Fire TV that stops answering (asleep, Wi-Fi nap) keeps its
                                    # connection this long before Matchstick gives up on it
    "relay_base_port": 20000,       # local ports for the per-Fire TV ADB relays (see Relay)
    "allowed_devices": [],          # empty = any private (LAN) address
    "allowed_clients": [],          # empty = anyone who can reach the port
    "memory_limit_mb": 150,         # watchdog: exit (launchd restarts us) above this
    "log_file": os.path.join(HERE, "logs", "firetv_bridge.log"),
    "log_level": "INFO",
    "app_aliases": {},
    "live_tv": "key:172",           # LIVETV (172 = Guide: the Live TV channel guide): "key:<android keycode>" or an app/package for LAUNCH
    "home_double_press_seconds": 0.6,  # 0 turns off HOME double-press = LIVETV
    "sony_ip_control": True,        # Sony TVs: also use the TV's Simple IP Control (port 20060)
}

# Android keycodes. Names are the bridge command names.
KEYS = {
    "UP": 19, "DOWN": 20, "LEFT": 21, "RIGHT": 22, "SELECT": 23,
    "BACK": 4, "HOME": 3, "MENU": 82,
    "PLAYPAUSE": 85, "PLAY": 126, "PAUSE": 127, "STOP": 86,
    "FF": 90, "REW": 89, "NEXT": 87, "PREV": 88,
    "VOLUP": 24, "VOLDOWN": 25, "MUTE": 164,
    "POWERON": 224, "POWEROFF": 223, "POWERTOGGLE": 26,
    "SEARCH": 84, "SETTINGS": 176,
    # TVs with a tuner (Android TV): channel entry and the TV keys. DASH is Savant's subchannel
    # key; ATSC channels type it as a dot (13.1). NUMBERENTER (the centre button) tunes at once
    # instead of the TV waiting about 3 s for more digits.
    "NUM0": 7, "NUM1": 8, "NUM2": 9, "NUM3": 10, "NUM4": 11,
    "NUM5": 12, "NUM6": 13, "NUM7": 14, "NUM8": 15, "NUM9": 16,
    "DOT": 56, "DASH": 56, "NUMBERENTER": 23,
    "CHUP": 166, "CHDOWN": 167, "LASTCHANNEL": 229, "GUIDE": 172, "INFO": 165, "CAPTIONS": 175,
}
# The window with focus (its line names the app and screen). Fire OS 6 lists it under
# `dumpsys window windows`; on Fire OS 8 (Android 11) that prints nothing, so fall back to the
# whole `dumpsys window`.
FOCUS = ("{ dumpsys window windows 2>/dev/null | grep -m1 -E 'mCurrentFocus|mFocusedApp' || "
         "dumpsys window 2>/dev/null | grep -m1 -E 'mCurrentFocus|mFocusedApp'; }")
# The Fire TV search keyboard has no submit key (Enter just presses the highlighted letter),
# so ENTER there reads the screen and taps the top suggestion, which opens the results page.
# Suggestions load a moment after typing, so it looks twice. Elsewhere ENTER is the Enter key.
ENTER_SCRIPT = (
    "if " + FOCUS + " | grep -q TextSearch; then "
    "for t in 1 2; do uiautomator dump /sdcard/matchstick.xml >/dev/null 2>&1; "
    "b=$(grep -o 'resource-id=\"com.amazon.tv.launcher:id/title\"[^>]*bounds=\"[^\"]*\"' /sdcard/matchstick.xml"
    " | head -n1 | sed 's/.*bounds=\"\\[\\([0-9]*\\),\\([0-9]*\\)\\]\\[\\([0-9]*\\),\\([0-9]*\\)\\]\"/\\1 \\2 \\3 \\4/'); "
    "rm -f /sdcard/matchstick.xml; [ -n \"$b\" ] && break; sleep 1; done; "
    "if [ -n \"$b\" ]; then set -- $b; input tap $((($1+$3)/2)) $((($2+$4)/2)); else echo NOSUGGEST; fi; "
    "else input keyevent 66; fi"
)
# A text box is up when the Fire TV search screen is open (its keyboard is part of the home
# screen app) or when an app has the on-screen keyboard showing.
KEYBOARD_TEST = ("{ " + FOCUS + " | grep -q TextSearch || "
                 "dumpsys input_method 2>/dev/null | grep -q 'mInputShown=true'; }")
# Empty the text box: jump to the end, then delete. Only when a text box is up, because
# Delete on other screens can act like Back.
CLEAR_SCRIPT = ("if %s; then input keyevent 123 %s; else echo NOKEYBOARD; fi"
                % (KEYBOARD_TEST, " ".join(["67"] * 40)))
# Fire OS 8 (Android 11, API 30+): the Search key does nothing, and the text search screen can't be
# opened directly (it needs a system permission). Search is the magnifier tab left of Home in the
# top menu; its keyboard is part of the home screen, so the window name doesn't change and
# Matchstick remembers that it opened it. It gets there the way the remote does (Home, Up, Up,
# Left, then Down into the keyboard, on "a"). Typed text goes into the box; Enter moves right
# from the keyboard to the first suggestion (the typed text itself) and selects it, which opens
# the results. Taps are ignored there.
FOS8_SDK = 30
SEARCH_FOS8 = "input keyevent 3; sleep 2; input keyevent 19 19 21; sleep 1.5; input keyevent 20"
ENTER_FOS8 = "input keyevent 22 22 22 22 22 22; sleep 0.5; input keyevent 23"
CLEAR_FOS8 = "input keyevent 123 " + " ".join(["67"] * 40)
# The home screen logs each time its search keyboard shows or hides, whichever remote opened it:
#   TextUpdateRelayV2: Sent search keyboard visibility emission isKeyboardVisible=true ...
# Matchstick follows that log line (the last one first, for the current state) while connected.
SEARCH_WATCH_CMD = "logcat -T 1 -v brief TextUpdateRelayV2:I '*:S'"
SEARCH_NOW_CMD = "logcat -d -v brief TextUpdateRelayV2:I '*:S' | grep isKeyboardVisible= | tail -n1"
# Android TV (Google): the Search key and the home screen's search open Google's voice search.
# The home screen's keyboard icon asks for the same search with search_type 2 (keyboard), which
# opens the typed search with its text box ready. The Settings key does nothing on some TVs
# (Sony), so Settings opens with its intent. A whole search (SENDTEXT from the home screen or
# search) goes straight to Google's results.
ATV_SEARCH = "am start -a android.intent.action.ASSIST --ei search_type 2 >/dev/null 2>&1"
ATV_SETTINGS = "am start -a android.settings.SETTINGS >/dev/null 2>&1"
ATV_QUERY = "am start -a android.search.action.GLOBAL_SEARCH --es query %s >/dev/null 2>&1"
ATV_IN_SEARCH = "{ " + FOCUS + " | grep -q -E 'katniss|tvlauncher|launcherx'; }"
# Live TV on a TV with a tuner: open the tuner's input (Android's TV input list names it), the
# way the TV app's own Watch TV does. The TV key isn't used: on a Sony it first asks which input
# it should go to. Without a tuner, the Guide key.
ATV_LIVETV = ("i=$(dumpsys tv_input 2>/dev/null | grep -o 'TvInputInfo{id=[^,]*' | sed 's/TvInputInfo{id=//'"
              " | grep -i -m1 tuner); if [ -n \"$i\" ]; then am start -a android.intent.action.VIEW"
              " -d \"content://android.media.tv/passthrough/$(echo $i | sed 's#/#%2F#g')\" >/dev/null 2>&1;"
              " else input keyevent 172; fi")
# Live TV channel. Android doesn't let ADB read the channel list, and Sony's IP control doesn't
# report the channel, but the TV's tuner logs each one it tunes, whatever changed it (Matchstick,
# the TV's remote, the guide). Seen on Sony (MediaTek chipset):
#   I/TIS_BroadcastTis: [mtk] MtkTvChannelList.getCurrentChannel() ATSCChannel[..., majorNo=11,
#     minorNo=2, ..., svcName=ShopLC, ...]
#   D/MtkTvBroadcast: MtkTvBannerInfo programTitle :Cupertino
# Matchstick follows those lines while connected to an Android TV. Not every tune logs the
# current channel (each logs MtkTvBroadcast.channelSelect), so when one doesn't within 2 s,
# Matchstick reads the TV app's channel banner instead (a screen dump: 3-10 s on a Sony, on its
# own adb connection so it doesn't hold up commands).
# A tune logs channelSelect(...) with the station and its record (svlRecId) but no subchannel;
# getCurrentChannel() follows with the full number, though not always (seen on 13.1). The
# channel list, which the TV logs now and then (MtkTvChannelList), maps records to numbers.
CHANNEL_WATCH_CMD = "logcat -T 1 -v brief TIS_BroadcastTis:I MtkTvBroadcast:D MtkTvChannelList:I '*:S'"
# Channel lines already in the log (list entries, and the channel on now, last).
CHANNEL_NOW_CMD = ("logcat -d -v brief TIS_BroadcastTis:I MtkTvChannelList:I '*:S' | "
                   "grep -F 'ATSCChannel[' | cut -c1-420")
BANNER_SCRIPT = ("uiautomator dump /sdcard/matchstick.xml >/dev/null 2>&1; "
                 "grep -o 'text=\"[^\"]*\" resource-id=\"[^\"]*:id/channel_[a-z]*\"' /sdcard/matchstick.xml; "
                 "rm -f /sdcard/matchstick.xml")
# Audio over HDMI. Stereo sends 2-channel PCM only (16-bit, 48 kHz), which an audio matrix or an
# AVR's other zones can pass on; Surround lets the Fire TV send Dolby when the AVR takes it.
# Android's encoded_surround_output (0 auto, 1 never) is what changes the output: the audio service
# applies it within a second. Fire OS's Display & Sounds > Audio > Surround Sound menu also writes
# the two Amazon settings, so the menu shows the same choice (Stereo or Best Available).
AUDIO_MODES = {
    "STEREO": ("settings put global encoded_surround_output 1; "
               "settings put secure amazon_settings_audio_format_compressed_pref 0; "
               "settings put global firetv_hdmi_dolby_passthrough_available 0"),
    "SURROUND": ("settings put global encoded_surround_output 0; "
                 "settings put secure amazon_settings_audio_format_compressed_pref 3; "
                 "settings put global firetv_hdmi_dolby_passthrough_available 1"),
}
AUDIO_ATV = {"STEREO": "settings put global encoded_surround_output 1",
             "SURROUND": "settings put global encoded_surround_output 0"}
AUDIO_NAMES = {"stereo": "STEREO", "2ch": "STEREO", "pcm": "STEREO",
               "surround": "SURROUND", "auto": "SURROUND", "51": "SURROUND", "best": "SURROUND"}
AUDIO_NOW = "settings get global encoded_surround_output"
# Keys that leave the search screen (arrows and Select move around its keyboard instead).
LEAVES_SEARCH = {"HOME", "BACK", "MENU", "SETTINGS", "POWERON", "POWEROFF", "POWERTOGGLE"}
# Apps that show on the Fire TV home screen, for AvailableApps (package names, and the
# app's name where the app gives it as text rather than a resource).
APPS_SCRIPT = ("cmd package query-activities -a android.intent.action.MAIN "
               "-c android.intent.category.LEANBACK_LAUNCHER 2>/dev/null | grep -E 'packageName=|nonLocalizedLabel='")
# Keys that change power state: poll right after so POWER updates quickly.
POWER_KEYS = {"POWERON", "POWEROFF", "POWERTOGGLE"}
# Key helper (keyhelper/Keys.java, shipped as matchstick-keys.dex next to this file): a small
# program kept running on the Fire TV that injects keys like `input keyevent` without starting
# Java for every press (about 0.05 s a press instead of 0.3-1.2 s). Used for every key while it
# runs; if it can't start or stops answering, the slower methods below take over.
HELPER_DEX = os.path.join(os.path.dirname(os.path.abspath(__file__)), "matchstick-keys.dex")
HELPER_REMOTE = "/data/local/tmp/matchstick-keys.dex"
HELPER_CMD = "CLASSPATH=%s exec app_process /system/bin com.matchstick.Keys" % HELPER_REMOTE
QUIET_COMMANDS = {"PING", "POLL", "VERSION", "REFRESH"}   # not logged at INFO
# Fast keys: written straight to the remote's input device, so the Fire TV sees a real button
# press. `input keyevent` starts a Java program per call (about 0.3 s on an idle Fire OS 6
# stick, over a second on a busy one). The fastest way is the shell's built-in `print` writing
# the raw input events (no program started, under 0.1 s); `sendevent` is the fallback (one small
# program per event, about 0.35 s a press on a busy stick), then `input keyevent`. The scan codes
# come from the stick's own key layout file; keys it can't map, and volume/power (HDMI-CEC),
# always use `input keyevent`.
FAST_KEYS = {
    "UP": "DPAD_UP", "DOWN": "DPAD_DOWN", "LEFT": "DPAD_LEFT", "RIGHT": "DPAD_RIGHT",
    "SELECT": "DPAD_CENTER", "BACK": "BACK", "HOME": "HOME", "MENU": "MENU",
    "PLAYPAUSE": "MEDIA_PLAY_PAUSE", "PLAY": "MEDIA_PLAY", "PAUSE": "MEDIA_PAUSE",
    "STOP": "MEDIA_STOP", "FF": "MEDIA_FAST_FORWARD", "REW": "MEDIA_REWIND",
    "NEXT": "MEDIA_NEXT", "PREV": "MEDIA_PREVIOUS",
    # TV remotes (Sony): digits, the subchannel dot, and the channel keys
    **{"NUM%d" % d: str(d) for d in range(10)}, "DOT": "PERIOD", "DASH": "PERIOD",
    "NUMBERENTER": "DPAD_CENTER", "CHUP": "CHANNEL_UP", "CHDOWN": "CHANNEL_DOWN",
    "LASTCHANNEL": "LAST_CHANNEL", "GUIDE": "GUIDE", "INFO": "INFO", "CAPTIONS": "CAPTIONS",
}
# Lists each input device with its key codes, vendor and product (parse_input_devices).
INPUT_DEVICES_SCRIPT = "for d in /dev/input/event*; do echo \"@@DEV $d\"; getevent -i $d 2>/dev/null; done"
KEYLAYOUT_SCRIPT = ("for f in /vendor/usr/keylayout/%(n)s.kl /system/usr/keylayout/%(n)s.kl "
                    "/system/usr/keylayout/Generic.kl; do [ -f $f ] && { cat $f; break; }; done")

# App package names. Verify on a given unit with: firetvctl apps <ip>
# Where the Fire TV and Android TV (Google) versions differ, the alias lists both, Fire TV
# first, and LAUNCH opens whichever is installed.
# Anything here can be overridden or extended in config.json "app_aliases".
BUILTIN_APPS = {
    "netflix": "com.netflix.ninja",
    "primevideo": ["com.amazon.firebat", "com.amazon.amazonvideo.livingroom"],
    "youtube": ["com.amazon.firetv.youtube", "com.google.android.youtube.tv"],
    "youtubetv": ["com.amazon.firetv.youtube.tv", "com.google.android.youtube.tvunplugged"],
    "disneyplus": "com.disney.disneyplus",
    "hulu": ["com.hulu.plus", "com.hulu.livingroomplus"],
    "max": "com.wbd.stream",
    "appletv": ["com.apple.atve.amazon.appletv", "com.apple.atve.androidtv.appletv"],
    "paramountplus": "com.cbs.ott",
    "peacock": ["com.peacock.peacockfiretv", "com.peacocktv.peacockandroid"],
    "plex": "com.plexapp.android",
    "spotify": "com.spotify.tv.android",
    "pluto": "tv.pluto.android",
    "sling": "com.sling",
    "kodi": "org.xbmc.kodi",
    # Fire TV Settings has no launcher entry (it lives inside the home screen app),
    # so open it with the standard Android intent. "action:<name>" = `am start -a <name>`.
    "settings": "action:android.settings.SETTINGS",
}
# Friendly names for APP_NAME (reverse of the aliases, plus the Fire TV home screen).
FRIENDLY = {
    "com.netflix.ninja": "Netflix", "com.amazon.firebat": "Prime Video",
    "com.amazon.firetv.youtube": "YouTube", "com.amazon.firetv.youtube.tv": "YouTube TV",
    "com.disney.disneyplus": "Disney+", "com.hulu.plus": "Hulu", "com.wbd.stream": "Max",
    "com.apple.atve.amazon.appletv": "Apple TV", "com.cbs.ott": "Paramount+",
    "com.peacocktv.peacockandroid": "Peacock", "com.plexapp.android": "Plex",
    "com.spotify.tv.android": "Spotify", "tv.pluto.android": "Pluto TV", "com.sling": "Sling TV",
    "org.xbmc.kodi": "Kodi", "com.amazon.tv.settings.v2": "Settings",
    "com.peacock.peacockfiretv": "Peacock", "com.amazon.bueller.music": "Amazon Music",
    "com.amazon.bueller.photos": "Amazon Photos",
    "action:android.settings.SETTINGS": "Settings",
    "com.amazon.tv.launcher": "Home", "com.amazon.firebat.home": "Home",
    # Android TV
    "com.google.android.youtube.tv": "YouTube", "com.google.android.youtube.tvunplugged": "YouTube TV",
    "com.amazon.amazonvideo.livingroom": "Prime Video", "com.hulu.livingroomplus": "Hulu",
    "com.apple.atve.androidtv.appletv": "Apple TV", "com.android.tv.settings": "Settings",
    "com.google.android.katniss": "Search", "com.google.android.tvlauncher": "Home",
    "com.google.android.apps.tv.launcherx": "Home", "com.sony.dtv.tvx": "Live TV",
}

STATUS_SCRIPT = (
    "dumpsys power 2>/dev/null | grep -m1 mWakefulness=; "
    + FOCUS + "; "
    # Only an active player's state counts: apps leave inactive sessions behind that still
    # say playing (seen on Fire OS 8 with YouTube). Each session lists active= before state=.
    # Plain shell, as older Fire OS has no awk.
    "dumpsys media_session 2>/dev/null | { a=0; while read -r l; do case \"$l\" in "
    "active=true*) a=1;; active=*) a=0;; state=*) [ $a = 1 ] && { echo \"$l\"; break; };; esac; done; }; "
    "dumpsys input_method 2>/dev/null | grep -m1 -o 'mInputShown=[a-z]*'"
)

log = logging.getLogger("firetv")


# --------------------------------------------------------------------------- config

def load_config(path):
    cfg = dict(DEFAULTS)
    if os.path.exists(path):
        with open(path) as f:
            user = json.load(f)
        cfg.update({k: v for k, v in user.items() if not k.startswith("_")})
    aliases = dict(BUILTIN_APPS)
    aliases.update({norm_alias(k): v for k, v in (cfg.get("app_aliases") or {}).items()})
    cfg["app_aliases"] = aliases
    return cfg


def norm_alias(s):
    return re.sub(r"[^a-z0-9]", "", s.lower().replace("+", "plus"))


def find_adb(cfg):
    candidates = [cfg.get("adb_path") or "", os.path.join(HERE, "platform-tools", "adb"),
                  shutil.which("adb") or ""]
    for c in candidates:
        if c and os.path.isfile(c) and os.access(c, os.X_OK):
            return c
    return None


# --------------------------------------------------------------------------- parsing

def parse_status(text):
    """Turn the STATUS_SCRIPT output into {POWER, APP_PACKAGE, PLAYBACK, KEYBOARD}."""
    out = {}
    m = re.search(r"mWakefulness=(\w+)", text)
    if m:
        out["POWER"] = "ON" if m.group(1).lower() == "awake" else "OFF"
    m = re.search(r"(?:mCurrentFocus|mFocusedApp)=\S*\{[^}]*?\s([A-Za-z0-9_.]+)/", text)
    if m:
        out["APP_PACKAGE"] = m.group(1)
    m = re.search(r"state=PlaybackState \{state=(\d+)", text) or re.search(r"\bstate=(\d+)", text)
    if m:
        out["PLAYBACK"] = {"3": "PLAYING", "2": "PAUSED", "6": "PLAYING", "4": "PLAYING",
                           "5": "PLAYING"}.get(m.group(1), "STOPPED")
    else:
        out["PLAYBACK"] = "STOPPED"
    out["KEYBOARD"] = "TextSearch" in text or "mInputShown=true" in text
    return out


def friendly_name(pkg):
    if not pkg:
        return ""
    if pkg in FRIENDLY:
        return FRIENDLY[pkg]
    if "launcher" in pkg or pkg.endswith(".home"):
        return "Home"
    # Last meaningful part: com.haystack.android -> Haystack, not Android.
    words = [w for w in pkg.split(".") if w.lower() not in GENERIC_PKG_WORDS] or pkg.split(".")
    return words[-1].replace("_", " ").title()


GENERIC_PKG_WORDS = {"com", "net", "org", "tv", "dev", "android", "androidtv", "firetv", "fire",
                     "amazon", "client", "app", "apps", "ott", "main", "mobile", "aftv", "player"}


def parse_input_devices(text):
    """getevent -i output per device -> [{path, name, vendor, product, keys:set(int)}]."""
    devs, cur, in_keys = [], None, False
    for line in text.splitlines():
        if line.startswith("@@DEV "):
            cur = {"path": line[6:].strip(), "name": "", "vendor": "", "product": "", "keys": set()}
            devs.append(cur)
            in_keys = False
            continue
        if cur is None:
            continue
        m = re.search(r'name:\s+"([^"]*)"', line)
        if m:
            cur["name"] = m.group(1)
        for k in ("vendor", "product"):
            m = re.search(r"\b%s\s+([0-9a-fA-F]{4})\b" % k, line)
            if m:
                cur[k] = m.group(1).lower()
        if "KEY (0001):" in line:
            in_keys, line = True, line.split(":", 1)[1]
        elif "(" in line or ":" in line:
            in_keys = False
        if in_keys:
            cur["keys"].update(int(t, 16) for t in line.split() if re.fullmatch(r"[0-9a-fA-F]{4}", t))
    return devs


def pick_remote(devs):
    """The input device to send fast keys to: one with arrow keys (Linux 103 up, 108 down),
    preferring a remote by name, then the most keys."""
    ok = [d for d in devs if {103, 108} <= d["keys"]]
    ok.sort(key=lambda d: ("remote" in d["name"].lower(), len(d["keys"])), reverse=True)
    return ok[0] if ok else None


def parse_keylayout(text, have):
    """Android .kl text -> {android key name: scan code}, using codes the device has."""
    out = {}
    for line in text.splitlines():
        parts = line.split("#", 1)[0].split()
        if len(parts) >= 3 and parts[0] == "key" and parts[1].isdigit():
            code, name = int(parts[1]), parts[2]
            if code in have and name not in out:
                out[name] = code
    return out


def parse_apps(text):
    """APPS_SCRIPT output -> [{"name", "identifier"}] sorted by name."""
    labels, pkg = {}, None
    for line in text.splitlines():
        m = re.search(r"packageName=(\S+)", line)
        if m:
            pkg = m.group(1)
            labels.setdefault(pkg, "")
        m = re.search(r"nonLocalizedLabel=(.+?)\s+icon=", line)
        if m and pkg and m.group(1) != "null" and not labels.get(pkg):
            labels[pkg] = m.group(1).strip()
    apps = [{"name": FRIENDLY.get(p) or l or friendly_name(p), "identifier": p} for p, l in labels.items()]
    return sorted(apps, key=lambda a: a["name"].lower())


def text_for_input(text):
    """Escape text for `input text`: spaces become %s, then shell-quote the rest."""
    text = text.replace("%", "\\%").replace(" ", "%s")
    return shlex.quote(text)


# --------------------------------------------------------------------------- ADB

def kill_quietly(proc):
    """Kill a subprocess that may already have exited (asyncio raises when it has)."""
    try:
        proc.kill()
    except ProcessLookupError:
        pass


class ADB:
    """Thin async wrapper around the adb client binary."""

    def __init__(self, path):
        self.path = path

    async def run(self, *args, timeout=10):
        proc = await asyncio.create_subprocess_exec(
            self.path, *args, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT)
        try:
            out, _ = await asyncio.wait_for(proc.communicate(), timeout)
        except asyncio.TimeoutError:
            kill_quietly(proc)
            await proc.wait()
            return 124, "timeout"
        return proc.returncode, out.decode(errors="ignore").strip()

    async def device_state(self, serial):
        rc, out = await self.run("devices")
        for line in out.splitlines():
            parts = line.split()
            if len(parts) >= 2 and parts[0] == serial:
                return parts[1]          # device | unauthorized | offline
        return "missing"


# --------------------------------------------------------------------------- ADB relay

TCP_RXT_CONNDROPTIME = 0x80     # macOS: seconds of unanswered retransmits before TCP gives up
TCP_USER_TIMEOUT = 18           # the Linux equivalent, in milliseconds


def load_relays():
    try:
        with open(RELAYS_FILE) as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


def save_relays(data):
    try:
        tmp = RELAYS_FILE + ".tmp"
        with open(tmp, "w") as f:
            json.dump(data, f, indent=1)
        os.replace(tmp, RELAYS_FILE)
    except OSError as e:
        log.debug("relays file not saved: %s", e)


class Relay:
    """Holds the TCP connection to one Fire TV's adbd on adb's behalf.

    adb gives up on a network device after about 10 s without an answer (its own 1-second
    keepalive), but the Fire TV never hears about it, and a Fire TV's adbd takes one connection
    at a time: it resets every new one, so the Fire TV stays OFFLINE until ADB debugging is
    toggled. So adb connects to this relay on 127.0.0.1, where nothing stalls, and the relay
    holds the Fire TV connection through a nap for up to stall_hold_seconds.

    If the Fire TV still ends up holding a connection this host has dropped, the relay
    reconnects from that connection's local port: the Fire TV answers the clashing SYN with an
    ACK, this host answers that with a reset, and the Fire TV drops the stale connection
    (RFC 5961). Recent ports are kept in relays.json so this works after a restart too."""

    def __init__(self, ip, cfg):
        self.ip = ip
        self.target = (ip, cfg["adb_port"])
        self.hold = int(cfg["stall_hold_seconds"])
        o = [int(x) for x in ip.split(".")]
        self.port = cfg["relay_base_port"] + (o[2] % 64) * 256 + o[3]
        self.recent = list(load_relays().get(ip, {}).get("ports", []))[-4:]
        self.suspect = False            # the Fire TV reset a new connection straight away
        self.last_clear = 0.0
        self.server = None

    @property
    def serial(self):
        return "127.0.0.1:%d" % self.port

    async def start(self):
        try:
            self.server = await asyncio.start_server(self.handle, "127.0.0.1", self.port)
        except OSError:
            self.server = await asyncio.start_server(self.handle, "127.0.0.1", 0)
            self.port = self.server.sockets[0].getsockname()[1]
        log.info("%s ADB relay on %s", self.ip, self.serial)
        self.save()

    async def stop(self):
        if self.server:
            self.server.close()
            await self.server.wait_closed()
            self.server = None

    def save(self):
        data = load_relays()
        data[self.ip] = {"serial": self.serial, "ports": self.recent}
        save_relays(data)

    def remember(self, port):
        if port in self.recent:
            self.recent.remove(port)
        self.recent = (self.recent + [port])[-4:]
        self.save()

    def new_socket(self, port=0):
        s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        if port and hasattr(socket, "SO_REUSEPORT"):
            s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEPORT, 1)
        s.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        try:                            # keep retransmitting through a nap instead of giving up
            if sys.platform == "darwin":
                s.setsockopt(socket.IPPROTO_TCP, TCP_RXT_CONNDROPTIME, self.hold)
            else:
                s.setsockopt(socket.IPPROTO_TCP, TCP_USER_TIMEOUT, self.hold * 1000)
        except OSError:
            pass
        if port:
            s.bind(("", port))
        s.setblocking(False)
        return s

    async def clear_stale(self):
        """Reconnect from each recent local port so the Fire TV drops a connection we've lost."""
        self.last_clear = time.monotonic()
        loop = asyncio.get_event_loop()
        for port in list(self.recent):
            try:
                s = self.new_socket(port)
            except OSError as e:
                log.info("%s can't reuse local port %d (%s)", self.ip, port, e)
                continue
            try:
                await asyncio.wait_for(loop.sock_connect(s, self.target), 2)
                outcome = "connected"
            except asyncio.TimeoutError:
                outcome = "no answer"
            except OSError as e:
                outcome = e.__class__.__name__
            s.setsockopt(socket.SOL_SOCKET, socket.SO_LINGER, struct.pack("ii", 1, 0))
            s.close()                   # abort: a reset, not a close handshake
            log.info("%s cleared old ADB connection from port %d (%s)", self.ip, port, outcome)

    async def handle(self, down_r, down_w):
        """adb connected to the relay: open the Fire TV connection and pass bytes both ways."""
        if self.suspect and time.monotonic() - self.last_clear > 20:
            self.suspect = False
            await self.clear_stale()
        loop = asyncio.get_event_loop()
        s = self.new_socket()
        try:
            await asyncio.wait_for(loop.sock_connect(s, self.target), 8)
        except (OSError, asyncio.TimeoutError) as e:
            s.close()
            down_w.close()
            log.debug("%s relay: can't reach the Fire TV (%s)", self.ip, e.__class__.__name__)
            return
        lport = s.getsockname()[1]
        up_r, up_w = await asyncio.open_connection(sock=s)
        started, got = time.monotonic(), 0

        async def pump(r, w, from_tv):
            nonlocal got
            try:
                while True:
                    data = await r.read(65536)
                    if not data:
                        return "closed"
                    if from_tv:
                        if not got:
                            self.remember(lport)    # a working connection: worth clearing later
                        got += len(data)
                    w.write(data)
                    await w.drain()
            except (ConnectionError, OSError) as e:
                return e.__class__.__name__

        to_tv = asyncio.ensure_future(pump(down_r, up_w, False))
        from_tv = asyncio.ensure_future(pump(up_r, down_w, True))
        done, pending = await asyncio.wait({to_tv, from_tv}, return_when=asyncio.FIRST_COMPLETED)
        for t in pending:
            t.cancel()
        if from_tv in done and not got and time.monotonic() - started < 3:
            self.suspect = True
            log.warning("%s Fire TV refused a new ADB connection (%s): it may be holding an old one",
                        self.ip, from_tv.result())
        else:
            log.info("%s ADB relay connection from port %d ended by the %s (%s) after %ds", self.ip,
                     lport, "Fire TV" if from_tv in done else "host",
                     (from_tv if from_tv in done else to_tv).result(), time.monotonic() - started)
        for w in (up_w, down_w):
            try:
                w.close()
            except Exception:
                pass


# Sony inputs for INPUT <ip> <name>: Simple IP Control's INPT (type, number).
SONY_INPUTS = {"hdmi1": (1, 1), "hdmi2": (1, 2), "hdmi3": (1, 3), "hdmi4": (1, 4),
               "video1": (3, 1), "video2": (3, 2), "component": (4, 1), "mirroring": (5, 1)}
# Sony power: PowerOn waits until the TV has been off this long. See FireTV.sony_power.
SONY_MIN_OFF = 5
# States that read blank unless INPUT is one of these (a Sony TV); see FireTV.set.
INPUT_STATES = {"CHANNEL": ("TV",), "CHANNEL_NAME": ("TV",), "PROGRAM": ("TV",),
                "APP_PACKAGE": ("TV", "Android TV"), "APP_NAME": ("TV", "Android TV")}
SONY_INPUT_NAMES = {0: "TV", 1: "HDMI %d", 3: "Video %d", 4: "Component", 5: "Screen mirroring"}  # 0: tuner and apps


class SonyIP:
    """Sony's Simple IP Control (TCP 20060, no password), for what ADB can't do on a Sony TV:
    power from standby, discrete inputs, and volume and mute levels. Each message is 24 bytes:
    *S, C (control), E (enquiry), A (answer) or N (notice of a change), a 4-letter command,
    16 characters of value, newline. An answer of all F's means not available here (INPT on the
    tuner or an app, for example). Turn it on at the TV: Network > Home network > IP control >
    Simple IP control (on by default on many models)."""

    PORT = 20060

    def __init__(self, dev):
        self.dev = dev
        self.writer = None
        self.waiting = {}               # command -> (future for its answer, C or E)
        self.lock = asyncio.Lock()

    async def open(self):
        if self.writer and not self.writer.is_closing():
            return True
        try:
            r, w = await asyncio.wait_for(asyncio.open_connection(self.dev.ip, self.PORT), 3)
        except (OSError, asyncio.TimeoutError):
            return False
        self.writer = w
        asyncio.ensure_future(self.read_loop(r, w))
        return True

    async def read_loop(self, reader, writer):
        while True:
            try:
                line = await reader.readline()
            except (OSError, ConnectionError):
                break
            if not line:
                break
            m = re.match(rb"\*S([AN])(\w{4})(.{16})", line)
            if not m:
                continue
            cmd, val = m.group(2).decode(), m.group(3).decode(errors="replace")
            fut, kind = self.waiting.pop(cmd, (None, None)) if m.group(1) == b"A" else (None, "N")
            if fut and not fut.done():
                fut.set_result(val)
            # An answer to a control (C) is a result code (0 = done), not the state: power on
            # answers 0, which isn't "off". Only enquiry answers and notices carry state.
            if kind in ("E", "N") and (not val.startswith("F") or cmd == "INPT"):
                self.dev.sony_state(cmd, val)
        if self.writer is writer:
            self.writer = None

    async def ask(self, kind, cmd, value="#" * 16):
        """Send one message; the answer's value, or None (no answer, error, or not available)."""
        async with self.lock:
            # A connection can stop answering without closing (seen after the TV restarted, and
            # once mid-session): drop it and try once more on a fresh one.
            for _ in range(2):
                if not await self.open():
                    return None
                fut = asyncio.get_event_loop().create_future()
                self.waiting[cmd] = (fut, kind)
                try:
                    self.writer.write(("*S%s%s%s\n" % (kind, cmd, value)).encode())
                    await self.writer.drain()
                    val = await asyncio.wait_for(fut, 3)
                except (asyncio.TimeoutError, OSError, ConnectionError):
                    self.waiting.pop(cmd, None)
                    await self.close()
                    continue
                return None if val.startswith("F") else val
            return None

    async def close(self):
        if self.writer:
            self.writer.close()
            self.writer = None


class FireTV:
    """One Fire TV or Android TV: keeps a persistent `adb shell` open and serialises commands."""

    def __init__(self, bridge, ip):
        self.bridge = bridge
        self.ip = ip
        self.relay = Relay(ip, bridge.cfg)
        self.direct_serial = "%s:%d" % (ip, bridge.cfg["adb_port"])   # adb's own name before 1.4.1
        self.stalled_since = None       # when the Fire TV stopped answering the shell
        self.adb = bridge.adb
        self.queue = asyncio.Queue()
        self.shell = None
        self.marker_n = 0
        self.state = {}
        self.subscribers = set()
        self.last_wanted = time.monotonic()
        self.last_connect_try = 0.0
        self.info_fetched = False
        self.sdk = 0                    # Android API level (30+ = Fire OS 8 on a Fire TV)
        self.fireos = True              # False on Android TV (Google), from the manufacturer
        self.remote_first = False       # Sony TVs: keys go to the remote's input device first
        self.packages = None            # installed package names, for aliases listing several
        self.sony = None                # SonyIP on a Sony TV (sony_ip_control)
        self.channel_watch = None       # Android TV: CHANNEL_WATCH_CMD process while it runs
        self.tunes = 0                  # channel tunes logged, and ...
        self.tunes_named = 0            # ... how many of them have logged the channel
        self.channels = {}              # Android TV tuner: record id -> (number, station)
        self.real = {}                  # INPUT_STATES values, also while they read blank
        self.sony_off_at = 0            # Sony: when the TV last went off (monotonic)
        self.refresh_queued = False     # a REFRESH is waiting in the queue
        self.refresh_task = None        # Android TV: the status read running beside the queue
        self.refresh_again = False      # ... and another wanted after it
        self.search_open = False        # Fire OS 8: Matchstick opened the search tab
        self.pair_task = None
        # The command worker, poller, refreshes and pairing all share one adb shell:
        # one connect attempt and one shell command at a time.
        self.connect_lock = asyncio.Lock()
        self.keydev = None              # remote input device path for fast keys
        self.scancodes = {}             # bridge key name -> Linux scan code
        self.key_method = None          # "print", "sendevent" or None (input keyevent)
        self.helper = None              # key helper process (HELPER_CMD) while it runs
        self.search_watch = None        # Fire OS 8: SEARCH_WATCH_CMD process while it runs
        self.last_home = 0.0            # time of the last HOME, for double-press = LIVETV
        self.helper_lock = asyncio.Lock()
        self.event_fmt = "<llHHi"       # struct input_event for the stick's word size
        self.shell_lock = asyncio.Lock()
        self.worker = asyncio.ensure_future(self.run())
        self.poller = asyncio.ensure_future(self.poll_loop())

    @property
    def slow(self):
        """Wait this many times longer before deciding a command got no answer. A TV running
        Android TV is slower than a Fire TV stick: short of memory (a 2015 Sony with a few
        apps open), a key press can take 4-6 s, which isn't the TV dropping off the network."""
        return 1 if self.fireos else 2

    @property
    def fos8(self):
        """Fire OS 8 (a Fire TV on Android 11+): search by moving to its tab."""
        return self.fireos and self.sdk >= FOS8_SDK

    @property
    def serial(self):
        """adb's name for this Fire TV: its relay on 127.0.0.1 (see Relay)."""
        return self.relay.serial

    # ---- state ---------------------------------------------------------
    def set(self, key, value):
        value = "" if value is None else str(value)
        # Some states only mean something on some inputs (INPUT_STATES): the channel on the
        # tuner, the app on the tuner or in an app (on HDMI the Sony's Live TV app shows the
        # picture, but no app is in use). Off those inputs they read blank; the real values are
        # kept in self.real and come back with the input.
        if key in INPUT_STATES:
            self.real[key] = value
            if self.state.get("INPUT", "TV") not in INPUT_STATES[key]:
                value = ""
        if self.state.get(key) != value:
            self.state[key] = value
            self.bridge.publish(self.ip, key, value)
        if key == "INPUT":
            for k in INPUT_STATES:
                if k in self.real:
                    self.set(k, self.real[k])

    def resend(self, writer):
        for k, v in sorted(self.state.items()):
            self.bridge.send(writer, "%s=%s" % (k, v))

    def set_pairing(self, st):
        """Publish atv-bridge style pairing states from an adb device state."""
        if st == "device":
            self.set("Discovered", "true")
            self.set("PairingState", "paired")
            self.set("PairingError", "")
        elif st == "unauthorized":
            self.set("Discovered", "true")
            self.set("PairingState", "awaiting_pin")
            self.set("PairingError", "Choose Allow on the TV (tick Always allow from this computer)")
        else:                           # unreachable: pairing unknown, leave it as it was
            self.set("Discovered", "false")

    # ---- connection ----------------------------------------------------
    async def ensure_connected(self, force=False):
        if self.shell and self.shell.returncode is None:
            return True
        async with self.connect_lock:
            return await self._connect(force)

    async def _connect(self, force):
        if self.shell and self.shell.returncode is None:
            return True             # another caller connected while we waited
        now = time.monotonic()
        if not force and now - self.last_connect_try < 5:
            return False
        self.last_connect_try = now
        await self.close_shell()
        if not self.relay.server:
            # A direct connection (older versions, firetvctl pair) would take the Fire TV's only
            # ADB slot; close it cleanly before the relay connects.
            await self.adb.run("disconnect", self.direct_serial, timeout=5)
            await self.relay.start()
        rc, out = await self.adb.run("connect", self.serial, timeout=8)
        log.debug("%s adb connect: %s", self.ip, out)
        st = await self.adb.device_state(self.serial)
        self.set_pairing(st)
        if st != "device":
            self.set("ONLINE", "1" if st == "unauthorized" else "0")
            self.set("ADB", "UNAUTHORIZED" if st == "unauthorized" else "OFFLINE")
            if st == "unauthorized":
                self.set("LAST_ERROR", "Accept 'Allow USB debugging' on the TV (tick Always allow)")
            elif "refused" in out.lower():
                self.set("LAST_ERROR", "Connection refused - turn on ADB debugging in Developer Options")
            elif self.relay.suspect or time.monotonic() - self.relay.last_clear < 60:
                self.set("LAST_ERROR", "Fire TV is holding an old ADB connection - clearing it; "
                         "if it stays offline, turn ADB debugging off and on")
            elif out:
                self.set("LAST_ERROR", out.splitlines()[-1][:120])
            # Leave an unauthorized connection open so the approval prompt stays on screen;
            # clear dead ones so the next try starts fresh.
            if st in ("offline", "missing"):
                await self.adb.run("disconnect", self.serial, timeout=5)
            return False
        self.shell = await asyncio.create_subprocess_exec(
            self.adb.path, "-s", self.serial, "shell",
            stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.STDOUT)
        self.set("ONLINE", "1")
        self.set("ADB", "CONNECTED")
        self.set("LAST_ERROR", "")
        log.info("%s connected", self.ip)
        if not self.info_fetched:
            info = await self.sh("for p in ro.product.model ro.build.version.name ro.build.version.sdk "
                                 "ro.product.manufacturer ro.build.version.release; do echo \"$p=$(getprop $p)\"; done")
            props = dict(l.strip().split("=", 1) for l in (info or "").splitlines() if "=" in l)
            if props.get("ro.product.model"):
                self.fireos = props.get("ro.product.manufacturer", "").lower() == "amazon"
                self.remote_first = props.get("ro.product.manufacturer", "").lower() == "sony"
                sdk = props.get("ro.build.version.sdk", "")
                self.sdk = int(sdk) if sdk.isdigit() else 0
                self.set("MODEL", props["ro.product.model"])
                self.set("PLATFORM", "Fire TV" if self.fireos else "Android TV")
                self.set("FIREOS", props.get("ro.build.version.name", "") if self.fireos
                         else "Android %s" % props.get("ro.build.version.release", ""))
                if props.get("ro.product.manufacturer", "").lower() == "sony" and self.bridge.cfg["sony_ip_control"]:
                    self.sony = SonyIP(self)
                    if await self.sony.ask("E", "POWR") is None:
                        log.info("%s Sony Simple IP Control isn't answering on port %d (turn it on "
                                 "under Network > Home network > IP control)", self.ip, SonyIP.PORT)
                self.info_fetched = True
        await self.read_audio()
        await self.find_remote()
        await self.start_helper()
        return True

    async def read_audio(self):
        """AUDIO state from encoded_surround_output: 1 (never) is STEREO, anything else SURROUND.
        Read on connect and after AUDIO rather than with every status refresh."""
        out = (await self.sh(AUDIO_NOW) or "").strip()
        if out:
            self.set("AUDIO", "STEREO" if out == "1" else "SURROUND")

    async def start_helper(self):
        """Copy the key helper to the Fire TV if needed and start it."""
        async with self.helper_lock:
            if self.helper and self.helper.returncode is None:
                return
            if self.stalled_since or not os.path.exists(HELPER_DEX):
                return
            size = os.path.getsize(HELPER_DEX)
            have = await self.sh("stat -c %%s %s 2>/dev/null" % HELPER_REMOTE) or ""
            if have.strip() != str(size):
                rc, out = await self.adb.run("-s", self.serial, "push", HELPER_DEX, HELPER_REMOTE, timeout=20)
                if rc != 0:
                    log.warning("%s key helper copy failed: %s", self.ip, out[-120:])
                    return
            proc = await asyncio.create_subprocess_exec(
                self.adb.path, "-s", self.serial, "shell", HELPER_CMD,
                stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.STDOUT)
            try:
                first = await asyncio.wait_for(proc.stdout.readline(), 10)
            except asyncio.TimeoutError:
                first = b""
            if first.strip() == b"ready":
                self.helper = proc
                log.info("%s key helper running", self.ip)
                if self.fos8:
                    await self.start_search_watch()
                if not self.fireos:
                    await self.start_channel_watch()
            else:
                kill_quietly(proc)
                log.warning("%s key helper did not start: %s", self.ip, first.decode(errors="ignore").strip()[:120])

    async def stop_helper(self):
        if self.helper and self.helper.returncode is None:
            kill_quietly(self.helper)
            await self.helper.wait()
        self.helper = None
        if self.search_watch and self.search_watch.returncode is None:
            kill_quietly(self.search_watch)
            await self.search_watch.wait()
        self.search_watch = None
        if self.channel_watch and self.channel_watch.returncode is None:
            kill_quietly(self.channel_watch)
            await self.channel_watch.wait()
        self.channel_watch = None

    async def start_search_watch(self):
        """Fire OS 8: follow the home screen's search keyboard (SEARCH_WATCH_CMD), so the Pro app
        keyboard pops up however search was opened. Runs with the key helper."""
        if self.search_watch and self.search_watch.returncode is None:
            return
        proc = await asyncio.create_subprocess_exec(
            self.adb.path, "-s", self.serial, "shell", SEARCH_WATCH_CMD,
            stdin=asyncio.subprocess.DEVNULL, stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL)
        self.search_watch = proc
        asyncio.ensure_future(self.read_search_watch(proc))

    async def start_channel_watch(self):
        """Android TV: follow the tuner's log for the channel (CHANNEL_WATCH_CMD). Runs with the
        key helper."""
        if self.channel_watch and self.channel_watch.returncode is None:
            return
        proc = await asyncio.create_subprocess_exec(
            self.adb.path, "-s", self.serial, "shell", CHANNEL_WATCH_CMD,
            stdin=asyncio.subprocess.DEVNULL, stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL)
        self.channel_watch = proc
        asyncio.ensure_future(self.read_channel_watch(proc))
        # The channel already on, and the channels the log lists (about 400 KB on a Sony, so
        # beside the command shell rather than in it)
        rc, out = await self.adb.run("-s", self.serial, "shell", CHANNEL_NOW_CMD, timeout=30)
        for line in out.splitlines() if rc == 0 else ():
            self.channel_line(line)

    async def read_channel_watch(self, proc):
        while True:
            line = (await proc.stdout.readline()).decode(errors="replace")
            if not line:
                break
            if "channelSelect(" in line:
                self.tunes += 1
                rec = re.search(r"svlRecId=(\d+)", line)
                if rec and rec.group(1) in self.channels:
                    self.show_channel(*self.channels[rec.group(1)])
                else:
                    self.bridge.later(2.0, self.check_tune_named)
            else:
                self.channel_line(line)

    def learn_channel(self, rec, major, minor, name):
        ch = (major + ("." + minor if minor != "0" else ""), name.strip())
        self.channels[rec] = ch
        return ch

    def show_channel(self, number, name):
        self.tunes_named = self.tunes
        if number != self.real.get("CHANNEL", self.state.get("CHANNEL")):
            self.set("CHANNEL", number)
            self.set("PROGRAM", "")
        self.set("CHANNEL_NAME", name)

    def channel_line(self, line):
        """A tuner log line: the current channel, a channel list entry, or the programme."""
        if "ATSCChannel[" in line:
            f = dict(re.findall(r"(majorNo|minorNo|svlRecId|svcName)=([^,\]]*)", line))
            if len(f) == 4:
                ch = self.learn_channel(f["svlRecId"], f["majorNo"], f["minorNo"], f["svcName"])
                if "getCurrentChannel() " in line:
                    self.show_channel(*ch)
            return
        m = re.search(r"programTitle :(.*\S)", line)
        if m:
            self.set("PROGRAM", m.group(1).strip())

    async def check_tune_named(self):
        """2 s after a tune: if the log still hasn't named the channel, read the banner."""
        if self.tunes_named >= self.tunes:
            return
        self.tunes_named = self.tunes
        rc, out = await self.adb.run("-s", self.serial, "shell", BANNER_SCRIPT, timeout=20)
        found = dict((k, v) for v, k in re.findall(r'text="([^"]*)" resource-id="[^"]*:id/(channel_[a-z]+)"', out))
        if found.get("channel_number") and self.tunes_named == self.tunes:
            self.set("CHANNEL", found["channel_number"])
            self.set("CHANNEL_NAME", html.unescape(found.get("channel_name", "")))
            self.set("PROGRAM", html.unescape(found.get("channel_info", "")))

    async def check_search(self):
        """Fire OS 8: read the search keyboard's current state from the log before typing or
        submitting, in case the watcher hasn't caught up (a bridge that just started). Enter on
        that keyboard types the focused letter, so this decides which way to submit."""
        if not self.fos8:
            return
        out = await self.sh(SEARCH_NOW_CMD) or ""
        m = re.search(r"isKeyboardVisible=(true|false)", out)
        if m:
            self.search_open = m.group(1) == "true"

    async def read_search_watch(self, proc):
        while True:
            line = await proc.stdout.readline()
            if not line:
                break
            m = re.search(rb"isKeyboardVisible=(true|false)", line)
            if m:
                self.search_open = m.group(1) == b"true"
                self.set("KeyboardFocused", "true" if self.search_open else "false")

    async def helper_keys(self, line):
        """Send one request to the key helper; True when it pressed the keys, None when the TV
        didn't take them (typing only), else False."""
        if not self.helper or self.helper.returncode is not None or self.stalled_since:
            return False                # during a stall, keys are dropped rather than replayed later
        async with self.helper_lock:
            try:
                self.helper.stdin.write((line + "\n").encode())
                await self.helper.stdin.drain()
                ans = await asyncio.wait_for(self.helper.stdout.readline(), 10 * self.slow)
            except (asyncio.TimeoutError, ConnectionError, BrokenPipeError, OSError):
                ans = b""
        if ans.strip() == b"ok":
            return True
        if ans.strip() == b"fail":
            return False                # it answered: the request failed (text it can't type)
        if ans.strip() == b"drop":
            return None
        log.warning("%s key helper stopped answering (%s); restarting it", self.ip, ans.strip()[:60])
        await self.stop_helper()
        self.bridge.later(2.0, self.start_helper)
        return False

    async def find_remote(self):
        """Find the remote's input device and its scan codes for fast keys (FAST_KEYS)."""
        self.keydev, self.scancodes, self.key_method = None, {}, None
        dev = pick_remote(parse_input_devices(await self.sh(INPUT_DEVICES_SCRIPT, timeout=10) or ""))
        if not dev:
            log.info("%s no remote input device (only matters if the key helper stops)", self.ip)
            return
        name = "Vendor_%s_Product_%s" % (dev["vendor"], dev["product"])
        layout = parse_keylayout(await self.sh(KEYLAYOUT_SCRIPT % {"n": name}) or "", dev["keys"])
        self.scancodes = {k: layout[a] for k, a in FAST_KEYS.items() if a in layout}
        if self.scancodes:
            self.keydev = dev["path"]
            # A raw input event holds a timeval, so its size follows the shell's word size.
            env = await self.sh("getprop ro.product.cpu.abi; type print") or ""
            self.event_fmt = "<qqHHi" if "64" in env.split("\n", 1)[0] else "<llHHi"
            self.key_method = "print" if "builtin" in env else "sendevent"
        log.info("%s fast keys via %s (%s, %s): %s", self.ip, dev["path"], dev["name"],
                 self.key_method, " ".join(sorted(self.scancodes)) or "none")

    def key_command(self, names):
        """Shell command pressing these keys on the remote device with the current method."""
        d = self.keydev
        if self.key_method == "print":
            ev = lambda t, c, v: struct.pack(self.event_fmt, 0, 0, t, c, v)
            raw = b"".join(ev(1, self.scancodes[n], 1) + ev(0, 0, 0) + ev(1, self.scancodes[n], 0)
                           + ev(0, 0, 0) for n in names)
            return 'print -n "%s" > %s' % ("".join("\\0%03o" % b for b in raw), d)
        return "; ".join("sendevent %s 1 %d 1; sendevent %s 0 0 0; sendevent %s 1 %d 0; sendevent %s 0 0 0"
                         % (d, self.scancodes[n], d, d, self.scancodes[n], d) for n in names)

    async def resolve_toggle(self, names):
        """Fire OS ignores the power key (KEYCODE_POWER), so a toggle becomes sleep or wake from
        the device's own state, read fresh (from a Sony's IP control when it has one). Each
        further toggle in the batch flips it again."""
        val = await self.sony.ask("E", "POWR") if self.sony else None
        if val is not None:
            awake = val.endswith("1")
        else:
            out = await self.sh("dumpsys power 2>/dev/null | grep -m1 mWakefulness=")
            awake = "awake" in out.lower() if out else self.state.get("POWER") != "OFF"
        resolved = []
        for n in names:
            if n == "POWERTOGGLE":
                n = "POWEROFF" if awake else "POWERON"
                awake = not awake
            resolved.append(n)
        return resolved

    async def send_keys(self, names):
        """Press keys in order on the remote device when all are mapped, else one input keyevent.
        A failed method steps down (print, then sendevent) and the device is looked up again.
        Sony TVs use the remote device first: the helper and `input` wait for the app to take
        each key, and the Sony tuner app can keep them waiting 20 s or more. Other Android TV
        devices (NVIDIA SHIELD) use the helper first, like a Fire TV: their remote is a Bluetooth
        device that comes and goes."""
        mapped = self.key_method and all(n in self.scancodes for n in names)
        if not (self.remote_first and mapped) and await self.helper_keys("k " + " ".join(str(KEYS[n]) for n in names)):
            return
        while self.key_method and all(n in self.scancodes for n in names):
            out = await self.sh("{ %s; } 2>&1 | grep -q . && echo SENDFAIL" % self.key_command(names))
            if out is None:
                return                  # shell lost; the keys can't be sent either way
            if "SENDFAIL" not in out:
                return
            log.warning("%s %s keys failed on %s", self.ip, self.key_method, self.keydev)
            if self.key_method == "print":
                self.key_method = "sendevent"
            else:                       # device gone (remote re-paired?): look again next time
                self.key_method = None
                self.bridge.later(0.1, self.find_remote)
        await self.sh("input keyevent %s" % " ".join(str(KEYS[n]) for n in names))

    async def pair_start(self):
        """Put 'Allow USB debugging?' on the TV and watch for the answer for 90 s."""
        if self.shell and self.shell.returncode is None:
            self.set_pairing("device")
            return
        # A fresh connection re-shows the prompt if it was dismissed earlier.
        await self.adb.run("disconnect", self.serial, timeout=5)
        if await self.ensure_connected(force=True):
            await self.refresh()
            return
        if self.pair_task and not self.pair_task.done():
            return
        self.pair_task = asyncio.ensure_future(self.pair_watch())

    async def pair_watch(self):
        for _ in range(45):
            await asyncio.sleep(2)
            if await self.ensure_connected(force=True):
                await self.refresh()
                return
        if self.state.get("PairingState") == "awaiting_pin":
            self.set("PairingError", "Timed out waiting for Allow on the TV - start pairing again")

    async def pair_pin(self):
        # Fire OS 6/7 pairing is the on-screen prompt only; there is no PIN to submit.
        if not await self.ensure_connected(force=True) and self.state.get("PairingState") == "awaiting_pin":
            self.set("PairingError", "Fire TV has no PIN - choose Allow on the TV screen")

    async def unpair(self):
        """Savant's Unpair (Pro app Settings > Devices) is ignored so a stray tap can't cut off
        control. The pairing state is re-sent so the app keeps showing what is really true."""
        log.info("%s Unpair ignored: the Fire TV stays connected", self.ip)
        if await self.ensure_connected(force=True):
            self.set_pairing("device")

    async def close_shell(self):
        await self.stop_helper()
        if self.shell and self.shell.returncode is None:
            try:
                self.shell.stdin.write(b"exit\n")
                await asyncio.wait_for(self.shell.wait(), 2)
            except Exception:
                kill_quietly(self.shell)
        self.shell = None

    async def sh(self, cmd, timeout=8):
        """Run a command in the persistent shell and return its output (None on failure)."""
        async with self.shell_lock:
            return await self._sh(cmd, timeout * self.slow)

    async def _sh(self, cmd, timeout):
        if not self.shell or self.shell.returncode is not None:
            return None
        if self.stalled_since:
            return None                 # waiting for the Fire TV to answer: send nothing more
        self.marker_n += 1
        marker = "__MATCHSTICK_%d__" % self.marker_n
        try:
            self.shell.stdin.write(("%s; echo %s\n" % (cmd, marker)).encode())
            await self.shell.stdin.drain()
            lines = []
            while True:
                raw = await asyncio.wait_for(self.shell.stdout.readline(), timeout)
                if not raw:
                    raise ConnectionError("shell closed")
                line = raw.decode(errors="ignore").rstrip("\r\n")
                if line.endswith(marker):
                    pre = line[: -len(marker)]
                    if pre:
                        lines.append(pre)
                    return "\n".join(lines)
                lines.append(line)
        except asyncio.TimeoutError:
            # Asleep or a Wi-Fi nap: tearing the connection down here is what leaves the Fire TV
            # holding a dead one, so hold it and wait for this command's answer instead.
            self.stalled_since = time.monotonic()
            log.warning("%s no answer in %ds (%s); holding the connection until it answers",
                        self.ip, timeout, cmd.split(None, 1)[0])
            self.set("LAST_ERROR", "Fire TV not answering (asleep or off Wi-Fi?) - waiting for it")
            asyncio.ensure_future(self.wait_out_stall(marker))
            return None
        except (ConnectionError, BrokenPipeError, OSError) as e:
            self.shell_lost(e)
            return None

    def shell_lost(self, e):
        log.warning("%s shell lost (%s)", self.ip, e.__class__.__name__)
        if self.shell:
            kill_quietly(self.shell)
        self.shell = None
        self.set("ONLINE", "0")
        self.set("ADB", "OFFLINE")

    async def wait_out_stall(self, marker):
        """Read the stalled command's answer whenever it comes; give up after stall_hold_seconds."""
        hold = self.bridge.cfg["stall_hold_seconds"]
        shell = self.shell
        try:
            while True:
                left = hold - (time.monotonic() - self.stalled_since)
                if left <= 0:
                    raise asyncio.TimeoutError()
                raw = await asyncio.wait_for(shell.stdout.readline(), left)
                if not raw:
                    raise ConnectionError("shell closed")
                if raw.decode(errors="ignore").rstrip("\r\n").endswith(marker):
                    break
        except (asyncio.TimeoutError, ConnectionError, OSError) as e:
            if isinstance(e, asyncio.TimeoutError):
                log.warning("%s no answer for %ds; reconnecting", self.ip, hold)
            else:
                log.warning("%s connection dropped after %ds without an answer; reconnecting",
                            self.ip, time.monotonic() - self.stalled_since)
            self.stalled_since = None
            if self.shell is shell:
                self.shell_lost(e)
            return
        log.info("%s answering again after %ds", self.ip, time.monotonic() - self.stalled_since)
        self.stalled_since = None
        self.set("LAST_ERROR", "")
        await self.start_helper()       # in case it was stopped during the stall
        await self.refresh()

    # ---- work ------------------------------------------------------------
    async def run(self):
        while True:
            item = await self.queue.get()
            # Merge a burst of plain key presses into one `input keyevent A B C` call;
            # each `input` start costs a few hundred ms on the Fire TV.
            batch = [item]
            if item[0] == "KEY":
                while not self.queue.empty() and len(batch) < 10:
                    nxt = self.queue.get_nowait()
                    if nxt[0] != "KEY":
                        await self.execute_batch(batch)
                        batch = [nxt]
                        break
                    batch.append(nxt)
            await self.execute_batch(batch)

    async def execute_batch(self, batch):
        kind = batch[0][0]
        if kind == "KEY" and self.sony and POWER_KEYS & {name for _, name in batch}:
            # Sony power goes by Simple IP Control first: in deep standby the TV may not answer ADB.
            names = [name for _, name in batch]
            if "POWERTOGGLE" in names:
                names = await self.resolve_toggle(names)
            names = await self.sony_power(names)
            self.bridge.later(1.0, self.refresh)
            self.bridge.later(3.0, self.refresh)
            if not names:
                return
            batch = [("KEY", name) for name in names]
        if not await self.ensure_connected(force=True):
            return
        if kind == "KEY":
            names = [name for _, name in batch]
            if "POWERTOGGLE" in names:
                names = await self.resolve_toggle(names)
            if self.fos8 and "SEARCH" in names:
                await self.fos8_keys(names)
            elif not self.fireos and {"SEARCH", "SETTINGS"} & set(names):
                await self.atv_keys(names)
            else:
                if LEAVES_SEARCH & set(names):
                    self.search_open = False
                await self.send_keys(names)
            if any(name in POWER_KEYS for _, name in batch):
                self.bridge.later(1.0, self.refresh)
                self.bridge.later(3.0, self.refresh)
            else:
                self.bridge.later(1.0, self.refresh)
            return
        for kind, arg in batch:
            if kind == "KEYCODE":
                if not await self.helper_keys("k %d" % arg):
                    await self.sh("input keyevent %d" % arg)
                self.bridge.later(1.0, self.refresh)
            elif kind == "HOLD":
                if not await self.helper_keys("l %d" % KEYS[arg]):
                    await self.sh("input keyevent --longpress %d" % KEYS[arg])
            elif kind == "AUDIO":
                await self.sh((AUDIO_MODES if self.fireos else AUDIO_ATV)[arg])
                await self.read_audio()
                log.info("%s audio %s", self.ip, self.state.get("AUDIO", "?"))
            elif kind == "LAUNCH":
                self.search_open = False
                pkg = await self.pick_package(arg) if isinstance(arg, list) else arg
                if pkg.startswith("action:"):
                    out = await self.sh("am start -a %s 2>&1 | grep -q '^Error' && echo NOLAUNCH"
                                        % shlex.quote(pkg[len("action:"):]), timeout=12)
                else:
                    q = shlex.quote(pkg)
                    out = await self.sh(
                        "c=$(cmd package resolve-activity --brief -c android.intent.category.LEANBACK_LAUNCHER %s"
                        " 2>/dev/null | tail -n1); case \"$c\" in */*) am start -n \"$c\" >/dev/null 2>&1;; "
                        "*) monkey -p %s -c android.intent.category.LAUNCHER 1 2>&1 | grep -q 'No activities'"
                        " && echo NOLAUNCH;; esac" % (q, q),
                        timeout=12)
                if out and "NOLAUNCH" in out:
                    self.set("LAST_ERROR", "Can't launch %s - not installed or has no launcher entry" % pkg)
                self.bridge.later(2.0, self.refresh)
            elif kind == "LIVETV":
                await self.live_tv(arg)
            elif kind == "SONY":
                await self.sony_command(*arg)
            elif kind == "TEXT":
                await self.type_text(arg)
            elif kind == "ENTER":
                await self.enter()
            elif kind == "SENDTEXT":
                # Like the Savant Pro app keyboard on Apple TV: the box ends up holding exactly
                # this text. It isn't submitted: each app's search and text screens differ (where
                # the results or the Search/Done button are), so the user picks with the remote.
                # ENTER is still there for a button or workflow that wants to submit.
                if not self.fireos:
                    # From Google TV's home screen or search there is no text box: the text goes
                    # to Google's search instead. In an app's own text box, replace the text.
                    out = await self.sh("if %s; then %s; echo QUERY; fi" % (ATV_IN_SEARCH, ATV_QUERY % shlex.quote(arg)),
                                        timeout=15) or ""
                    if "QUERY" not in out:
                        await self.sh(CLEAR_SCRIPT, timeout=10)
                        await self.type_text(arg)
                    self.bridge.later(2.0, self.refresh)
                    continue
                await self.check_search()
                if self.search_open:
                    # Search opened with the remote leaves focus on the menu's search icon, where
                    # typed keys are ignored and the Deletes that clear the box act as Back (to
                    # Home). Open it again Matchstick's way, so focus is on the keyboard's "a".
                    await self.sh(SEARCH_FOS8, timeout=10)
                await self.sh(CLEAR_FOS8 if self.search_open else CLEAR_SCRIPT, timeout=10)
                await self.type_text(arg)
                self.bridge.later(1.0, self.refresh)
            elif kind == "CLEARTEXT":
                await self.check_search()
                out = await self.sh(CLEAR_FOS8 if self.search_open else CLEAR_SCRIPT, timeout=10)
                if out and "NOKEYBOARD" in out:
                    self.set("LAST_ERROR", "CLEARTEXT: no text box on screen")
                self.bridge.later(1.0, self.refresh)
            elif kind == "LISTAPPS":
                self.packages = None
                out = await self.sh(APPS_SCRIPT, timeout=10) or ""
                self.set("AvailableApps", json.dumps(parse_apps(out)))
            elif kind == "REFRESH":
                self.refresh_queued = False
                await self.refresh_now()

    async def fos8_keys(self, names):
        """Fire OS 8: SEARCH opens the search tab by moving there; other keys are sent as usual."""
        for name in names:
            if name == "SEARCH":
                await self.sh(SEARCH_FOS8, timeout=10)
                self.search_open = True
                self.set("KeyboardFocused", "true")
            else:
                if name in LEAVES_SEARCH:
                    self.search_open = False
                await self.send_keys([name])
        self.bridge.later(1.0, self.refresh)

    async def sony_power(self, names):
        """Sony: POWERON and POWEROFF through Simple IP Control (it also wakes the TV from deep
        standby, where ADB can't reach it). Returns the keys still to send by ADB.
        POWERON waits until the TV has been off SONY_MIN_OFF, so it isn't woken mid-shutdown."""
        rest = []
        for name in names:
            if name == "POWEROFF" and self.sony:
                if await self.sony.ask("C", "POWR", "%016d" % 0) is not None:
                    self.sony_off_at = time.monotonic()
                    self.set("POWER", "OFF")
                    continue
            if name == "POWERON" and self.sony:
                # Savant sends PowerOn with every source change. Sony's own Savant profile only
                # sends it when the TV is off; so does this, asking the TV first.
                if await self.sony.ask("E", "POWR") == "0" * 15 + "1":
                    self.set("POWER", "ON")
                    continue
                wait = self.sony_off_at + SONY_MIN_OFF - time.monotonic() if self.sony_off_at else 0
                if wait > 0:
                    log.info("%s TV went off %.0fs ago; waiting %.0fs before PowerOn",
                             self.ip, SONY_MIN_OFF - wait, wait)
                    await asyncio.sleep(wait)
                if await self.sony.ask("C", "POWR", "%016d" % 1) is not None:
                    self.set("POWER", "ON")
                    continue
            rest.append(name)
        return rest

    def sony_state(self, cmd, val):
        """A Sony answer or change notice: POWR, VOLU, AMUT, INPT."""
        if cmd == "POWR":
            if not val.endswith("1") and self.state.get("POWER") != "OFF":
                self.sony_off_at = time.monotonic()     # off by any means (the TV's remote too)
            self.set("POWER", "ON" if val.endswith("1") else "OFF")
        elif cmd == "VOLU" and val.isdigit():
            self.set("VOLUME", str(int(val)))
        elif cmd == "AMUT":
            self.set("MUTE", "ON" if val.endswith("1") else "OFF")
        elif cmd == "INPT" and val.isdigit():
            kind, n = int(val[:8]), int(val[8:])
            self.set("INPUT", SONY_INPUT_NAMES.get(kind, "Input %d" % kind).replace("%d", str(n)))
        elif cmd == "INPT":             # no input number: the tuner or an app
            self.set("INPUT", "TV" if self.real.get("APP_PACKAGE") == "com.sony.dtv.tvx" else "Android TV")

    async def sony_command(self, what, arg):
        """INPUT, SETVOLUME, MUTEON and MUTEOFF on a Sony (Simple IP Control)."""
        if not self.sony:
            self.set("LAST_ERROR", "%s needs a Sony TV with Simple IP Control" % what)
            return
        if what == "INPUT":
            kind, n = SONY_INPUTS[arg]
            ok = await self.sony.ask("C", "INPT", "%08d%08d" % (kind, n))
            if ok is not None:
                self.set("INPUT", SONY_INPUT_NAMES[kind].replace("%d", str(n)))
        elif what == "SETVOLUME":
            ok = await self.sony.ask("C", "VOLU", "%016d" % arg)
        else:
            ok = await self.sony.ask("C", "AMUT", "%016d" % (what == "MUTEON"))
        if ok is None:
            self.set("LAST_ERROR", "Sony TV didn't accept %s (is Simple IP Control on?)" % what)
        self.bridge.later(1.0, self.refresh)

    async def type_text(self, text):
        """Type into the focused text box: by the key helper (no Java start per call, which
        takes 1.5-3 s on a Sony TV), else `input text`."""
        ok = await self.helper_keys("t " + text) if "\n" not in text else False
        if ok:
            return
        if ok is None:
            # Not `input text`: it waits on the same app (seen for 40 s on a Sony with search
            # still starting after a restart), and could type the start of the text twice.
            self.set("LAST_ERROR", "TEXT: the TV didn't take the keys (is a text box open?)")
            return
        await self.sh("input text %s" % text_for_input(text), timeout=20)

    async def atv_keys(self, names):
        """Android TV: SEARCH and SETTINGS open with their intents; other keys as usual."""
        for name in names:
            if name == "SEARCH":
                await self.sh(ATV_SEARCH)
            elif name == "SETTINGS":
                await self.sh(ATV_SETTINGS)
            else:
                await self.send_keys([name])
        self.bridge.later(1.5, self.refresh)

    async def pick_package(self, candidates):
        """The first of an alias's packages that is installed (the first if none is)."""
        if self.packages is None:
            out = await self.sh("pm list packages 2>/dev/null", timeout=15) or ""
            self.packages = set(re.findall(r"package:(\S+)", out)) or None
        for pkg in candidates:
            if self.packages and pkg in self.packages:
                return pkg
        return candidates[0]

    async def live_tv(self, target):
        """LIVETV: the configured key or app; on Android TV with the default setting, the tuner."""
        if not self.fireos and target == DEFAULTS["live_tv"]:
            await self.sh(ATV_LIVETV, timeout=12)
            if self.sony:
                self.set("INPUT", "TV")
            self.bridge.later(2.0, self.refresh)
        elif target.lower().startswith("key:"):
            await self.queue.put(("KEYCODE", int(target[4:])))
        else:
            await self.queue.put(("LAUNCH", self.bridge.resolve_app(target) or target))

    async def enter(self):
        await self.check_search()
        if self.search_open:
            await self.sh(ENTER_FOS8, timeout=10)
            self.search_open = False
            self.bridge.later(2.0, self.refresh)
            return
        out = await self.sh(ENTER_SCRIPT, timeout=15)
        if out and "NOSUGGEST" in out:
            self.set("LAST_ERROR", "ENTER: no search suggestions on screen to open")
        self.bridge.later(2.0, self.refresh)

    async def refresh(self):
        if not self.fireos:
            # Android TV: read status beside the command queue, in its own adb shell. On a Sony
            # short of memory a status read takes 2-14 s, and commands would wait behind it.
            if self.refresh_task and not self.refresh_task.done():
                self.refresh_again = True
            else:
                self.refresh_task = asyncio.ensure_future(self.refresh_aside())
            return
        # One waiting refresh is enough: repeated ones would pile up ahead of the user's commands.
        if not self.refresh_queued:
            self.refresh_queued = True
            await self.queue.put(("REFRESH", None))

    async def refresh_aside(self):
        while True:
            self.refresh_again = False
            if not self.shell or self.stalled_since:
                return
            rc, out = await self.adb.run("-s", self.serial, "shell", STATUS_SCRIPT, timeout=15 * self.slow)
            if rc == 0:
                await self.refresh_now(out)
            if not self.refresh_again:
                return

    async def refresh_now(self, out=None):
        if out is None:
            out = await self.sh(STATUS_SCRIPT)
        if out is None:
            return
        st = parse_status(out)
        for k in ("POWER", "PLAYBACK"):
            if k in st:
                self.set(k, st[k])
        if st.get("POWER") == "OFF":
            self.set("PLAYBACK", "STOPPED")
        if "APP_PACKAGE" in st:
            self.set("APP_PACKAGE", st["APP_PACKAGE"])
            self.set("APP_NAME", friendly_name(st["APP_PACKAGE"]))
        if st.get("APP_PACKAGE") not in (None, "com.amazon.tv.launcher") or st.get("POWER") == "OFF":
            self.search_open = False    # left the home screen app, so the search tab is gone
        self.set("KeyboardFocused", "true" if st["KEYBOARD"] or self.search_open else "false")
        if self.sony:
            for cmd in ("VOLU", "AMUT", "INPT"):
                await self.sony.ask("E", cmd)

    async def poll_loop(self):
        idle = self.bridge.cfg["idle_disconnect_minutes"] * 60
        while True:
            await asyncio.sleep(self.bridge.cfg["poll_seconds"])
            if self.stalled_since:
                continue                # wait_out_stall is listening for the Fire TV
            if self.subscribers:
                self.last_wanted = time.monotonic()
                if await self.ensure_connected():
                    await self.refresh()
            elif time.monotonic() - self.last_wanted > idle and self.shell:
                log.info("%s idle, closing ADB", self.ip)
                await self.close_shell()

    async def stop(self):
        self.worker.cancel()
        self.poller.cancel()
        if self.sony:
            await self.sony.close()
        await self.close_shell()
        await self.adb.run("disconnect", self.serial, timeout=3)
        await self.relay.stop()


# --------------------------------------------------------------------------- bridge

class Bridge:
    def __init__(self, cfg, adb):
        self.cfg = cfg
        self.adb = adb
        self.devices = {}
        self.writers = set()
        self.server = None
        self.stopping = asyncio.Event()
        self.allowed_devices = set(cfg.get("allowed_devices") or [])
        self.allowed_clients = set(cfg.get("allowed_clients") or [])

    # ---- output ---------------------------------------------------------
    def send(self, writer, line):
        try:
            writer.write((line + "\r\n").encode())
        except Exception:
            pass

    def publish(self, ip, key, value):
        dev = self.devices.get(ip)
        if not dev:
            return
        for w in list(dev.subscribers):
            if w.is_closing():
                dev.subscribers.discard(w)
            else:
                self.send(w, "%s=%s" % (key, value))

    def later(self, delay, coro_fn):
        async def _go():
            await asyncio.sleep(delay)
            await coro_fn()
        asyncio.ensure_future(_go())

    # ---- device lookup ----------------------------------------------------
    def device_ok(self, ip):
        try:
            addr = ipaddress.ip_address(ip)
        except ValueError:
            return False
        if self.allowed_devices:
            return ip in self.allowed_devices
        return addr.is_private and not addr.is_loopback

    def device(self, ip):
        dev = self.devices.get(ip)
        if not dev:
            dev = FireTV(self, ip)
            self.devices[ip] = dev
        return dev

    # ---- commands ----------------------------------------------------------
    async def command(self, line, writer):
        parts = line.split(None, 2)
        cmd = parts[0].upper()
        if cmd == "PING":
            self.send(writer, "PONG")
            return
        if cmd == "VERSION":
            self.send(writer, "BRIDGE_VERSION=%s" % VERSION)
            return
        if len(parts) < 2:
            self.send(writer, "LAST_ERROR=Missing Fire TV IP in '%s' - set the IP state variable" % cmd)
            return
        ip, arg = parts[1].strip(), (parts[2].strip() if len(parts) > 2 else "")
        if not self.device_ok(ip):
            self.send(writer, "LAST_ERROR=IP %s not allowed (private LAN addresses only, or see allowed_devices)" % ip)
            return
        dev = self.device(ip)
        new_sub = writer not in dev.subscribers
        dev.subscribers.add(writer)
        dev.last_wanted = time.monotonic()
        if new_sub:
            self.send(writer, "BRIDGE_VERSION=%s" % VERSION)
            dev.resend(writer)

        double = arg.strip().lower() if cmd == "HOME" else ""
        if cmd == "HOME" and double not in ("off", "none") and self.cfg["home_double_press_seconds"] > 0:
            # The Apple TV service only has Home (the app's TV button): a quick second press does
            # the double action (the Keyboard profile's Double Home Action, default Live TV). The
            # first press has already gone Home, so single presses aren't delayed.
            now = time.monotonic()
            if now - dev.last_home < self.cfg["home_double_press_seconds"]:
                dev.last_home = 0.0
                cmd, arg = "LIVETV", (arg.strip() if double not in ("", "livetv") else "")
            else:
                dev.last_home = now
        if cmd == "LIVETV":
            target = arg.strip()
            if target.lower() in ("", "livetv"):
                target = str(self.cfg["live_tv"])
            if target.lower().startswith("key:") and not target[4:].isdigit():
                self.send(writer, "LAST_ERROR=Bad key code in '%s'" % target)
            else:
                await dev.queue.put(("LIVETV", target))
        elif cmd in KEYS:
            await dev.queue.put(("KEY", cmd))
        elif cmd == "HOLD":
            key = arg.upper()
            if key in KEYS:
                await dev.queue.put(("HOLD", key))
            else:
                self.send(writer, "LAST_ERROR=Unknown key for HOLD: %s" % arg)
        elif cmd == "LAUNCH":
            pkg = self.resolve_app(arg)
            if pkg:
                await dev.queue.put(("LAUNCH", pkg))
            else:
                self.send(writer, "LAST_ERROR=Unknown app '%s' - add it to app_aliases or use its package name" % arg)
        elif cmd == "CHANNEL":
            # CHANNEL <ip> 13.1 (or 13-1, or 7): the digits, the dot and the centre button,
            # sent together so the TV tunes at once.
            m = re.fullmatch(r"(\d{1,4})(?:[.\-](\d{1,4}))?", arg)
            if not m:
                self.send(writer, "LAST_ERROR=Bad channel '%s' - use a number like 13.1" % arg)
            else:
                keys = ["NUM" + d for d in m.group(1)]
                if m.group(2):
                    keys += ["DOT"] + ["NUM" + d for d in m.group(2)]
                for k in keys + ["NUMBERENTER"]:
                    await dev.queue.put(("KEY", k))
        elif cmd == "INPUT":
            name = norm_alias(arg)
            if name in ("tv", "antenna", "tuner", "livetv"):
                await dev.queue.put(("LIVETV", str(DEFAULTS["live_tv"])))
            elif name in SONY_INPUTS:
                await dev.queue.put(("SONY", ("INPUT", name)))
            else:
                self.send(writer, "LAST_ERROR=Unknown input '%s' - use hdmi1-hdmi4, tv, video1, "
                                  "video2, component or mirroring" % arg)
        elif cmd == "SETVOLUME":
            if arg.isdigit() and int(arg) <= 100:
                await dev.queue.put(("SONY", ("SETVOLUME", int(arg))))
            else:
                self.send(writer, "LAST_ERROR=SETVOLUME needs a level from 0 to 100")
        elif cmd in ("MUTEON", "MUTEOFF"):
            await dev.queue.put(("SONY", (cmd, None)))
        elif cmd == "AUDIO":
            mode = AUDIO_NAMES.get(norm_alias(arg))
            if mode:
                await dev.queue.put(("AUDIO", mode))
            else:
                self.send(writer, "LAST_ERROR=Unknown audio mode '%s' - use stereo or surround" % arg)
        elif cmd == "TEXT":
            if arg:
                await dev.queue.put(("TEXT", arg))
        elif cmd == "ENTER":
            await dev.queue.put(("ENTER", None))
        elif cmd == "SENDTEXT":
            await dev.queue.put(("SENDTEXT", arg))
        elif cmd in ("CLEARTEXT", "LISTAPPS"):
            await dev.queue.put((cmd, None))
        elif cmd == "PAIRSTART":
            await dev.pair_start()
        elif cmd == "PAIRPIN":
            await dev.pair_pin()
        elif cmd == "UNPAIR":
            await dev.unpair()
        elif cmd == "DISCOVER":
            if await dev.ensure_connected(force=True):
                await dev.refresh()
        elif cmd == "POLL":
            await dev.ensure_connected()
            await dev.refresh()
        elif cmd == "STATUS":
            dev.resend(writer)
        else:
            self.send(writer, "LAST_ERROR=Unknown command %s" % cmd)

    def resolve_app(self, name):
        if not name:
            return None
        if re.fullmatch(r"[A-Za-z][A-Za-z0-9_]*(\.[A-Za-z0-9_]+)+", name):
            return name
        return self.cfg["app_aliases"].get(norm_alias(name))

    # ---- connections ----------------------------------------------------------
    async def client(self, reader, writer):
        peer = writer.get_extra_info("peername") or ("?", 0)
        if self.allowed_clients and peer[0] not in self.allowed_clients:
            log.warning("rejected client %s", peer[0])
            writer.close()
            return
        log.info("client connected %s:%s", *peer[:2])
        self.writers.add(writer)
        buf = b""
        try:
            while True:
                try:
                    chunk = await asyncio.wait_for(reader.read(1024), timeout=0.3 if buf else None)
                except asyncio.TimeoutError:
                    chunk = b"\n"      # no terminator arrived: a pause ends the command
                if not chunk:
                    break
                buf += chunk
                parts = re.split(rb"[\r\n]+", buf)
                buf = parts.pop()
                if len(buf) > 4096:
                    buf = b""
                for part in parts:
                    line = part.decode(errors="ignore").strip()
                    if line:
                        # Log what each client asked for (the port tells Savant's lasting
                        # connections from one-off firetvctl ones); timer traffic only at debug.
                        quiet = line.split(None, 1)[0].upper() in QUIET_COMMANDS
                        (log.debug if quiet else log.info)("<- %s:%s %s", peer[0], peer[1], line)
                        try:
                            await self.command(line, writer)
                        except Exception:
                            log.exception("command failed: %s", line)
                await writer.drain()
        except (ConnectionError, asyncio.CancelledError):
            pass
        finally:
            self.writers.discard(writer)
            for dev in self.devices.values():
                dev.subscribers.discard(writer)
            try:
                writer.close()
            except Exception:
                pass
            log.info("client disconnected %s:%s", *peer[:2])

    async def watchdog(self):
        limit = self.cfg.get("memory_limit_mb") or 0
        while limit:
            await asyncio.sleep(60)
            rss = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
            mb = rss / (1024 * 1024) if sys.platform == "darwin" else rss / 1024
            if mb > limit:
                log.error("memory %.0f MB over limit %d MB - exiting for restart", mb, limit)
                self.stopping.set()
                return

    async def serve(self):
        await self.adb.run("start-server", timeout=15)
        self.server = await asyncio.start_server(
            self.client, self.cfg["listen_host"], self.cfg["listen_port"])
        log.info("Fire TV bridge %s listening on %s:%s (adb: %s)", VERSION,
                 self.cfg["listen_host"], self.cfg["listen_port"], self.adb.path)
        wd = asyncio.ensure_future(self.watchdog())
        await self.stopping.wait()
        wd.cancel()
        log.info("shutting down")
        self.server.close()
        await self.server.wait_closed()
        for w in list(self.writers):
            w.close()
        for dev in list(self.devices.values()):
            await dev.stop()
        await self.adb.run("kill-server", timeout=5)
        log.info("stopped")


# --------------------------------------------------------------------------- main

def setup_logging(cfg, foreground):
    level = getattr(logging, str(cfg.get("log_level", "INFO")).upper(), logging.INFO)
    log.setLevel(level)
    fmt = logging.Formatter("%(asctime)s %(levelname)s %(message)s")
    path = cfg.get("log_file")
    if path:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        h = logging.handlers.RotatingFileHandler(path, maxBytes=1_000_000, backupCount=3)
        h.setFormatter(fmt)
        log.addHandler(h)
    if foreground or not path:
        s = logging.StreamHandler()
        s.setFormatter(fmt)
        log.addHandler(s)


def main():
    import argparse
    ap = argparse.ArgumentParser(description="Matchstick - Fire TV bridge for Savant")
    ap.add_argument("-c", "--config", default=DEFAULT_CONFIG)
    ap.add_argument("-f", "--foreground", action="store_true", help="also log to the terminal")
    ap.add_argument("--version", action="version", version=VERSION)
    args = ap.parse_args()

    cfg = load_config(args.config)
    setup_logging(cfg, args.foreground)
    adb_path = find_adb(cfg)
    if not adb_path:
        log.error("adb not found. Run install.sh (it downloads Android platform-tools) "
                  "or set adb_path in config.json.")
        sys.exit(2)

    loop = asyncio.new_event_loop()
    asyncio.set_event_loop(loop)
    bridge = Bridge(cfg, ADB(adb_path))
    for sig in (signal.SIGTERM, signal.SIGINT):
        loop.add_signal_handler(sig, bridge.stopping.set)
    try:
        loop.run_until_complete(bridge.serve())
    finally:
        loop.close()


if __name__ == "__main__":
    main()
