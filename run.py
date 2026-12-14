"""
CLI entry point.

    python run.py cycle          # run one US + India cycle (propose-only unless AUTO_EXECUTE=true)
    python run.py cycle --market US
    python run.py cycle --stops-only   # check open positions' stop/take-profit against current price only
    python run.py retry-entry --market US --symbol QQQ   # re-attempt one symbol's BUY that was
                                                           # REJECTED earlier today (e.g. after a
                                                           # sizing bug fix) -- run_market_cycle
                                                           # itself never retries same-day by design
    python run.py backtest       # run the strategy backtest, all universes (see paper_trader/backtest/run_backtest.py)
    python run.py backtest --universe commodities
    python run.py backtest --universe crypto           # Binance spot pairs (see settings.crypto_pairs)
    python run.py backtest --universe crypto_futures   # same pairs, USD-M futures OHLCV (no leverage/funding modeled)
    python run.py backtest --sweep donchian   # compare Donchian entry/exit/trend-filter variants
    python run.py rotation       # run the momentum rotation backtest (see paper_trader/backtest/run_rotation_backtest.py)
    python run.py rotation --universe india
    python run.py crypto         # one crypto paper-trading cycle (propose-only unless AUTO_EXECUTE=true)
    python run.py crypto --loop --interval-hours 24   # run cycles forever, sleeping between them
    python run.py rebalance --market US [--execute]   # one-off: resize held positions to confidence-scaled 12% slices
                                  # (dry-run unless --execute; never closes a position)
    python run.py shadow-india   # propose-only run of the India momentum candidate; never executes,
                                  # keeps its own hypothetical ledger (see paper_trader/shadow.py)
    python run.py shadow-crypto  # propose-only run of crypto Donchian 20/10; never executes
                                  # (see paper_trader/shadow.py)
    python run.py jev-trade [--markets US,INDIA,CRYPTO]   # Jev makes the buy/sell/hold decisions in its OWN paper accounts
    python run.py jev-report     # calibration of the log-only Jev opinions vs real outcomes
    python run.py status         # refresh open positions to the latest price (via check_stops_only,
                                  # so a real stop can still fire) and print P&L for US, INDIA, CRYPTO
"""
import argparse
import json
import time

from loguru import logger

from paper_trader.config import settings
from paper_trader.orchestrator import MARKETS, TradingBot
from paper_trader.crypto_orchestrator import CryptoTradingBot


