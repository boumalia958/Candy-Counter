"""Point d'entrée ASGI.

    uv run uvicorn app.main:app --reload        ->  http://localhost:8000
"""

from app.api import create_app

app = create_app()
