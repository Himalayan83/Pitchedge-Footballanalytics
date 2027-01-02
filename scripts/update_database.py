#!/usr/bin/env python3
"""
PitchEdge Analytics v3.3 – Auto-Sync, Erweiterte Statistik-Features & Selbstlern-Engine
100 % kostenlose Quellen (ohne API-Key):
  - OpenLigaDB (1. Bundesliga, 2. Bundesliga, UEFA Champions League)
  - ESPN Public Soccer API (Premier League, LaLiga, Serie A, Ligue 1 + Spielberichte: Torschüsse & Rote Karten)
  - Club Elo CSV API (schneller Abruf max. 2x6s + dynamisches Tabellen-Elo als Reserve)

Neu in v3.3:
  1. Echte Heim-/Auswärts-Splits (bis 65 % Split / 35 % Gesamt, stichprobengewichtet)
  2. Gewichtete 5-Spiele-Form (Formkurve S/U/N + gedämpfter Formfaktor max. 22 %)
  3. Torschüsse aufs Tor & Rote Karten aus ESPN-Spieldetails (gecached + Dämpfung bei Platzverweis)
  4. Torschützen-Prognosen ("Trifft im Spiel") für alle 7 Ligen inkl. Vereins-Zuordnung & eigenem Brier-Audit
  5. Lernender 1.-Halbzeit-Anteil (ht_share) pro Liga
  6. Kürzere Club-Elo-Wartezeit (max. 2 Versuche à 6 Sek. -> Workflow deutlich unter 1 Min.)
"""

import csv
import difflib
import io
import json
import math
import re
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DB_PATH = ROOT / "database.json"
DATA_DIR = ROOT / "data"
HISTORY_PATH = DATA_DIR / "history.json"
REPORT_PATH = ROOT / "LEARNING_REPORT.md"

HEADERS = {
    "User-Agent": "Mozilla/5.0 (compatible; PitchEdgeAnalytics/3.3; +https://github.com/)",
    "Accept": "application/json, text/csv, text/plain, */*",
}

LEAGUES = {
    "ucl": {
        "name": "UEFA Champions League",
        "openliga": "ucl",
        "espn": "uefa.champions",
        "default_ha": 1.12,
        "default_rho": -0.11,
        "default_ht_share": 0.44,
        "avg_goals": 1.48,
    },
    "bl1": {
        "name": "1. Bundesliga",
        "openliga": "bl1",
        "espn": "ger.1",
        "default_ha": 1.15,
        "default_rho": -0.10,
        "default_ht_share": 0.45,
        "avg_goals": 1.56,
    },
    "bl2": {
        "name": "2. Bundesliga",
        "openliga": "bl2",
        "espn": "ger.2",
        "default_ha": 1.14,
        "default_rho": -0.10,
        "default_ht_share": 0.44,
        "avg_goals": 1.48,
    },
    "pl": {
        "name": "Premier League",
        "openliga": None,
        "espn": "eng.1",
        "default_ha": 1.14,
        "default_rho": -0.11,
        "default_ht_share": 0.44,
        "avg_goals": 1.49,
    },
    "laliga": {
        "name": "LaLiga",
        "openliga": None,
        "espn": "esp.1",
        "default_ha": 1.16,
        "default_rho": -0.12,
        "default_ht_share": 0.43,
        "avg_goals": 1.32,
    },
    "seriea": {
        "name": "Serie A",
        "openliga": None,
        "espn": "ita.1",
        "default_ha": 1.13,
        "default_rho": -0.12,
        "default_ht_share": 0.43,
        "avg_goals": 1.35,
    },
    "ligue1": {
        "name": "Ligue 1",
        "openliga": None,
        "espn": "fra.1",
        "default_ha": 1.15,
        "default_rho": -0.11,
        "default_ht_share": 0.44,
        "avg_goals": 1.40,
    },
}

ELO_ALIASES = {
    "fc bayern münchen": "Bayern",
    "bayern munich": "Bayern",
    "borussia dortmund": "Dortmund",
    "bayer 04 leverkusen": "Leverkusen",
    "bayer leverkusen": "Leverkusen",
    "rb leipzig": "RB Leipzig",
    "vfb stuttgart": "Stuttgart",
    "eintracht frankfurt": "Frankfurt",
    "sc freiburg": "Freiburg",
    "1 fsv mainz 05": "Mainz",
    "mainz": "Mainz",
    "1 fc köln": "Koeln",
    "fc cologne": "Koeln",
    "1 fc union berlin": "Union Berlin",
    "tsg hoffenheim": "Hoffenheim",
    "sv werder bremen": "Werder",
    "werder bremen": "Werder",
    "fc augsburg": "Augsburg",
    "borussia mönchengladbach": "Gladbach",
    "fc schalke 04": "Schalke",
    "hamburger sv": "Hamburg",
    "sc paderborn 07": "Paderborn",
    "sv 07 elversberg": "Elversberg",
    "paris saint germain": "Paris SG",
    "manchester city": "Man City",
    "manchester united": "Man United",
    "fc arsenal": "Arsenal",
    "fc liverpool": "Liverpool",
    "fc barcelona": "Barcelona",
    "real madrid": "Real Madrid",
    "atlético madrid": "Atletico",
    "atletico madrid": "Atletico",
    "inter mailand": "Inter",
    "internazionale": "Inter",
    "ac mailand": "Milan",
    "ac milan": "Milan",
    "ssc neapel": "Napoli",
    "as rom": "Roma",
    "as roma": "Roma",
    "juventus turin": "Juventus",
    "sporting lissabon": "Sporting",
    "fc porto": "Porto",
    "slavia prag": "Slavia Praha",
    "galatasaray istanbul": "Galatasaray",
    "fenerbahçe istanbul": "Fenerbahce",
    "psv eindhoven": "PSV",
    "feyenoord rotterdam": "Feyenoord",
    "fc brügge": "Brugge",
    "fc villarreal": "Villarreal",
    "real betis balompié": "Betis",
}


# ---------------------------------------------------------------------------
# Hilfsfunktionen: HTTP, Datum, Normalisierung & Persistenz
# ---------------------------------------------------------------------------
def http_get_text(url: str, timeout: int = 18) -> str | None:
    req = urllib.request.Request(url, headers=HEADERS)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.read().decode("utf-8", errors="replace")
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        print(f"[WARN] Abruf fehlgeschlagen ({url}): {exc}")
        return None


def http_get_json(url: str, timeout: int = 18):
    raw = http_get_text(url, timeout=timeout)
    if not raw:
        return None
    try:
        return json.loads(raw)
    except json.JSONDecodeError as exc:
        print(f"[WARN] JSON-Fehler ({url}): {exc}")
        return None


def norm_name(name: str) -> str:
    s = (name or "").lower()
    s = (
        s.replace("ä", "ae").replace("ö", "oe").replace("ü", "ue").replace("ß", "ss")
        .replace("é", "e").replace("è", "e").replace("ê", "e")
        .replace("á", "a").replace("à", "a").replace("ñ", "n")
        .replace("í", "i").replace("ó", "o").replace("ú", "u")
    )
    cleaned = re.sub(r"[^a-z0-9 ]+", " ", s).strip()
    return re.sub(r"\s+", " ", cleaned)


def norm_team_key(name: str) -> str:
    n = norm_name(name)
    tokens = [
        t for t in n.split()
        if t not in {
            "fc", "sv", "sc", "tsg", "vfb", "vfl", "fsv", "1", "04", "05", "07", "1899",
            "cf", "ac", "as", "ss", "ssc", "rc", "cd", "ud", "ogc", "olympique", "stade", "de", "club"
        }
    ]
    return " ".join(tokens) if tokens else n


def names_match(a: str, b: str) -> bool:
    na, nb = norm_name(a), norm_name(b)
    if not na or not nb:
        return False
    if na == nb:
        return True
    ka, kb = norm_team_key(a), norm_team_key(b)
    if ka == kb or (len(ka) >= 4 and ka in kb) or (len(kb) >= 4 and kb in ka):
        return True
    return difflib.SequenceMatcher(None, ka, kb).ratio() >= 0.78


def clamp(val: float, low: float, high: float) -> float:
    return max(low, min(high, val))


