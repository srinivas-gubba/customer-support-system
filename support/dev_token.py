import argparse
from datetime import datetime, timedelta, timezone

import jwt

from .config import settings
from .schemas import customer_key


def main():
    parser = argparse.ArgumentParser(description="Issue a local test customer token")
    parser.add_argument("customer_id")
    args = parser.parse_args()
    config = settings()
    now = datetime.now(timezone.utc)
    print(jwt.encode({"sub": str(customer_key(args.customer_id)), "iss": config.jwt_issuer,
                      "aud": config.jwt_audience, "iat": now, "exp": now + timedelta(hours=1)},
                     config.jwt_secret.get_secret_value(), algorithm="HS256"))


if __name__ == "__main__":
    main()
