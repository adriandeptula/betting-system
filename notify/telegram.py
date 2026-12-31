"""
notify/telegram.py
Wysyła kupony i alerty przez Telegram Bot API.

v1.6 zmiany:
  - send_stats(): sekcja CLV (avg_clv, clv_positive_pct, clv_legs)
  - tryb „na papierze” (config.PAPER_MODE): typy bez stawek
"""
import logging
from datetime import datetime
from html import escape
from zoneinfo import ZoneInfo

import requests

from config import LEAGUES, TELEGRAM_CHAT_ID, TELEGRAM_TOKEN
from pipeline.api_utils import redact

log = logging.getLogger(__name__)

_API_URL = "https://api.telegram.org/bot{token}/sendMessage"
_WARSAW  = ZoneInfo("Europe/Warsaw")

# Licznik niewysłanych wiadomości; main.py kończy zadanie błędem, gdy > 0.
failed_sends = 0


def send_message(text: str) -> bool:
    """
    Wysyła wiadomość na Telegram. Zwraca True przy sukcesie.
    W trybie developerskim (brak tokenu) wypisuje na konsolę.
    """
    global failed_sends
    if not TELEGRAM_TOKEN or not TELEGRAM_CHAT_ID:
        failed_sends += 1
        log.error("Brak TELEGRAM_TOKEN lub TELEGRAM_CHAT_ID!")
        print("\n" + "=" * 60)
        print(text)
        print("=" * 60 + "\n")
        return False

    url = _API_URL.format(token=TELEGRAM_TOKEN)
    try:
        resp = requests.post(
            url,
            json={"chat_id": TELEGRAM_CHAT_ID, "text": text, "parse_mode": "HTML"},
            timeout=10,
        )
        resp.raise_for_status()
        return True
    except Exception as e:
        failed_sends += 1
        log.error(f"Błąd Telegram: {redact(e)}")
        return False


def _outcome_emoji(outcome: str) -> str:
    return {
        "H":  "🏠",
        "D":  "🤝",
        "A":  "✈️",
        "1X": "🏠🤝",
        "X2": "🤝✈️",
        "12": "🏠✈️",
    }.get(outcome, "❓")


def _type_emoji(coupon_type: str) -> str:
    return {"SINGIEL": "🎯", "PODWÓJNY": "⚡", "POTRÓJNY": "🔥"}.get(coupon_type, "📋")


def _confidence_bar(prob: float) -> str:
    filled = round(prob * 10)
    return "█" * filled + "░" * (10 - filled)


def format_coupon(coupon: dict, index: int) -> str:
    """
    Formatuje kupon do wiadomości HTML dla Telegrama.
    Numer #index widoczny w nagłówku — gracz używa go w /stake i /won.
    """
    league_names = {code: info["name"] for code, info in LEAGUES.items()}
    emoji        = _type_emoji(coupon["type"])

    lines = [
        f"{emoji} <b>KUPON #{index} — {coupon['type']}</b>",
        f"<i>Użyj /stake {index} [kwota] aby zalogować stawkę</i>",
        "━━━━━━━━━━━━━━━━━━━━━━",
    ]

    for i, leg in enumerate(coupon["legs"], 1):
        league = league_names.get(leg.get("league_code", ""), leg.get("league_code", ""))
        oe     = _outcome_emoji(leg["bet_outcome"])
        conf   = _confidence_bar(leg["model_prob"])

        lines += [
            f"\n<b>{i}. {leg['home_team']} vs {leg['away_team']}</b>",
            f"   🏆 {league}",
            f"   {oe} <b>{leg['bet_label']}</b>",
            f"   💰 Kurs: <b>{leg['bet_odds']:.2f}</b>",
            f"   📊 Model: {leg['model_prob']:.0%}  [{conf}]",
            f"   🎯 Rynek: {leg['market_prob']:.0%}",
            f"   📈 Edge: <b>+{leg['edge']:.1%}</b>",
        ]
        if i < len(coupon["legs"]):
            lines.append("   ─────────────────────")

    lines += [
        "",
        "━━━━━━━━━━━━━━━━━━━━━━",
        f"🎲 Łączny kurs:     <b>{coupon['total_odds']:.2f}</b>",
        f"📊 Szansa wygranej:  {coupon['combined_prob']:.0%}",
        f"💵 Stawka Kelly:    <b>{coupon['stake']:.0f} PLN</b>",
        f"📈 Oczek. zwrot:    +{coupon['expected_value']:.1%}",
        f"\n➡️ <code>/stake {index} {coupon['stake']:.0f}</code>  lub  "
        f"<code>/stake {index} 0</code> jeśli nie grasz",
    ]

    return "\n".join(lines)


