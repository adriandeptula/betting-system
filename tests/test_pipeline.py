"""
Testy całego procesu: każdy tryb main.py uruchamiany na kopii repo z atrapą sieci.

Powstały po awarii z 7.05.2026, gdy main.py nadpisano kopią bota i wszystkie
zadania przez 8 miesięcy kończyły się „sukcesem”, nie robiąc nic.
"""
import json
import os
import pathlib
import shutil
import subprocess
import sys
from datetime import datetime, timedelta, timezone

import pytest

ROOT = pathlib.Path(__file__).resolve().parent.parent
KEY, TOKEN = "SEKRETNYKLUCZ", "123:SEKRETNYTOKEN"


def iso(**delta) -> str:
    return (datetime.now(timezone.utc) + timedelta(**delta)).strftime("%Y-%m-%dT%H:%M:%SZ")


@pytest.fixture
def repo(tmp_path):
    work = tmp_path / "repo"
    shutil.copytree(ROOT, work, ignore=shutil.ignore_patterns(
        ".git", "webapp", "odds", "__pycache__", ".pytest_cache"))
    (work / "data/odds").mkdir()
    history_file = work / "data/results/coupons_history.json"
    history_file.write_text("[]")

    class Repo:
        path = work

        def set_history(self, *coupons):
            history_file.write_text(json.dumps([{"date": "2026-04-21 23:34", "coupons": list(coupons)}]))

        @property
        def coupons(self):
            return [c for e in json.loads(history_file.read_text()) for c in e["coupons"]]

        def set_odds(self, *events):
            (work / f"data/odds/odds_{datetime.now().date()}.json").write_text(json.dumps(events))

        def run(self, mode, **scenario):
            calls = tmp_path / "calls.jsonl"
            calls.write_text("")
            env = {**os.environ, "SCENARIO": json.dumps(scenario), "CALLS": str(calls),
                   "BANKROLL": "1000", "TELEGRAM_TOKEN": TOKEN, "TELEGRAM_CHAT_ID": "1", "ODDS_API_KEY": KEY}
            proc = subprocess.run([sys.executable, "tests/fake_network.py", mode],
                                  cwd=work, env=env, capture_output=True, text=True)
            log = [json.loads(line) for line in calls.read_text().splitlines()]
            self.exit_code = proc.returncode
            self.output    = proc.stdout + proc.stderr
            self.messages  = [c["post"] for c in log if c.get("ok")]
            self.requests  = [c["get"] for c in log if "get" in c]
            return self

    return Repo()


def odds_event(event_id, home, away, odds=(2.6, 3.4, 2.9), start=None):
    prices = zip((home, "Draw", away), odds)
    return {
        "id": event_id, "sport_key": "soccer_epl", "_league_code": "EPL",
        "home_team": home, "away_team": away, "commence_time": start or iso(days=2),
        "bookmakers": [{"last_update": iso(hours=-1), "markets": [
            {"key": "h2h", "outcomes": [{"name": n, "price": p} for n, p in prices]}]}],
    }


def leg(match_id="m1", start=None, bet="H", home="Levante", away="Sevilla"):
    return {"match_id": match_id, "home_team": home, "away_team": away, "league_code": "LL",
            "bet_outcome": bet, "bet_label": "Wygrana gospodarza", "bet_odds": 2.6,
            "commence_time": start or iso(hours=-5)}


def coupon(*legs, paper=True):
    return {"type": "SINGIEL", "legs": list(legs), "total_odds": 2.6, "result": "PENDING",
            "stake": 0.0 if paper else 5.0, "paper": paper}


def score(match_id="m1", goals=(2, 0), start=None, home="Levante", away="Sevilla"):
    return {"id": match_id, "sport_key": "soccer_spain_la_liga", "completed": True,
            "home_team": home, "away_team": away, "commence_time": start or iso(hours=-5),
            "scores": [{"name": home, "score": str(goals[0])}, {"name": away, "score": str(goals[1])}]}


# ── Każdy tryb robi to, co powinien ───────────────────────────────────────────

def test_main_is_not_a_copy_of_another_module():
    main = (ROOT / "main.py").read_text(encoding="utf-8")
    for path in ROOT.glob("*/*.py"):
        assert main != path.read_text(encoding="utf-8"), f"main.py to kopia {path.name}"


def test_workflows_use_existing_modes(repo):
    import re
    import main
    for path in (ROOT / ".github/workflows").glob("*.yml"):
        for mode in re.findall(r"python main\.py (\w+)", path.read_text(encoding="utf-8")):
            assert mode in main.MODES, f"{path.name}: nieznany tryb {mode}"


def test_unknown_mode_fails(repo):
    assert repo.run("bzdura").exit_code == 1


def test_fetch_saves_results_and_odds(repo):
    (repo.path / "data/raw/all_matches.csv").unlink()
    repo.run("fetch", odds=[odds_event("a", "Arsenal", "Chelsea")])
    assert repo.exit_code == 0, repo.output
    assert "Arsenal" in (repo.path / "data/raw/all_matches.csv").read_text()
    assert len(list((repo.path / "data/odds").glob("odds_*.json"))) == 1


