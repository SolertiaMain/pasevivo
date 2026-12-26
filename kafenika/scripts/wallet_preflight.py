"""Validate the configured Wallet identities without creating passes or campaigns."""
from __future__ import annotations

import argparse

from app.config import get_settings, get_wallet_secret
from app.google_wallet import API_BASE, GoogleWalletService, GoogleWalletError
from app.wallet_pass import WalletPassService


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--apple", action="store_true", help="Check the dedicated signing material")
    parser.add_argument("--google", action="store_true", help="Read issuer and loyalty class status")
    args = parser.parse_args()
    if not args.apple and not args.google:
        parser.error("Select --apple, --google or both")
    success = True
    settings = get_settings()
    if args.apple:
        try:
            secret = get_wallet_secret()
            if not settings.apple_pass_type_id or secret["pass_type_identifier"] != settings.apple_pass_type_id:
                raise ValueError("Configure the matching dedicated APPLE_PASS_TYPE_ID")
            if secret["team_identifier"] != settings.apple_team_id:
                raise ValueError("Configure the matching dedicated APPLE_TEAM_ID")
            WalletPassService.validate_signing_material(secret)
            print("Apple: identity and signing material validated")
        except Exception as exc:
            print(f"Apple: validation failed ({type(exc).__name__}); check the configured dedicated secret")
            success = False
    if args.google:
        service = GoogleWalletService()
        try:
            if not service.enabled:
                raise RuntimeError("Google Wallet configuration incomplete")
            issuer = service._request("GET", f"{API_BASE}/issuer/{service.issuer_id}")
            loyalty_class = service._request("GET", f"{API_BASE}/loyaltyClass/{service.class_id}", allow_not_found=True)
            print(f"Google: issuer HTTP {issuer.status_code}; loyalty class HTTP {loyalty_class.status_code}")
            if loyalty_class.status_code == 200:
                review_status = loyalty_class.json().get("reviewStatus", "UNKNOWN")
                print(f"Google: class review status {review_status}")
                success = success and review_status == "APPROVED"
            else:
                success = False
        except GoogleWalletError as exc:
            print(f"Google: provider access failed (HTTP {exc.status_code})")
            success = False
        except Exception as exc:
            print(f"Google: validation failed ({type(exc).__name__}); check issuer and credentials")
            success = False
    return 0 if success else 1


if __name__ == "__main__":
    raise SystemExit(main())
