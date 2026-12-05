"""PostgreSQL bilan ishlash (asyncpg). Barcha o'zgarishlar audit_log jadvaliga yoziladi."""
from __future__ import annotations

import json
from datetime import date

import asyncpg

from .config import LOCK_MINUTES
from .importer import ParsedGroup, name_key

SCHEMA = """
CREATE TABLE IF NOT EXISTS users (
    tg_id        BIGINT PRIMARY KEY,
    full_name    TEXT NOT NULL,
    tg_username  TEXT,
    role         TEXT NOT NULL DEFAULT 'teacher',      -- teacher | admin
    status       TEXT NOT NULL DEFAULT 'pending',      -- pending | active | blocked | rejected
    created_at   TIMESTAMPTZ NOT NULL DEFAULT now(),
    decided_by   BIGINT,
    decided_at   TIMESTAMPTZ,
    last_seen    TIMESTAMPTZ
);
CREATE TABLE IF NOT EXISTS groups (
    id          SERIAL PRIMARY KEY,
    name        TEXT NOT NULL,
    name_key    TEXT NOT NULL UNIQUE,
    course      SMALLINT,
    is_active   BOOLEAN NOT NULL DEFAULT TRUE,
    created_at  TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE TABLE IF NOT EXISTS students (
    id          SERIAL PRIMARY KEY,
    group_id    INT NOT NULL REFERENCES groups(id) ON DELETE CASCADE,
    full_name   TEXT NOT NULL,
    name_key    TEXT NOT NULL,
    birth_year  TEXT,
    address     TEXT,
    is_active   BOOLEAN NOT NULL DEFAULT TRUE,
    created_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (group_id, name_key)
);
CREATE TABLE IF NOT EXISTS attendance (
    id             SERIAL PRIMARY KEY,
    group_id       INT NOT NULL REFERENCES groups(id) ON DELETE CASCADE,
    att_date       DATE NOT NULL,
    para           SMALLINT NOT NULL,
    teacher_id     BIGINT NOT NULL REFERENCES users(tg_id),
    total          INT NOT NULL,
    present_count  INT NOT NULL,
    absent_count   INT NOT NULL,
    version        INT NOT NULL DEFAULT 1,
    created_at     TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at     TIMESTAMPTZ,
    updated_by     BIGINT,
    UNIQUE (group_id, att_date, para)
);
CREATE TABLE IF NOT EXISTS attendance_marks (
    attendance_id  INT NOT NULL REFERENCES attendance(id) ON DELETE CASCADE,
    student_id     INT NOT NULL REFERENCES students(id) ON DELETE CASCADE,
    present        BOOLEAN NOT NULL,
    PRIMARY KEY (attendance_id, student_id)
);
CREATE TABLE IF NOT EXISTS attendance_locks (
    group_id    INT NOT NULL,
    att_date    DATE NOT NULL,
    para        SMALLINT NOT NULL,
    teacher_id  BIGINT NOT NULL,
    expires_at  TIMESTAMPTZ NOT NULL,
    PRIMARY KEY (group_id, att_date, para)
);
CREATE TABLE IF NOT EXISTS edit_requests (
    id             SERIAL PRIMARY KEY,
    attendance_id  INT NOT NULL REFERENCES attendance(id) ON DELETE CASCADE,
    requester_id   BIGINT NOT NULL REFERENCES users(tg_id),
    absent_ids     INT[] NOT NULL,
    base_version   INT NOT NULL,
    status         TEXT NOT NULL DEFAULT 'pending',     -- pending | approved | rejected
    created_at     TIMESTAMPTZ NOT NULL DEFAULT now(),
    decided_by     BIGINT,
    decided_at     TIMESTAMPTZ
);
CREATE TABLE IF NOT EXISTS audit_log (
    id          BIGSERIAL PRIMARY KEY,
    actor_id    BIGINT,
    action      TEXT NOT NULL,
    entity      TEXT,
    entity_id   TEXT,
    details     JSONB,
    created_at  TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS ix_att_date ON attendance (att_date);
CREATE INDEX IF NOT EXISTS ix_att_teacher ON attendance (teacher_id, created_at DESC);
CREATE INDEX IF NOT EXISTS ix_students_group ON students (group_id);
CREATE INDEX IF NOT EXISTS ix_audit_created ON audit_log (created_at DESC);
CREATE INDEX IF NOT EXISTS ix_editreq_status ON edit_requests (status);
"""