def test_coupon_sends_paper_tips_without_stakes(repo):
    repo.set_odds(*[odds_event(str(i), h, a) for i, (h, a) in enumerate([
        ("Arsenal", "Chelsea"), ("Liverpool", "Everton"), ("Manchester City", "Tottenham Hotspur"),
        ("Fulham", "Brentford"), ("Burnley", "Sunderland"), ("Leeds United", "Aston Villa")])])
    repo.run("coupon")
    assert repo.exit_code == 0, repo.output
    assert repo.coupons and all(c["paper"] and c["stake"] == 0 for c in repo.coupons)
    assert len(repo.messages) == len(repo.coupons) + 1
    text = "\n".join(repo.messages)
    assert "Tryb testowy" in text and "🗓" in text
    assert "PLN" not in text and "/stake" not in text and "brak danych" not in text


def test_train_without_data_fails(repo):
    (repo.path / "data/raw/all_matches.csv").unlink()
    repo.run("train")
    assert repo.exit_code == 1 and "ALERT" in repo.messages[0]


def test_stats_does_not_use_api(repo):
    repo.set_history(coupon(leg(start=iso(days=-10))))
    repo.run("stats")
    assert repo.exit_code == 0 and not repo.requests
    assert "STATYSTYKI" in repo.messages[0] and "bez wyniku" in repo.messages[0]


def test_bot_answers_command_without_using_odds_api(repo):
    repo.set_history(coupon(leg()))
    repo.run("bot", updates=[{"update_id": 99999999, "message": {"chat": {"id": 1}, "text": "/help"}}])
    assert repo.exit_code == 0 and "Komendy" in repo.messages[0]
    assert not any("the-odds-api" in url for url in repo.requests)


# ── Rozliczanie ───────────────────────────────────────────────────────────────

def test_resolve_settles_by_match_id(repo):
    repo.set_history(coupon(leg()))
    repo.run("resolve", scores=[score(goals=(2, 0))])
    assert repo.coupons[0]["result"] == "WON"
    assert len(repo.messages) == 1 and "2:0" in repo.messages[0]


def test_old_coupon_is_not_settled_by_next_season_match(repo):
    """Regresja: wygrany kupon na Levante–Sevilla (kwiecień) ogłoszono w październiku jako przegrany."""
    old = leg(match_id="kwiecien", start="2026-04-23T17:00:00Z")
    other = leg(match_id="inny", home="Barcelona", away="Valencia")   # wymusza zapytanie o ligę
    repo.set_history(coupon(old), coupon(other))
    repo.run("resolve", scores=[score(match_id="pazdziernik", goals=(0, 1))])
    assert any(url.endswith("/scores") for url in repo.requests)
    assert repo.coupons[0]["result"] == "PENDING" and not repo.messages


def test_name_fallback_works_when_date_agrees(repo):
    repo.set_history(coupon(leg(match_id="stare-id")))
    repo.run("resolve", scores=[score(match_id="nowe-id", goals=(0, 1))])
    assert repo.coupons[0]["result"] == "LOST"


def test_leg_result_is_kept_until_last_match(repo):
    """API oddaje wyniki z 3 dni, a mecze jednego kuponu mogą dzielić dni lub tygodnie."""
    first, second = leg("m1"), leg("m2", start=iso(days=6), home="Getafe", away="Betis")
    repo.set_history(coupon(first, second))
    repo.run("resolve", scores=[score("m1")])
    assert repo.coupons[0]["result"] == "PENDING"

    c = repo.coupons[0]
    c["legs"][0]["commence_time"], c["legs"][1]["commence_time"] = iso(days=-6), iso(hours=-5)
    repo.set_history(c)
    repo.run("resolve", scores=[score("m2", (1, 0), home="Getafe", away="Betis")])
    assert repo.coupons[0]["result"] == "WON"


@pytest.mark.parametrize("start", [{"days": 2}, {"minutes": -30}, {"days": -30}])
def test_no_api_call_when_nothing_to_settle(repo, start):
    repo.set_history(coupon(leg(start=iso(**start))))
    assert repo.run("resolve").requests == [] and repo.exit_code == 0


# ── Awaria musi być widoczna ──────────────────────────────────────────────────

@pytest.mark.parametrize("mode", ["fetch", "resolve"])
def test_exhausted_api_limit_raises_alarm(repo, mode):
    repo.set_history(coupon(leg()))
    repo.run(mode, quota_exhausted=True)
    assert repo.exit_code == 1 and "ALERT" in repo.messages[0]


def test_results_source_down_still_saves_odds(repo):
    repo.run("fetch", results_down=True, odds=[odds_event("a", "Arsenal", "Chelsea")])
    assert repo.exit_code == 1 and "ALERT" in repo.messages[0]
    assert list((repo.path / "data/odds").glob("odds_*.json"))


def test_unsent_message_fails_the_job(repo):
    repo.set_history(coupon(leg()))
    assert repo.run("resolve", scores=[score()], telegram_down=True).exit_code == 1


@pytest.mark.parametrize("status", [401, 409])
def test_bad_token_or_second_bot_raises_alarm(repo, status):
    assert repo.run("bot", updates_status=status).exit_code == 1


def test_secrets_are_redacted():
    from pipeline.api_utils import redact
    url = f"https://x/y?apiKey={KEY}&a=1 https://api.telegram.org/bot{TOKEN}/sendMessage"
    assert KEY not in redact(url) and TOKEN not in redact(url) and "a=1" in redact(url)