def main():
    parser = argparse.ArgumentParser()
    sub = parser.add_subparsers(dest="command", required=True)

    cycle_parser = sub.add_parser("cycle")
    cycle_parser.add_argument("--market", choices=["US", "INDIA"], default=None)
    cycle_parser.add_argument(
        "--stops-only", action="store_true",
        help=(
            "Run only TradingBot.check_stops_only() instead of the full cycle -- checks "
            "open positions' stop/take-profit against the current price and exits on a "
            "breach, never opens a new position. Meant for a separate, more frequent "
            "schedule than the once-daily full cycle, limited to market hours; see "
            "stocks-intraday-stops.yml and CHECKPOINT.md 'Intraday stop monitoring'."
        ),
    )

    backtest_parser = sub.add_parser("backtest")
    backtest_parser.add_argument(
        "--universe",
        default="us,india,commodities",
        help="Comma-separated subset to run: us, india, commodities (default: all three)",
    )
    backtest_parser.add_argument(
        "--sweep",
        choices=["donchian"],
        default=None,
        help="Run a parameter sweep for the named strategy instead of the fixed strategy list",
    )

    retry_parser = sub.add_parser("retry-entry")
    retry_parser.add_argument("--market", choices=["US", "INDIA"], required=True)
    retry_parser.add_argument("--symbol", required=True)

    sub.add_parser("commodities")
    sub.add_parser("carry")
    sub.add_parser("options")
    advise_plan = sub.add_parser("advise-plan")
    advise_plan.add_argument("--out", required=True)
    advise_plan.add_argument("--max", type=int, default=6)
    advise_record = sub.add_parser("advise-record")
    advise_record.add_argument("--results", required=True)
    watch_parser = sub.add_parser("watch")
    watch_parser.add_argument("--digest", action="store_true", help="also send the daily Telegram summary")
    sub.add_parser("status")
    sub.add_parser("shadow-india")
    rebalance_parser = sub.add_parser("rebalance")
    rebalance_parser.add_argument("--market", choices=["US", "INDIA"], default="US")
    rebalance_parser.add_argument("--execute", action="store_true")
    sub.add_parser("shadow-crypto")
    sub.add_parser("jev-report")
    jev_trade_parser = sub.add_parser("jev-trade")
    jev_trade_parser.add_argument("--markets", default="US,INDIA,CRYPTO")

    rotation_parser = sub.add_parser("rotation")
    rotation_parser.add_argument(
        "--universe",
        default="us,india",
        help="Comma-separated subset to run: us, india (default: both)",
    )

    crypto_parser = sub.add_parser("crypto")
    crypto_parser.add_argument("--loop", action="store_true", help="Run cycles forever instead of once")
    crypto_parser.add_argument(
        "--interval-hours", type=float, default=24.0,
        help="Hours to sleep between cycles when --loop is set (default: 24, matches the daily-bar strategy)",
    )
    crypto_parser.add_argument(
        "--stops-only", action="store_true",
        help=(
            "Run only CryptoTradingBot.check_stops_only() instead of the full cycle -- "
            "checks open positions' stop/take-profit against the current price and exits "
            "on a breach, never opens a new position. Meant for a separate, more frequent "
            "schedule than the once-daily full cycle; see CHECKPOINT.md 'Intraday stop "
            "monitoring'. Not combinable with --loop (looping the full cycle already covers "
            "this; loop the stops-only check via its own scheduler/cron instead)."
        ),
    )

    args = parser.parse_args()

    if args.command == "backtest":
        from paper_trader.backtest.run_backtest import main as run_backtest_main
        backtest_args = ["--universe", args.universe]
        if args.sweep:
            backtest_args += ["--sweep", args.sweep]
        run_backtest_main(backtest_args)
        return

    if args.command == "retry-entry":
        logger.info(f"AUTO_EXECUTE={settings.auto_execute}")
        bot = TradingBot()
        result = bot.retry_entry(args.market, args.symbol)
        print(json.dumps(result, indent=2, default=str))
        return

    if args.command == "rebalance":
        from datetime import datetime, timedelta
        from paper_trader import rebalance
        from paper_trader.confidence import rule_confidence
        bot = TradingBot()
        cfg = MARKETS[args.market]
        trader = bot.traders[args.market]
        symbols = list(trader.portfolio.positions)
        data = bot.fetcher.fetch_many(symbols, start_date=(datetime.now() - timedelta(days=400)).strftime("%Y-%m-%d"), india=cfg["india"])
        prices = {s: float(df["close"].iloc[-1]) for s, df in data.items() if not df.empty}
        confs = {s: rule_confidence(df).score for s, df in data.items() if not df.empty}
        result = rebalance.plan(trader, prices, confs, india=cfg["india"], market=args.market)
        result["executed"] = []
        if args.execute:
            result["executed"] = rebalance.execute(trader, result, f"{args.market} rebalance")
            bot._save(args.market)
            result["cash_after"] = trader.portfolio.capital
            result["portfolio_value_after"] = trader.portfolio.total_value
        print(json.dumps(result, indent=2, default=str))
        return

    if args.command == "shadow-india":
        from paper_trader.shadow import IndiaShadowRun
        print(json.dumps(IndiaShadowRun().run(), indent=2, default=str))
        return

    if args.command == "shadow-crypto":
        from paper_trader.shadow import CryptoShadowRun
        print(json.dumps(CryptoShadowRun().run(), indent=2, default=str))
        return

    if args.command == "jev-trade":
        from paper_trader.jev_trader import JevTrader
        print(json.dumps(JevTrader().run([m.strip().upper() for m in args.markets.split(",")]), indent=2, default=str))
        return

    if args.command == "jev-report":
        from paper_trader import jev
        print(json.dumps(jev.report(), indent=2, default=str))
        return

    if args.command == "advise-plan":
        from paper_trader import advisor
        from paper_trader.persistence.state_store import load_state
        plan = advisor.select(load_state("market_watch") or {}, args.max)
        json.dump(plan, open(args.out, "w"))
        print(json.dumps([f"{p['market']}:{p['ticker']}" for p in plan]))
        return

    if args.command == "advise-record":
        from datetime import datetime, timezone
        from paper_trader import advisor
        from paper_trader.persistence.state_store import load_state, save_state
        results = json.load(open(args.results))
        today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
        log = advisor.record(load_state(advisor.STATE_KEY), results, today)
        save_state(advisor.STATE_KEY, log)
        print(json.dumps({"results": len(results), "failed": sum(1 for r in results if r.get("error")),
                          "logged_total": len(log["entries"])}))
        return

    if args.command == "watch":
        from paper_trader.watch import run as run_watch
        watch = run_watch(digest=args.digest)
        print(json.dumps({m: len(b["rows"]) for m, b in watch["markets"].items()}))
        return

    if args.command == "options":
        from paper_trader.options_orchestrator import OptionsBot
        logger.info(f"AUTO_EXECUTE={settings.auto_execute}")
        print(json.dumps(OptionsBot().run_cycle(), indent=2, default=str))
        return

    if args.command == "carry":
        from paper_trader import carry
        from paper_trader.notify import send_telegram_message
        from paper_trader.persistence.state_store import load_state, save_state
        out = carry.run_cycle(load_state(carry.STATE_KEY), notify=send_telegram_message)
        save_state(carry.STATE_KEY, out["state"])
        print(json.dumps({k: v for k, v in out.items() if k != "state"}, indent=2, default=str))
        return

    if args.command == "commodities":
        from paper_trader.commodities_orchestrator import CommoditiesBot
        logger.info(f"AUTO_EXECUTE={settings.auto_execute}")
        print(json.dumps(CommoditiesBot().run_cycle(), indent=2, default=str))
        return

    if args.command == "status":
        from paper_trader.persistence.state_store import load_state
        from paper_trader.commodities_orchestrator import CommoditiesBot
        stock_bot = TradingBot()
        crypto_bot = CryptoTradingBot()
        commodities_bot = CommoditiesBot()
        commodities_bot.mark_to_market()
        from paper_trader.options_orchestrator import OptionsBot
        options_bot = OptionsBot()
        try:
            options_bot.mark_to_market()
        except Exception as e:  # an options data hiccup must never break the whole status page
            logger.warning(f"options mark failed: {type(e).__name__}")
        stop_actions = stock_bot.check_all_stops_only()
        crypto_stop_actions = crypto_bot.check_stops_only()
        from paper_trader.jev_trader import jev_status
        result = {
            "JEV": jev_status(["US", "INDIA", "CRYPTO"]),
            "US": {**stock_bot.get_status("US"), "stop_actions": stop_actions["US"]},
            "INDIA": {**stock_bot.get_status("INDIA"), "stop_actions": stop_actions["INDIA"]},
            "CRYPTO": {**crypto_bot.get_status(), "stop_actions": crypto_stop_actions},
            "COMMODITIES": commodities_bot.get_status(),
            "OPTIONS": options_bot.get_status(),
            "WATCH": load_state("market_watch"),
            "FUTURES": load_state("futures_watch"),
            "ADVISOR": __import__("paper_trader.advisor", fromlist=["x"]).view(
                load_state("advisor_log"), load_state("market_watch")),
        }
        from paper_trader import carry
        result["CARRY"] = carry.status(load_state(carry.STATE_KEY))
        if result["CARRY"] is None:
            result.pop("CARRY")
        from paper_trader.benchmark import all_compare
        result["VS_MARKET"] = all_compare(result)
        print(json.dumps(result, indent=2, default=str))
        return

    if args.command == "rotation":
        from paper_trader.backtest.run_rotation_backtest import main as run_rotation_main
        run_rotation_main(["--universe", args.universe])
        return

    if args.command == "crypto":
        logger.info(f"AUTO_EXECUTE={settings.auto_execute}")
        bot = CryptoTradingBot()

        if args.stops_only:
            if args.loop:
                raise SystemExit("--stops-only and --loop cannot be combined; see --stops-only's help text")
            actions = bot.check_stops_only()
            print(json.dumps(actions, indent=2, default=str))
            return

        if not args.loop:
            actions = bot.run_cycle()
            print(json.dumps(actions, indent=2, default=str))
            return
        logger.info(f"Looping crypto cycles every {args.interval_hours}h. Ctrl+C to stop.")
        while True:
            try:
                actions = bot.run_cycle()
                print(json.dumps(actions, indent=2, default=str))
            except Exception as e:
                # A single bad cycle (network blip, bad data) must not kill
                # a process meant to run unattended for days.
                logger.error(f"Crypto cycle failed, will retry next interval: {e}")
            time.sleep(args.interval_hours * 3600)
        return

    logger.info(f"AUTO_EXECUTE={settings.auto_execute}")
    bot = TradingBot()

    if args.stops_only:
        if args.market:
            actions = bot.check_stops_only(args.market)
            print(json.dumps(actions, indent=2, default=str))
        else:
            results = bot.check_all_stops_only()
            print(json.dumps(results, indent=2, default=str))
        return

    if args.market:
        actions = bot.run_market_cycle(args.market)
        print(json.dumps(actions, indent=2, default=str))
    else:
        results = bot.run_all()
        print(json.dumps(results, indent=2, default=str))


if __name__ == "__main__":
    main()
