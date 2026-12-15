"""Vercel Serverless ASGI entrypoint for the standalone Public ATS Checker."""
from ats_service.app import app

__all__ = ["app"]
