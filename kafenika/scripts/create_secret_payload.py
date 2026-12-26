#!/usr/bin/env python3
from __future__ import annotations

import argparse
import json
import secrets
from pathlib import Path


def main() -> None:
    parser = argparse.ArgumentParser(description="Build the Kafenika Apple Wallet secret JSON")
    parser.add_argument("--pass-type-id", required=True)
    parser.add_argument("--team-id", required=True)
    parser.add_argument("--organization", default="Kafenika Coffee Rehab")
    parser.add_argument("--certificate", required=True)
    parser.add_argument("--private-key", required=True)
    parser.add_argument("--wwdr-certificate", required=True)
    parser.add_argument("--private-key-password", default="")
    parser.add_argument(
        "--issuer-api-key",
        default="",
        help="Legacy field retained for compatibility with the existing Apple secret",
    )
    args = parser.parse_args()

    def read(path: str) -> str:
        return Path(path).read_text(encoding="utf-8")

    print(json.dumps({
        "pass_type_identifier": args.pass_type_id,
        "team_identifier": args.team_id,
        "organization_name": args.organization,
        "certificate_pem": read(args.certificate),
        "private_key_pem": read(args.private_key),
        "private_key_password": args.private_key_password,
        "wwdr_certificate_pem": read(args.wwdr_certificate),
        "issuer_api_key": args.issuer_api_key or secrets.token_urlsafe(48),
    }, indent=2))


if __name__ == "__main__":
    main()
