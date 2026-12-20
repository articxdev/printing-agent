from __future__ import annotations

import argparse
import logging
import os
import signal
import sys

from printkiosk import __version__
from printkiosk.config import ConfigError, load_config, permission_problems

DEFAULT_CONFIG = "/etc/printkiosk/config.json"


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="printkiosk-agent", description="Kiosk print agent")
    ap.add_argument("--config", default=os.environ.get("PRINTKIOSK_CONFIG", DEFAULT_CONFIG))
    ap.add_argument("--selftest", action="store_true", help="check config, network, token, CUPS and printer, then exit")
    ap.add_argument("--print-test-page", action="store_true", help="with --selftest: also print the bundled test page")
    ap.add_argument("--show-options", action="store_true", help="show the printer's CUPS options (lpoptions -l)")
    ap.add_argument("--version", action="store_true")
    args = ap.parse_args(argv)

    if args.version:
        print(__version__)
        return 0
    if args.selftest:
        from printkiosk.selftest import run_selftest
        return run_selftest(args.config, args.print_test_page)

    try:
        cfg = load_config(args.config)
    except ConfigError as e:
        print(f"CONFIG ERROR: {e}", file=sys.stderr)
        return 2

    if args.show_options:
        from printkiosk.selftest import show_options
        return show_options(cfg.printer_name)

    from printkiosk.logutil import setup_logging
    setup_logging([cfg.kiosk_token])
    log = logging.getLogger("printkiosk")
    for problem in permission_problems(args.config):
        log.warning("%s", problem)

    from printkiosk.api_client import ApiClient
    from printkiosk.cups_client import CupsError, make_cups_client
    from printkiosk.job_runner import Agent
    from printkiosk.notify import Notifier
    from printkiosk.state_db import StateDb

    try:
        os.makedirs(cfg.state_dir, mode=0o700, exist_ok=True)
        db = StateDb(os.path.join(cfg.state_dir, "state.db"))
        cups = make_cups_client(cfg.printer_name, cfg.cups_backend)
    except (OSError, CupsError) as e:
        log.error("startup failed: %s", e)
        return 3

    agent = Agent(cfg, ApiClient(cfg.api_base_url, cfg.kiosk_token, cfg.request_timeout_seconds), cups, db, Notifier())

    def _stop(signum, _frame):
        log.info("signal %s received, shutting down", signum)
        agent.stop.set()

    signal.signal(signal.SIGTERM, _stop)
    signal.signal(signal.SIGINT, _stop)
    agent.run()
    return 0
