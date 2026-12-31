"""
pipeline/fetch_odds.py – Pobiera aktualne kursy z The Odds API.

Źródło: https://the-odds-api.com
Rynek: h2h (1X2), regiony europejskie.

3 klucze API z automatycznym fallback gdy limit wyczerpany.
Darmowy tier: 500 requestów/miesiąc/konto.
Z 3 kontami: 1500 req/miesiąc — przy 5 ligach × 2 req/dzień wystarczy z zapasem.

Zapisuje: data/odds/odds_YYYY-MM-DD.json
"""
import json
import logging
import os
from datetime import date

import config
from pipeline.api_utils import api_get

log = logging.getLogger(__name__)


def fetch_odds_for_league(odds_key: str) -> list[dict]:
    """Pobiera mecze i kursy dla jednej ligi. Rzuca wyjątek przy błędzie API."""
    data, _ = api_get(
        url=f"{config.ODDS_API_BASE}/sports/{odds_key}/odds",
        keys=config.ODDS_API_KEYS,
        params={
            "regions":    config.ODDS_API_REGIONS,
            "markets":    config.ODDS_API_MARKETS,
            "oddsFormat": "decimal",
        },
        key_param="apiKey",
    )
    if not isinstance(data, list):
        raise RuntimeError(f"nieoczekiwany format odpowiedzi: {type(data).__name__}")

    log.info(f"  {odds_key}: {len(data)} meczów z kursami")
    return data


def fetch_all_odds() -> None:
    """
    Pobiera kursy dla wszystkich lig i zapisuje do jednego pliku JSON.

    Zapisuje to, co udało się pobrać, a potem zgłasza błąd, jeśli zawiodła
    którakolwiek liga. Zero meczów bez błędu API (przerwa w lidze) jest normalne.
    """
    all_events: list[dict] = []
    errors:     list[str]  = []

    for league_code, league_cfg in config.LEAGUES.items():
        try:
            events = fetch_odds_for_league(league_cfg["odds_key"])
        except Exception as exc:
            log.error(f"The Odds API [{league_code}]: {exc}")
            errors.append(f"{league_code}: {exc}")
            continue
        for ev in events:
            ev["_league_code"] = league_code
        all_events.extend(events)

    if all_events:
        os.makedirs(config.DATA_ODDS, exist_ok=True)
        out_path = os.path.join(config.DATA_ODDS, f"odds_{date.today().isoformat()}.json")
        with open(out_path, "w", encoding="utf-8") as f:
            json.dump(all_events, f, ensure_ascii=False, indent=2, default=str)
        log.info(f"✓ Zapisano {len(all_events)} eventów z kursami → {out_path}")
    elif not errors:
        log.warning("Brak nadchodzących meczów z kursami.")

    if errors:
        raise RuntimeError("Kursy niepobrane: " + "; ".join(errors))
