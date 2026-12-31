"""
model/evaluate.py
Rozliczanie kuponów i statystyki.

Zasady rozliczania:
  - Mecz rozpoznajemy po ID z The Odds API. Zapasowo po nazwach drużyn, ale tylko
    gdy zgadza się też data (te same drużyny grają ze sobą w każdym sezonie).
  - Wynik każdej nogi jest zapisywany od razu. API oddaje wyniki tylko z ostatnich
    3 dni, a mecze jednego kuponu bywają od siebie odległe o tydzień.
  - Pytamy tylko o ligi, w których jest zakończony, nierozliczony mecz
    (zapytanie o wyniki kosztuje 2 kredyty).
"""
import json
import logging
from datetime import datetime, timedelta, timezone
from pathlib import Path

from config import (
    DATA_RESULTS, LEAGUES, ODDS_API_BASE, ODDS_API_KEYS,
    ODDS_API_SCORES_MAX_DAYS,
)

log = logging.getLogger(__name__)

# Najkrótszy czas od rozpoczęcia, po którym mecz może mieć wynik końcowy
_MATCH_DURATION = timedelta(hours=2)
# O tyle może się różnić termin meczu przy dopasowaniu po nazwach drużyn
_NAME_MATCH_TOLERANCE = timedelta(hours=36)


def _history_path() -> Path:
    return Path(DATA_RESULTS) / "coupons_history.json"


def _load_history() -> list:
    if not _history_path().exists():
        return []
    with open(_history_path(), encoding="utf-8") as f:
        return json.load(f)


def _parse_time(value: str | None) -> datetime | None:
    try:
        return datetime.fromisoformat((value or "").replace("Z", "+00:00"))
    except ValueError:
        return None


# ── Pobieranie wynikow z The Odds API ────────────────────────────────────────

def fetch_results(league_key: str) -> list:
    """Pobiera wyniki z ostatnich dni (limit API: 3). Rzuca wyjątek przy błędzie."""
    from pipeline.api_utils import api_get
    data, _ = api_get(
        url=f"{ODDS_API_BASE}/sports/{league_key}/scores",
        keys=ODDS_API_KEYS,
        params={"daysFrom": ODDS_API_SCORES_MAX_DAYS, "dateFormat": "iso"},
        key_param="apiKey",
    )
    if not isinstance(data, list):
        raise RuntimeError(f"nieoczekiwany format odpowiedzi: {type(data).__name__}")
    return data


# ── Logika rozliczania ────────────────────────────────────────────────────────

def _determine_ftr(home_score: int, away_score: int) -> str:
    if home_score > away_score:
        return "H"
    if home_score == away_score:
        return "D"
    return "A"


def _leg_won(ftr: str, bet_outcome: str) -> bool:
    mapping = {
        "H":  ftr == "H",
        "D":  ftr == "D",
        "A":  ftr == "A",
        "1X": ftr in ("H", "D"),
        "X2": ftr in ("D", "A"),
        "12": ftr in ("H", "A"),
    }
    return mapping.get(bet_outcome, False)


def _parse_score(event: dict) -> dict | None:
    """Zamienia wpis z /scores na wynik lub None, gdy mecz nie ma wyniku końcowego."""
    from pipeline.name_mapping import normalize

    if not event.get("completed"):
        return None
    home, away = event.get("home_team", ""), event.get("away_team", "")
    try:
        goals = {s["name"]: int(s["score"]) for s in event.get("scores") or []}
        hs, as_ = goals[home], goals[away]
    except (KeyError, ValueError, TypeError):
        return None
    return {
        "id":    event.get("id", ""),
        "teams": (normalize(home, "scores_api").lower(), normalize(away, "scores_api").lower()),
        "start": _parse_time(event.get("commence_time")),
        "ftr":   _determine_ftr(hs, as_),
        "score": f"{hs}:{as_}",
    }


def _find_result(leg: dict, results: list[dict]) -> dict | None:
    """Szuka wyniku nogi: po ID, a zapasowo po nazwach drużyn i dacie."""
    match_id = leg.get("match_id")
    for r in results:
        if match_id and r["id"] == match_id:
            return r

    teams = (leg.get("home_team", "").lower(), leg.get("away_team", "").lower())
    start = _parse_time(leg.get("commence_time"))
    for r in results:
        if (r["teams"] == teams and start and r["start"]
                and abs(r["start"] - start) <= _NAME_MATCH_TOLERANCE):
            return r
    return None


