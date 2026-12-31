"""
parallax keys                 print new secrets
parallax rotate-signing-key   replace the signing key, keeping old records good
parallax replay               recompute stored decisions and compare
parallax whatif CHANGES.json  show what would change
parallax verify RECEIPT.json  check a signed receipt, offline
"""

import argparse
import base64
import json
import os
import secrets
import sys

import httpx
from cryptography.fernet import Fernet

from .crypto import public_of
from .receipts import check


def new_keys() -> str:
    signing = base64.b64encode(secrets.token_bytes(32)).decode()
    return (
        f"PARALLAX_API_KEY={secrets.token_hex(32)}\n"
        f"PARALLAX_ADMIN_KEY={secrets.token_hex(32)}\n"
        f"PARALLAX_MASTER_KEY={Fernet.generate_key().decode()}\n"
        f"PARALLAX_SIGNING_KEY={signing}"
    )


def rotated(signing_key: str, retired: str) -> str:
    """The two settings that replace the signing key and remember the old one."""
    old = [k for k in (public_of(signing_key), *retired.split(",")) if k]
    signing = base64.b64encode(secrets.token_bytes(32)).decode()
    return (
        f"PARALLAX_SIGNING_KEY={signing}\n"
        f"PARALLAX_RETIRED_PUBLIC_KEYS={','.join(dict.fromkeys(old))}"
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


def combine(total: dict, page: dict) -> None:
    """Add one page of a replay or what if to what came before."""
    for name, value in page.items():
        if name in ("truncated", "next_after"):
            continue
        if isinstance(value, int):
            total[name] = total.get(name, 0) + value
        elif isinstance(value, list):
            total[name] = total.get(name, []) + value
        elif isinstance(value, dict):
            counts = total.setdefault(name, {})
            for key, count in value.items():
                counts[key] = counts.get(key, 0) + count


def every_page(path: str, body: dict) -> dict:
    """The server answers a few thousand decisions at a time: follow them all."""
    total: dict = {}
    while True:
        page = call(path, body)
        combine(total, page)
        if page.get("next_after") is None:
            return total
        body = {**body, "after": page["next_after"]}


def print_replay(result: dict) -> None:
    print(
        f"Replayed {result['checked']}: {result['matched']} match, "
        f"{len(result['mismatches'])} differ, {result['erased']} erased, "
        f"{result['unsealed']} not yet sealed"
    )
    for item in result["mismatches"]:
        print(f"  {item['decision_id']}: {'; '.join(item['problems'])}")
    if "missing" in result:
        print(f"Sealed decisions missing from the database: {len(result['missing'])}")
        for decision_id in result["missing"]:
            print(f"  {decision_id}")


def print_what_if(result: dict) -> None:
    print(
        f"Evaluated {result['evaluated']}: {len(result['changed'])} would change, "
        f"{result['unchanged']} would not"
    )
    for move, count in result["moves"].items():
        print(f"  {move}: {count}")
    for kind, count in result.get("labelled", {}).items():
        print(f"  Labelled: {kind}: {count}")
    for item in result["changed"][:20]:
        why = "; ".join(item["reasons"]) or "nothing flags it any more"
        print(f"    {item['transaction_id']}: {why}")
    if len(result["changed"]) > 20:
        print(f"    and {len(result['changed']) - 20} more (use --json)")
    if result["unreadable"]:
        print(f"  Unreadable records: {', '.join(result['unreadable'])}")


def verify_receipt(path: str, public_keys: list) -> None:
    if not public_keys:
        sys.exit(
            "Give the issuer's key with --public-key or PARALLAX_PUBLIC_KEY. "
            "The key written inside a receipt proves nothing."
        )
    try:
        with open(path) as source:
            document = json.load(source)
    except (OSError, ValueError) as error:
        sys.exit(f"Cannot read {path}: {error}")
    problems = check(document, public_keys)
    if problems:
        sys.exit("NOT VERIFIED: " + "; ".join(problems))
    receipt = document["receipt"]
    print(
        f"VERIFIED: {receipt['transaction_id']} was decided "
        f"{receipt['outcome']} at {receipt['created_at']}"
    )


def main(argv=None) -> None:
    parser = argparse.ArgumentParser(prog="parallax")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("keys", help="print new secrets")
    verifier = commands.add_parser("verify", help="check a signed receipt")
    verifier.add_argument("receipt")
    verifier.add_argument(
        "--public-key",
        action="append",
        help="the issuer's key; repeat it for keys retired by rotation",
    )
    commands.add_parser("rotate-signing-key", help="print a new signing key")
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
    if args.command == "rotate-signing-key":
        current = os.getenv("PARALLAX_SIGNING_KEY", "")
        if not current:
            sys.exit("Set PARALLAX_SIGNING_KEY to the key being replaced")
        print(rotated(current, os.getenv("PARALLAX_RETIRED_PUBLIC_KEYS", "")))
        return
    if args.command == "verify":
        given = args.public_key or os.getenv("PARALLAX_PUBLIC_KEY", "").split(",")
        verify_receipt(args.receipt, [key for key in given if key])
        return
    body = {k: v for k, v in (("since", args.since), ("until", args.until)) if v}
    if args.command == "whatif":
        source = sys.stdin if args.changes == "-" else open(args.changes)
        with source:
            body["changes"] = json.load(source)
    result = every_page(f"/v1/{args.command}", body)
    # Missing rows can only be told apart from unselected ones on a full replay.
    if args.command == "replay" and not (args.since or args.until):
        result["missing"] = call("/v1/audit", {})["missing"]
    if args.json:
        print(json.dumps(result, indent=2))
    elif args.command == "replay":
        print_replay(result)
    else:
        print_what_if(result)
    if args.command == "replay" and (result["mismatches"] or result.get("missing")):
        sys.exit(1)
