#!/usr/bin/env python3
import argparse

from dashboard import server

if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "command", nargs="?", default="serve", choices=["serve", "probe-agy"]
    )
    parser.add_argument("--force", action="store_true")
    args = parser.parse_args()
    if args.command == "probe-agy":
        import ao_account_fp

        result = ao_account_fp.bootstrap_agy_probes(force=args.force)
        print("passed" if result["passed"] else "unverified")
    else:
        with server() as srv:
            srv.serve_forever()
