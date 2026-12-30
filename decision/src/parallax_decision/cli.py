"""
parallax keys                 print new secrets
parallax replay               recompute stored decisions and compare
parallax whatif CHANGES.json  show what would change
"""

import argparse
import base64
import json
import os
import secrets
import sys

import httpx
from cryptography.fernet import Fernet


def new_keys() -> str:
    signing = base64.b64encode(secrets.token_bytes(32)).decode()
    return (
        f"PARALLAX_API_KEY={secrets.token_hex(32)}\n"
        f"PARALLAX_ADMIN_KEY={secrets.token_hex(32)}\n"
        f"PARALLAX_MASTER_KEY={Fernet.generate_key().decode()}\n"
        f"PARALLAX_SIGNING_KEY={signing}"
    )


def call(path: str, body: dict) -> dict:
    url = os.getenv("PARALLAX_URL", "http://127.0.0.1:8100")
    key = os.getenv("PARALLAX_ADMIN_KEY", "")
    if not key:
        sys.exit("Set PARALLAX_ADMIN_KEY")
    try:
        response = httpx.post(
            url + path, json=body, headers={"X-API-Key": key}, timeout=600
        )
    except httpx.HTTPError as error:
        sys.exit(f"Cannot reach {url}: {type(error).__name__}")
    if response.status_code != 200:
        sys.exit(f"{response.status_code}: {response.text}")
    return response.json()


def print_replay(result: dict) -> None:
    print(
        f"Replayed {result['checked']}: {result['matched']} match, "
        f"{len(result['mismatches'])} differ, {result['erased']} erased, "
        f"{result['unsealed']} not yet sealed"
    )
    for item in result["mismatches"]:
        print(f"  {item['decision_id']}: {'; '.join(item['problems'])}")


def print_what_if(result: dict) -> None:
    print(
        f"Evaluated {result['evaluated']}: {len(result['changed'])} would change, "
        f"{result['unchanged']} would not"
    )
    for move, count in result["moves"].items():
        print(f"  {move}: {count}")
    for item in result["changed"][:20]:
        why = "; ".join(item["reasons"]) or "nothing flags it any more"
        print(f"    {item['transaction_id']}: {why}")
    if len(result["changed"]) > 20:
        print(f"    and {len(result['changed']) - 20} more (use --json)")
    if result["unreadable"]:
        print(f"  Unreadable records: {', '.join(result['unreadable'])}")


LEFT_OUT = (
    "Not every decision in the selection was looked at. "
    "Narrow it with --since and --until."
)


def main(argv=None) -> None:
    parser = argparse.ArgumentParser(prog="parallax")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("keys", help="print new secrets")
    for name in ("replay", "whatif"):
        sub = commands.add_parser(name)
        sub.add_argument("--since", help="ISO 8601 time with an offset")
        sub.add_argument("--until")
        sub.add_argument("--json", action="store_true")
        if name == "whatif":
            sub.add_argument("changes", help="JSON file, or - for standard input")
    args = parser.parse_args(argv)

    if args.command == "keys":
        print(new_keys())
        return
    body = {k: v for k, v in (("since", args.since), ("until", args.until)) if v}
    if args.command == "whatif":
        source = sys.stdin if args.changes == "-" else open(args.changes)
        with source:
            body["changes"] = json.load(source)
    result = call(f"/v1/{args.command}", body)
    if args.json:
        print(json.dumps(result, indent=2))
    elif args.command == "replay":
        print_replay(result)
    else:
        print_what_if(result)
    truncated = result.get("truncated", False)
    if truncated:
        print(LEFT_OUT, file=sys.stderr)
    # A replay that skipped decisions has not shown that they all still match.
    if args.command == "replay" and (result["mismatches"] or truncated):
        sys.exit(1)
