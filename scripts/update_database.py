#!/usr/bin/env python3
"""
PitchEdge Analytics v3.2 - Auto-Sync (aktueller + kommende Spieltage) & Selbstlern-Engine
Quellen (100 % kostenlos, ohne API-Key):
  - OpenLigaDB (1. Bundesliga, 2. Bundesliga, UEFA Champions League)
  - ESPN Public Soccer API (Premier League, LaLiga, Serie A, Ligue 1 + Fallback)
  - Club Elo CSV API (tägliche europäische Team-Elo-Werte + Tabellen-Fallback)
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
    "User-Agent": "Mozilla/5.0 (compatible; PitchEdgeAnalytics/3.2; +https://github.com/)",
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
    "rb leipzig": "RB Leipzig",
    "vfb stuttgart": "Stuttgart",
    "eintracht frankfurt": "Frankfurt",
    "sc freiburg": "Freiburg",
    "1 fsv mainz 05": "Mainz",
    "1 fc köln": "Koeln",
    "1 fc union berlin": "Union Berlin",
    "tsg hoffenheim": "Hoffenheim",
    "sv werder bremen": "Werder",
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
    "inter mailand": "Inter",
    "internazionale": "Inter",
    "ac mailand": "Milan",
    "ssc neapel": "Napoli",
    "as rom": "Roma",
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
# Hilfsfunktionen: HTTP, Datum, Namen & Persistenz
# ---------------------------------------------------------------------------
def http_get_text(url: str, timeout: int = 25) -> str | None:
    req = urllib.request.Request(url, headers=HEADERS)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.read().decode("utf-8", errors="replace")
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        print(f"[WARN] Abruf fehlgeschlagen ({url}): {exc}")
        return None


def http_get_json(url: str, timeout: int = 25):
    raw = http_get_text(url, timeout=timeout)
    if not raw:
        return None
    try:
        return json.loads(raw)
    except json.JSONDecodeError as exc:
        print(f"[WARN] JSON-Fehler ({url}): {exc}")
        return None


def norm_name(name: str) -> str:
    cleaned = re.sub(r"[^a-z0-9äöüß ]+", " ", (name or "").lower()).strip()
    return re.sub(r"\s+", " ", cleaned)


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
        "schema_version": "3.2",
        "params": {
            lid: {
                "home_adv": cfg["default_ha"],
                "rho": cfg["default_rho"],
                "ht_share": cfg["default_ht_share"],
            }
            for lid, cfg in LEAGUES.items()
        },
        "team_residuals": {},
        "locked_predictions": {},
        "audited_matches": [],
        "previous_day_probs": {},
        "snapshots": [],
        "audit_log": [],
    }


# ---------------------------------------------------------------------------
# Datenquellen: Club Elo, OpenLigaDB & ESPN Public Soccer API
# ---------------------------------------------------------------------------
def fetch_club_elo(now: datetime) -> dict[str, float]:
    """Lädt tagesaktuelle Elo-Werte aller europäischen Klubs."""
    for offset in (0, 1, 2, 3):
        date_str = (now - timedelta(days=offset)).strftime("%Y-%m-%d")
        for scheme in ("http", "https"):
            text = http_get_text(f"{scheme}://api.clubelo.com/{date_str}", timeout=18)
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
                    print(f"[OK] Club Elo geladen ({date_str}, {scheme}): {len(ratings)} Klubs")
                    return ratings
    print("[WARN] Club Elo nicht erreichbar – nutze dynamisches Tabellen-Elo.")
    return {}


def estimate_table_elo(row: dict | None, league_id: str) -> float:
    """Realistische Elo-Schätzung aus Tabellenpunkten & Tordifferenz als Fallback."""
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
    if n in ELO_ALIASES and ELO_ALIASES[n] in elo_map:
        return elo_map[ELO_ALIASES[n]]
    if team_name in elo_map:
        return elo_map[team_name]
    lower_index = {norm_name(k): v for k, v in elo_map.items()}
    if n in lower_index:
        return lower_index[n]
    matches = difflib.get_close_matches(team_name, list(elo_map.keys()), n=1, cutoff=0.72)
    if matches:
        return elo_map[matches[0]]
    return fallback


def fetch_openligadb_league(shortcut: str, season: int) -> dict | None:
    """Holt aktuellen + kommende 2 Spieltage, Tabelle & Torjäger über OpenLigaDB."""
    group = http_get_json(f"https://api.openligadb.de/getcurrentgroup/{shortcut}")
    if not group or "groupOrderID" not in group:
        return None
    current_round = int(group["groupOrderID"])

    def parse_match(m: dict, round_no: int) -> dict:
        ht_h, ht_a, ft_h, ft_a = None, None, None, None
        for res in m.get("matchResults") or []:
            rt = res.get("resultTypeID")
            if rt == 1:
                ht_h, ht_a = res.get("pointsTeam1"), res.get("pointsTeam2")
            elif rt == 2:
                ft_h, ft_a = res.get("pointsTeam1"), res.get("pointsTeam2")
        goals = [
            {
                "scorer": g.get("goalGetterName") or "Unbekannt",
                "minute": g.get("matchMinute"),
                "is_penalty": bool(g.get("isPenalty")),
            }
            for g in (m.get("goals") or [])
        ]
        return {
            "id": f"oldb_{shortcut}_{m.get('matchID')}",
            "round": round_no,
            "kickoff_utc": m.get("matchDateTimeUTC") or m.get("matchDateTime"),
            "home": (m.get("team1") or {}).get("teamName", "Heim"),
            "away": (m.get("team2") or {}).get("teamName", "Auswärts"),
            "finished": bool(m.get("matchIsFinished")),
            "ft_home": ft_h,
            "ft_away": ft_a,
            "ht_home": ht_h,
            "ht_away": ht_a,
            "goals": goals,
            "source": "OpenLigaDB",
        }

    # Aktuellen + kommende 2 Spieltage laden
    rounds_raw = []
    for r_no in (current_round, current_round + 1, current_round + 2):
        raw_m = http_get_json(f"https://api.openligadb.de/getmatchdata/{shortcut}/{season}/{r_no}") or []
        if not raw_m:
            continue
        parsed = [parse_match(m, r_no) for m in raw_m]
        parsed.sort(key=lambda x: x.get("kickoff_utc") or "")
        all_done = all(m["finished"] for m in parsed)
        any_done = any(m["finished"] for m in parsed)
        g_name = (raw_m[0].get("group") or {}).get("groupName") or f"{r_no}. Spieltag"
        status = "finished" if all_done else ("live" if any_done else "upcoming")
        rounds_raw.append({
            "id": f"r_{r_no}",
            "round_no": r_no,
            "label": g_name,
            "status": status,
            "matches": parsed,
        })

    # Vorherigen Spieltag nur für das Post-Matchday-Audit mitladen
    recent_matches = []
    if current_round > 1:
        prev_raw = http_get_json(
            f"https://api.openligadb.de/getmatchdata/{shortcut}/{season}/{current_round - 1}"
        ) or []
        recent_matches = [parse_match(m, current_round - 1) for m in prev_raw]

    table_raw = http_get_json(f"https://api.openligadb.de/getbltable/{shortcut}/{season}") or []
    scorers_raw = http_get_json(f"https://api.openligadb.de/getgoalgetters/{shortcut}/{season}") or []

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

    top_scorers = [
        {"name": s.get("goalGetterName") or "", "goals": int(s.get("goalCount") or 0)}
        for s in scorers_raw[:40]
        if s.get("goalGetterName")
    ]

    # Standard-Spieltag: Erster noch nicht komplett abgeschlossener Spieltag!
    default_round = next((r for r in rounds_raw if r["status"] != "finished"), None)
    if not default_round and rounds_raw:
        default_round = rounds_raw[0]

    return {
        "source": "OpenLigaDB",
        "rounds": rounds_raw,
        "default_round_id": default_round["id"] if default_round else None,
        "recent_matches": recent_matches,
        "standings": standings,
        "top_scorers": top_scorers,
    }


def group_matches_into_rounds(events: list[dict]) -> list[dict]:
    """Gruppiert ESPN-Spiele chronologisch in Spieltage (Trennung bei > 3 Tagen Pause)."""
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
        if dt and prev_dt and (dt - prev_dt).total_seconds() > 3.2 * 86400:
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


def fetch_espn_league(espn_slug: str, now: datetime) -> dict | None:
    """Holt Spiele (-4 Tage bis +28 Tage in Wochenblöcken) & Tabelle über ESPN Public API."""
    seen_ids = set()
    all_events = []

    # In 7-Tage-Blöcken abrufen, damit ESPN keine Spiele abschneidet
    windows = [(-4, 3), (4, 11), (12, 20), (21, 29)]
    for d_from, d_to in windows:
        start_d = (now + timedelta(days=d_from)).strftime("%Y%m%d")
        end_d = (now + timedelta(days=d_to)).strftime("%Y%m%d")
        sb = http_get_json(
            f"https://site.api.espn.com/apis/site/v2/sports/soccer/{espn_slug}/scoreboard?dates={start_d}-{end_d}&limit=100"
        )
        for ev in (sb or {}).get("events") or []:
            ev_id = str(ev.get("id") or "")
            if not ev_id or ev_id in seen_ids:
                continue
            seen_ids.add(ev_id)
            comp = (ev.get("competitions") or [{}])[0]
            competitors = comp.get("competitors") or []
            home_c = next((c for c in competitors if c.get("homeAway") == "home"), None)
            away_c = next((c for c in competitors if c.get("homeAway") == "away"), None)
            if not home_c or not away_c:
                continue
            status_type = ((comp.get("status") or {}).get("type") or {})
            finished = bool(status_type.get("completed"))
            ft_h = int(home_c["score"]) if finished and str(home_c.get("score", "")).isdigit() else None
            ft_a = int(away_c["score"]) if finished and str(away_c.get("score", "")).isdigit() else None
            goals = []
            for det in comp.get("details") or []:
                if det.get("scoringPlay"):
                    athletes = det.get("athletesInvolved") or []
                    scorer_name = athletes[0].get("displayName") if athletes else "Unbekannt"
                    goals.append({
                        "scorer": scorer_name,
                        "minute": (det.get("clock") or {}).get("displayValue"),
                        "is_penalty": bool(det.get("penaltyKick")),
                    })
            all_events.append({
                "id": f"espn_{espn_slug}_{ev_id}",
                "round": None,
                "kickoff_utc": ev.get("date"),
                "home": (home_c.get("team") or {}).get("displayName", "Heim"),
                "away": (away_c.get("team") or {}).get("displayName", "Auswärts"),
                "finished": finished,
                "ft_home": ft_h,
                "ft_away": ft_a,
                "ht_home": None,
                "ht_away": None,
                "goals": goals,
                "source": "ESPN",
            })

    st = http_get_json(f"https://site.api.espn.com/apis/v2/sports/soccer/{espn_slug}/standings")
    if not all_events and not st:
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

    rounds = group_matches_into_rounds(all_events)
    # Maximal 1 abgeschlossene + bis zu 3 kommende Runden behalten
    finished_rounds = [r for r in rounds if r["status"] == "finished"][-1:]
    open_rounds = [r for r in rounds if r["status"] != "finished"][:3]
    selected_rounds = finished_rounds + open_rounds

    default_round = open_rounds[0] if open_rounds else (selected_rounds[0] if selected_rounds else None)
    recent_finished = [m for m in all_events if m["finished"]]

    return {
        "source": "ESPN",
        "rounds": selected_rounds,
        "default_round_id": default_round["id"] if default_round else None,
        "recent_matches": recent_finished,
        "standings": standings,
        "top_scorers": [],
    }


# ---------------------------------------------------------------------------
# Dixon-Coles-Prognose-Engine (90 Min. & 1. Halbzeit)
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
    standings: list[dict],
    elo_map: dict[str, float],
    residuals: dict,
) -> tuple[float, float, float]:
    avg_g = LEAGUES[league_id]["avg_goals"]
    row = next((r for r in standings if norm_name(r["team"]) == norm_name(team_name)), None)
    elo = lookup_elo(team_name, elo_map, row, league_id)
    elo_factor = 10 ** ((elo - 1650.0) / 800.0)

    if row and row["played"] >= 3:
        att_goals = max(0.45, row["gf_per_game"] / avg_g)
        def_goals = max(0.45, row["ga_per_game"] / avg_g)
        attack = 0.55 * elo_factor + 0.45 * att_goals
        defense = 0.55 * (1.0 / elo_factor) + 0.45 * def_goals
    else:
        attack = elo_factor
        defense = 1.0 / elo_factor

    res = residuals.get(norm_name(team_name), {"att": 0.0, "def": 0.0})
    attack = clamp(attack + res.get("att", 0.0), 0.45, 2.35)
    defense = clamp(defense + res.get("def", 0.0), 0.45, 2.35)
    return attack, defense, round(elo, 1)


def predict_match(
    league_id: str,
    match: dict,
    standings: list[dict],
    elo_map: dict[str, float],
    params: dict,
    residuals: dict,
    ucl_teams_this_week: set[str],
) -> dict:
    avg_g = LEAGUES[league_id]["avg_goals"]
    att_h, def_h, elo_h = estimate_team_strengths(league_id, match["home"], standings, elo_map, residuals)
    att_a, def_a, elo_a = estimate_team_strengths(league_id, match["away"], standings, elo_map, residuals)

    fat_h = 0.97 if (league_id != "ucl" and norm_name(match["home"]) in ucl_teams_this_week) else 1.0
    fat_a = 0.97 if (league_id != "ucl" and norm_name(match["away"]) in ucl_teams_this_week) else 1.0

    ha = params["home_adv"]
    rho = params["rho"]
    ht_share = params["ht_share"]

    lam_h = clamp(avg_g * att_h * def_a * ha * fat_h, 0.25, 3.80)
    lam_a = clamp(avg_g * att_a * def_h / math.sqrt(ha) * fat_a, 0.20, 3.40)

    ft = score_matrix_summary(lam_h, lam_a, rho)
    ht = score_matrix_summary(lam_h * ht_share, lam_a * ht_share, rho * 0.85, max_goals=4)

    return {
        "elo_home": elo_h,
        "elo_away": elo_a,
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
    }


# ---------------------------------------------------------------------------
# Post-Matchday Kontroll- & Selbstlern-Engine (3 Ebenen + Guardrails)
# ---------------------------------------------------------------------------
def brier_and_logloss(probs: dict, ft_h: int, ft_a: int) -> tuple[float, float]:
    y_h = 1.0 if ft_h > ft_a else 0.0
    y_d = 1.0 if ft_h == ft_a else 0.0
    y_a = 1.0 if ft_h < ft_a else 0.0
    brier = ((probs["home"] - y_h) ** 2 + (probs["draw"] - y_d) ** 2 + (probs["away"] - y_a) ** 2) / 3.0
    p_true = probs["home"] if y_h else (probs["draw"] if y_d else probs["away"])
    logloss = -math.log(max(1e-6, p_true))
    return round(brier, 5), round(logloss, 5)


def audit_and_learn(history: dict, finished_lookup: dict[str, dict], now_iso: str) -> dict:
    newly_audited = []
    locked = history["locked_predictions"]
    residuals = history["team_residuals"]

    for mid, lock in list(locked.items()):
        if lock.get("audited"):
            continue
        real = finished_lookup.get(mid)
        if not real or not real.get("finished") or real.get("ft_home") is None:
            continue

        ft_h, ft_a = int(real["ft_home"]), int(real["ft_away"])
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
            "ht_home": real.get("ht_home"),
            "ht_away": real.get("ht_away"),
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

        lr_team = 0.08
        for tname, err_att, err_def in (
            (lock["home"], capped_h - exp_h, capped_a - exp_a),
            (lock["away"], capped_a - exp_a, capped_h - exp_h),
        ):
            key = norm_name(tname)
            cur = residuals.get(key, {"att": 0.0, "def": 0.0})
            cur["att"] = round(clamp(cur["att"] * 0.92 + lr_team * err_att * 0.25, -0.25, 0.25), 4)
            cur["def"] = round(clamp(cur["def"] * 0.92 + lr_team * err_def * 0.25, -0.25, 0.25), 4)
            residuals[key] = cur

    audited_all = history["audited_matches"]
    n_total = len(audited_all)
    avg_basis_brier = round(sum(x["basis_brier"] for x in audited_all) / n_total, 5) if n_total else None
    avg_adapt_brier = round(sum(x["adaptive_brier"] for x in audited_all) / n_total, 5) if n_total else None

    action_note = f"{len(newly_audited)} neue Spiele ausgewertet (gesamt: {n_total})."

    if newly_audited and n_total >= 25:
        recent20 = audited_all[-20:]
        r_basis = sum(x["basis_brier"] for x in recent20) / len(recent20)
        r_adapt = sum(x["adaptive_brier"] for x in recent20) / len(recent20)
        if (r_adapt - r_basis) > 0.005 and history["snapshots"]:
            last_good = history["snapshots"][-1]["params"]
            history["params"] = json.loads(json.dumps(last_good))
            action_note += (
                f" AUTO-ROLLBACK ausgelöst (Adaptiv-Brier {r_adapt:.4f} > Basis {r_basis:.4f})."
            )
        else:
            history["snapshots"].append({
                "timestamp": now_iso,
                "n_matches": n_total,
                "params": json.loads(json.dumps(history["params"])),
            })
            history["snapshots"] = history["snapshots"][-15:]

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
            action_note += " Liga-Parameter gedämpft nachjustiert (max. ±2 %)."

    if newly_audited:
        history["audit_log"].append({
            "timestamp": now_iso,
            "new_games": len(newly_audited),
            "total_games": n_total,
            "basis_brier": avg_basis_brier,
            "adaptive_brier": avg_adapt_brier,
            "note": action_note,
        })
        history["audit_log"] = history["audit_log"][-60:]

    return {
        "total_audited": n_total,
        "newly_audited": len(newly_audited),
        "basis_brier": avg_basis_brier,
        "adaptive_brier": avg_adapt_brier,
        "note": action_note,
    }


def write_markdown_report(now_iso: str, summary: dict, history: dict):
    lines = [
        "# PitchEdge Analytics – Automatisches Lern- & Audit-Protokoll",
        "",
        f"- **Letzter Lauf (UTC):** `{now_iso}`",
        f"- **Ausgewertete Lock-In-Spiele:** `{summary['total_audited']}` (neu: `{summary['newly_audited']}`)",
        f"- **Brier Score Basis-Modell:** `{summary['basis_brier']}`",
        f"- **Brier Score Adaptives Modell:** `{summary['adaptive_brier']}`",
        f"- **Status:** {summary['note']}",
        "",
        "## Aktuelle gelernte Liga-Parameter",
        "| Liga | Heimvorteil | Dixon-Coles ρ | 1.-HZ-Anteil |",
        "| :--- | :---: | :---: | :---: |",
    ]
    for lid, cfg in LEAGUES.items():
        p = history["params"][lid]
        lines.append(f"| {cfg['name']} | {p['home_adv']:.3f} | {p['rho']:.3f} | {p['ht_share']:.2f} |")

    lines.extend(["", "## Letzte ausgewertete Spiele", "| Liga | Partie | Endstand | Brier Basis | Brier Adaptiv |", "| :--- | :--- | :---: | :---: | :---: |"])
    for m in history["audited_matches"][-15:][::-1]:
        lines.append(
            f"| {m['league_id'].upper()} | {m['home']} – {m['away']} | {m['ft_home']}:{m['ft_away']} | "
            f"{m['basis_brier']:.4f} | {m['adaptive_brier']:.4f} |"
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

    history = load_json(HISTORY_PATH, init_history())
    elo_map = fetch_club_elo(now)

    raw_leagues = {}
    finished_lookup = {}
    ucl_teams_this_week = set()

    for lid, cfg in LEAGUES.items():
        data = None
        if cfg["openliga"]:
            data = fetch_openligadb_league(cfg["openliga"], season)
        if not data and cfg["espn"]:
            data = fetch_espn_league(cfg["espn"], now)
        if not data:
            print(f"[WARN] Keine Live-Daten für {cfg['name']} – behalte leeren Platzhalter.")
            data = {
                "source": "Fallback",
                "rounds": [],
                "default_round_id": None,
                "recent_matches": [],
                "standings": [],
                "top_scorers": [],
            }

        raw_leagues[lid] = data
        all_m = list(data["recent_matches"])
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

    learning_summary = audit_and_learn(history, finished_lookup, now_iso)

    output_leagues = {}
    today_probs = {}

    for lid, cfg in LEAGUES.items():
        data = raw_leagues[lid]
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
                    lid, m, data["standings"], elo_map, basis_params, {}, ucl_teams_this_week
                )
                pred_adapt = predict_match(
                    lid, m, data["standings"], elo_map, adapt_params, history["team_residuals"], ucl_teams_this_week
                )

                prev = history["previous_day_probs"].get(m["id"])
                delta_home = round((pred_adapt["ft"]["home"] - prev["home"]) * 100, 1) if prev else 0.0
                today_probs[m["id"]] = pred_adapt["ft"]

                # Automatisches Vor-Anstoß-Lock-In: nur für Spiele innerhalb der nächsten 48 Stunden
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
            "standings": data["standings"],
            "top_scorers": data["top_scorers"][:25],
            "matches": default_rd["matches"] if default_rd else [],
        }

    last_db = load_json(DB_PATH, {})
    if str(last_db.get("generated_at", ""))[:10] != now_iso[:10]:
        history["previous_day_probs"] = today_probs

    db_payload = {
        "schema_version": "3.2",
        "generated_at": now_iso,
        "season": f"{season}/{str(season + 1)[-2:]}",
        "learning_summary": learning_summary,
        "audit_log": history["audit_log"][-20:],
        "audited_matches": history["audited_matches"][-100:],
        "leagues": output_leagues,
    }

    DB_PATH.write_text(json.dumps(db_payload, ensure_ascii=False, indent=2), encoding="utf-8")
    HISTORY_PATH.write_text(json.dumps(history, ensure_ascii=False, indent=2), encoding="utf-8")
    write_markdown_report(now_iso, learning_summary, history)
    print(f"[DONE] database.json v3.2 aktualisiert ({now_iso}). {learning_summary['note']}")


if __name__ == "__main__":
    main()
