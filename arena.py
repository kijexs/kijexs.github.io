"""Небольшая арена: все изменения игрового состояния выполняются под одним lock."""
import random
import re
import secrets
import sqlite3
import threading
import time
from contextlib import contextmanager
from pathlib import Path

WEAPONS = {"baguette": "🥖", "pan": "🍳", "fish": "🐟", "banana": "🍌", "duck": "🦆", "broom": "🧹"}
BOT = {"id": 0, "name": "Бот Батон", "color": "#9e4c58", "weapon": "baguette"}


class Arena:
    def __init__(self, path):
        self.path = str(path)
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        self.lock = threading.RLock()
        self.online, self.queue, self.matches, self.current = {}, [], {}, {}
        with self.db() as db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS users (
                    id INTEGER PRIMARY KEY, yandex_id TEXT UNIQUE NOT NULL, name TEXT NOT NULL,
                    color TEXT NOT NULL DEFAULT '#9e4c58', weapon TEXT NOT NULL DEFAULT 'baguette',
                    bot_wins INTEGER NOT NULL DEFAULT 0, human_wins INTEGER NOT NULL DEFAULT 0);
                CREATE TABLE IF NOT EXISTS results (
                    id TEXT PRIMARY KEY, p1 INTEGER NOT NULL, p2 INTEGER,
                    winner INTEGER, reason TEXT NOT NULL, ended REAL NOT NULL);
            """)

    @contextmanager
    def db(self):
        connection = sqlite3.connect(self.path, timeout=10)
        try:
            with connection:
                yield connection
        finally:
            connection.close()

    def login(self, identity, name):
        with self.db() as db:
            db.execute("INSERT INTO users(yandex_id,name) VALUES (?,?) "
                       "ON CONFLICT(yandex_id) DO UPDATE SET name=excluded.name", (identity, name[:60]))
            return db.execute("SELECT id FROM users WHERE yandex_id=?", (identity,)).fetchone()[0]

    def user(self, uid):
        with self.db() as db:
            db.row_factory = sqlite3.Row
            row = db.execute("SELECT * FROM users WHERE id=?", (uid,)).fetchone()
            return dict(row) if row else None

    def leaders(self):
        with self.db() as db:
            db.row_factory = sqlite3.Row
            return [dict(row) for row in db.execute(
                "SELECT name,bot_wins,human_wins FROM users "
                "ORDER BY human_wins DESC,bot_wins DESC,id LIMIT 20")]

    def finish(self, match, winner, reason, now):
        if match["status"] == "done":
            return
        # Уникальный id результата и счётчик побед сохраняются одной транзакцией.
        with self.db() as db:
            inserted = db.execute(
                "INSERT OR IGNORE INTO results VALUES (?,?,?,?,?,?)",
                (match["id"], match["players"][0]["id"], match["players"][1]["id"] or None,
                 winner, reason, time.time())).rowcount
            if inserted and winner:
                column = "bot_wins" if match["bot"] else "human_wins"
                db.execute(f"UPDATE users SET {column}={column}+1 WHERE id=?", (winner,))
        match.update(status="done", winner=winner, reason=reason, ended=now)

    def damage(self, match, side, count, now):
        match["hits"][side] += count
        match["hp"][1 - side] = max(0, match["hp"][1 - side] - count)
        if match["hp"][1 - side] == 0:
            self.finish(match, match["players"][side]["id"], "hp", now)

    def tick(self, now):
        self.online = {uid: seen for uid, seen in self.online.items() if now - seen < 8}
        self.queue = [uid for uid in self.queue if uid in self.online]
        for mid, match in list(self.matches.items()):
            if match["status"] == "done":
                if now - match["ended"] > 120:
                    del self.matches[mid]
                    for player in match["players"]:
                        if self.current.get(player["id"]) == mid:
                            self.current.pop(player["id"], None)
                continue
            # При паузе запросов сначала воспроизводим бой до тайм-аута подключения.
            disconnect = min(match["seen"][uid] + 8 for uid in match["seen"])
            until = min(now, match["start"] + 25, disconnect)
            if match["bot"]:
                while match["next_bot"] <= until and match["status"] != "done":
                    self.damage(match, 1, 1, match["next_bot"])
                    match["next_bot"] += random.uniform(.13, .48)
            if match["status"] == "done":
                continue
            if until >= match["start"] + 25:
                hp = match["hp"]
                winner = None if hp[0] == hp[1] else match["players"][int(hp[1] > hp[0])]["id"]
                self.finish(match, winner, "time", now)
            elif now >= disconnect:
                live = [uid for uid, seen in match["seen"].items() if now - seen < 8]
                winner = live[0] if len(live) == 1 and not match["bot"] else (0 if match["bot"] else None)
                self.finish(match, winner, "disconnect", now)
            elif now >= match["start"]:
                match["status"] = "active"

    def create(self, uid, opponent, now):
        players = [self.user(uid), self.user(opponent) if opponent else dict(BOT)]
        mid = secrets.token_hex(16)
        match = dict(id=mid, players=players, bot=not opponent, status="countdown",
                     start=now + 3, hp=[100, 100], hits=[0, 0], seen={uid: now},
                     tokens=[4., 4.], refill=[now + 3, now + 3], seq=[0, 0],
                     next_bot=now + 3 + random.uniform(.13, .48))
        if opponent:
            match["seen"][opponent] = now
        self.matches[mid] = match
        for player in players:
            if player["id"]:
                self.current[player["id"]] = mid
        return match

    def leave(self, uid, now):
        if uid in self.queue:
            self.queue.remove(uid)
        match = self.matches.get(self.current.get(uid))
        if match and match["status"] != "done":
            other = next(p["id"] for p in match["players"] if p["id"] != uid)
            self.finish(match, other, "disconnect", now)
        self.current.pop(uid, None)

    def handle(self, uid, action, data):
        with self.lock:
            now = time.monotonic()
            self.tick(now)
            self.online[uid] = now
            match = self.matches.get(self.current.get(uid))
            if match and match["status"] != "done":
                match["seen"][uid] = now
            busy = match and match["status"] != "done"
            if action == "profile":
                if busy or uid in self.queue:
                    raise ValueError("Сначала завершите бой или отмените поиск.")
                color, weapon = data.get("color", ""), data.get("weapon", "")
                if not isinstance(color, str) or not re.fullmatch(r"#[0-9a-fA-F]{6}", color) or weapon not in WEAPONS:
                    raise ValueError("Неизвестный цвет или оружие.")
                with self.db() as db:
                    db.execute("UPDATE users SET color=?,weapon=? WHERE id=?", (color, weapon, uid))
            elif action in ("bot", "search"):
                if not busy and uid not in self.queue:
                    self.current.pop(uid, None)
                    if action == "bot":
                        match = self.create(uid, None, now)
                    elif self.queue:
                        match = self.create(self.queue.pop(0), uid, now)
                    else:
                        self.queue.append(uid)
                        match = None
            elif action == "cancel":
                # Если пара уже найдена, отмена означает выход, а не зависший матч.
                self.leave(uid, now)
                match = None
            elif action == "leave":
                self.leave(uid, now)
                self.online.pop(uid, None)
                match = None
            elif action == "hit":
                if not match or data.get("match") != match["id"]:
                    raise ValueError("Это не ваш текущий матч.")
                seq = data.get("seq")
                if type(seq) is not int or seq < 1:
                    raise ValueError("Некорректный номер нажатия.")
                side = next(i for i, p in enumerate(match["players"]) if p["id"] == uid)
                if match["status"] == "active" and seq > match["seq"][side]:
                    count = seq - match["seq"][side]
                    # Лимит: 20 нажатий/с с запасом на сетевой пакет; повтор seq безопасен.
                    tokens = min(8., match["tokens"][side] + (now - match["refill"][side]) * 20)
                    match["seq"][side] = seq
                    match["refill"][side] = now
                    match["tokens"][side] = max(0., tokens - count)
                    if count <= 8 and count <= int(tokens):
                        self.damage(match, side, count, now)
            elif action != "state":
                raise ValueError("Неизвестное действие.")
            view = None
            if match:
                view = {key: match[key] for key in ("id", "status", "hp", "hits", "bot")}
                view["players"] = [{k: p[k] for k in ("id", "name", "color", "weapon")} for p in match["players"]]
                view.update(you=next(i for i, p in enumerate(match["players"]) if p["id"] == uid),
                            countdown=max(0, match["start"] - now),
                            remaining=max(0, match["start"] + 25 - now),
                            winner=match.get("winner"), reason=match.get("reason"),
                            seq=match["seq"][next(i for i, p in enumerate(match["players"]) if p["id"] == uid)])
            user = self.user(uid)
            user.pop("yandex_id", None)
            return dict(user=user, online=len(self.online), searching=uid in self.queue,
                        match=view, leaders=self.leaders())
