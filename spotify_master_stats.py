#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
spotify_master_stats.py  v2.0
=============================
Lifetime stats from your Spotify "Extended Streaming History" export.

What it does
  * Reads every Streaming_History_Audio_*.json and Streaming_History_Video_*.json
    (searches sub-folders too, handles old and new Spotify field names).
  * Prints the full pretty report (also saved to spotify_report.txt):
    lifetime totals, per-year totals, per-month timelines, peak day / peak month
    for every year and for all time (with top artists/songs/albums for each),
    platform share, hourly clock, audio vs video, and most-skipped lists.
  * Writes music_stats_data.json  -> this is the file the Music Stats App loads.
  * Cross-checks your export against Spotify Wrapped 2026 (Jan 1 - Nov 15).

Run it
    python spotify_master_stats.py
    python spotify_master_stats.py "C:\\path\\to\\Spotify Extended Streaming History"
    python spotify_master_stats.py --quiet          (JSON + report file only)
    python spotify_master_stats.py --fixed-est      (always UTC-5, no daylight saving)

Then copy music_stats_data.json into the  data/  folder of your GitHub Pages repo
(next to index.html). The app picks it up on the next page load - no HTML upload.
"""
import argparse
import glob
import json
import os
import sys
from collections import defaultdict, namedtuple
from datetime import datetime, timedelta, timezone

VERSION = "2.0"

# ----------------------------------------------------------------------------
# SETTINGS
# ----------------------------------------------------------------------------
DEFAULT_FOLDER = (
    r"C:\Users\bdayb\OneDrive\Desktop\Claude\Claude Apps\Music Stats App"
    r"\Spotify Wrapped\Top Songs All-Time\Spotify Extended Streaming History (1)"
    r"\Spotify Extended Streaming History"
)
DEFAULT_TZ = "America/New_York"   # Eastern time WITH daylight saving (Georgia)
TOP_N = 10                        # rows in every console table
JSON_TOP_N = 25                   # rows kept per all-time list in the JSON
FULL_LISTEN_MS = 30_000           # Spotify counts a "stream" at 30 seconds

# ----------------------------------------------------------------------------
# SPOTIFY WRAPPED 2026 (read from your screenshots/recordings, Dec 2-3 2026)
# ----------------------------------------------------------------------------
WRAPPED_2026 = {
    "window": ("2026-01-01", "2026-11-15"),
    "minutes": 32338,
    "top_percent_of_listeners": 9,
    "songs_total": 4225,
    "artists_total": 1285,
    "albums_total": 97,
    "genres_total": 280,
    "playlists_total": 88,
    "listening_age": 19,
    "top_artists": ["Destroy Lonely", "Ken Carson", "Drake", "The Kid LAROI", "Future"],
    "top_artist_minutes": {"Destroy Lonely": 2346},
    "top_albums": [
        ("LOVE LASTS FOREVER V2.5", "Destroy Lonely", 955),
        ("OCTANE", "Don Toliver", None),
        ("THE FIRST TIME (DELUXE VERSION)", "The Kid LAROI", None),
        ("Half Blood (BloodLuxe)", "slayr", None),
        ("BEFORE I FORGET (DELUXE)", "The Kid LAROI", None),
    ],
    # (title, artists as Spotify shows them, Wrapped "listens")
    "top_songs": [
        ("Let King Tonka Talk", "Yeat, King Kylie", 72),
        ("ON NOTHING", "Yeat", 41),
        ("drop dead", "Olivia Rodrigo", 40),
        ("I CONDEMN", "The Kid LAROI", 35),
        ("E85", "Don Toliver", 34),
        ("MOVE YOUR BODY", "The Kid LAROI", 33),
        ("like JENNIE", "JENNIE", 32),
        ("Jennifer's Body", "Julia Wolf", 31),
        ("Ca$ino", "Baby Keem", 30),
        ("GIRLS", "The Kid LAROI", 30),
        ("No Face", "Drake", 28),
        ("Radio", "Future", 28),
        ("Catch You Up", "Spike Fearn", 26),
        ("BreakTheRules!", "Ski Mask The Slump God", 26),
        ("COME DOWN", "The Kid LAROI", 25),
        ("ME + YOU", "The Kid LAROI", 23),
        ("Body", "Don Toliver", 23),
        ("90210 (feat. Kacy Hill)", "Travis Scott, Kacy Hill", 22),
        ("LOVE HURTS (with Lil Uzi Vert)", "Destroy Lonely, Lil Uzi Vert", 22),
        ("Trade Places", "Jack Harlow", 22),
        ("RATHER BE (feat. Lithe)", "The Kid LAROI, Lithe", 21),
        ("Blakk Rokkstar", "Ken Carson", 21),
        ("FOREVER", "Destroy Lonely", 21),
        ("PRIVATE", "The Kid LAROI", 21),
        ("Made It On Our Own", "Yeat, EsDeeKid", 21),
    ],
}

Event = namedtuple("Event", "local ms artist track album platform skipped video")


# ----------------------------------------------------------------------------
# LOADING
# ----------------------------------------------------------------------------
def get_tz(fixed_est):
    """Return (tzinfo, label). Falls back to fixed UTC-5 if zoneinfo is missing."""
    if not fixed_est:
        try:
            from zoneinfo import ZoneInfo
            return ZoneInfo(DEFAULT_TZ), DEFAULT_TZ
        except Exception:
            print("! zoneinfo/tzdata not available (run: pip install tzdata) "
                  "- using fixed UTC-5 instead.")
    return timezone(timedelta(hours=-5)), "UTC-5 (fixed EST)"


def parse_ts(entry):
    ts = entry.get("ts")
    if ts:
        try:
            return datetime.strptime(ts, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
        except ValueError:
            pass
    et = entry.get("endTime")  # very old export format
    if et:
        try:
            return datetime.strptime(et, "%Y-%m-%d %H:%M").replace(tzinfo=timezone.utc)
        except ValueError:
            pass
    return None


def names(entry):
    artist = entry.get("master_metadata_album_artist_name") or entry.get("artistName")
    track = entry.get("master_metadata_track_name") or entry.get("trackName")
    album = entry.get("master_metadata_album_album_name") or entry.get("albumName")
    if not track and entry.get("episode_name"):
        track = entry.get("episode_name")
        artist = entry.get("episode_show_name") or "Podcast"
        album = "Podcast"
    if not track and entry.get("audiobook_chapter_title"):
        track = entry.get("audiobook_chapter_title")
        artist = entry.get("audiobook_title") or "Audiobook"
        album = "Audiobook"
    return (artist or "Unknown Artist", track or "Unknown Track", album or "Unknown Album")


def load_events(folder, tz, skip_flag_only):
    pattern_a = os.path.join(folder, "**", "Streaming_History_Audio_*.json")
    pattern_v = os.path.join(folder, "**", "Streaming_History_Video_*.json")
    files = sorted(set(glob.glob(pattern_a, recursive=True) + glob.glob(pattern_v, recursive=True)))
    if not files:
        print("ERROR: no Streaming_History_Audio_*.json / Streaming_History_Video_*.json "
              "files found in:\n  " + folder)
        sys.exit(1)
    events, bad_files, skipped_rows = [], [], 0
    for path in files:
        is_video = "Video" in os.path.basename(path)
        try:
            with open(path, "r", encoding="utf-8") as fh:
                rows = json.load(fh)
        except Exception as exc:
            bad_files.append((os.path.basename(path), str(exc)))
            continue
        for e in rows:
            when = parse_ts(e)
            if when is None:
                skipped_rows += 1
                continue
            ms = e.get("ms_played", e.get("msPlayed", 0)) or 0
            artist, track, album = names(e)
            skipped = bool(e.get("skipped")) if skip_flag_only else (
                bool(e.get("skipped")) or e.get("reason_end") == "fwdbtn")
            events.append(Event(when.astimezone(tz), int(ms), artist, track, album,
                                e.get("platform") or "Unknown Device", skipped, is_video))
    return events, files, bad_files, skipped_rows


# ----------------------------------------------------------------------------
# AGGREGATION HELPERS
# ----------------------------------------------------------------------------
def tally(events):
    """Return artists, songs, albums dicts: key -> [ms, streams, listens, skips]."""
    artists, songs, albums = {}, {}, {}
    for e in events:
        for table, key in ((artists, e.artist),
                           (songs, (e.track, e.artist)),
                           (albums, (e.album, e.artist))):
            row = table.get(key)
            if row is None:
                row = table[key] = [0, 0, 0, 0]
            row[0] += e.ms
            row[1] += 1
            row[2] += 1 if e.ms >= FULL_LISTEN_MS else 0
            row[3] += 1 if e.skipped else 0
    return artists, songs, albums


def ranked(table, by=0):
    return sorted(table.items(), key=lambda kv: (-kv[1][by], str(kv[0])))


def mins(ms):
    return round(ms / 60000.0, 1)


def pack_tops(events, n):
    artists, songs, albums = tally(events)
    return {
        "artists": [{"name": k, "minutes": mins(v[0]), "streams": v[1]}
                    for k, v in ranked(artists)[:n]],
        "songs": [{"title": k[0], "artist": k[1], "minutes": mins(v[0]),
                   "streams": v[1], "listens": v[2]} for k, v in ranked(songs)[:n]],
        "albums": [{"album": k[0], "artist": k[1], "minutes": mins(v[0])}
                   for k, v in ranked(albums)[:n]],
    }


def peak_of(totals):
    if not totals:
        return None
    return max(totals.items(), key=lambda kv: (kv[1], kv[0]))  # (key, ms)


def platform_family(raw):
    p = (raw or "").lower()
    if "android" in p:
        return "Android"
    if "ios" in p or "iphone" in p or "ipad" in p:
        return "iOS"
    if "windows" in p:
        return "Windows"
    if "os x" in p or "macos" in p or "mac" in p:
        return "macOS"
    if "web" in p:
        return "Web Player"
    if "linux" in p:
        return "Linux"
    if any(w in p for w in ("tv", "cast", "playstation", "xbox", "sonos", "car", "echo", "alexa")):
        return "TV / Console / Speaker / Car"
    return "Other / Unknown"


# ----------------------------------------------------------------------------
# BUILD EVERYTHING
# ----------------------------------------------------------------------------
def build(events, tz_label, n_files):
    by_year, by_month, by_day = defaultdict(list), defaultdict(list), defaultdict(list)
    day_ms, month_ms, year_ms = defaultdict(int), defaultdict(int), defaultdict(int)
    hour_ms = {f"{h:02d}:00": 0 for h in range(24)}
    plat_ms, fam_ms = defaultdict(int), defaultdict(int)
    fmt_ms = {"Audio Logs": 0, "Video Logs": 0}
    grand_ms = 0
    for e in events:
        d = e.local.strftime("%Y-%m-%d")
        m, y = d[:7], d[:4]
        by_year[y].append(e)
        by_month[m].append(e)
        by_day[d].append(e)
        if e.ms > 0:
            grand_ms += e.ms
            day_ms[d] += e.ms
            month_ms[m] += e.ms
            year_ms[y] += e.ms
            hour_ms[e.local.strftime("%H:00")] += e.ms
            plat_ms[e.platform] += e.ms
            fam_ms[platform_family(e.platform)] += e.ms
            fmt_ms["Video Logs" if e.video else "Audio Logs"] += e.ms

    first = min(events, key=lambda e: e.local).local
    last = max(events, key=lambda e: e.local).local
    streams = len(events)
    skips = sum(1 for e in events if e.skipped)

    def share(table, n=None):
        total = sum(table.values()) or 1
        rows = sorted(table.items(), key=lambda kv: -kv[1])[:n]
        return [{"name": k, "minutes": mins(v), "pct": round(v * 100.0 / total, 1)}
                for k, v in rows]

    years = {}
    for y in sorted(year_ms):
        ev_y = by_year[y]
        months_y = sorted(m for m in month_ms if m.startswith(y))
        pd = peak_of({d: v for d, v in day_ms.items() if d.startswith(y)})
        pm = peak_of({m: month_ms[m] for m in months_y})
        years[y] = {
            "minutes": mins(year_ms[y]), "hours": round(year_ms[y] / 3600000.0, 1),
            "streams": len(ev_y), "skips": sum(1 for e in ev_y if e.skipped),
            "first_day": min(e.local for e in ev_y).strftime("%Y-%m-%d"),
            "last_day": max(e.local for e in ev_y).strftime("%Y-%m-%d"),
            "top": pack_tops(ev_y, TOP_N),
            "peak_day": {"date": pd[0], "minutes": mins(pd[1]),
                         "top": pack_tops(by_day[pd[0]], TOP_N)} if pd else None,
            "peak_month": {"month": pm[0], "minutes": mins(pm[1]),
                           "top": pack_tops(by_month[pm[0]], TOP_N)} if pm else None,
            "months": {m: {"minutes": mins(month_ms[m]), "hours": round(month_ms[m] / 3600000.0, 1),
                           "top": pack_tops(by_month[m], TOP_N)} for m in months_y},
        }

    apd, apm = peak_of(day_ms), peak_of(month_ms)
    a_t, s_t, al_t = tally(events)

    def skip_list(table, kind):
        out = []
        for k, v in sorted(table.items(), key=lambda kv: (-kv[1][3], str(kv[0])))[:TOP_N]:
            if v[3] == 0:
                continue
            row = {"skips": v[3], "streams": v[1], "rate": round(v[3] * 100.0 / v[1], 1)}
            if kind == "artist":
                row["name"] = k
            elif kind == "song":
                row["title"], row["artist"] = k
            else:
                row["album"], row["artist"] = k
            out.append(row)
        return out

    data = {
        "schema": 1,
        "tool": "spotify_master_stats.py " + VERSION,
        "generated": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "timezone": tz_label,
        "source_files": n_files,
        "range": {"first": first.strftime("%Y-%m-%d"), "last": last.strftime("%Y-%m-%d")},
        "totals": {
            "minutes": mins(grand_ms), "hours": round(grand_ms / 3600000.0, 1),
            "days": round(grand_ms / 86400000.0, 1), "streams": streams, "skips": skips,
            "skip_rate": round(skips * 100.0 / streams, 1) if streams else 0.0,
            "audio_minutes": mins(fmt_ms["Audio Logs"]), "video_minutes": mins(fmt_ms["Video Logs"]),
        },
        "years": years,
        "all_time": {
            "top": pack_tops(events, JSON_TOP_N),
            "peak_day": {"date": apd[0], "minutes": mins(apd[1]),
                         "top": pack_tops(by_day[apd[0]], TOP_N)} if apd else None,
            "peak_month": {"month": apm[0], "minutes": mins(apm[1]),
                           "top": pack_tops(by_month[apm[0]], TOP_N)} if apm else None,
        },
        "platforms": share(plat_ms, 10),
        "platform_families": share(fam_ms),
        "hourly": [{"hour": h, "minutes": mins(v),
                    "pct": round(v * 100.0 / (grand_ms or 1), 1)} for h, v in hour_ms.items()],
        "formats": share(fmt_ms),
        "skipped": {"songs": skip_list(s_t, "song"), "artists": skip_list(a_t, "artist"),
                    "albums": skip_list(al_t, "album")},
    }
    data["wrapped_check"] = wrapped_check(events, last)
    return data


# ----------------------------------------------------------------------------
# WRAPPED 2026 CROSS-CHECK
# ----------------------------------------------------------------------------
def norm(s):
    return " ".join(str(s).casefold().split())


def wrapped_check(events, last_dt):
    w = WRAPPED_2026
    start, end = w["window"]
    in_win = [e for e in events if start <= e.local.strftime("%Y-%m-%d") <= end]
    win_ms = sum(e.ms for e in in_win)
    covers = last_dt.strftime("%Y-%m-%d") >= end
    exp_min = round(win_ms / 60000.0)
    out = {
        "window": [start, end],
        "export_covers_window": covers,
        "export_last_day": last_dt.strftime("%Y-%m-%d"),
        "wrapped_minutes": w["minutes"],
        "export_minutes": exp_min,
        "difference_pct": round((exp_min - w["minutes"]) * 100.0 / w["minutes"], 1),
        "songs": [],
    }
    listens = defaultdict(int)
    streams = defaultdict(int)
    for e in in_win:
        k = (norm(e.track), norm(e.artist))
        streams[k] += 1
        if e.ms >= FULL_LISTEN_MS:
            listens[k] += 1
    for title, artists, wl in w["top_songs"]:
        ks = [(norm(title), norm(a)) for a in artists.split(",")]
        best = max(ks, key=lambda k: listens.get(k, 0))
        out["songs"].append({
            "title": title, "artists": artists, "wrapped_listens": wl,
            "export_listens": listens.get(best, 0), "export_streams": streams.get(best, 0),
        })
    return out


# ----------------------------------------------------------------------------
# PRETTY CONSOLE REPORT
# ----------------------------------------------------------------------------
class Report:
    def __init__(self):
        self.lines = []

    def add(self, text=""):
        self.lines.append(text)

    def table(self, heading, headers, rows, name_cols=(1,)):
        self.add("")
        self.add("🔹 " + heading.upper() + ":")
        if not rows:
            self.add("   (no data)")
            return
        widths = [len(h) for h in headers]
        for r in rows:
            for i, cell in enumerate(r):
                widths[i] = max(widths[i], len(str(cell)))
        for i in name_cols:
            widths[i] = min(widths[i], 56)
        line = lambda l, m, r_: l + m.join("─" * (w + 2) for w in widths) + r_
        def fmt(cells):
            out = []
            for i, c in enumerate(cells):
                c = str(c)
                if i in name_cols and len(c) > widths[i]:
                    c = c[: widths[i] - 1] + "…"
                out.append(" " + (c.ljust(widths[i]) if i in name_cols else c.rjust(widths[i])) + " ")
            return "│" + "│".join(out) + "│"
        self.add("  " + line("┌", "┬", "┐"))
        self.add("  " + fmt(headers))
        self.add("  " + line("├", "┼", "┤"))
        for r in rows:
            self.add("  " + fmt(r))
        self.add("  " + line("└", "┴", "┘"))

    def box(self, title, subtitle, minutes):
        hours = minutes / 60.0
        w = 68
        self.add("")
        self.add("╔" + "═" * w + "╗")
        self.add("║ " + title.ljust(w - 2) + " ║")
        self.add("║ " + ("📅 Period: " + subtitle).ljust(w - 3) + " ║")
        self.add("║ " + (f"🕒 Total Time: {minutes:,.1f} Mins ({hours:,.1f} Hours)").ljust(w - 3) + " ║")
        self.add("╚" + "═" * w + "╝")

    def banner(self, text):
        self.add("")
        self.add("█" * 70)
        self.add("░░░░ " + text.center(58) + " ░░░░")
        self.add("█" * 70)


def tops_tables(rep, tops):
    rep.table("Artists", ["#", "Name", "Minutes", "Hours"],
              [(i, a["name"], f'{a["minutes"]:,.1f}', f'{a["minutes"] / 60:,.2f}')
               for i, a in enumerate(tops["artists"], 1)])
    rep.table("Songs", ["#", "Name", "Minutes", "Hours"],
              [(i, f'{s["title"]} — {s["artist"]}', f'{s["minutes"]:,.1f}', f'{s["minutes"] / 60:,.2f}')
               for i, s in enumerate(tops["songs"], 1)])
    rep.table("Albums", ["#", "Name", "Minutes", "Hours"],
              [(i, f'{a["album"]} — {a["artist"]}', f'{a["minutes"]:,.1f}', f'{a["minutes"] / 60:,.2f}')
               for i, a in enumerate(tops["albums"], 1)])


def month_label(key):
    return datetime.strptime(key, "%Y-%m").strftime("%B %Y")


def render_report(d):
    rep = Report()
    t = d["totals"]
    rep.banner("👑 LIFETIME ALL-TIME GRAND WRAPPED")
    rep.box("👑 LIFETIME PROFILE GRAND TOTAL REPORT",
            f'{d["range"]["first"]} → {d["range"]["last"]}  ({d["timezone"]})', t["minutes"])
    rep.add(f'  Streams logged: {t["streams"]:,}   Skips: {t["skips"]:,} ({t["skip_rate"]}%)   '
            f'Days of music: {t["days"]:,}')
    tops_tables(rep, {k: v[:TOP_N] for k, v in d["all_time"]["top"].items()})

    rep.banner("🗓️ CHRONOLOGICAL ANNUAL METRIC STACK")
    rep.table("Year totals", ["Year", "Minutes", "Hours", "Streams"],
              [(y, f'{v["minutes"]:,.1f}', f'{v["hours"]:,.1f}', f'{v["streams"]:,}')
               for y, v in d["years"].items()], name_cols=())
    for y, v in d["years"].items():
        rep.add("")
        rep.add(f"==================== 🌟 GRAND ANALYSIS FOR {y} ====================")
        rep.box("👑 YEAR GRAND TOTAL REPORT", f'Full Year {y} ({v["first_day"]} → {v["last_day"]})', v["minutes"])
        tops_tables(rep, v["top"])
        if v["peak_day"]:
            rep.box("🔥 YEARLY PEAK LISTENING DAY", v["peak_day"]["date"], v["peak_day"]["minutes"])
            tops_tables(rep, v["peak_day"]["top"])
        if v["peak_month"]:
            rep.box("📅 YEARLY PEAK LISTENING MONTH", month_label(v["peak_month"]["month"]),
                    v["peak_month"]["minutes"])
            tops_tables(rep, v["peak_month"]["top"])
        rep.table(f"Monthly totals for {y}", ["Month", "Minutes", "Hours"],
                  [(month_label(m), f'{x["minutes"]:,.1f}', f'{x["hours"]:,.1f}')
                   for m, x in v["months"].items()], name_cols=(0,))
        rep.add(f"\n🔹 Month-by-month detail for {y}:")
        for m, x in v["months"].items():
            rep.box(f"{y} MONTH TIMELINE ANALYSIS", month_label(m), x["minutes"])
            tops_tables(rep, x["top"])

    rep.banner("🏆 ALL-TIME ABSOLUTE TRACK RECORD BREAKERS")
    pd_, pm_ = d["all_time"]["peak_day"], d["all_time"]["peak_month"]
    if pd_:
        rep.box("🏆 ALL-TIME ABSOLUTE BUSIEST DAY", pd_["date"], pd_["minutes"])
        tops_tables(rep, pd_["top"])
    if pm_:
        rep.box("🏆 ALL-TIME ABSOLUTE BUSIEST MONTH", month_label(pm_["month"]), pm_["minutes"])
        tops_tables(rep, pm_["top"])

    rep.banner("📊 LIFETIME PROFILE PLATFORM EXTENSIONS")
    rep.table("Platform hardware share", ["#", "Platform", "Minutes", "Share"],
              [(i, p["name"], f'{p["minutes"]:,.1f}', f'{p["pct"]}%') for i, p in enumerate(d["platforms"], 1)])
    rep.table("Platform family share", ["#", "Family", "Minutes", "Share"],
              [(i, p["name"], f'{p["minutes"]:,.1f}', f'{p["pct"]}%') for i, p in enumerate(d["platform_families"], 1)])
    rep.table("Hourly timeblocks (local time)", ["Hour", "Minutes", "Share"],
              [(h["hour"], f'{h["minutes"]:,.1f}', f'{h["pct"]}%') for h in d["hourly"]], name_cols=(0,))
    rep.table("Streaming media formats", ["#", "Format", "Minutes", "Share"],
              [(i, f["name"], f'{f["minutes"]:,.1f}', f'{f["pct"]}%') for i, f in enumerate(d["formats"], 1)])

    rep.add("")
    rep.add("═" * 70)
    rep.add("⛔          ❌ GLOBAL ALL-TIME SKIPPED TRACKS DOSSIER         ⛔")
    rep.add("═" * 70)
    sk = d["skipped"]
    rep.table("Most skipped tracks", ["#", "Name", "Skips", "Skip %"],
              [(i, f'{r["title"]} — {r["artist"]}', r["skips"], f'{r["rate"]}%') for i, r in enumerate(sk["songs"], 1)])
    rep.table("Most skipped artists", ["#", "Name", "Skips", "Skip %"],
              [(i, r["name"], r["skips"], f'{r["rate"]}%') for i, r in enumerate(sk["artists"], 1)])
    rep.table("Most skipped albums", ["#", "Name", "Skips", "Skip %"],
              [(i, f'{r["album"]} — {r["artist"]}', r["skips"], f'{r["rate"]}%') for i, r in enumerate(sk["albums"], 1)])

    wc = d["wrapped_check"]
    rep.banner("🎁 SPOTIFY WRAPPED 2026 CROSS-CHECK")
    rep.add(f'  Wrapped window: {wc["window"][0]} → {wc["window"][1]}')
    rep.add(f'  Your export ends: {wc["export_last_day"]}'
            + ("" if wc["export_covers_window"] else
               "   ⚠ export ends BEFORE the Wrapped window does - request a fresh export for an exact match"))
    rep.add(f'  Wrapped minutes: {wc["wrapped_minutes"]:,}   |   Export minutes in window: '
            f'{wc["export_minutes"]:,}   ({wc["difference_pct"]:+}%)')
    rep.table("Wrapped top songs vs your export (≥30s listens)",
              ["#", "Song", "Wrapped", "Export", "All streams"],
              [(i, f'{s["title"]} — {s["artists"]}', s["wrapped_listens"], s["export_listens"], s["export_streams"])
               for i, s in enumerate(wc["songs"], 1)])
    rep.add("")
    rep.add("█" * 70)
    return rep


# ----------------------------------------------------------------------------
# MAIN
# ----------------------------------------------------------------------------
def main():
    ap = argparse.ArgumentParser(description="Lifetime Spotify stats + JSON for the Music Stats App")
    ap.add_argument("folder", nargs="?", default=DEFAULT_FOLDER, help="folder with the Streaming_History_*.json files")
    ap.add_argument("--out", default=os.path.dirname(os.path.abspath(__file__)), help="where to write the outputs")
    ap.add_argument("--fixed-est", action="store_true", help="use fixed UTC-5 (no daylight saving) like the old script")
    ap.add_argument("--skip-flag-only", action="store_true",
                    help="count a skip only when Spotify's own 'skipped' flag is true (default also counts reason_end=fwdbtn)")
    ap.add_argument("--quiet", action="store_true", help="do not print the long report to the console")
    args = ap.parse_args()

    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except Exception:
        pass

    tz, tz_label = get_tz(args.fixed_est)
    print("📦 Loading streaming history ...")
    events, files, bad_files, bad_rows = load_events(args.folder, tz, args.skip_flag_only)
    if not events:
        print("ERROR: files were found but no usable rows were read.")
        sys.exit(1)
    print(f"   {len(events):,} rows from {len(files)} files  (timezone: {tz_label})")
    for name, err in bad_files:
        print(f"   ! could not read {name}: {err}")
    if bad_rows:
        print(f"   ! skipped {bad_rows:,} rows with no readable timestamp")

    print("📦 Crunching numbers ...")
    data = build(events, tz_label, len(files))
    report = render_report(data)

    os.makedirs(args.out, exist_ok=True)
    json_path = os.path.join(args.out, "music_stats_data.json")
    txt_path = os.path.join(args.out, "spotify_report.txt")
    with open(json_path, "w", encoding="utf-8") as fh:
        json.dump(data, fh, ensure_ascii=False, separators=(",", ":"))
    with open(txt_path, "w", encoding="utf-8") as fh:
        fh.write("\n".join(report.lines))

    if not args.quiet:
        print("\n".join(report.lines))
    t = data["totals"]
    print(f"\n✅ {t['minutes']:,.1f} minutes ({t['hours']:,.1f} h) across {len(data['years'])} years "
          f"[{data['range']['first']} → {data['range']['last']}]")
    print(f"✅ JSON for the app : {json_path}")
    print(f"✅ Full text report : {txt_path}")
    print("   Next: copy music_stats_data.json into the data/ folder of your GitHub Pages repo.")


if __name__ == "__main__":
    main()