def parse_iso_dt(iso_str: str | None) -> datetime | None:
    if not iso_str:
        return None
    try:
        s = iso_str.strip().replace("Z", "+00:00")
        dt = datetime.fromisoformat(s)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc)
    except Exception:
        return None


def current_season_year(now: datetime) -> int:
    return now.year if now.month >= 7 else now.year - 1


def load_json(path: Path, default):
    if path.exists():
        try:
            return json.loads(path.read_text(encoding="utf-8"))
        except Exception as exc:
            print(f"[WARN] Konnte {path} nicht lesen: {exc}")
    return default


def init_history() -> dict:
    return {
        "schema_version": "3.3",
        "params": {
            lid: {
                "home_adv": cfg["default_ha"],
                "rho": cfg["default_rho"],
                "ht_share": cfg["default_ht_share"],
            }
            for lid, cfg in LEAGUES.items()
        },
        "scorer_calib": 1.0,
        "team_residuals": {},
        "locked_predictions": {},
        "audited_matches": [],
        "audited_scorers": [],
        "previous_day_probs": {},
        "snapshots": [],
        "audit_log": [],
        "espn_summary_cache": {},
        "espn_season_matches": {},
    }


def ensure_history_keys(history: dict) -> dict:
    base = init_history()
    for k, v in base.items():
        if k not in history:
            history[k] = v
    for lid, cfg in LEAGUES.items():
        if lid not in history["params"]:
            history["params"][lid] = {
                "home_adv": cfg["default_ha"],
                "rho": cfg["default_rho"],
                "ht_share": cfg["default_ht_share"],
            }
    history["schema_version"] = "3.3"
    return history


# ---------------------------------------------------------------------------
# Datenquellen: Club Elo (schnell 2x6s), OpenLigaDB (volle Saison) & ESPN
# ---------------------------------------------------------------------------
def fetch_club_elo(now: datetime) -> dict[str, float]:
    """Max. 2 Versuche à 6 Sek. (HTTP) -> hält den Workflow deutlich unter 1 Min."""
    for offset in (0, 1):
        date_str = (now - timedelta(days=offset)).strftime("%Y-%m-%d")
        text = http_get_text(f"http://api.clubelo.com/{date_str}", timeout=6)
        if text and "Club,Country" in text:
            ratings = {}
            reader = csv.DictReader(io.StringIO(text))
            for row in reader:
                club = (row.get("Club") or "").strip()
                elo_raw = row.get("Elo")
                if club and elo_raw:
                    try:
                        ratings[club] = float(elo_raw)
                    except ValueError:
                        continue
            if ratings:
                print(f"[OK] Club Elo geladen ({date_str}): {len(ratings)} Klubs")
                return ratings
    print("[INFO] Club Elo nicht erreichbar (Timeout 2x6s) – nutze dynamisches Tabellen-Elo.")
    return {}


def estimate_table_elo(row: dict | None, league_id: str) -> float:
    base_by_league = {
        "ucl": 1760.0, "pl": 1720.0, "bl1": 1685.0, "laliga": 1690.0,
        "seriea": 1685.0, "ligue1": 1645.0, "bl2": 1525.0,
    }
    base = base_by_league.get(league_id, 1620.0)
    if not row or row.get("played", 0) < 2:
        return base
    mp = max(1, row["played"])
    ppg = row.get("pts", 0) / mp
    gd_pg = (row.get("gf", 0) - row.get("ga", 0)) / mp
    return round(clamp(base + (ppg - 1.38) * 145.0 + gd_pg * 42.0, 1380.0, 2040.0), 1)


def lookup_elo(
    team_name: str,
    elo_map: dict[str, float],
    row: dict | None,
    league_id: str,
) -> float:
    fallback = estimate_table_elo(row, league_id)
    if not elo_map:
        return fallback
    n = norm_name(team_name)
    raw_low = (team_name or "").lower().strip()
    for candidate in (raw_low, n):
        if candidate in ELO_ALIASES and ELO_ALIASES[candidate] in elo_map:
            return elo_map[ELO_ALIASES[candidate]]
    if team_name in elo_map:
        return elo_map[team_name]
    lower_index = {norm_name(k): v for k, v in elo_map.items()}
    if n in lower_index:
        return lower_index[n]
    matches = difflib.get_close_matches(team_name, list(elo_map.keys()), n=1, cutoff=0.72)
    if matches:
        return elo_map[matches[0]]
    return fallback


def parse_openligadb_match(m: dict, shortcut: str) -> dict:
    ht_h, ht_a, ft_h, ft_a = None, None, None, None
    for res in m.get("matchResults") or []:
        rt = res.get("resultTypeID")
        if rt == 1:
            ht_h, ht_a = res.get("pointsTeam1"), res.get("pointsTeam2")
        elif rt == 2:
            ft_h, ft_a = res.get("pointsTeam1"), res.get("pointsTeam2")

    home_name = (m.get("team1") or {}).get("teamName", "Heim")
    away_name = (m.get("team2") or {}).get("teamName", "Auswärts")

    raw_goals = sorted(
        m.get("goals") or [],
        key=lambda g: (g.get("scoreTeam1") or 0) + (g.get("scoreTeam2") or 0),
    )
    prev_s1, prev_s2 = 0, 0
    goals = []
    for g in raw_goals:
        s1 = g.get("scoreTeam1")
        s2 = g.get("scoreTeam2")
        scorer_name = (g.get("goalGetterName") or "").strip()
        is_og = bool(g.get("isOwnGoal"))
        team_side = None
        if s1 is not None and s2 is not None:
            if s1 > prev_s1:
                team_side = "home"
            elif s2 > prev_s2:
                team_side = "away"
            prev_s1, prev_s2 = s1, s2
        team_name = home_name if team_side == "home" else (away_name if team_side == "away" else None)
        goals.append({
            "scorer": scorer_name or "Unbekannt",
            "team": team_name,
            "side": team_side,
            "minute": g.get("matchMinute"),
            "is_penalty": bool(g.get("isPenalty")),
            "is_own_goal": is_og,
        })

    grp = m.get("group") or {}
    return {
        "id": f"oldb_{shortcut}_{m.get('matchID')}",
        "round": grp.get("groupOrderID"),
        "round_name": grp.get("groupName"),
        "kickoff_utc": m.get("matchDateTimeUTC") or m.get("matchDateTime"),
        "home": home_name,
        "away": away_name,
        "finished": bool(m.get("matchIsFinished")),
        "ft_home": ft_h,
        "ft_away": ft_a,
        "ht_home": ht_h,
        "ht_away": ht_a,
        "goals": goals,
        "source": "OpenLigaDB",
    }


def fetch_openligadb_league(shortcut: str, season: int) -> dict | None:
    """Holt in 1 Abruf die komplette Saison -> Heim/Auswärts-Splits, 5-Spiele-Form & Torschützen pro Klub."""
    group = http_get_json(f"https://api.openligadb.de/getcurrentgroup/{shortcut}")
    if not group or "groupOrderID" not in group:
        return None
    current_round = int(group["groupOrderID"])

    all_raw = http_get_json(f"https://api.openligadb.de/getmatchdata/{shortcut}/{season}", timeout=22) or []
    all_matches = [parse_openligadb_match(m, shortcut) for m in all_raw]

    if not all_matches:
        for r_no in range(max(1, current_round - 1), current_round + 3):
            rm = http_get_json(f"https://api.openligadb.de/getmatchdata/{shortcut}/{season}/{r_no}") or []
            all_matches.extend(parse_openligadb_match(m, shortcut) for m in rm)

    rounds_raw = []
    for r_no in (current_round, current_round + 1, current_round + 2):
        r_matches = [m for m in all_matches if m.get("round") == r_no]
        if not r_matches:
            continue
        r_matches.sort(key=lambda x: x.get("kickoff_utc") or "")
        all_done = all(m["finished"] for m in r_matches)
        any_done = any(m["finished"] for m in r_matches)
        g_name = r_matches[0].get("round_name") or f"{r_no}. Spieltag"
        status = "finished" if all_done else ("live" if any_done else "upcoming")
        rounds_raw.append({
            "id": f"r_{r_no}",
            "round_no": r_no,
            "label": g_name,
            "status": status,
            "matches": r_matches,
        })

    table_raw = http_get_json(f"https://api.openligadb.de/getbltable/{shortcut}/{season}") or []
    standings = []
    for idx, row in enumerate(table_raw, start=1):
        mp = max(1, int(row.get("matches") or 0))
        standings.append({
            "rank": idx,
            "team": row.get("teamName") or "",
            "played": int(row.get("matches") or 0),
            "won": int(row.get("won") or 0),
            "draw": int(row.get("draw") or 0),
            "lost": int(row.get("lost") or 0),
            "gf": int(row.get("goals") or 0),
            "ga": int(row.get("opponentGoals") or 0),
            "pts": int(row.get("points") or 0),
            "gf_per_game": round(int(row.get("goals") or 0) / mp, 3),
            "ga_per_game": round(int(row.get("opponentGoals") or 0) / mp, 3),
            "form": "",
        })

    finished_season = [m for m in all_matches if m.get("finished") and m.get("ft_home") is not None]
    default_round = next((r for r in rounds_raw if r["status"] != "finished"), None)
    if not default_round and rounds_raw:
        default_round = rounds_raw[0]

    return {
        "source": "OpenLigaDB",
        "rounds": rounds_raw,
        "default_round_id": default_round["id"] if default_round else None,
        "season_finished_matches": finished_season,
        "standings": standings,
    }


