"""
Protected CLI utility to create an authorized Seller (Admin) account in Supabase.
Requires SELLER_SETUP_SECRET from .env so arbitrary visitors cannot create Sellers.

Usage:
    python setup_seller.py --name "Admin Seller" --email "seller@example.com" --phone "+15550101" --password "StrongPassword123" --secret "<SELLER_SETUP_SECRET>"
"""

import argparse
import hmac
import sys

from werkzeug.security import generate_password_hash

from app import EMAIL_REGEX, PHONE_REGEX, app, get_supabase, is_supabase_configured


def main() -> int:
    parser = argparse.ArgumentParser(description="Create an authorized NovaMart Seller account.")
    parser.add_argument("--name", required=True, help="Seller full name")
    parser.add_argument("--email", required=True, help="Seller email address")
    parser.add_argument("--phone", required=True, help="Seller phone number")
    parser.add_argument("--password", required=True, help="Seller password (min 8 characters)")
    parser.add_argument("--secret", required=True, help="SELLER_SETUP_SECRET from .env")
    args = parser.parse_args()

    expected_secret = app.config.get("SELLER_SETUP_SECRET", "")
    if not expected_secret:
        print("ERROR: SELLER_SETUP_SECRET is not set in .env.", file=sys.stderr)
        return 1

    if not hmac.compare_digest(args.secret.strip(), expected_secret):
        print("ERROR: Invalid SELLER_SETUP_SECRET.", file=sys.stderr)
        return 1

    if not is_supabase_configured():
        print("ERROR: Supabase credentials are missing in .env.", file=sys.stderr)
        return 1

    email = args.email.strip().lower()
    if not EMAIL_REGEX.match(email):
        print("ERROR: Invalid email format.", file=sys.stderr)
        return 1
    if not PHONE_REGEX.match(args.phone.strip()):
        print("ERROR: Invalid phone format.", file=sys.stderr)
        return 1
    if len(args.password) < 8:
        print("ERROR: Password must be at least 8 characters.", file=sys.stderr)
        return 1

    sb = get_supabase()
    existing = sb.table("profiles").select("id, role").eq("email", email).limit(1).execute()
    password_hash = generate_password_hash(args.password, method="pbkdf2:sha256")

    if existing.data:
        print(f"ERROR: Account with email {email} already exists.", file=sys.stderr)
        return 1

    res = (
        sb.table("profiles")
        .insert(
            {
                "full_name": args.name.strip(),
                "email": email,
                "phone": args.phone.strip(),
                "password_hash": password_hash,
                "role": "seller",
            }
        )
        .execute()
    )
    if res.data:
        print(f"SUCCESS: Authorized Seller account created for {email} (id={res.data[0]['id']}).")
        return 0

    print("ERROR: Failed to insert Seller profile.", file=sys.stderr)
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
