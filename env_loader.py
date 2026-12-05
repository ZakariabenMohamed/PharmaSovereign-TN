"""
Loads `.env` then `.env.local` (local overrides) from the project root into os.environ.
Real environment variables always win over `.env`; `.env.local` wins over `.env`.
Docker uses only `.env` (via env_file), so `.env.local` is for running on your own laptop.
"""
import os
from pathlib import Path

try:
    from dotenv import dotenv_values
except ImportError:  # python-dotenv missing: rely on exported variables
    dotenv_values = None

ROOT = Path(__file__).resolve().parent


def load_env() -> None:
    if dotenv_values is None:
        return
    protected = set(os.environ)                       # variables the user exported explicitly
    for name in (".env", ".env.local"):
        path = ROOT / name
        if path.exists():
            for key, value in dotenv_values(path).items():
                if key not in protected and value is not None:
                    os.environ[key] = value


load_env()