def parse_espn_event(ev: dict, espn_slug: str) -> dict | None:
    ev_id = str(ev.get("id") or "")
    if not ev_id:
        return None
    comp = (ev.get("competitions") or [{}])[0]
    competitors = comp.get("competitors") or []
    home_c = next((c for c in competitors if c.get("homeAway") == "home"), None)
    away_c = next((c for c in competitors if c.get("homeAway") == "away"), None)
    if not home_c or not away_c:
        return None

    home_id = str((home_c.get("team") or {}).get("id") or "")
    away_id = str((away_c.get("team") or {}).get("id") or "")
    home_name = (home_c.get("team") or {}).get("displayName", "Heim")
    away_name = (away_c.get("team") or {}).get("displayName", "Auswärts")

    status_type = ((comp.get("status") or {}).get("type") or {})
    finished = bool(status_type.get("completed"))
    ft_h = int(home_c["score"]) if finished and str(home_c.get("score", "")).isdigit() else None
    ft_a = int(away_c["score"]) if finished and str(away_c.get("score", "")).isdigit() else None

    goals = []
    red_cards_home = 0
    red_cards_away = 0
    for det in comp.get("details") or []:
        det_tid = str((det.get("team") or {}).get("id") or "")
        side = "home" if det_tid == home_id else ("away" if det_tid == away_id else None)
        t_name = home_name if side == "home" else (away_name if side == "away" else None)

        if det.get("redCard"):
            if side == "home":
                red_cards_home += 1
            elif side == "away":
                red_cards_away += 1

        if det.get("scoringPlay"):
            athletes = det.get("athletesInvolved") or []
            scorer_name = (athletes[0].get("displayName") if athletes else "") or "Unbekannt"
            is_og = bool(det.get("ownGoal"))
            goals.append({
                "scorer": scorer_name,
                "team": t_name,
                "side": side,
                "minute": (det.get("clock") or {}).get("displayValue"),
                "is_penalty": bool(det.get("penaltyKick")),
                "is_own_goal": is_og,
            })

    return {
        "id": f"espn_{espn_slug}_{ev_id}",
        "espn_event_id": ev_id,
        "espn_slug": espn_slug,
        "round": None,
        "kickoff_utc": ev.get("date"),
        "home": home_name,
        "away": away_name,
        "finished": finished,
        "ft_home": ft_h,
        "ft_away": ft_a,
        "ht_home": None,
        "ht_away": None,
        "red_cards_home": red_cards_home,
        "red_cards_away": red_cards_away,
        "goals": goals,
        "source": "ESPN",
    }


def fetch_espn_summary_stats(espn_slug: str, event_id: str, cache: dict) -> dict | None:
    """Lädt Torschüsse, Torschüsse aufs Tor, Rote Karten & 1.-HZ-Tore aus ESPN-Spielbericht (gecached)."""
    cache_key = f"{espn_slug}:{event_id}"
    if cache_key in cache:
        return cache[cache_key]

    data = http_get_json(
        f"https://site.api.espn.com/apis/site/v2/sports/soccer/{espn_slug}/summary?event={event_id}",
        timeout=10,
    )
    if not data:
        return None

    stats_out = {
        "shots_home": None, "shots_away": None,
        "sot_home": None, "sot_away": None,
        "red_home": 0, "red_away": 0,
        "ht_home": None, "ht_away": None,
    }

    header_comp = ((data.get("header") or {}).get("competitions") or [{}])[0]
    h_id = a_id = None
    for c in header_comp.get("competitors") or []:
        tid = str((c.get("team") or {}).get("id") or "")
        if c.get("homeAway") == "home":
            h_id = tid
        elif c.get("homeAway") == "away":
            a_id = tid

    box_teams = (data.get("boxscore") or {}).get("teams") or []
    for bt in box_teams:
        tid = str((bt.get("team") or {}).get("id") or "")
        side = "home" if tid == h_id else ("away" if tid == a_id else None)
        if not side:
            continue
        stat_map = {}
        for st in bt.get("statistics") or []:
            nm = (st.get("name") or "").lower()
            val = st.get("displayValue")
            try:
                stat_map[nm] = float(str(val).replace("%", "").strip())
            except (ValueError, TypeError):
                continue
        for k in ("totalshots", "shots", "shotssummary"):
            if k in stat_map:
                stats_out[f"shots_{side}"] = int(stat_map[k])
                break
        for k in ("shotsontarget", "shotsongoal"):
            if k in stat_map:
                stats_out[f"sot_{side}"] = int(stat_map[k])
                break

    ht_h = ht_a = 0
    saw_events = False
    for ke in data.get("keyEvents") or []:
        saw_events = True
        tid = str((ke.get("team") or {}).get("id") or "")
        side = "home" if tid == h_id else ("away" if tid == a_id else None)
        ev_type = ((ke.get("type") or {}).get("text") or "").lower()
        period_no = (ke.get("period") or {}).get("number")
        if "red card" in ev_type:
            if side == "home":
                stats_out["red_home"] += 1
            elif side == "away":
                stats_out["red_away"] += 1
        if ke.get("scoringPlay") and period_no == 1:
            if side == "home":
                ht_h += 1
            elif side == "away":
                ht_a += 1

    if saw_events:
        stats_out["ht_home"] = ht_h
        stats_out["ht_away"] = ht_a

    cache[cache_key] = stats_out
    return stats_out


def group_matches_into_rounds(events: list[dict]) -> list[dict]:
    if not events:
        return []
    events_sorted = sorted(events, key=lambda m: m.get("kickoff_utc") or "")
    clusters: list[list[dict]] = []
    for m in events_sorted:
        dt = parse_iso_dt(m.get("kickoff_utc"))
        if not clusters:
            clusters.append([m])
            continue
        prev_dt = parse_iso_dt(clusters[-1][-1].get("kickoff_utc"))
        if dt and prev_dt and (dt - prev_dt).total_seconds() > 2.7 * 86400:
            clusters.append([m])
        else:
            clusters[-1].append(m)

    rounds = []
    upcoming_idx = 0
    for idx, cl in enumerate(clusters):
        all_done = all(m["finished"] for m in cl)
        any_done = any(m["finished"] for m in cl)
        status = "finished" if all_done else ("live" if any_done else "upcoming")
        first_dt = parse_iso_dt(cl[0].get("kickoff_utc"))
        date_tag = first_dt.strftime("%d.%m.") if first_dt else f"#{idx + 1}"
        if status == "finished":
            label = f"Letzte Runde ({date_tag})"
        elif status == "live":
            label = f"Aktuelle Runde ({date_tag})"
        else:
            upcoming_idx += 1
            label = f"Kommende Runde ({date_tag})" if upcoming_idx == 1 else f"Vorschau +{upcoming_idx - 1} ({date_tag})"
        rounds.append({
            "id": f"espn_r_{idx + 1}",
            "round_no": idx + 1,
            "label": label,
            "status": status,
            "matches": cl,
        })
    return rounds



