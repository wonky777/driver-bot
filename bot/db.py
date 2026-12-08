import time

import aiosqlite

SCHEMA = """
CREATE TABLE IF NOT EXISTS chats (
    chat_id   INTEGER PRIMARY KEY,
    title     TEXT NOT NULL DEFAULT '',
    kind      TEXT NOT NULL CHECK (kind IN ('source', 'partner')),
    active    INTEGER NOT NULL DEFAULT 1,
    added_at  INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS tags (
    id       INTEGER PRIMARY KEY AUTOINCREMENT,
    name     TEXT NOT NULL UNIQUE,          -- нормализованный: нижний регистр, ё→е
    display  TEXT NOT NULL,                 -- как показывать: GRIFON
    chat_id  INTEGER REFERENCES chats(chat_id) ON DELETE SET NULL,
    active   INTEGER NOT NULL DEFAULT 1
);
CREATE TABLE IF NOT EXISTS routes (
    source_chat_id INTEGER NOT NULL REFERENCES chats(chat_id) ON DELETE CASCADE,
    tag_id         INTEGER NOT NULL REFERENCES tags(id) ON DELETE CASCADE,
    PRIMARY KEY (source_chat_id, tag_id)
);
CREATE TABLE IF NOT EXISTS admins (
    user_id   INTEGER PRIMARY KEY,
    added_by  INTEGER,
    added_at  INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS requests (
    id                 INTEGER PRIMARY KEY AUTOINCREMENT,
    created_at         INTEGER NOT NULL,
    source_chat_id     INTEGER NOT NULL,
    source_message_id  INTEGER NOT NULL,
    manager_id         INTEGER,
    client_name        TEXT,
    phone              TEXT,
    tag                TEXT NOT NULL,
    partner_chat_id    INTEGER NOT NULL,
    partner_message_id INTEGER,
    status             TEXT NOT NULL DEFAULT 'new'
);
CREATE INDEX IF NOT EXISTS idx_req_created ON requests(created_at);
CREATE TABLE IF NOT EXISTS status_history (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    request_id  INTEGER NOT NULL REFERENCES requests(id) ON DELETE CASCADE,
    status      TEXT NOT NULL,
    changed_at  INTEGER NOT NULL,
    changed_by  INTEGER
);
CREATE TABLE IF NOT EXISTS pending_chats (    -- бот в группе, но чат ещё не подключён
    chat_id   INTEGER PRIMARY KEY,
    title     TEXT NOT NULL DEFAULT '',
    added_by  INTEGER,
    added_at  INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS settings (
    key   TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
"""

DEFAULT_SETTINGS = {"status_buttons": "1", "notify_managers": "0", "strict_form": "1", "required_fields": "name,phone"}
NEW_REQUEST_COLUMNS = {"car": "TEXT", "issue_date": "TEXT", "comment": "TEXT", "resched_date": "TEXT"}


def now() -> int:
    return int(time.time())


