"""
main.py – Główny orkiestrator pipeline'u.
Uruchamiany przez GitHub Actions lub ręcznie.

Tryby użycia:
  python main.py fetch    – pobierz wyniki historyczne i kursy, zaktualizuj CLV
  python main.py train    – wytrenuj model
  python main.py coupon   – wygeneruj typy i wyślij na Telegram
  python main.py resolve  – rozlicz zakończone kupony (raz dziennie)
  python main.py stats    – wyślij statystyki
  python main.py bot      – odpowiedz na komendy z Telegrama
  python main.py full     – fetch + train + coupon

UWAGA: ten plik NIE jest botem. Kod komend bota jest w notify/bot_handler.py.
7.05.2026 main.py został omyłkowo nadpisany kopią bota i przez 8 miesięcy żadne
zadanie nie robiło tego, co powinno. Pilnuje tego tests/test_pipeline.py.

Zasada: każda awaria kończy się kodem wyjścia 1 (czerwone zadanie w GitHub
Actions) i, jeśli Telegram działa, wiadomością z alertem.
"""
import logging
import sys

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(name)-25s %(levelname)s %(message)s",
)
log = logging.getLogger("main")


def run_fetch() -> None:
    from pipeline.fetch_clv import update_clv
    from pipeline.fetch_odds import fetch_all_odds
    from pipeline.fetch_stats import fetch_all_stats

    # Awaria jednego źródła nie blokuje drugiego, ale na końcu i tak jest błędem.
    errors = []
    for step in (fetch_all_stats, fetch_all_odds, update_clv):
        try:
            step()
        except Exception as exc:
            log.exception(f"Krok {step.__name__} nie powiódł się")
            errors.append(f"{step.__name__}: {exc}")
    if errors:
        raise RuntimeError("; ".join(errors))


def run_train() -> None:
    from model.train import train_model
    train_model()


def run_coupon() -> None:
    from coupon.builder import build_coupons, next_coupon_number, save_coupons
    from coupon.value_engine import find_value_bets
    from model.predict import predict_matches
    from notify.telegram import send_alert, send_coupons

    predictions = predict_matches()
    if not predictions:
        send_alert("Brak predykcji! Sprawdź: dane, kursy, model.")
        return

    coupons     = build_coupons(find_value_bets(predictions))
    first_index = next_coupon_number()
    if coupons:
        save_coupons(coupons)
    send_coupons(coupons, first_coupon_index=first_index)


def run_resolve() -> None:
    from model.evaluate import auto_resolve_pending_coupons
    from notify.telegram import send_resolved_notification

    resolved, errors = auto_resolve_pending_coupons()
    if resolved:
        send_resolved_notification(resolved)
    if errors:
        raise RuntimeError("Nie pobrano wyników: " + "; ".join(errors))


def run_stats() -> None:
    from model.evaluate import update_coupon_results
    from notify.telegram import send_stats
    send_stats(update_coupon_results())


def run_bot() -> None:
    from notify.bot_handler import poll_and_respond
    poll_and_respond()


def run_full() -> None:
    run_fetch()
    run_train()
    run_coupon()


MODES = {
    "fetch":   run_fetch,
    "train":   run_train,
    "coupon":  run_coupon,
    "resolve": run_resolve,
    "stats":   run_stats,
    "bot":     run_bot,
    "full":    run_full,
}


def main() -> int:
    mode = sys.argv[1] if len(sys.argv) > 1 else ""
    if mode not in MODES:
        log.error(f"Nieznany tryb: '{mode}'. Dostępne: {', '.join(MODES)}")
        return 1

    from notify import telegram

    log.info(f"Tryb: {mode}")
    try:
        MODES[mode]()
    except Exception as exc:
        log.exception(f"Błąd w trybie '{mode}'")
        telegram.send_alert(f"Zadanie „{mode}” nie powiodło się.\n{type(exc).__name__}: {exc}")
        return 1

    if telegram.failed_sends:
        log.error(f"Nie wysłano {telegram.failed_sends} wiadomości na Telegram.")
        return 1

    log.info(f"Tryb '{mode}' zakończony.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