def fetch_espn_scoreboard_events(
    espn_slug: str,
    d1: str | None = None,
    d2: str | None = None,
    timeout: int = 12,
) -> list[dict]:
    """Ruft ESPN-Scoreboard robust ab (ohne limit-Parameter, da ESPN sonst oft HTTP 400 liefert)."""
    base = f"https://site.api.espn.com/apis/site/v2/sports/soccer/{espn_slug}/scoreboard"
    urls = []
    if d1 and d2:
        urls.append(f"{base}?dates={d1}-{d2}")
    elif d1:
        urls.append(f"{base}?dates={d1}")
    else:
        urls.append(base)

    for url in urls:
        sb = http_get_json(url, timeout=timeout)
        if sb and isinstance(sb.get("events"), list):
            return sb["events"]
    return []


def fetch_espn_league(espn_slug: str, now: datetime, season: int, history: dict) -> dict | None:
    cache_bucket = history["espn_season_matches"].setdefault(espn_slug, {"season": season, "matches": {}})
    if cache_bucket.get("season") != season:
        cache_bucket["season"] = season
        cache_bucket["matches"] = {}
    cached_map: dict = cache_bucket["matches"]

    # Einmaliger schneller Backfill ab Saisonstart (August), danach dauerhaft gecached
    if len(cached_map) < 15:
        season_start = datetime(season, 8, 1, tzinfo=timezone.utc)
        cursor = season_start
        while cursor < now - timedelta(days=4):
            w_end = min(cursor + timedelta(days=28), now - timedelta(days=4))
            d1, d2 = cursor.strftime("%Y%m%d"), w_end.strftime("%Y%m%d")
            events_raw = fetch_espn_scoreboard_events(espn_slug, d1, d2, timeout=14)
            for ev in events_raw:
                parsed = parse_espn_event(ev, espn_slug)
                if parsed and parsed["finished"]:
                    cached_map[parsed["id"]] = parsed
            cursor = w_end + timedelta(days=1)

    seen_recent = {}
    # Tagweise Abfrage für den nahen Zeitraum (-3 bis +10 Tage), damit ESPN keine Folgetage abschneidet
    for offset in range(-3, 11):
        d_day = (now + timedelta(days=offset)).strftime("%Y%m%d")
        events_raw = fetch_espn_scoreboard_events(espn_slug, d_day, d_day, timeout=12)
        for ev in events_raw:
            parsed = parse_espn_event(ev, espn_slug)
            if not parsed:
                continue
            seen_recent[parsed["id"]] = parsed
            if parsed["finished"]:
                cached_map[parsed["id"]] = parsed

    # Weitere Vorschaufenster für spätere Spieltage
    windows = [(-10, -4), (11, 20), (21, 29), (30, 38)]
    for d_from, d_to in windows:
        d1 = (now + timedelta(days=d_from)).strftime("%Y%m%d")
        d2 = (now + timedelta(days=d_to)).strftime("%Y%m%d")
        events_raw = fetch_espn_scoreboard_events(espn_slug, d1, d2, timeout=14)
        for ev in events_raw:
            parsed = parse_espn_event(ev, espn_slug)
            if not parsed:
                continue
            seen_recent[parsed["id"]] = parsed
            if parsed["finished"]:
                cached_map[parsed["id"]] = parsed

    # Fallback: Falls Datumsbereiche blockiert wurden, Standard-Scoreboard (aktueller/nächster Spieltag) laden
    if not seen_recent:
        for ev in fetch_espn_scoreboard_events(espn_slug, None, None, timeout=14):
            parsed = parse_espn_event(ev, espn_slug)
            if not parsed:
                continue
            seen_recent[parsed["id"]] = parsed
            if parsed["finished"]:
                cached_map[parsed["id"]] = parsed

    cutoff_display = now - timedelta(days=4)
    merged_recent = dict(cached_map)
    merged_recent.update(seen_recent)
    display_events = [
        m for m in merged_recent.values()
        if (parse_iso_dt(m.get("kickoff_utc")) or now) >= cutoff_display
    ]

    st = http_get_json(f"https://site.api.espn.com/apis/v2/sports/soccer/{espn_slug}/standings", timeout=14)
    if not display_events and not st and not cached_map:
        return None

    standings = []
    children = (st or {}).get("children") or []
    entries = ((children[0].get("standings") or {}).get("entries")) or [] if children else []
    for idx, entry in enumerate(entries, start=1):
        team_name = (entry.get("team") or {}).get("displayName", "")
        stats_map = {s.get("name"): s.get("value") for s in (entry.get("stats") or [])}
        played = int(stats_map.get("gamesPlayed") or 0)
        gf = int(stats_map.get("pointsFor") or 0)
        ga = int(stats_map.get("pointsAgainst") or 0)
        mp = max(1, played)
        standings.append({
            "rank": int(stats_map.get("rank") or idx),
            "team": team_name,
            "played": played,
            "won": int(stats_map.get("wins") or 0),
            "draw": int(stats_map.get("ties") or 0),
            "lost": int(stats_map.get("losses") or 0),
            "gf": gf,
            "ga": ga,
            "pts": int(stats_map.get("points") or 0),
            "gf_per_game": round(gf / mp, 3),
            "ga_per_game": round(ga / mp, 3),
            "form": "",
        })

    rounds = group_matches_into_rounds(display_events)
    finished_rounds = [r for r in rounds if r["status"] == "finished"][-2:]
    open_rounds = [r for r in rounds if r["status"] != "finished"][:4]
    selected_rounds = finished_rounds + open_rounds
    default_round = open_rounds[0] if open_rounds else (selected_rounds[0] if selected_rounds else None)

    season_finished = [
        m for m in cached_map.values()
        if m.get("finished") and m.get("ft_home") is not None
    ]

    return {
        "source": "ESPN",
        "rounds": selected_rounds,
        "default_round_id": default_round["id"] if default_round else None,
        "season_finished_matches": season_finished,
        "standings": standings,
    }


def fetch_espn_recent_for_enrichment(espn_slug: str, now: datetime) -> list[dict]:
    """Holt ESPN-Scoreboard der letzten 8 Tage für Torschüsse & Rote Karten in BL1/BL2/UCL."""
    d1 = (now - timedelta(days=8)).strftime("%Y%m%d")
    d2 = now.strftime("%Y%m%d")
    events_raw = fetch_espn_scoreboard_events(espn_slug, d1, d2, timeout=10)
    out = []
    for ev in events_raw:
        parsed = parse_espn_event(ev, espn_slug)
        if parsed and parsed["finished"]:
            out.append(parsed)
    return out


