"""
Uruchamia main.py z atrapą sieci: żadne zapytanie nie wychodzi na zewnątrz.
Używane przez test_pipeline.py jako osobny proces.

Zmienne: SCENARIO (JSON z odpowiedziami), CALLS (plik na zapis wywołań).
"""
import json
import os
import runpy
import sys
import time

import requests

SCENARIO = json.loads(os.environ["SCENARIO"])


class Response:
    headers: dict = {}

    def __init__(self, status: int, data=None, content: bytes = b""):
        self.status_code, self._data, self.content = status, data, content

    def json(self):
        return self._data

    def raise_for_status(self):
        if self.status_code >= 400:
            raise requests.HTTPError(f"HTTP {self.status_code}")


def record(**call) -> None:
    with open(os.environ["CALLS"], "a", encoding="utf-8") as f:
        f.write(json.dumps(call) + "\n")


def fake_get(url, params=None, **_):
    record(get=url)
    if "getUpdates" in url:
        return Response(SCENARIO.get("updates_status", 200), {"result": SCENARIO.get("updates", [])})
    if "the-odds-api" in url:
        if SCENARIO.get("quota_exhausted"):
            return Response(401)
        kind = "scores" if url.endswith("/scores") else "odds"
        return Response(200, [e for e in SCENARIO.get(kind, []) if e["sport_key"] in url])
    if "football-data" in url:
        if SCENARIO.get("results_down"):
            return Response(503)
        return Response(200, content=(
            b"Date,HomeTeam,AwayTeam,FTHG,FTAG,FTR,HST,AST,B365H,B365D,B365A\n"
            b"09/05/2026,Arsenal,Chelsea,2,1,H,5,3,2.0,3.5,4.0\n"))
    raise AssertionError(f"Nieznany adres: {url}")


def fake_post(url, json=None, **_):
    ok = not SCENARIO.get("telegram_down") and len(json["text"]) <= 4096
    record(post=json["text"], ok=ok)
    return Response(200 if ok else 500)


requests.get, requests.post = fake_get, fake_post
time.sleep = lambda _: None
sys.path.insert(0, os.getcwd())
sys.argv = ["main.py", *sys.argv[1:]]
runpy.run_path("main.py", run_name="__main__")
