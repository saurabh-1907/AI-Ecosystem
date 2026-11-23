"""ASGI entrypoint: `uvicorn brain_cloud.wsgi:app`."""

from .app import create_app

app = create_app()