# ---------------------------------------------------------------------------
# Team-Profile: Echte Heim-/Auswärts-Splits, 5-Spiele-Form & Torschützen-Anteile
# ---------------------------------------------------------------------------
def build_league_analytics(finished_matches: list[dict], avg_goals: float) -> tuple[dict, list[dict]]:
    sorted_m = sorted(finished_matches, key=lambda x: x.get("kickoff_utc") or "")
    teams: dict[str, dict] = {}
    player_totals: dict[tuple[str, str], dict] = {}

    def ensure_team(tname: str) -> dict:
        key = norm_name(tname)
        if key not in teams:
            teams[key] = {
                "name": tname,
                "home_mp": 0, "home_gf": 0, "home_ga": 0,
                "away_mp": 0, "away_gf": 0, "away_ga": 0,
                "recent": [],
                "total_gf": 0,
                "scorers": {},
            }
        return teams[key]

    for m in sorted_m:
        if m.get("ft_home") is None or m.get("ft_away") is None:
            continue
        fh, fa = int(m["ft_home"]), int(m["ft_away"])
        ht = ensure_team(m["home"])
        at = ensure_team(m["away"])

        ht["home_mp"] += 1
        ht["home_gf"] += fh
        ht["home_ga"] += fa
        ht["total_gf"] += fh

        at["away_mp"] += 1
        at["away_gf"] += fa
        at["away_ga"] += fh
        at["total_gf"] += fa

        h_res = "S" if fh > fa else ("U" if fh == fa else "N")
        a_res = "S" if fa > fh else ("U" if fa == fh else "N")

        h_match_scorers = []
        a_match_scorers = []
        for g in m.get("goals") or []:
            if g.get("is_own_goal"):
                continue
            sc = (g.get("scorer") or "").strip()
            if not sc or sc.lower() in {"unbekannt", "unknown"}:
                continue
            side = g.get("side")
            if side == "home":
                h_match_scorers.append((sc, bool(g.get("is_penalty"))))
            elif side == "away":
                a_match_scorers.append((sc, bool(g.get("is_penalty"))))

        ht["recent"].append({"res": h_res, "gf": fh, "ga": fa, "scorers": h_match_scorers})
        at["recent"].append({"res": a_res, "gf": fa, "ga": fh, "scorers": a_match_scorers})

        for t_obj, sc_list in ((ht, h_match_scorers), (at, a_match_scorers)):
            for sc_name, is_pen in sc_list:
                pk = norm_name(sc_name)
                if pk not in t_obj["scorers"]:
                    t_obj["scorers"][pk] = {"name": sc_name, "season_goals": 0, "recent5_goals": 0, "penalties": 0}
                t_obj["scorers"][pk]["season_goals"] += 1
                if is_pen:
                    t_obj["scorers"][pk]["penalties"] += 1

                global_key = (pk, norm_name(t_obj["name"]))
                if global_key not in player_totals:
                    player_totals[global_key] = {"name": sc_name, "team": t_obj["name"], "goals": 0, "recent5": 0}
                player_totals[global_key]["goals"] += 1

    weights_5 = [0.12, 0.16, 0.20, 0.24, 0.28]
    for key, t in teams.items():
        last5 = t["recent"][-5:]
        t["form_str"] = "".join(g["res"] for g in last5)
        t["form_pts"] = sum(3 if g["res"] == "S" else (1 if g["res"] == "U" else 0) for g in last5)

        if last5:
            w = weights_5[-len(last5):]
            w_sum = sum(w)
            w_gf = sum(min(3.5, g["gf"]) * wi for g, wi in zip(last5, w)) / w_sum
            w_ga = sum(min(3.5, g["ga"]) * wi for g, wi in zip(last5, w)) / w_sum
            t["form_att"] = round(clamp(w_gf / max(0.8, avg_goals), 0.55, 1.65), 3)
            t["form_def"] = round(clamp(w_ga / max(0.8, avg_goals), 0.55, 1.65), 3)
        else:
            t["form_att"] = 1.0
            t["form_def"] = 1.0

        recent5_team_goals = sum(g["gf"] for g in last5)
        for g in last5:
            for sc_name, _ in g["scorers"]:
                pk = norm_name(sc_name)
                if pk in t["scorers"]:
                    t["scorers"][pk]["recent5_goals"] += 1
                gk = (pk, key)
                if gk in player_totals:
                    player_totals[gk]["recent5"] += 1

        team_total = max(1, t["total_gf"])
        scorer_list = []
        for pk, sdata in t["scorers"].items():
            season_share = sdata["season_goals"] / (team_total + 2.0)
            rec5_share = (sdata["recent5_goals"] / max(3.0, recent5_team_goals + 1.5)) if last5 else season_share
            blended_share = clamp(0.65 * season_share + 0.35 * rec5_share, 0.03, 0.52)
            scorer_list.append({
                "name": sdata["name"],
                "season_goals": sdata["season_goals"],
                "recent5_goals": sdata["recent5_goals"],
                "penalties": sdata["penalties"],
                "share": round(blended_share, 4),
            })
        scorer_list.sort(key=lambda x: (x["share"], x["season_goals"]), reverse=True)
        t["top_scorers"] = scorer_list[:5]

        t["home_gf_pg"] = round(t["home_gf"] / t["home_mp"], 3) if t["home_mp"] else None
        t["home_ga_pg"] = round(t["home_ga"] / t["home_mp"], 3) if t["home_mp"] else None
        t["away_gf_pg"] = round(t["away_gf"] / t["away_mp"], 3) if t["away_mp"] else None
        t["away_ga_pg"] = round(t["away_ga"] / t["away_mp"], 3) if t["away_mp"] else None

    league_scorers = sorted(
        player_totals.values(),
        key=lambda x: (x["goals"], x["recent5"]),
        reverse=True,
    )[:30]
    return teams, league_scorers


# ---------------------------------------------------------------------------
# Dixon-Coles-Engine & Torschützen-Prognose
# ---------------------------------------------------------------------------
def poisson_pmf(k: int, lam: float) -> float:
    lam = max(0.05, lam)
    return math.exp(-lam) * (lam ** k) / math.factorial(k)


def dixon_coles_tau(x: int, y: int, lam: float, mu: float, rho: float) -> float:
    if x == 0 and y == 0:
        return max(0.01, 1.0 - lam * mu * rho)
    if x == 0 and y == 1:
        return max(0.01, 1.0 + lam * rho)
    if x == 1 and y == 0:
        return max(0.01, 1.0 + mu * rho)
    if x == 1 and y == 1:
        return max(0.01, 1.0 - rho)
    return 1.0


def score_matrix_summary(lam: float, mu: float, rho: float, max_goals: int = 7) -> dict:
    matrix = []
    total = 0.0
    for h in range(max_goals + 1):
        row = []
        ph = poisson_pmf(h, lam)
        for a in range(max_goals + 1):
            p = ph * poisson_pmf(a, mu) * dixon_coles_tau(h, a, lam, mu, rho)
            row.append(p)
            total += p
        matrix.append(row)

    p_home = p_draw = p_away = p_over25 = p_btts = 0.0
    scores = []
    for h in range(max_goals + 1):
        for a in range(max_goals + 1):
            p = matrix[h][a] / total
            if h > a:
                p_home += p
            elif h == a:
                p_draw += p
            else:
                p_away += p
            if h + a >= 3:
                p_over25 += p
            if h >= 1 and a >= 1:
                p_btts += p
            scores.append((f"{h}:{a}", p))

    scores.sort(key=lambda item: item[1], reverse=True)
    return {
        "home": round(p_home, 4),
        "draw": round(p_draw, 4),
        "away": round(p_away, 4),
        "over25": round(p_over25, 4),
        "btts": round(p_btts, 4),
        "xg_home": round(lam, 3),
        "xg_away": round(mu, 3),
        "top_scores": [{"score": s, "prob": round(p, 4)} for s, p in scores[:3]],
    }


def estimate_team_strengths(
    league_id: str,
    team_name: str,
    is_home: bool,
    standings: list[dict],
    team_analytics: dict,
    elo_map: dict[str, float],
    residuals: dict,
    use_v33_features: bool = True,
) -> tuple[float, float, float, str]:
    avg_g = LEAGUES[league_id]["avg_goals"]
    t_key = norm_name(team_name)
    row = next((r for r in standings if norm_name(r["team"]) == t_key), None)
    elo = lookup_elo(team_name, elo_map, row, league_id)
    elo_factor = 10 ** ((elo - 1650.0) / 800.0)

    if row and row["played"] >= 3:
        att_overall = clamp(row["gf_per_game"] / avg_g, 0.45, 2.20)
        def_overall = clamp(row["ga_per_game"] / avg_g, 0.45, 2.20)
    else:
        att_overall = elo_factor
        def_overall = 1.0 / elo_factor

    t_info = team_analytics.get(t_key) or {}
    form_str = t_info.get("form_str") or ""

    if use_v33_features and t_info:
        mp_split = t_info.get("home_mp", 0) if is_home else t_info.get("away_mp", 0)
        gf_split = t_info.get("home_gf_pg") if is_home else t_info.get("away_gf_pg")
        ga_split = t_info.get("home_ga_pg") if is_home else t_info.get("away_ga_pg")
        if mp_split >= 2 and gf_split is not None and ga_split is not None:
            split_w = min(0.65, mp_split / (mp_split + 4.0))
            att_table = split_w * clamp(gf_split / avg_g, 0.45, 2.25) + (1.0 - split_w) * att_overall
            def_table = split_w * clamp(ga_split / avg_g, 0.45, 2.25) + (1.0 - split_w) * def_overall
        else:
            att_table, def_table = att_overall, def_overall

        n_rec = len(t_info.get("recent") or [])
        form_w = 0.22 * min(1.0, n_rec / 5.0)
        table_w = 0.36 + (0.22 - form_w) * 0.5
        elo_w = 1.0 - form_w - table_w

        attack = elo_w * elo_factor + table_w * att_table + form_w * t_info.get("form_att", 1.0)
        defense = elo_w * (1.0 / elo_factor) + table_w * def_table + form_w * t_info.get("form_def", 1.0)
    else:
        attack = 0.55 * elo_factor + 0.45 * att_overall
        defense = 0.55 * (1.0 / elo_factor) + 0.45 * def_overall

    res = residuals.get(t_key, {"att": 0.0, "def": 0.0})
    attack = clamp(attack + res.get("att", 0.0), 0.45, 2.35)
    defense = clamp(defense + res.get("def", 0.0), 0.45, 2.35)
    return attack, defense, round(elo, 1), form_str