def _coupon_status(coupon: dict) -> str:
    """Status kuponu na podstawie zapisanych wyników nóg."""
    results = [leg.get("leg_result") for leg in coupon.get("legs", [])]
    if "LOST" in results:
        return "LOST"
    return "WON" if results and all(r == "WON" for r in results) else "PENDING"


def _leg_awaits_result(leg: dict, now: datetime) -> bool:
    """Mecz już się skończył i API nadal udostępnia jego wynik."""
    start = _parse_time(leg.get("commence_time"))
    return (
        not leg.get("leg_result") and start is not None
        and now - timedelta(days=ODDS_API_SCORES_MAX_DAYS) <= start <= now - _MATCH_DURATION
    )


def auto_resolve_pending_coupons() -> tuple[list[dict], list[str]]:
    """
    Rozlicza zakończone kupony.

    Zwraca (rozliczone kupony, błędy pobierania). To, co udało się pobrać,
    jest zapisywane także wtedy, gdy część lig zwróciła błąd.
    """
    history = _load_history()
    now     = datetime.now(timezone.utc)

    pending: list[tuple[int, dict]] = []
    number = 0
    for entry in history:
        for coupon in entry.get("coupons", []):
            number += 1
            if coupon.get("result", "PENDING") == "PENDING":
                pending.append((number, coupon))

    leagues = sorted({
        leg["league_code"]
        for _, coupon in pending for leg in coupon.get("legs", [])
        if leg.get("league_code") in LEAGUES and _leg_awaits_result(leg, now)
    })
    if not leagues:
        log.info("Brak zakończonych meczów do rozliczenia – nie odpytuję API.")
        return [], []

    results: list[dict] = []
    errors:  list[str]  = []
    for code in leagues:
        try:
            results += filter(None, map(_parse_score, fetch_results(LEAGUES[code]["odds_key"])))
        except Exception as exc:
            log.error(f"Wyniki [{code}]: {exc}")
            errors.append(f"{code}: {exc}")
    log.info(f"Pobrano {len(results)} wyników, ligi: {', '.join(leagues)}")

    changed  = False
    resolved = []
    for number, coupon in pending:
        for leg in coupon.get("legs", []):
            if leg.get("leg_result"):
                continue
            found = _find_result(leg, results)
            if found:
                won = _leg_won(found["ftr"], leg.get("bet_outcome", ""))
                leg["leg_result"]  = "WON" if won else "LOST"
                leg["final_score"] = found["score"]
                changed = True

        status = _coupon_status(coupon)
        if status == "PENDING":
            continue
        coupon["result"]      = status
        coupon["resolved_at"] = now.isoformat()
        changed = True

        stake = float(coupon.get("stake", 0))
        odds  = float(coupon.get("total_odds", 1))
        resolved.append({
            "coupon_nr":  number,
            "type":       coupon.get("type", "?"),
            "result":     status,
            "paper":      coupon.get("paper", False),
            "total_odds": odds,
            "stake":      stake,
            "payout":     round(stake * odds, 2) if status == "WON" else 0.0,
            "legs":       coupon.get("legs", []),
            "clv_parts":  [f"{leg['clv_pct']:+.1f}%" for leg in coupon.get("legs", [])
                           if leg.get("clv_pct") is not None],
        })
        log.info(f"  [{status}] #{number} {coupon.get('type', '?')} @ {odds}")

    if changed:
        with open(_history_path(), "w", encoding="utf-8") as f:
            json.dump(history, f, ensure_ascii=False, indent=2)

    log.info(f"Rozliczono {len(resolved)} kuponów.")
    return resolved, errors


# ── Statystyki ────────────────────────────────────────────────────────────────