class DB:
    def __init__(self, path: str):
        self.path = path
        self.conn: aiosqlite.Connection

    async def connect(self, request_id_start: int = 1) -> None:
        self.conn = await aiosqlite.connect(self.path)
        self.conn.row_factory = aiosqlite.Row
        await self.conn.execute("PRAGMA foreign_keys = ON")
        await self.conn.execute("PRAGMA journal_mode = WAL")
        await self.conn.executescript(SCHEMA)
        cols = {r["name"] for r in await self._all("PRAGMA table_info(requests)")}
        for col, typ in NEW_REQUEST_COLUMNS.items():  # миграция старой базы
            if col not in cols:
                await self.conn.execute(f"ALTER TABLE requests ADD COLUMN {col} {typ}")
        if request_id_start > 1:
            await self.conn.execute(
                "INSERT INTO sqlite_sequence(name, seq) SELECT 'requests', ? "
                "WHERE NOT EXISTS (SELECT 1 FROM sqlite_sequence WHERE name = 'requests')",
                (request_id_start - 1,),
            )
        for k, v in DEFAULT_SETTINGS.items():
            await self.conn.execute("INSERT OR IGNORE INTO settings VALUES (?, ?)", (k, v))
        await self.conn.commit()

    async def close(self) -> None:
        await self.conn.close()

    async def _all(self, sql: str, args=()) -> list[aiosqlite.Row]:
        async with self.conn.execute(sql, args) as cur:
            return list(await cur.fetchall())

    async def _one(self, sql: str, args=()):
        async with self.conn.execute(sql, args) as cur:
            return await cur.fetchone()

    async def _exec(self, sql: str, args=()) -> int:
        cur = await self.conn.execute(sql, args)
        await self.conn.commit()
        return cur.lastrowid

    # ---------- чаты ----------
    async def upsert_chat(self, chat_id: int, title: str, kind: str) -> None:
        await self._exec(
            "INSERT INTO chats (chat_id, title, kind, added_at) VALUES (?, ?, ?, ?) "
            "ON CONFLICT(chat_id) DO UPDATE SET title = excluded.title, kind = excluded.kind",
            (chat_id, title, kind, now()),
        )
        await self.remove_pending(chat_id)

    async def add_pending(self, chat_id: int, title: str, added_by: int | None) -> None:
        await self._exec(
            "INSERT OR REPLACE INTO pending_chats VALUES (?, ?, ?, ?)", (chat_id, title, added_by, now())
        )

    async def remove_pending(self, chat_id: int) -> None:
        await self._exec("DELETE FROM pending_chats WHERE chat_id = ?", (chat_id,))

    async def list_pending(self):
        return await self._all("SELECT * FROM pending_chats ORDER BY added_at DESC")

    async def get_pending(self, chat_id: int):
        return await self._one("SELECT * FROM pending_chats WHERE chat_id = ?", (chat_id,))

    async def get_chat(self, chat_id: int):
        return await self._one("SELECT * FROM chats WHERE chat_id = ?", (chat_id,))

    async def list_chats(self, kind: str):
        return await self._all("SELECT * FROM chats WHERE kind = ? ORDER BY title", (kind,))

    async def set_chat_active(self, chat_id: int, active: bool) -> None:
        await self._exec("UPDATE chats SET active = ? WHERE chat_id = ?", (int(active), chat_id))

    async def set_chat_title(self, chat_id: int, title: str) -> None:
        await self._exec("UPDATE chats SET title = ? WHERE chat_id = ?", (title, chat_id))

    async def delete_chat(self, chat_id: int) -> None:
        await self._exec("DELETE FROM chats WHERE chat_id = ?", (chat_id,))

    async def migrate_chat(self, old_id: int, new_id: int) -> None:
        """Группа превратилась в супергруппу — у неё новый ID."""
        await self.conn.execute("PRAGMA foreign_keys = OFF")
        for sql in (
            "UPDATE chats SET chat_id = ? WHERE chat_id = ?",
            "UPDATE pending_chats SET chat_id = ? WHERE chat_id = ?",
            "UPDATE tags SET chat_id = ? WHERE chat_id = ?",
            "UPDATE routes SET source_chat_id = ? WHERE source_chat_id = ?",
            "UPDATE requests SET source_chat_id = ? WHERE source_chat_id = ?",
            "UPDATE requests SET partner_chat_id = ? WHERE partner_chat_id = ?",
        ):
            await self.conn.execute(sql, (new_id, old_id))
        await self.conn.commit()
        await self.conn.execute("PRAGMA foreign_keys = ON")

    # ---------- хештеги ----------
    async def add_tag(self, name: str, display: str, chat_id: int | None) -> int:
        return await self._exec(
            "INSERT INTO tags (name, display, chat_id) VALUES (?, ?, ?)", (name, display, chat_id)
        )

    async def bind_tag_by_name(self, name: str, display: str, chat_id: int) -> None:
        await self._exec(
            "INSERT INTO tags (name, display, chat_id) VALUES (?, ?, ?) "
            "ON CONFLICT(name) DO UPDATE SET chat_id = excluded.chat_id, display = excluded.display",
            (name, display, chat_id),
        )

    async def get_tag(self, tag_id: int):
        return await self._one(
            "SELECT t.*, c.title AS chat_title, c.active AS chat_active "
            "FROM tags t LEFT JOIN chats c ON c.chat_id = t.chat_id WHERE t.id = ?",
            (tag_id,),
        )

    async def get_tag_by_name(self, name: str):
        return await self._one("SELECT * FROM tags WHERE name = ?", (name,))

    async def list_tags(self):
        return await self._all(
            "SELECT t.*, c.title AS chat_title, c.active AS chat_active "
            "FROM tags t LEFT JOIN chats c ON c.chat_id = t.chat_id ORDER BY t.display"
        )

    async def tags_for_chat(self, chat_id: int):
        return await self._all("SELECT * FROM tags WHERE chat_id = ? ORDER BY display", (chat_id,))

    async def find_tags(self, names: list[str]):
        """Зарегистрированные хештеги из списка, в порядке появления в сообщении."""
        if not names:
            return []
        q = ",".join("?" * len(names))
        rows = await self._all(
            f"SELECT t.*, c.title AS chat_title, c.active AS chat_active, c.kind AS chat_kind "
            f"FROM tags t LEFT JOIN chats c ON c.chat_id = t.chat_id WHERE t.name IN ({q})",
            names,
        )
        order = {n: i for i, n in enumerate(names)}
        return sorted(rows, key=lambda r: order[r["name"]])

    async def update_tag(self, tag_id: int, **fields) -> None:
        cols = ", ".join(f"{k} = ?" for k in fields)
        await self._exec(f"UPDATE tags SET {cols} WHERE id = ?", (*fields.values(), tag_id))

    async def delete_tag(self, tag_id: int) -> None:
        await self._exec("DELETE FROM tags WHERE id = ?", (tag_id,))

    # ---------- направления ----------
    async def allowed_tag_ids(self, source_chat_id: int) -> set[int]:
        rows = await self._all("SELECT tag_id FROM routes WHERE source_chat_id = ?", (source_chat_id,))
        return {r["tag_id"] for r in rows}

    async def toggle_route(self, source_chat_id: int, tag_id: int) -> None:
        if tag_id in await self.allowed_tag_ids(source_chat_id):
            await self._exec(
                "DELETE FROM routes WHERE source_chat_id = ? AND tag_id = ?", (source_chat_id, tag_id)
            )
        else:
            await self._exec("INSERT INTO routes VALUES (?, ?)", (source_chat_id, tag_id))

    # ---------- администраторы ----------
    async def is_admin(self, user_id: int) -> bool:
        return await self._one("SELECT 1 FROM admins WHERE user_id = ?", (user_id,)) is not None

    async def add_admin(self, user_id: int, added_by: int) -> None:
        await self._exec(
            "INSERT OR IGNORE INTO admins VALUES (?, ?, ?)", (user_id, added_by, now())
        )

    async def remove_admin(self, user_id: int) -> None:
        await self._exec("DELETE FROM admins WHERE user_id = ?", (user_id,))

    async def list_admins(self):
        return await self._all("SELECT * FROM admins ORDER BY added_at")

    # ---------- заявки ----------
    async def create_request(self, *, source_chat_id, source_message_id, manager_id,
                             client_name, phone, tag, partner_chat_id,
                             car=None, issue_date=None, comment=None) -> int:
        ts = now()
        rid = await self._exec(
            "INSERT INTO requests (created_at, source_chat_id, source_message_id, manager_id, "
            "client_name, phone, tag, partner_chat_id, car, issue_date, comment) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (ts, source_chat_id, source_message_id, manager_id, client_name, phone, tag, partner_chat_id,
             car, issue_date, comment),
        )
        await self._exec(
            "INSERT INTO status_history (request_id, status, changed_at, changed_by) VALUES (?, 'new', ?, ?)",
            (rid, ts, manager_id),
        )
        return rid

    async def was_sent(self, source_chat_id: int, source_message_id: int) -> bool:
        row = await self._one(
            "SELECT 1 FROM requests WHERE source_chat_id = ? AND source_message_id = ? AND status != 'failed'",
            (source_chat_id, source_message_id),
        )
        return row is not None

    async def set_source_message(self, request_id: int, message_id: int) -> None:
        await self._exec("UPDATE requests SET source_message_id = ? WHERE id = ?", (message_id, request_id))

    async def set_partner_message(self, request_id: int, message_id: int) -> None:
        await self._exec(
            "UPDATE requests SET partner_message_id = ? WHERE id = ?", (message_id, request_id)
        )

    async def set_status(self, request_id: int, status: str, changed_by: int | None) -> None:
        await self.conn.execute("UPDATE requests SET status = ? WHERE id = ?", (status, request_id))
        await self.conn.execute(
            "INSERT INTO status_history (request_id, status, changed_at, changed_by) VALUES (?, ?, ?, ?)",
            (request_id, status, now(), changed_by),
        )
        await self.conn.commit()

    async def set_resched_date(self, request_id: int, value: str, changed_by: int | None) -> None:
        await self.conn.execute("UPDATE requests SET resched_date = ? WHERE id = ?", (value, request_id))
        await self.conn.execute(
            "INSERT INTO status_history (request_id, status, changed_at, changed_by) VALUES (?, 'resched', ?, ?)",
            (request_id, now(), changed_by),
        )
        await self.conn.commit()

    async def get_request(self, request_id: int):
        return await self._one(
            "SELECT r.*, c.title AS partner_title FROM requests r "
            "LEFT JOIN chats c ON c.chat_id = r.partner_chat_id WHERE r.id = ?",
            (request_id,),
        )

    async def recent_requests(self, limit: int, offset: int = 0):
        return await self._all(
            "SELECT * FROM requests ORDER BY id DESC LIMIT ? OFFSET ?", (limit, offset)
        )

    async def count_requests(self) -> int:
        return (await self._one("SELECT COUNT(*) AS n FROM requests"))["n"]

    async def status_history(self, request_id: int):
        return await self._all(
            "SELECT * FROM status_history WHERE request_id = ? ORDER BY id", (request_id,)
        )

    async def all_requests(self):
        return await self._all(
            "SELECT r.*, c.title AS partner_title, s.title AS source_title FROM requests r "
            "LEFT JOIN chats c ON c.chat_id = r.partner_chat_id "
            "LEFT JOIN chats s ON s.chat_id = r.source_chat_id ORDER BY r.id"
        )

    # ---------- статистика ----------
    async def count_since(self, ts: int) -> int:
        return (await self._one("SELECT COUNT(*) AS n FROM requests WHERE created_at >= ?", (ts,)))["n"]

    async def group_count(self, column: str, since: int = 0, limit: int = 20):
        assert column in {"tag", "status", "manager_id"}
        return await self._all(
            f"SELECT {column} AS k, COUNT(*) AS n FROM requests WHERE created_at >= ? "
            f"GROUP BY {column} ORDER BY n DESC LIMIT ?",
            (since, limit),
        )

    async def backup_to(self, path: str) -> None:
        async with aiosqlite.connect(path) as target:
            await self.conn.backup(target)

    # ---------- настройки ----------
    async def get_setting(self, key: str) -> str:
        row = await self._one("SELECT value FROM settings WHERE key = ?", (key,))
        return row["value"] if row else DEFAULT_SETTINGS.get(key, "")

    async def set_setting(self, key: str, value: str) -> None:
        await self._exec("INSERT OR REPLACE INTO settings VALUES (?, ?)", (key, value))
