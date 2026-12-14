"""Entry point for uvicorn: `uvicorn shirono_broker.main:app`."""

from .app import create_app

app = create_app()