def predict_scorers_for_team(
    team_name: str,
    team_xg: float,
    team_analytics: dict,
    scorer_calib: float,
) -> list[dict]:
    t_info = team_analytics.get(norm_name(team_name)) or {}
    cands = t_info.get("top_scorers") or []
    out = []
    for c in cands[:3]:
        lam_p = max(0.02, team_xg * c["share"] * scorer_calib)
        prob = clamp(1.0 - math.exp(-lam_p), 0.03, 0.82)
        out.append({
            "name": c["name"],
            "season_goals": c["season_goals"],
            "recent5_goals": c["recent5_goals"],
            "share": c["share"],
            "prob": round(prob, 4),
            "fair_odds": round(1.0 / prob, 2),
        })
    return out


def predict_match(
    league_id: str,
    match: dict,
    standings: list[dict],
    team_analytics: dict,
    elo_map: dict[str, float],
    params: dict,
    residuals: dict,
    ucl_teams_this_week: set[str],
    scorer_calib: float,
    use_v33_features: bool = True,
) -> dict:
    avg_g = LEAGUES[league_id]["avg_goals"]
    att_h, def_h, elo_h, form_h = estimate_team_strengths(
        league_id, match["home"], True, standings, team_analytics, elo_map, residuals, use_v33_features
    )
    att_a, def_a, elo_a, form_a = estimate_team_strengths(
        league_id, match["away"], False, standings, team_analytics, elo_map, residuals, use_v33_features
    )

    fat_h = 0.97 if (league_id != "ucl" and norm_name(match["home"]) in ucl_teams_this_week) else 1.0
    fat_a = 0.97 if (league_id != "ucl" and norm_name(match["away"]) in ucl_teams_this_week) else 1.0

    ha_raw = params["home_adv"]
    ha_eff = (1.0 + (ha_raw - 1.0) * 0.55) if use_v33_features else ha_raw
    rho = params["rho"]
    ht_share = params["ht_share"]

    lam_h = clamp(avg_g * att_h * def_a * ha_eff * fat_h, 0.25, 3.80)
    lam_a = clamp(avg_g * att_a * def_h / math.sqrt(ha_eff) * fat_a, 0.20, 3.40)

    ft = score_matrix_summary(lam_h, lam_a, rho)
    ht = score_matrix_summary(lam_h * ht_share, lam_a * ht_share, rho * 0.85, max_goals=4)

    scorers_h = predict_scorers_for_team(match["home"], lam_h, team_analytics, scorer_calib)
    scorers_a = predict_scorers_for_team(match["away"], lam_a, team_analytics, scorer_calib)

    return {
        "elo_home": elo_h,
        "elo_away": elo_a,
        "form_home": form_h,
        "form_away": form_a,
        "fatigue_home": fat_h < 1.0,
        "fatigue_away": fat_a < 1.0,
        "ft": ft,
        "ht": {
            "home": ht["home"],
            "draw": ht["draw"],
            "away": ht["away"],
            "xg_home": ht["xg_home"],
            "xg_away": ht["xg_away"],
            "over05": round(1.0 - math.exp(-(ht["xg_home"] + ht["xg_away"])), 4),
        },
        "scorers": {
            "home": scorers_h,
            "away": scorers_a,
        },
    }


# ---------------------------------------------------------------------------
# Post-Matchday Kontroll- & Selbstlern-Engine (Torschüsse, Rote Karten, 1. HZ & Torschützen)
# ---------------------------------------------------------------------------
def brier_and_logloss(probs: dict, ft_h: int, ft_a: int) -> tuple[float, float]:
    y_h = 1.0 if ft_h > ft_a else 0.0
    y_d = 1.0 if ft_h == ft_a else 0.0
    y_a = 1.0 if ft_h < ft_a else 0.0
    brier = ((probs["home"] - y_h) ** 2 + (probs["draw"] - y_d) ** 2 + (probs["away"] - y_a) ** 2) / 3.0
    p_true = probs["home"] if y_h else (probs["draw"] if y_d else probs["away"])
    logloss = -math.log(max(1e-6, p_true))
    return round(brier, 5), round(logloss, 5)


def match_espn_stats_for_audit(
    real_match: dict,
    league_id: str,
    espn_recent_by_league: dict[str, list[dict]],
    summary_cache: dict,
) -> dict | None:
    espn_slug = LEAGUES[league_id]["espn"]
    ev_id = real_match.get("espn_event_id")

    if not ev_id:
        for cand in espn_recent_by_league.get(league_id, []):
            if names_match(real_match["home"], cand["home"]) and names_match(real_match["away"], cand["away"]):
                ev_id = cand.get("espn_event_id")
                break
    if not ev_id:
        return None
    return fetch_espn_summary_stats(espn_slug, ev_id, summary_cache)