def _local_time(value: str) -> str:
    """Czas UTC z API → czas polski, np. „sob. 09.05, 13:30”."""
    try:
        dt = datetime.fromisoformat(value.replace("Z", "+00:00")).astimezone(_WARSAW)
    except (ValueError, AttributeError):
        return "brak danych"
    days = ("pon.", "wt.", "śr.", "czw.", "pt.", "sob.", "niedz.")
    return f"{days[dt.weekday()]} {dt:%d.%m, %H:%M}"


def format_paper_coupon(coupon: dict, index: int) -> str:
    """Typ „na papierze”: bez stawek, z datą meczu, godziną kursu i zastrzeżeniami."""
    names = {code: info["name"] for code, info in LEAGUES.items()}
    lines = [f"{_type_emoji(coupon['type'])} <b>TYP #{index} — {coupon['type']}</b>"]

    for i, leg in enumerate(coupon["legs"], 1):
        code  = leg.get("league_code", "")
        teams = f"{escape(leg['home_team'])} – {escape(leg['away_team'])}"
        lines += [
            f"\n<b>{i}. {teams}</b>",
            f"   🏆 {names.get(code, code)}",
            f"   🗓 {_local_time(leg.get('commence_time', ''))}",
            f"   {_outcome_emoji(leg['bet_outcome'])} <b>{leg['bet_label']}</b>",
            f"   💰 Kurs: <b>{leg['bet_odds']:.2f}</b> (z {_local_time(leg.get('odds_at', ''))})",
            f"   📊 Szansa: model {leg['model_prob']:.0%}, rynek {leg['market_prob']:.0%}",
        ]
        if leg["bet_outcome"] in ("1X", "X2", "12"):
            lines.append("   ⚠️ <i>Kurs wyliczony, u bukmachera będzie niższy.</i>")
        if code == "EK":
            lines.append("   ⚠️ <i>Model nie ma danych o Ekstraklasie.</i>")

    lines.append(f"\n🎲 Łączny kurs: <b>{coupon['total_odds']:.2f}</b>")
    return "\n".join(lines)


def send_coupons(coupons: list, first_coupon_index: int = 1) -> None:
    """Wysyła wszystkie kupony na Telegram."""
    date_str = datetime.now(_WARSAW).strftime("%d.%m.%Y %H:%M")

    if not coupons:
        send_message(
            f"ℹ️ <b>AI Betting System</b> — {date_str}\n\n"
            "Żaden mecz nie spełnia dziś kryteriów."
        )
        return

    paper = any(c.get("paper") for c in coupons)
    if paper:
        intro = (
            "📝 <b>Tryb testowy, bez stawek.</b>\n"
            "Model nie ma potwierdzonej przewagi nad bukmacherem. "
            "Te typy służą do sprawdzenia go, nie do gry."
        )
    else:
        intro = (
            f"Łączna stawka Kelly: <b>{sum(c['stake'] for c in coupons):.0f} PLN</b>\n"
            "⚠️ <i>To szacunki, nie gwarancja zysku.</i>"
        )
    send_message(f"🤖 <b>AI BETTING SYSTEM</b>\n📅 {date_str}, typów: {len(coupons)}\n\n{intro}")

    for i, coupon in enumerate(coupons, first_coupon_index):
        send_message(format_paper_coupon(coupon, i) if paper else format_coupon(coupon, i))


def send_alert(message: str) -> None:
    """Wysyła alert o błędzie pipeline'u."""
    send_message(f"🚨 <b>ALERT SYSTEMU</b>\n\n{escape(redact(message)[:3000])}")


