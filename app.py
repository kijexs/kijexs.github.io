import json
import os
import secrets
import time
from pathlib import Path
from urllib.error import URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

from flask import Flask, jsonify, redirect, render_template, request, session
from arena import Arena, WEAPONS

# Простой .env без дополнительной зависимости; переменные Render имеют приоритет.
env_file = Path(__file__).with_name(".env")
if env_file.exists():
    for line in env_file.read_text().splitlines():
        line = line.strip()
        if line and not line.startswith("#") and "=" in line:
            key, value = line.split("=", 1)
            os.environ.setdefault(key.strip(), value.strip().strip("\"'"))

app = Flask(__name__)
app.config.update(
    SECRET_KEY=os.environ.get("FLASK_SECRET_KEY"),
    SESSION_COOKIE_HTTPONLY=True, SESSION_COOKIE_SAMESITE="Lax",
    SESSION_COOKIE_SECURE=os.environ.get("YANDEX_REDIRECT_URI", "").startswith("https://"),
    MAX_CONTENT_LENGTH=4096,
)
arena = Arena(os.environ.get("ARENA_DB", str(Path(app.instance_path) / "arena.sqlite3")))


@app.get("/")
def index():
    return render_template("index.html")


@app.get("/magic")
def magic():
    if app.secret_key:
        session.setdefault("csrf", secrets.token_hex(24))
    return render_template("magic.html", logged_in=bool(session.get("uid")),
                           weapons=WEAPONS, csrf=session.get("csrf", ""))


@app.get("/magic/login")
def login():
    required = ("YANDEX_CLIENT_ID", "YANDEX_CLIENT_SECRET", "YANDEX_REDIRECT_URI", "FLASK_SECRET_KEY")
    if not all(os.environ.get(key) for key in required):
        return render_template("magic.html", error="Авторизация пока не настроена на сервере."), 503
    session["oauth_state"] = secrets.token_urlsafe(32)
    session["oauth_time"] = time.time()
    return redirect("https://oauth.yandex.ru/authorize?" + urlencode({
        "response_type": "code", "client_id": os.environ["YANDEX_CLIENT_ID"],
        "redirect_uri": os.environ["YANDEX_REDIRECT_URI"], "state": session["oauth_state"],
    }))


@app.get("/magic/callback")
def callback():
    expected = session.pop("oauth_state", None)
    issued = session.pop("oauth_time", 0)
    state = request.args.get("state", "")
    if not expected or not secrets.compare_digest(expected, state) or time.time() - issued > 600:
        return render_template("magic.html", error="Проверка state не пройдена. Войдите заново."), 400
    if request.args.get("error") or not request.args.get("code"):
        return render_template("magic.html", error="Вход отменён. Можно попробовать ещё раз."), 400
    try:
        payload = urlencode({"grant_type": "authorization_code", "code": request.args["code"],
                             "client_id": os.environ["YANDEX_CLIENT_ID"],
                             "client_secret": os.environ["YANDEX_CLIENT_SECRET"],
                             "redirect_uri": os.environ["YANDEX_REDIRECT_URI"]}).encode()
        with urlopen(Request("https://oauth.yandex.ru/token", data=payload), timeout=10) as response:
            token = json.load(response)["access_token"]
        with urlopen(Request("https://login.yandex.ru/info?format=json",
                             headers={"Authorization": "OAuth " + token}), timeout=10) as response:
            profile = json.load(response)
        uid = arena.login(str(profile["id"]), profile.get("display_name") or profile["login"])
    except (URLError, ValueError, KeyError, OSError):
        return render_template("magic.html", error="Яндекс недоступен. Попробуйте войти позже."), 502
    session.clear()
    session.update(uid=uid, csrf=secrets.token_hex(24))
    return redirect("/magic")


def authorized():
    return session.get("uid") and arena.user(session["uid"])


def valid_csrf():
    token = request.headers.get("X-CSRF-Token") or request.form.get("csrf", "")
    return bool(session.get("csrf")) and secrets.compare_digest(session["csrf"], token)


@app.post("/magic/logout")
def logout():
    if not valid_csrf():
        return "Недействительный CSRF-токен", 403
    with arena.lock:
        arena.leave(session.get("uid"), time.monotonic())
        arena.online.pop(session.get("uid"), None)
    session.clear()
    return redirect("/magic")


@app.route("/api/arena", methods=["GET", "POST"])
def api():
    if not authorized():
        return jsonify(error="Войдите через Яндекс заново."), 401
    if request.method == "POST" and not valid_csrf():
        return jsonify(error="Недействительный CSRF-токен. Обновите страницу."), 403
    data = request.get_json(silent=True) if request.method == "POST" else {}
    if not isinstance(data, dict):
        return jsonify(error="Ожидается JSON-объект."), 400
    try:
        return jsonify(arena.handle(session["uid"], data.get("action", "state"), data))
    except (ValueError, TypeError):
        return jsonify(error="Некорректное действие, профиль или нажатие."), 400


@app.after_request
def private_responses(response):
    if request.path.startswith(("/magic", "/api/", "/auth/")):
        response.headers["Cache-Control"] = "no-store"
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Referrer-Policy"] = "same-origin"
        response.headers["Content-Security-Policy"] = "frame-ancestors 'none'"
    return response


if __name__ == "__main__":
    app.run()
