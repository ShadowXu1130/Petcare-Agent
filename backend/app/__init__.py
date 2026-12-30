"""Application package initialization and local environment configuration."""

from dotenv import load_dotenv

# Read the root .env before importing modules that construct services from env vars.
load_dotenv()