def update_coupon_results() -> dict:
    """
    Oblicza statystyki z zapisanej historii. Nie odpytuje API (robi to tryb resolve).

    paper_*    – typy „na papierze”, 1 jednostka na kupon
    pozostałe  – starsze kupony ze stawką Kelly
    overdue    – kupony, których wyniku API już nie udostępnia
    """
    stats = _empty_stats()
    now   = datetime.now(timezone.utc)

    for entry in _load_history():
        for coupon in entry.get("coupons", []):
            result = coupon.get("result", "PENDING")
            odds   = float(coupon.get("total_odds", 1))
            prefix = "paper_" if coupon.get("paper") else ""

            stats[prefix + "total_coupons"] += 1
            key = {"WON": "won", "LOST": "lost"}.get(result, "pending")
            stats[prefix + key] += 1

            if result not in ("WON", "LOST"):
                if any(
                    not leg.get("leg_result")
                    and (start := _parse_time(leg.get("commence_time")))
                    and start < now - timedelta(days=ODDS_API_SCORES_MAX_DAYS)
                    for leg in coupon.get("legs", [])
                ):
                    stats["overdue"] += 1
            elif prefix:
                stats["paper_return"] += odds if result == "WON" else 0.0
            else:
                stake = float(coupon.get("stake", 0))
                stats["staked_resolved"]    += stake
                stats["total_model_return"] += stake * odds if result == "WON" else 0.0

    if stats["staked_resolved"] > 0:
        stats["model_roi"] = (
            (stats["total_model_return"] - stats["staked_resolved"])
            / stats["staked_resolved"] * 100
        )
    settled = stats["paper_won"] + stats["paper_lost"]
    if settled:
        stats["paper_roi"] = (stats["paper_return"] / settled - 1) * 100

    try:
        from pipeline.fetch_clv import get_clv_summary
        clv = get_clv_summary()
        stats["clv_avg"]          = clv["avg_clv"]
        stats["clv_legs"]         = clv["legs_with_clv"]
        stats["clv_positive_pct"] = clv["positive_clv_pct"]
    except Exception as e:
        log.warning(f"Nie udalo sie zaladowac statystyk CLV: {e}")

    log.info(f"Statystyki: {stats}")
    Path(DATA_RESULTS).mkdir(parents=True, exist_ok=True)
    stats["updated_at"] = now.isoformat()
    with open(Path(DATA_RESULTS) / "stats.json", "w", encoding="utf-8") as f:
        json.dump(stats, f, indent=2)
    return stats


def _empty_stats() -> dict:
    return {
        "total_coupons":       0,
        "won":                 0,
        "lost":                0,
        "pending":             0,
        "staked_resolved":     0.0,
        "total_model_return":  0.0,
        "model_roi":           0.0,
        "paper_total_coupons": 0,
        "paper_won":           0,
        "paper_lost":          0,
        "paper_pending":       0,
        "paper_return":        0.0,
        "paper_roi":           0.0,
        "overdue":             0,
        "clv_avg":             0.0,
        "clv_legs":            0,
        "clv_positive_pct":    0.0,
    }


# ── Kupony oczekujace (dla bota) ──────────────────────────────────────────────

def get_pending_summary() -> dict:
    """Zwraca podsumowanie PENDING kuponow z ich numerami."""
    history_path = Path(DATA_RESULTS) / "coupons_history.json"
    if not history_path.exists():
        return {
            "count": 0, "total_staked_model": 0.0,
            "potential_return": 0.0, "legs_summary": [],
        }

    with open(history_path, encoding="utf-8") as f:
        history = json.load(f)

    count            = 0
    total_staked     = 0.0
    potential_return = 0.0
    legs_summary     = []

    global_idx = 0
    for entry in history:
        for coupon in entry.get("coupons", []):
            global_idx += 1
            if coupon.get("result", "PENDING") != "PENDING":
                continue

            count        += 1
            stake         = float(coupon.get("stake", 0))
            odds          = float(coupon.get("total_odds", 1.0))
            total_staked     += stake
            potential_return += stake * odds

            date_str    = entry.get("date", "?")[:10]
            coupon_type = coupon.get("type", "?")
            legs        = coupon.get("legs", [])
            teams       = " + ".join(
                f"{l.get('home_team','?')[:12]} vs {l.get('away_team','?')[:12]}"
                for l in legs
            )
            legs_summary.append(
                f"#{global_idx} {date_str} | {coupon_type} @ {odds:.2f}x | {teams}"
            )

    return {
        "count":              count,
        "total_staked_model": round(total_staked, 2),
        "potential_return":   round(potential_return, 2),
        "legs_summary":       legs_summary,
    }


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    update_coupon_results()