def audit_and_learn(
    history: dict,
    finished_lookup: dict[str, dict],
    espn_recent_by_league: dict[str, list[dict]],
    now_iso: str,
) -> dict:
    newly_audited = []
    red_card_dampened = 0
    sot_enriched = 0
    locked = history["locked_predictions"]
    residuals = history["team_residuals"]
    summary_cache = history["espn_summary_cache"]

    for mid, lock in list(locked.items()):
        if lock.get("audited"):
            continue
        real = finished_lookup.get(mid)
        if not real or not real.get("finished") or real.get("ft_home") is None:
            continue

        ft_h, ft_a = int(real["ft_home"]), int(real["ft_away"])
        espn_stats = match_espn_stats_for_audit(real, lock["league_id"], espn_recent_by_league, summary_cache)

        ht_h = real.get("ht_home")
        ht_a = real.get("ht_away")
        if ht_h is None and espn_stats and espn_stats.get("ht_home") is not None:
            ht_h = espn_stats["ht_home"]
            ht_a = espn_stats["ht_away"]

        red_h = (espn_stats.get("red_home", 0) if espn_stats else 0) or real.get("red_cards_home", 0)
        red_a = (espn_stats.get("red_away", 0) if espn_stats else 0) or real.get("red_cards_away", 0)
        has_red_card = (red_h + red_a) > 0

        sot_h = espn_stats.get("sot_home") if espn_stats else None
        sot_a = espn_stats.get("sot_away") if espn_stats else None
        shots_h = espn_stats.get("shots_home") if espn_stats else None
        shots_a = espn_stats.get("shots_away") if espn_stats else None

        b_brier, b_ll = brier_and_logloss(lock["basis"]["ft"], ft_h, ft_a)
        a_brier, a_ll = brier_and_logloss(lock["adaptive"]["ft"], ft_h, ft_a)

        record = {
            "match_id": mid,
            "league_id": lock["league_id"],
            "home": lock["home"],
            "away": lock["away"],
            "audited_at": now_iso,
            "ft_home": ft_h,
            "ft_away": ft_a,
            "ht_home": ht_h,
            "ht_away": ht_a,
            "sot_home": sot_h,
            "sot_away": sot_a,
            "shots_home": shots_h,
            "shots_away": shots_a,
            "red_cards_home": red_h,
            "red_cards_away": red_a,
            "pred_basis": lock["basis"]["ft"],
            "pred_adaptive": lock["adaptive"]["ft"],
            "basis_brier": b_brier,
            "adaptive_brier": a_brier,
            "basis_logloss": b_ll,
            "adaptive_logloss": a_ll,
        }
        history["audited_matches"].append(record)
        lock["audited"] = True
        newly_audited.append(record)

        exp_h = lock["adaptive"]["ft"]["xg_home"]
        exp_a = lock["adaptive"]["ft"]["xg_away"]
        capped_h = min(ft_h, ft_a + 3) if ft_h > ft_a else ft_h
        capped_a = min(ft_a, ft_h + 3) if ft_a > ft_h else ft_a

        if sot_h is not None and sot_a is not None:
            sot_enriched += 1
            prox_h = clamp(0.28 * sot_h + 0.04 * (shots_h or sot_h * 2), 0.15, 3.8)
            prox_a = clamp(0.28 * sot_a + 0.04 * (shots_a or sot_a * 2), 0.15, 3.8)
            eff_h = 0.55 * capped_h + 0.45 * prox_h
            eff_a = 0.55 * capped_a + 0.45 * prox_a
        else:
            eff_h, eff_a = float(capped_h), float(capped_a)

        lr_team = 0.028 if has_red_card else 0.08
        if has_red_card:
            red_card_dampened += 1

        for tname, err_att, err_def in (
            (lock["home"], eff_h - exp_h, eff_a - exp_a),
            (lock["away"], eff_a - exp_a, eff_h - exp_h),
        ):
            key = norm_name(tname)
            cur = residuals.get(key, {"att": 0.0, "def": 0.0})
            cur["att"] = round(clamp(cur["att"] * 0.92 + lr_team * err_att * 0.25, -0.25, 0.25), 4)
            cur["def"] = round(clamp(cur["def"] * 0.92 + lr_team * err_def * 0.25, -0.25, 0.25), 4)
            residuals[key] = cur

        real_scorers_norm = {
            norm_name(g.get("scorer") or "")
            for g in (real.get("goals") or [])
            if not g.get("is_own_goal") and g.get("scorer")
        }
        locked_sc = (lock["adaptive"].get("scorers") or {})
        for side_key, team_lbl in (("home", lock["home"]), ("away", lock["away"])):
            for cand in (locked_sc.get(side_key) or [])[:2]:
                p_sc = float(cand.get("prob", 0.0))
                cn = norm_name(cand.get("name", ""))
                last_tok = cn.split()[-1] if cn else ""
                scored = any(
                    cn == rs or (len(last_tok) >= 4 and last_tok in rs.split())
                    for rs in real_scorers_norm if rs
                )
                y = 1.0 if scored else 0.0
                history["audited_scorers"].append({
                    "match_id": mid,
                    "league_id": lock["league_id"],
                    "player": cand["name"],
                    "team": team_lbl,
                    "prob": p_sc,
                    "scored": int(y),
                    "brier": round((p_sc - y) ** 2, 5),
                    "audited_at": now_iso,
                })

    audited_all = history["audited_matches"]
    n_total = len(audited_all)
    avg_basis_brier = round(sum(x["basis_brier"] for x in audited_all) / n_total, 5) if n_total else None
    avg_adapt_brier = round(sum(x["adaptive_brier"] for x in audited_all) / n_total, 5) if n_total else None

    sc_all = history["audited_scorers"][-400:]
    history["audited_scorers"] = sc_all
    scorer_brier = round(sum(x["brier"] for x in sc_all) / len(sc_all), 5) if sc_all else None
    scorer_hits = sum(x["scored"] for x in sc_all)

    if newly_audited and len(sc_all) >= 30:
        recent_sc = sc_all[-60:]
        real_rate = sum(x["scored"] for x in recent_sc) / len(recent_sc)
        pred_rate = sum(x["prob"] for x in recent_sc) / len(recent_sc)
        step_sc = clamp((real_rate - pred_rate) * 0.25, -0.03, 0.03)
        history["scorer_calib"] = round(clamp(history.get("scorer_calib", 1.0) + step_sc, 0.80, 1.20), 4)

    notes = [f"{len(newly_audited)} neue Spiele ausgewertet (gesamt: {n_total})."]
    if sot_enriched:
        notes.append(f"{sot_enriched}x mit Torschuss-Daten angereichert.")
    if red_card_dampened:
        notes.append(f"{red_card_dampened}x Rote-Karte-Dämpfung aktiv.")

    if newly_audited and n_total >= 25:
        recent20 = audited_all[-20:]
        r_basis = sum(x["basis_brier"] for x in recent20) / len(recent20)
        r_adapt = sum(x["adaptive_brier"] for x in recent20) / len(recent20)
        if (r_adapt - r_basis) > 0.005 and history["snapshots"]:
            last_good = history["snapshots"][-1]["params"]
            history["params"] = json.loads(json.dumps(last_good))
            notes.append(f"AUTO-ROLLBACK ausgelöst (Adaptiv {r_adapt:.4f} > Basis {r_basis:.4f}).")
        else:
            history["snapshots"].append({
                "timestamp": now_iso,
                "n_matches": n_total,
                "params": json.loads(json.dumps(history["params"])),
            })
            history["snapshots"] = history["snapshots"][-15:]

            ht_updated = 0
            for lid in LEAGUES:
                lg_games = [x for x in audited_all if x["league_id"] == lid][-30:]
                if len(lg_games) < 10:
                    continue
                real_home_rate = sum(1 for x in lg_games if x["ft_home"] > x["ft_away"]) / len(lg_games)
                pred_home_rate = sum(x["pred_adaptive"]["home"] for x in lg_games) / len(lg_games)
                ha_step = clamp((real_home_rate - pred_home_rate) * 0.08, -0.02, 0.02)
                history["params"][lid]["home_adv"] = round(
                    clamp(history["params"][lid]["home_adv"] + ha_step, 1.05, 1.24), 4
                )

                real_draw_rate = sum(1 for x in lg_games if x["ft_home"] == x["ft_away"]) / len(lg_games)
                pred_draw_rate = sum(x["pred_adaptive"]["draw"] for x in lg_games) / len(lg_games)
                rho_step = clamp((pred_draw_rate - real_draw_rate) * 0.05, -0.015, 0.015)
                history["params"][lid]["rho"] = round(
                    clamp(history["params"][lid]["rho"] + rho_step, -0.18, -0.02), 4
                )

                # Lernender 1.-Halbzeit-Anteil (ht_share)
                ht_games = [
                    x for x in lg_games
                    if x.get("ht_home") is not None and x.get("ht_away") is not None
                    and (x["ft_home"] + x["ft_away"]) > 0
                ]
                if len(ht_games) >= 8:
                    tot_ft = sum(x["ft_home"] + x["ft_away"] for x in ht_games)
                    tot_ht = sum(x["ht_home"] + x["ht_away"] for x in ht_games)
                    obs_share = tot_ht / max(1, tot_ft)
                    cur_ht = history["params"][lid]["ht_share"]
                    ht_step = clamp((obs_share - cur_ht) * 0.15, -0.015, 0.015)
                    history["params"][lid]["ht_share"] = round(clamp(cur_ht + ht_step, 0.36, 0.52), 4)
                    ht_updated += 1

            notes.append(f"Liga-Parameter (inkl. 1.-HZ-Anteil bei {ht_updated} Ligen) gedämpft nachjustiert.")

    action_note = " ".join(notes)

    if newly_audited:
        history["audit_log"].append({
            "timestamp": now_iso,
            "new_games": len(newly_audited),
            "total_games": n_total,
            "basis_brier": avg_basis_brier,
            "adaptive_brier": avg_adapt_brier,
            "red_cards_dampened": red_card_dampened,
            "sot_enriched": sot_enriched,
            "note": action_note,
        })
        history["audit_log"] = history["audit_log"][-60:]

    return {
        "total_audited": n_total,
        "newly_audited": len(newly_audited),
        "basis_brier": avg_basis_brier,
        "adaptive_brier": avg_adapt_brier,
        "scorer_audited": len(sc_all),
        "scorer_hits": scorer_hits,
        "scorer_brier": scorer_brier,
        "scorer_calib": history.get("scorer_calib", 1.0),
        "note": action_note,
    }


