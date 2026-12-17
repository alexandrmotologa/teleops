"""Vercel Python ASGI entrypoint wrapping the TeleOps FastAPI application."""

from teleops.main import app

__all__ = ["app"]
