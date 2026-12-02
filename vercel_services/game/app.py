"""Vercel preview status only; stateful sandbox operations stay on Render."""
from flask import Flask, jsonify

app = Flask(__name__, static_folder=None)


@app.get("/preview-game/healthz")
def health():
    response = jsonify(
        service="preview-game", mode="status_only", checkout_available=False,
        durable_storage_connected=False, live_payments=False,
    )
    response.headers["Cache-Control"] = "no-store"
    return response