GROUP_ORDER = (
    "NULLIF(substring(g.name from '^[0-9]+'),'')::int NULLS LAST, "
    "NULLIF(substring(g.name from '^[0-9]+-([0-9]+)'),'')::int NULLS LAST, g.name"
)


async def _init_conn(conn):
    await conn.set_type_codec(
        "jsonb", schema="pg_catalog",
        encoder=lambda v: json.dumps(v, ensure_ascii=False, default=str), decoder=json.loads,
    )


class DB:
    def __init__(self):
        self.pool: asyncpg.Pool | None = None

    async def connect(self, dsn: str):
        self.pool = await asyncpg.create_pool(dsn, min_size=1, max_size=10, init=_init_conn)
        async with self.pool.acquire() as c:
            await c.execute(SCHEMA)

    async def close(self):
        if self.pool:
            await self.pool.close()

    # ------------------------------------------------------------------ audit
    @staticmethod
    async def _audit(c, actor, action, entity=None, entity_id=None, details=None):
        await c.execute(
            "INSERT INTO audit_log(actor_id,action,entity,entity_id,details) VALUES($1,$2,$3,$4,$5)",
            actor, action, entity, None if entity_id is None else str(entity_id), details or {},
        )

    async def audit(self, actor, action, entity=None, entity_id=None, details=None):
        async with self.pool.acquire() as c:
            await self._audit(c, actor, action, entity, entity_id, details)

    async def recent_audit(self, limit=20):
        return await self.pool.fetch(
            "SELECT a.*, u.full_name AS actor_name FROM audit_log a LEFT JOIN users u ON u.tg_id=a.actor_id "
            "ORDER BY a.id DESC LIMIT $1", limit)

    async def audit_range(self, d1: date, d2: date):
        return await self.pool.fetch(
            "SELECT a.*, u.full_name AS actor_name FROM audit_log a LEFT JOIN users u ON u.tg_id=a.actor_id "
            "WHERE (a.created_at AT TIME ZONE 'Asia/Tashkent')::date BETWEEN $1 AND $2 ORDER BY a.id", d1, d2)

    # ------------------------------------------------------------------ users
    async def get_user(self, uid: int):
        return await self.pool.fetchrow("SELECT * FROM users WHERE tg_id=$1", uid)

    async def ensure_admin(self, uid: int, name: str, username: str | None):
        async with self.pool.acquire() as c:
            row = await c.fetchrow("SELECT * FROM users WHERE tg_id=$1", uid)
            if row and row["role"] == "admin" and row["status"] == "active":
                return row
            row = await c.fetchrow(
                """INSERT INTO users(tg_id,full_name,tg_username,role,status,decided_at)
                   VALUES($1,$2,$3,'admin','active',now())
                   ON CONFLICT (tg_id) DO UPDATE SET role='admin', status='active'
                   RETURNING *""", uid, name or "Admin", username)
            await self._audit(c, uid, "user.admin_bootstrap", "user", uid, {"source": "ADMIN_IDS"})
            return row

    async def touch(self, uid: int):
        await self.pool.execute("UPDATE users SET last_seen=now() WHERE tg_id=$1", uid)

    async def register(self, uid: int, name: str, username: str | None):
        async with self.pool.acquire() as c, c.transaction():
            row = await c.fetchrow(
                """INSERT INTO users(tg_id,full_name,tg_username,status) VALUES($1,$2,$3,'pending')
                   ON CONFLICT (tg_id) DO UPDATE SET full_name=EXCLUDED.full_name,
                        tg_username=EXCLUDED.tg_username, status='pending', decided_by=NULL, decided_at=NULL
                   WHERE users.status IN ('pending','rejected')
                   RETURNING *""", uid, name, username)
            if row:
                await self._audit(c, uid, "user.register", "user", uid, {"full_name": name})
            return row

    async def decide_user(self, uid: int, status: str, actor: int, only_from: tuple[str, ...] | None = None):
        """status: active | rejected | blocked. only_from — faqat shu holatlardan o'zgartirish."""
        async with self.pool.acquire() as c, c.transaction():
            cur = await c.fetchrow("SELECT * FROM users WHERE tg_id=$1 FOR UPDATE", uid)
            if not cur or (only_from and cur["status"] not in only_from):
                return None, cur
            row = await c.fetchrow(
                "UPDATE users SET status=$2, decided_by=$3, decided_at=now() WHERE tg_id=$1 RETURNING *",
                uid, status, actor)
            verb = {"active": "activate", "rejected": "reject", "blocked": "block"}[status]
            await self._audit(c, actor, f"user.{verb}", "user", uid,
                              {"from": cur["status"], "to": status, "full_name": cur["full_name"]})
            return row, cur

    async def active_admin_ids(self) -> list[int]:
        return [r["tg_id"] for r in await self.pool.fetch(
            "SELECT tg_id FROM users WHERE role='admin' AND status='active'")]

    async def user_counts(self):
        rows = await self.pool.fetch("SELECT status, count(*) n FROM users WHERE role='teacher' GROUP BY status")
        return {r["status"]: r["n"] for r in rows}

    async def list_users(self, offset: int, limit: int):
        total = await self.pool.fetchval("SELECT count(*) FROM users")
        rows = await self.pool.fetch(
            """SELECT u.*, (SELECT count(*) FROM attendance a WHERE a.teacher_id=u.tg_id) AS att_count
               FROM users u
               ORDER BY CASE u.status WHEN 'pending' THEN 0 WHEN 'active' THEN 1 WHEN 'blocked' THEN 2 ELSE 3 END,
                        u.full_name
               OFFSET $1 LIMIT $2""", offset, limit)
        return rows, total

    async def pending_users(self):
        return await self.pool.fetch("SELECT * FROM users WHERE status='pending' ORDER BY created_at")

    async def user_stats(self, uid: int, d: date):
        return await self.pool.fetchrow(
            """SELECT count(*) AS total,
                      count(*) FILTER (WHERE att_date=$2) AS today,
                      count(*) FILTER (WHERE att_date >= $2::date - 6) AS week,
                      max(created_at) AS last_att
               FROM attendance WHERE teacher_id=$1""", uid, d)

    async def user_audit(self, uid: int, limit=10):
        return await self.pool.fetch(
            "SELECT * FROM audit_log WHERE actor_id=$1 ORDER BY id DESC LIMIT $2", uid, limit)

    # ------------------------------------------------------------------ groups / students
    async def groups_page(self, offset: int, limit: int, active_only=True):
        where = "WHERE g.is_active" if active_only else ""
        total = await self.pool.fetchval(f"SELECT count(*) FROM groups g {where}")
        rows = await self.pool.fetch(
            f"""SELECT g.*, (SELECT count(*) FROM students s WHERE s.group_id=g.id AND s.is_active) AS n
                FROM groups g {where} ORDER BY {GROUP_ORDER} OFFSET $1 LIMIT $2""", offset, limit)
        return rows, total

    async def search_groups(self, q: str, active_only=True, limit=40):
        # "7 25", "7-25", "725", "7.25" — hammasi 7-25 ni topadi
        q = "".join(ch for ch in q.lower() if ch.isalnum())
        if not q:
            return []
        cond = "AND g.is_active" if active_only else ""
        return await self.pool.fetch(
            f"""SELECT g.*, (SELECT count(*) FROM students s WHERE s.group_id=g.id AND s.is_active) AS n
                FROM groups g
                WHERE regexp_replace(g.name_key, '[^[:alnum:]]', '', 'g') LIKE '%' || $1::text || '%' {cond}
                ORDER BY {GROUP_ORDER} LIMIT $2""", q, limit)

    async def get_group(self, gid: int):
        return await self.pool.fetchrow(
            """SELECT g.*, (SELECT count(*) FROM students s WHERE s.group_id=g.id AND s.is_active) AS n
               FROM groups g WHERE g.id=$1""", gid)

    async def set_group_active(self, gid: int, active: bool, actor: int):
        async with self.pool.acquire() as c, c.transaction():
            row = await c.fetchrow("UPDATE groups SET is_active=$2 WHERE id=$1 RETURNING *", gid, active)
            if row:
                await self._audit(c, actor, "group.activate" if active else "group.archive", "group", gid,
                                  {"name": row["name"]})
            return row

    async def group_count(self):
        return await self.pool.fetchval("SELECT count(*) FROM groups WHERE is_active")

    async def students(self, gid: int, active_only=True):
        cond = "AND is_active" if active_only else ""
        return await self.pool.fetch(
            f"SELECT * FROM students WHERE group_id=$1 {cond} ORDER BY full_name", gid)

    async def set_student_active(self, sid: int, active: bool, actor: int):
        async with self.pool.acquire() as c, c.transaction():
            row = await c.fetchrow("UPDATE students SET is_active=$2 WHERE id=$1 RETURNING *", sid, active)
            if row:
                await self._audit(c, actor, "student.activate" if active else "student.deactivate", "student", sid,
                                  {"full_name": row["full_name"], "group_id": row["group_id"]})
            return row

    async def names_by_ids(self, ids) -> dict[int, str]:
        if not ids:
            return {}
        rows = await self.pool.fetch("SELECT id, full_name FROM students WHERE id = ANY($1::int[])", list(ids))
        return {r["id"]: r["full_name"] for r in rows}

    # ------------------------------------------------------------------ import
    @staticmethod
    def _match(existing: dict[str, int], key: str):
        """Mavjud o'quvchini topish: aynan teng yoki qisqa/uzun ism varianti."""
        if key in existing:
            return existing[key], False
        for k, sid in existing.items():
            if k.startswith(key + " "):
                return sid, False          # bazada to'liqroq ism bor
            if key.startswith(k + " "):
                return sid, True           # fayldagi ism to'liqroq — yangilaymiz
        return None, False

    async def preview_import(self, groups: list[ParsedGroup]):
        out = []
        async with self.pool.acquire() as c:
            for g in groups:
                row = await c.fetchrow("SELECT id FROM groups WHERE name_key=$1", g.key)
                existing = {}
                if row:
                    existing = {r["name_key"]: r["id"] for r in
                                await c.fetch("SELECT id,name_key FROM students WHERE group_id=$1", row["id"])}
                new = sum(1 for s in g.students if self._match(existing, name_key(s["full_name"]))[0] is None)
                out.append({"name": g.name, "exists": bool(row), "total": len(g.students), "new": new})
        return out

    async def import_groups(self, groups: list[ParsedGroup], actor: int, filename: str):
        st = {"groups_new": 0, "groups_existing": 0, "students_new": 0, "students_updated": 0, "students_same": 0}
        async with self.pool.acquire() as c, c.transaction():
            for g in groups:
                row = await c.fetchrow(
                    """INSERT INTO groups(name,name_key,course) VALUES($1,$2,$3)
                       ON CONFLICT (name_key) DO UPDATE SET course=COALESCE(groups.course, EXCLUDED.course)
                       RETURNING id, (xmax = 0) AS inserted""", g.name, g.key, g.course)
                gid = row["id"]
                st["groups_new" if row["inserted"] else "groups_existing"] += 1
                existing = {r["name_key"]: r["id"] for r in
                            await c.fetch("SELECT id,name_key FROM students WHERE group_id=$1", gid)}
                for s in g.students:
                    key = name_key(s["full_name"])
                    sid, upgrade = self._match(existing, key)
                    if sid is None:
                        new_id = await c.fetchval(
                            """INSERT INTO students(group_id,full_name,name_key,birth_year,address)
                               VALUES($1,$2,$3,$4,$5) RETURNING id""",
                            gid, s["full_name"], key, s.get("birth_year"), s.get("address"))
                        existing[key] = new_id
                        st["students_new"] += 1
                    else:
                        await c.execute(
                            f"""UPDATE students SET birth_year=COALESCE($2,birth_year), address=COALESCE($3,address)
                                {", full_name=$4, name_key=$5" if upgrade else ""} WHERE id=$1""",
                            *( [sid, s.get("birth_year"), s.get("address")] +
                               ([s["full_name"], key] if upgrade else []) ))
                        if upgrade:
                            existing = {k: v for k, v in existing.items() if v != sid}
                            existing[key] = sid
                            st["students_updated"] += 1
                        else:
                            st["students_same"] += 1
            await self._audit(c, actor, "import", "file", filename,
                              {**st, "groups": [g.name for g in groups]})
        return st

    # ------------------------------------------------------------------ locks (parallel yozishni oldini olish)
    async def acquire_lock(self, gid: int, d: date, para: int, uid: int) -> str | None:
        """None — qulf olindi. Aks holda qulfni ushlab turgan o'qituvchi ismi."""
        async with self.pool.acquire() as c:
            got = await c.fetchval(
                """INSERT INTO attendance_locks(group_id,att_date,para,teacher_id,expires_at)
                   VALUES($1,$2,$3,$4, now() + make_interval(mins => $5))
                   ON CONFLICT (group_id,att_date,para) DO UPDATE
                       SET teacher_id=EXCLUDED.teacher_id, expires_at=EXCLUDED.expires_at
                       WHERE attendance_locks.expires_at < now() OR attendance_locks.teacher_id = EXCLUDED.teacher_id
                   RETURNING teacher_id""", gid, d, para, uid, LOCK_MINUTES)
            if got is not None:
                return None
            return await c.fetchval(
                """SELECT u.full_name FROM attendance_locks l JOIN users u ON u.tg_id=l.teacher_id
                   WHERE l.group_id=$1 AND l.att_date=$2 AND l.para=$3""", gid, d, para) or "Boshqa o'qituvchi"

    async def release_lock(self, gid: int, d: date, para: int, uid: int):
        await self.pool.execute(
            "DELETE FROM attendance_locks WHERE group_id=$1 AND att_date=$2 AND para=$3 AND teacher_id=$4",
            gid, d, para, uid)

    async def active_locks(self, gid: int, d: date):
        rows = await self.pool.fetch(
            """SELECT l.para, l.teacher_id, u.full_name FROM attendance_locks l JOIN users u ON u.tg_id=l.teacher_id
               WHERE l.group_id=$1 AND l.att_date=$2 AND l.expires_at > now()""", gid, d)
        return {r["para"]: r for r in rows}

    # ------------------------------------------------------------------ attendance
    ATT_SELECT = """SELECT a.*, g.name AS group_name, u.full_name AS teacher_name, ub.full_name AS updated_by_name
                    FROM attendance a JOIN groups g ON g.id=a.group_id JOIN users u ON u.tg_id=a.teacher_id
                    LEFT JOIN users ub ON ub.tg_id=a.updated_by"""

    async def para_status(self, gid: int, d: date):
        rows = await self.pool.fetch(f"{self.ATT_SELECT} WHERE a.group_id=$1 AND a.att_date=$2", gid, d)
        return {r["para"]: r for r in rows}

    async def get_attendance(self, gid: int, d: date, para: int):
        return await self.pool.fetchrow(
            f"{self.ATT_SELECT} WHERE a.group_id=$1 AND a.att_date=$2 AND a.para=$3", gid, d, para)

    async def get_attendance_by_id(self, aid: int):
        return await self.pool.fetchrow(f"{self.ATT_SELECT} WHERE a.id=$1", aid)

    async def absent_ids(self, aid: int) -> list[int]:
        return [r["student_id"] for r in await self.pool.fetch(
            "SELECT student_id FROM attendance_marks WHERE attendance_id=$1 AND NOT present", aid)]

    async def absent_names(self, aid: int) -> list[str]:
        return [r["full_name"] for r in await self.pool.fetch(
            """SELECT s.full_name FROM attendance_marks m JOIN students s ON s.id=m.student_id
               WHERE m.attendance_id=$1 AND NOT m.present ORDER BY s.full_name""", aid)]

    async def create_attendance(self, gid: int, d: date, para: int, uid: int, absent: list[int]):
        """(True, id) — saqlandi; (False, None) — boshqa o'qituvchi allaqachon saqlagan."""
        async with self.pool.acquire() as c, c.transaction():
            sids = [r["id"] for r in await c.fetch(
                "SELECT id FROM students WHERE group_id=$1 AND is_active", gid)]
            ab = set(absent) & set(sids)
            aid = await c.fetchval(
                """INSERT INTO attendance(group_id,att_date,para,teacher_id,total,present_count,absent_count)
                   VALUES($1,$2,$3,$4,$5,$6,$7)
                   ON CONFLICT (group_id,att_date,para) DO NOTHING RETURNING id""",
                gid, d, para, uid, len(sids), len(sids) - len(ab), len(ab))
            if aid is None:
                return False, None
            await c.executemany(
                "INSERT INTO attendance_marks(attendance_id,student_id,present) VALUES($1,$2,$3)",
                [(aid, s, s not in ab) for s in sids])
            await c.execute("DELETE FROM attendance_locks WHERE group_id=$1 AND att_date=$2 AND para=$3", gid, d, para)
            await self._audit(c, uid, "attendance.create", "attendance", aid,
                              {"group_id": gid, "date": d, "para": para, "total": len(sids),
                               "absent_ids": sorted(ab)})
            return True, aid

    async def update_attendance(self, aid: int, actor: int, absent: list[int], expected_version: int | None,
                                action="attendance.update", extra: dict | None = None):
        """Natija: 'ok' | 'conflict' | 'notfound'."""
        async with self.pool.acquire() as c, c.transaction():
            cur = await c.fetchrow("SELECT * FROM attendance WHERE id=$1 FOR UPDATE", aid)
            if not cur:
                return "notfound"
            if expected_version is not None and cur["version"] != expected_version:
                return "conflict"
            old = {r["student_id"] for r in await c.fetch(
                "SELECT student_id FROM attendance_marks WHERE attendance_id=$1 AND NOT present", aid)}
            sids = [r["id"] for r in await c.fetch(
                "SELECT id FROM students WHERE group_id=$1 AND is_active", cur["group_id"])]
            ab = set(absent) & set(sids)
            await c.execute("DELETE FROM attendance_marks WHERE attendance_id=$1", aid)
            await c.executemany(
                "INSERT INTO attendance_marks(attendance_id,student_id,present) VALUES($1,$2,$3)",
                [(aid, s, s not in ab) for s in sids])
            await c.execute(
                """UPDATE attendance SET total=$2, present_count=$3, absent_count=$4, version=version+1,
                          updated_at=now(), updated_by=$5 WHERE id=$1""",
                aid, len(sids), len(sids) - len(ab), len(ab), actor)
            await self._audit(c, actor, action, "attendance", aid, {
                "group_id": cur["group_id"], "date": cur["att_date"], "para": cur["para"],
                "version": cur["version"] + 1,
                "now_absent": sorted(ab - old), "now_present": sorted(old - ab), **(extra or {})})
            return "ok"

    async def delete_attendance(self, aid: int, actor: int):
        async with self.pool.acquire() as c, c.transaction():
            cur = await c.fetchrow("SELECT * FROM attendance WHERE id=$1 FOR UPDATE", aid)
            if not cur:
                return None
            ab = [r["student_id"] for r in await c.fetch(
                "SELECT student_id FROM attendance_marks WHERE attendance_id=$1 AND NOT present", aid)]
            await c.execute("DELETE FROM attendance WHERE id=$1", aid)
            await self._audit(c, actor, "attendance.delete", "attendance", aid, {
                "group_id": cur["group_id"], "date": cur["att_date"], "para": cur["para"],
                "teacher_id": cur["teacher_id"], "total": cur["total"], "absent_ids": ab})
            return cur

    async def teacher_recent(self, uid: int, limit=15):
        return await self.pool.fetch(
            f"{self.ATT_SELECT} WHERE a.teacher_id=$1 ORDER BY a.att_date DESC, a.para DESC LIMIT $2", uid, limit)

    async def group_history(self, gid: int, limit=20):
        return await self.pool.fetch(
            f"{self.ATT_SELECT} WHERE a.group_id=$1 ORDER BY a.att_date DESC, a.para DESC LIMIT $2", gid, limit)

    # ------------------------------------------------------------------ edit requests
    async def create_edit_request(self, aid: int, uid: int, absent: list[int], base_version: int):
        async with self.pool.acquire() as c, c.transaction():
            await c.execute(
                """UPDATE edit_requests SET status='rejected', decided_by=$2, decided_at=now()
                   WHERE attendance_id=$1 AND requester_id=$2 AND status='pending'""", aid, uid)
            rid = await c.fetchval(
                """INSERT INTO edit_requests(attendance_id,requester_id,absent_ids,base_version)
                   VALUES($1,$2,$3,$4) RETURNING id""", aid, uid, sorted(set(absent)), base_version)
            await self._audit(c, uid, "edit_request.create", "edit_request", rid,
                              {"attendance_id": aid, "absent_ids": sorted(set(absent))})
            return rid

    async def get_edit_request(self, rid: int):
        return await self.pool.fetchrow(
            """SELECT r.*, u.full_name AS requester_name FROM edit_requests r
               JOIN users u ON u.tg_id=r.requester_id WHERE r.id=$1""", rid)

    async def pending_edit_requests(self):
        return await self.pool.fetch(
            """SELECT r.*, u.full_name AS requester_name, g.name AS group_name, a.att_date, a.para
               FROM edit_requests r JOIN users u ON u.tg_id=r.requester_id
               JOIN attendance a ON a.id=r.attendance_id JOIN groups g ON g.id=a.group_id
               WHERE r.status='pending' ORDER BY r.created_at""")

    async def decide_edit_request(self, rid: int, actor: int, approve: bool):
        """Natija: ('ok'|'decided'|'notfound', request_row, version_changed)"""
        async with self.pool.acquire() as c:
            async with c.transaction():
                req = await c.fetchrow("SELECT * FROM edit_requests WHERE id=$1 FOR UPDATE", rid)
                if not req:
                    return "notfound", None, False
                if req["status"] != "pending":
                    return "decided", req, False
                await c.execute(
                    "UPDATE edit_requests SET status=$2, decided_by=$3, decided_at=now() WHERE id=$1",
                    rid, "approved" if approve else "rejected", actor)
                ver = await c.fetchval("SELECT version FROM attendance WHERE id=$1", req["attendance_id"])
                if not approve:
                    await self._audit(c, actor, "edit_request.reject", "edit_request", rid,
                                      {"attendance_id": req["attendance_id"]})
                    return "ok", req, False
        # tasdiqlash: o'zgarishni qo'llash (alohida tranzaksiyada qulf bilan)
        res = await self.update_attendance(req["attendance_id"], actor, list(req["absent_ids"]), None,
                                           action="edit_request.approve",
                                           extra={"request_id": rid, "requester_id": req["requester_id"]})
        return ("ok" if res == "ok" else res), req, (ver is not None and ver != req["base_version"])

    # ------------------------------------------------------------------ monitoring / reports
    async def day_overview(self, d: date):
        return await self.pool.fetch(
            f"""SELECT g.id, g.name,
                       (SELECT count(*) FROM students s WHERE s.group_id=g.id AND s.is_active) AS n,
                       COALESCE(array_agg(a.para ORDER BY a.para) FILTER (WHERE a.id IS NOT NULL), '{{}}') AS paras,
                       COALESCE(sum(a.present_count),0) AS present, COALESCE(sum(a.absent_count),0) AS absent
                FROM groups g LEFT JOIN attendance a ON a.group_id=g.id AND a.att_date=$1
                WHERE g.is_active GROUP BY g.id ORDER BY {GROUP_ORDER}""", d)

    async def report_attendance(self, d1: date, d2: date):
        return await self.pool.fetch(
            f"""{self.ATT_SELECT} WHERE a.att_date BETWEEN $1 AND $2
                ORDER BY a.att_date, {GROUP_ORDER}, a.para""", d1, d2)

    async def report_absent(self, d1: date, d2: date):
        return await self.pool.fetch(
            f"""SELECT a.att_date, g.name AS group_name, a.para, s.full_name, u.full_name AS teacher_name
                FROM attendance_marks m JOIN attendance a ON a.id=m.attendance_id
                JOIN students s ON s.id=m.student_id JOIN groups g ON g.id=a.group_id
                JOIN users u ON u.tg_id=a.teacher_id
                WHERE NOT m.present AND a.att_date BETWEEN $1 AND $2
                ORDER BY a.att_date, {GROUP_ORDER}, a.para, s.full_name""", d1, d2)

    async def report_teachers(self, d1: date, d2: date):
        return await self.pool.fetch(
            """SELECT u.full_name, u.status, count(a.id) AS cnt,
                      count(DISTINCT a.group_id) AS groups, count(DISTINCT a.att_date) AS days,
                      max(a.created_at) AS last_att
               FROM users u LEFT JOIN attendance a ON a.teacher_id=u.tg_id AND a.att_date BETWEEN $1 AND $2
               WHERE u.status IN ('active','blocked')
               GROUP BY u.tg_id ORDER BY cnt DESC, u.full_name""", d1, d2)

    async def taken_pairs(self, d1: date, d2: date):
        rows = await self.pool.fetch(
            "SELECT DISTINCT att_date, group_id FROM attendance WHERE att_date BETWEEN $1 AND $2", d1, d2)
        return {(r["att_date"], r["group_id"]) for r in rows}

    async def active_groups(self):
        return await self.pool.fetch(f"SELECT g.id, g.name FROM groups g WHERE g.is_active ORDER BY {GROUP_ORDER}")


db = DB()