def write_markdown_report(now_iso: str, summary: dict, history: dict):
    lines = [
        "# PitchEdge Analytics v3.3 – Automatisches Lern- & Audit-Protokoll",
        "",
        f"- **Letzter Lauf (UTC):** `{now_iso}`",
        f"- **Ausgewertete Lock-In-Spiele:** `{summary['total_audited']}` (neu: `{summary['newly_audited']}`)",
        f"- **Brier Score Basis vs. Adaptiv:** `{summary['basis_brier']}` vs. `{summary['adaptive_brier']}`",
        f"- **Torschützen-Audit:** `{summary['scorer_hits']}/{summary['scorer_audited']}` Treffer · Brier `{summary['scorer_brier']}` · Faktor `{summary['scorer_calib']}`",
        f"- **Status:** {summary['note']}",
        "",
        "## Aktuelle gelernte Liga-Parameter",
        "| Liga | Heimvorteil | Dixon-Coles ρ | 1.-HZ-Anteil |",
        "| :--- | :---: | :---: | :---: |",
    ]
    for lid, cfg in LEAGUES.items():
        p = history["params"][lid]
        lines.append(f"| {cfg['name']} | {p['home_adv']:.3f} | {p['rho']:.3f} | {p['ht_share']:.3f} |")

    lines.extend([
        "",
        "## Letzte ausgewertete Spiele",
        "| Liga | Partie | Endstand | SoT | Rot | Brier Basis | Brier Adaptiv |",
        "| :--- | :--- | :---: | :---: | :---: | :---: | :---: |",
    ])
    for m in history["audited_matches"][-15:][::-1]:
        sot_txt = f"{m['sot_home']}:{m['sot_away']}" if m.get("sot_home") is not None else "—"
        rc_txt = f"{m.get('red_cards_home', 0)}:{m.get('red_cards_away', 0)}" if (m.get("red_cards_home", 0) + m.get("red_cards_away", 0)) else "—"
        lines.append(
            f"| {m['league_id'].upper()} | {m['home']} – {m['away']} | {m['ft_home']}:{m['ft_away']} | "
            f"{sot_txt} | {rc_txt} | {m['basis_brier']:.4f} | {m['adaptive_brier']:.4f} |"
        )
    REPORT_PATH.write_text("\n".join(lines) + "\n", encoding="utf-8")


# ---------------------------------------------------------------------------
# Hauptablauf
# ---------------------------------------------------------------------------
def main():
    now = datetime.now(timezone.utc)
    now_iso = now.strftime("%Y-%m-%dT%H:%M:%SZ")
    season = current_season_year(now)
    DATA_DIR.mkdir(parents=True, exist_ok=True)

    history = ensure_history_keys(load_json(HISTORY_PATH, init_history()))
    elo_map = fetch_club_elo(now)

    raw_leagues = {}
    finished_lookup = {}
    espn_recent_by_league = {}
    ucl_teams_this_week = set()

    for lid, cfg in LEAGUES.items():
        data = None
        if cfg["openliga"]:
            data = fetch_openligadb_league(cfg["openliga"], season)
            if data and cfg["espn"]:
                espn_recent_by_league[lid] = fetch_espn_recent_for_enrichment(cfg["espn"], now)
        if not data and cfg["espn"]:
            data = fetch_espn_league(cfg["espn"], now, season, history)
        if not data:
            print(f"[WARN] Keine Live-Daten für {cfg['name']} – behalte leeren Platzhalter.")
            data = {
                "source": "Fallback",
                "rounds": [],
                "default_round_id": None,
                "season_finished_matches": [],
                "standings": [],
            }

        raw_leagues[lid] = data
        all_m = list(data.get("season_finished_matches") or [])
        for rd in data["rounds"]:
            all_m.extend(rd["matches"])
        for m in all_m:
            if m.get("finished"):
                finished_lookup[m["id"]] = m
            if lid == "ucl":
                dt = parse_iso_dt(m.get("kickoff_utc"))
                if dt and abs((dt - now).total_seconds()) <= 5 * 86400:
                    ucl_teams_this_week.add(norm_name(m["home"]))
                    ucl_teams_this_week.add(norm_name(m["away"]))

    learning_summary = audit_and_learn(history, finished_lookup, espn_recent_by_league, now_iso)

    output_leagues = {}
    today_probs = {}
    scorer_calib = history.get("scorer_calib", 1.0)

    for lid, cfg in LEAGUES.items():
        data = raw_leagues[lid]
        team_analytics, league_scorers = build_league_analytics(
            data.get("season_finished_matches") or [],
            cfg["avg_goals"],
        )

        enriched_standings = []
        for row in data["standings"]:
            t_info = team_analytics.get(norm_name(row["team"])) or {}
            enriched_standings.append({
                **row,
                "form": t_info.get("form_str", ""),
                "home_gf_pg": t_info.get("home_gf_pg"),
                "away_gf_pg": t_info.get("away_gf_pg"),
            })

        basis_params = {
            "home_adv": cfg["default_ha"],
            "rho": cfg["default_rho"],
            "ht_share": cfg["default_ht_share"],
        }
        adapt_params = history["params"][lid]

        enriched_rounds = []
        for rd in data["rounds"]:
            enriched_matches = []
            for m in rd["matches"]:
                pred_basis = predict_match(
                    lid, m, enriched_standings, team_analytics, elo_map, basis_params, {},
                    ucl_teams_this_week, 1.0, use_v33_features=False
                )
                pred_adapt = predict_match(
                    lid, m, enriched_standings, team_analytics, elo_map, adapt_params, history["team_residuals"],
                    ucl_teams_this_week, scorer_calib, use_v33_features=True
                )

                prev = history["previous_day_probs"].get(m["id"])
                delta_home = round((pred_adapt["ft"]["home"] - prev["home"]) * 100, 1) if prev else 0.0
                today_probs[m["id"]] = pred_adapt["ft"]

                ko_dt = parse_iso_dt(m.get("kickoff_utc"))
                within_48h = ko_dt is not None and (-2 * 3600 <= (ko_dt - now).total_seconds() <= 48 * 3600)
                if not m["finished"] and within_48h and m["id"] not in history["locked_predictions"]:
                    history["locked_predictions"][m["id"]] = {
                        "league_id": lid,
                        "home": m["home"],
                        "away": m["away"],
                        "locked_at": now_iso,
                        "basis": pred_basis,
                        "adaptive": pred_adapt,
                        "audited": False,
                    }

                enriched_matches.append({
                    **m,
                    "delta_home_pct": delta_home,
                    "locked": m["id"] in history["locked_predictions"],
                    "prediction_basis": pred_basis,
                    "prediction_adaptive": pred_adapt,
                })

            enriched_rounds.append({
                "id": rd["id"],
                "round_no": rd.get("round_no"),
                "label": rd["label"],
                "status": rd["status"],
                "matches": enriched_matches,
            })

        default_rd = next((r for r in enriched_rounds if r["id"] == data["default_round_id"]), None)
        if not default_rd and enriched_rounds:
            default_rd = enriched_rounds[0]

        output_leagues[lid] = {
            "id": lid,
            "name": cfg["name"],
            "source": data["source"],
            "current_round_label": default_rd["label"] if default_rd else "Aktueller Spieltag",
            "default_round_id": default_rd["id"] if default_rd else None,
            "rounds": enriched_rounds,
            "params_adaptive": adapt_params,
            "standings": enriched_standings,
            "top_scorers": league_scorers[:25],
            "matches": default_rd["matches"] if default_rd else [],
        }

    last_db = load_json(DB_PATH, {})
    if str(last_db.get("generated_at", ""))[:10] != now_iso[:10]:
        history["previous_day_probs"] = today_probs

    if len(history["espn_summary_cache"]) > 600:
        keys = list(history["espn_summary_cache"].keys())[-450:]
        history["espn_summary_cache"] = {k: history["espn_summary_cache"][k] for k in keys}

    db_payload = {
        "schema_version": "3.3",
        "generated_at": now_iso,
        "season": f"{season}/{str(season + 1)[-2:]}",
        "learning_summary": learning_summary,
        "audit_log": history["audit_log"][-20:],
        "audited_matches": history["audited_matches"][-100:],
        "audited_scorers": history["audited_scorers"][-60:],
        "leagues": output_leagues,
    }

    DB_PATH.write_text(json.dumps(db_payload, ensure_ascii=False, indent=2), encoding="utf-8")
    HISTORY_PATH.write_text(json.dumps(history, ensure_ascii=False, indent=2), encoding="utf-8")
    write_markdown_report(now_iso, learning_summary, history)
    print(f"[DONE] database.json v3.3 aktualisiert ({now_iso}). {learning_summary['note']}")


if __name__ == "__main__":
    main()
