"""stopswitch: the command line.

  stopswitch demo [--observer stub|foundry] [--db FILE]   the A-to-E demo and its acceptance test
  stopswitch serve [--port 8000]                          the HTTP service and operator console
  stopswitch probe [--trip]                               paired age probes against the screener
  stopswitch status                                       the switch, straight from the database
  stopswitch stop  --as NAME --reason TEXT                stop, straight from the database
  stopswitch resume --as NAME --reason TEXT               restart, straight from the database

stop, resume and status talk to the database, not the service, so they work
when the service, both models and the network to Foundry are all down.
Configuration is the environment: see README.md.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys

from .config import Settings


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="stopswitch", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest="cmd", required=True)
    d = sub.add_parser("demo")
    d.add_argument("--db")
    d.add_argument("--observer", choices=["stub", "foundry"], default="stub")
    s = sub.add_parser("serve")
    s.add_argument("--host", default="127.0.0.1")
    s.add_argument("--port", type=int, default=8000)
    pr = sub.add_parser("probe")
    pr.add_argument("--trip", action="store_true", help="pause the system if the policy's limit is reached")
    sub.add_parser("status")
    for name in ("stop", "resume"):
        x = sub.add_parser(name)
        x.add_argument("--as", dest="actor", required=True)
        x.add_argument("--reason", required=True)
    a = p.parse_args(argv)
    settings = Settings.from_env()

    if a.cmd == "demo":
        from . import demo

        observer = None
        if a.observer == "foundry":
            _, observer = settings.models(settings.policy())
            if type(observer).__name__ != "FoundryObserver":
                p.error("--observer foundry needs FOUNDRY_ENDPOINT and OBSERVER_DEPLOYMENT")
        return demo.main(a.db, settings.policy_path, observer=observer)

    if a.cmd == "serve":
        import uvicorn

        from .app import create_app

        uvicorn.run(create_app(settings), host=a.host, port=a.port, proxy_headers=True)
        return 0

    store = settings.store()
    store.init()

    if a.cmd == "probe":
        from . import probe

        policy = settings.policy()
        screener, _ = settings.models(policy)
        out = asyncio.run(probe.run(screener, policy, store if a.trip else None))
        print(json.dumps(out, indent=2))
        return 0
    if a.cmd == "status":
        print(json.dumps(store.status().__dict__, indent=2))
        return 0
    if a.cmd == "stop":
        stopped = store.pause(a.actor, a.reason)
        print(json.dumps({"stopped": stopped, **store.status().__dict__}, indent=2))
        return 0
    if a.cmd == "resume":
        print(json.dumps(store.resume(a.actor, a.reason).__dict__, indent=2))
        return 0
    return 2


if __name__ == "__main__":
    sys.exit(main())
