# Core configuration and shared infrastructure

This package contains application-wide security helpers. `security.py` resolves the `X-API-Key` header to a household id; `tenancy.py` loads and validates local household/key configuration. Logging and general application configuration remain planned.

Configuration should be validated at startup and read from environment variables. Never commit real credentials. Logs must be structured and must not include veterinary document contents, secrets, or unnecessary personal data.
