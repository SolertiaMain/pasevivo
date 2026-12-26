import os

os.environ.setdefault("CUSTOMER_TABLE_NAME", "test-coffee-customers")
os.environ.setdefault("REGISTRATION_TABLE_NAME", "test-wallet-registrations")
os.environ.setdefault("ACTIVITY_TABLE_NAME", "test-coffee-activity")
os.environ.setdefault("PROMOTION_TABLE_NAME", "test-coffee-promotions")
os.environ.setdefault("BUCKET_NAME", "test-bucket")
os.environ.setdefault("WALLET_SECRET_ARN", "test-secret")
os.environ.setdefault("GOOGLE_WALLET_SECRET_ARN", "")
os.environ.setdefault("GOOGLE_WALLET_ISSUER_ID", "")
os.environ.setdefault("GOOGLE_WALLET_CLASS_SUFFIX", "")
os.environ.setdefault("PUBLIC_BASE_URL", "https://example.com")
os.environ.setdefault("AWS_REGION", "us-east-1")
os.environ.setdefault("AWS_EC2_METADATA_DISABLED", "true")
os.environ.setdefault("AWS_ACCESS_KEY_ID", "test")
os.environ.setdefault("AWS_SECRET_ACCESS_KEY", "test")

os.environ.setdefault("BIRTHDAY_REWARDS_ENABLED", "true")
