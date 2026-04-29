"""
Application entry point.
Run locally:  python run.py
Production:   gunicorn "run:app" --workers 4 --bind 0.0.0.0:5000
"""

from app import create_app, db

app = create_app()

if __name__ == "__main__":
    with app.app_context():
        db.create_all()   # only for local dev; use Alembic migrations in prod
    app.run(host="0.0.0.0", port=5000, debug=True)