def send_stats(stats: dict) -> None:
    """Wysyła statystyki: typy na papierze, starsze kupony i CLV."""
    settled = stats.get("paper_won", 0) + stats.get("paper_lost", 0)
    msg = (
        "📊 <b>STATYSTYKI</b>\n\n"
        "<b>Typy testowe</b> (1 jednostka na kupon)\n"
        f"Wygrane {stats.get('paper_won', 0)}, przegrane {stats.get('paper_lost', 0)}, "
        f"w grze {stats.get('paper_pending', 0)}\n"
    )
    if settled:
        msg += f"Zwrot: <b>{stats['paper_roi']:+.1f}%</b>\n"
    if settled < 300:
        msg += f"<i>Próba za mała na wnioski ({settled} z min. 300).</i>\n"

    if stats.get("total_coupons", 0):
        msg += (
            "\n<b>Starsze kupony</b> (kwiecień–maj 2026)\n"
            f"Wygrane {stats['won']}, przegrane {stats['lost']}, nierozliczone {stats['pending']}\n"
            f"Zwrot: {stats['model_roi']:+.1f}%. <i>To nie dowód skuteczności: "
            "dwa prawie identyczne kupony z kursem 19 dały ponad połowę zwrotu.</i>\n"
        )

    if stats.get("clv_legs", 0) >= 5:
        msg += (
            f"\n📐 CLV: <b>{stats['clv_avg']:+.2f}%</b>, "
            f"dodatnie {stats['clv_positive_pct']:.0f}% z {stats['clv_legs']} typów\n"
        )
    if stats.get("overdue", 0):
        msg += f"\n⚠️ Kupony bez wyniku od ponad 3 dni: {stats['overdue']}. Wymagają sprawdzenia.\n"

    send_message(msg)


def format_resolved_notification(resolved: list[dict]) -> str:
    """
    Formatuje powiadomienie o automatycznie rozliczonych kuponach.

    Args:
        resolved: lista slownikow z auto_resolve_pending_coupons()
                  [{coupon_nr, type, result, total_odds, stake, payout, legs, clv_parts}]

    Przyklad wyjscia:
      🤖 Auto-rozliczono 2 kupony

      ✅ #3 SINGIEL @ 2.10
         Man City vs Arsenal → H (wygrana gosp.)
         Kelly: 30 PLN | Zwrot: 63 PLN
         CLV: +2.4%

      ❌ #4 PODWOJNY @ 5.20
         Liverpool vs Chelsea → A
         Dortmund vs Bayern → H
         Kelly: 20 PLN
    """
    if not resolved:
        return ""

    won  = [r for r in resolved if r["result"] == "WON"]
    lost = [r for r in resolved if r["result"] == "LOST"]

    lines = [f"🤖 <b>Auto-rozliczono {len(resolved)} {'kupon' if len(resolved) == 1 else 'kupony' if len(resolved) < 5 else 'kuponow'}</b>"]

    for r in resolved:
        nr         = r["coupon_nr"]
        result     = r["result"]
        coupon_type = r["type"]
        odds       = r["total_odds"]
        stake      = r["stake"]
        payout     = r["payout"]
        clv_parts  = r.get("clv_parts", [])

        emoji = "✅" if result == "WON" else "❌"
        lines.append("")
        lines.append(f"{emoji} <b>#{nr} {coupon_type} @ {odds:.2f}</b>")

        # Nogi kuponu
        for leg in r.get("legs", []):
            home    = leg.get("home_team", "?")[:14]
            away    = leg.get("away_team", "?")[:14]
            outcome = leg.get("bet_outcome", "?")
            label   = leg.get("bet_label", outcome)
            score   = f", wynik {leg['final_score']}" if leg.get("final_score") else ""
            day     = _local_time(leg.get("commence_time", ""))
            lines.append(f"   {escape(home)} – {escape(away)} ({day}): <b>{label}</b>{score}")

        # Finansowe
        if r.get("paper"):
            pass
        elif result == "WON":
            lines.append(f"   💰 Kelly: {stake:.0f} PLN | Zwrot: <b>{payout:.0f} PLN</b> (+{payout - stake:.0f})")
        else:
            lines.append(f"   💸 Kelly: {stake:.0f} PLN | Strata: -{stake:.0f} PLN")

        # CLV jesli dostepne
        if clv_parts:
            clv_str = " | ".join(clv_parts)
            lines.append(f"   📐 CLV: {clv_str}")

    # Podsumowanie finansowe
    if any(not r.get("paper") for r in resolved) and len(resolved) > 1:
        lines.append("")
        lines.append("━━━━━━━━━━━━━━━━━━━━━━")
        total_stake  = sum(r["stake"]  for r in resolved)
        total_payout = sum(r["payout"] for r in resolved)
        net          = total_payout - total_stake
        net_emoji    = "✅" if net >= 0 else "❌"
        lines.append(f"{net_emoji} Bilans tej sesji: <b>{net:+.0f} PLN</b>")
        lines.append(f"   Wygrane: {len(won)} | Przegrane: {len(lost)}")

    return "\n".join(lines)


def send_resolved_notification(resolved: list[dict]) -> None:
    """Wysyła powiadomienie o rozliczonych kuponach."""
    if resolved:
        send_message(format_resolved_notification(resolved))
