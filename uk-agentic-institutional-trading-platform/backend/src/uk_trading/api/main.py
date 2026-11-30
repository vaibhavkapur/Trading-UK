"""ASGI entry point: ``uvicorn uk_trading.api.main:app``."""

from uk_trading.api.app import create_app

app = create_app(warm=True)
