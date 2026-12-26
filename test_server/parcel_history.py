"""Station events in the logistics database. No hardware client is imported here."""
import logging
import sqlite3
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path

from sqlalchemy import create_engine
from sqlalchemy.engine import URL

from backend.app.db.models import Parcel

STORAGE = Path(__file__).resolve().parents[1] / "backend" / "storage"
VN = timezone(timedelta(hours=7))
REGIONS = ("BAC", "TRUNG", "NAM")
logger = logging.getLogger(__name__)


def utc_text(stamp):
    return datetime.fromtimestamp(stamp, timezone.utc).replace(tzinfo=None).isoformat(" ")


class ParcelHistory:
    def __init__(self, path=STORAGE / "logistics.db"):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        engine = create_engine(URL.create("sqlite", database=str(self.path)))
        try:
            Parcel.__table__.create(engine, checkfirst=True)
        finally:
            engine.dispose()
        with self.connection() as db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS station_scans(
                    parcel_id INTEGER PRIMARY KEY REFERENCES parcels(id),
                    event TEXT NOT NULL UNIQUE, reason TEXT, photo BLOB,
                    version INTEGER NOT NULL DEFAULT 0
                );
                CREATE TABLE IF NOT EXISTS station_picks(
                    attempt TEXT PRIMARY KEY, parcel_id INTEGER REFERENCES parcels(id),
                    code TEXT, zone TEXT NOT NULL, started REAL NOT NULL,
                    finished REAL, outcome TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS picks_by_parcel ON station_picks(parcel_id, started DESC);
                CREATE TABLE IF NOT EXISTS station_edits(
                    id INTEGER PRIMARY KEY, parcel_id INTEGER NOT NULL REFERENCES parcels(id),
                    username TEXT NOT NULL, at REAL NOT NULL, method TEXT NOT NULL,
                    old_code TEXT, new_code TEXT, old_zone TEXT NOT NULL, new_zone TEXT NOT NULL,
                    note TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS edits_by_parcel ON station_edits(parcel_id);
            """)

    @contextmanager
    def connection(self, write=False):
        db = sqlite3.connect(self.path, timeout=5)
        db.row_factory = sqlite3.Row
        try:
            db.execute("PRAGMA foreign_keys=ON")
            with db:
                if write:
                    db.execute("BEGIN IMMEDIATE")
                yield db
        finally:
            db.close()

    def scan(self, event, at, code, zone, reason, method, photo):
        with self.connection(True) as db:
            existing = db.execute("SELECT parcel_id FROM station_scans WHERE event=?", (event,)).fetchone()
            if existing:
                return existing[0]
            status = "MANUAL_REVIEW" if zone == "ERROR" else "DECODED"
            parcel_id = db.execute("""INSERT INTO parcels
                (tracking_code,zone,detect_method,payload_format,status,created_at,confidence)
                VALUES(?,?,?,'NONE',?,?,?)""",
                (code, zone, method, status, utc_text(at), float(zone != "ERROR"))).lastrowid
            db.execute("INSERT INTO station_scans(parcel_id,event,reason,photo) VALUES(?,?,?,?)",
                       (parcel_id, event, reason, photo))
            return parcel_id

    def recover_code(self, event, code, zone, reason, method, at):
        """A late read may correct its own track only while it is still untouched."""
        with self.connection(True) as db:
            row = db.execute("""SELECT parcel_id FROM station_scans s JOIN parcels p ON p.id=s.parcel_id
                WHERE s.event=? AND s.version=0 AND p.status='MANUAL_REVIEW' AND p.tracking_code IS NULL""",
                (event,)).fetchone()
            if not row:
                return
            status = "MANUAL_REVIEW" if zone == "ERROR" else "DECODED"
            db.execute("UPDATE parcels SET tracking_code=?,zone=?,detect_method=?,status=? WHERE id=?",
                       (code,zone,method,status,row[0]))
            db.execute("UPDATE station_scans SET reason=?,version=1 WHERE event=?", (reason,event))
            db.execute("""INSERT INTO station_edits(parcel_id,username,at,method,new_code,old_zone,new_zone,note)
                       VALUES(?,'Camera trạm',?,'automatic',?,'ERROR',?,'Đọc lại cùng kiện')""",
                       (row[0],at,code,zone))

    def begin_pick(self, attempt, event, code, zone, at):
        with self.connection(True) as db:
            db.execute("""INSERT OR IGNORE INTO station_picks(attempt,parcel_id,code,zone,started,outcome)
                VALUES(?,(SELECT parcel_id FROM station_scans WHERE event=?),?,?,?,'pending')""",
                (attempt, event, code, zone, at))

    def resolve_pick(self, attempt, event, code, zone):
        """Bind a QR confirmed after lifting to the same, still-running attempt."""
        with self.connection(True) as db:
            db.execute("""UPDATE station_picks SET code=?, zone=?,
                parcel_id=coalesce(parcel_id,(SELECT parcel_id FROM station_scans WHERE event=?))
                WHERE attempt=? AND outcome='pending' AND (zone='PENDING' OR zone=?)""",
                (code, zone, event, attempt, zone))

    def end_pick(self, attempt, outcome, at):
        with self.connection(True) as db:
            row = db.execute("""UPDATE station_picks SET outcome=?,finished=?
                WHERE attempt=? AND outcome='pending' RETURNING parcel_id""", (outcome, at, attempt)).fetchone()
            if row and row[0] is not None:
                db.execute("""UPDATE parcels SET status=? WHERE id=? AND status IN ('DECODED','PICK_FAILED')""",
                           ("SORTED" if outcome == "success" else "PICK_FAILED", row[0]))

    def totals(self):
        with self.connection() as db:
            pending = db.execute("SELECT count(*) FROM parcels WHERE status='MANUAL_REVIEW'").fetchone()[0]
            latest = db.execute("""SELECT p.id,s.reason,p.detect_method FROM parcels p
                LEFT JOIN station_scans s ON s.parcel_id=p.id
                WHERE p.status='MANUAL_REVIEW' ORDER BY p.id DESC LIMIT 1""").fetchone() if pending else None
            picks = db.execute("""SELECT count(*) AS attempts,
                count(CASE WHEN outcome='success' THEN 1 END) AS completed,
                count(CASE WHEN outcome='success' AND parcel_id IS NULL THEN 1 END) AS unlinked,
                count(CASE WHEN outcome='pending' THEN 1 END) AS pending
                FROM station_picks""").fetchone()
            return {"errors": pending, "latest_error": dict(latest) if latest else None, **dict(picks)}

    def records(self, search="", day=None, zone=None, pending=False, before=None, limit=30):
        conditions, args = [], []
        if search:
            conditions.append("instr(upper(p.tracking_code),upper(?))>0")
            args.append(search.strip())
        if day:
            start = datetime.combine(day, datetime.min.time(), tzinfo=VN).timestamp()
            conditions.append("p.created_at>=? AND p.created_at<?")
            args.extend([utc_text(start), utc_text(start + 86400)])
        if zone:
            conditions.append("p.zone=?")
            args.append(zone)
        if pending:
            conditions.append("p.status='MANUAL_REVIEW'")
        if before:
            conditions.append("p.id<?")
            args.append(before)
        where = " AND ".join(conditions) or "1"
        with self.connection() as db:
            rows = db.execute("""SELECT p.id,p.tracking_code AS code,p.zone,p.status,
                p.created_at||'Z' AS at,p.detect_method AS method,s.reason,
                coalesce(s.version,0) AS version,s.photo IS NOT NULL AS has_photo,
                (SELECT outcome FROM station_picks WHERE parcel_id=p.id ORDER BY started DESC LIMIT 1) AS outcome
                FROM parcels p LEFT JOIN station_scans s ON s.parcel_id=p.id WHERE """ + where +
                " ORDER BY p.id DESC LIMIT ?", (*args, limit+1)).fetchall()
        return {"items": [dict(row) for row in rows[:limit]],
                "next": rows[limit-1]["id"] if len(rows) > limit else None}

    def detail(self, parcel_id):
        with self.connection() as db:
            row = db.execute("""SELECT p.id,p.tracking_code AS code,p.zone,p.status,p.created_at||'Z' AS at,
                p.detect_method AS method,s.reason,coalesce(s.version,0) AS version,s.photo IS NOT NULL AS has_photo
                FROM parcels p LEFT JOIN station_scans s ON s.parcel_id=p.id WHERE p.id=?""",(parcel_id,)).fetchone()
            if not row:
                return None
            edits = db.execute("SELECT * FROM station_edits WHERE parcel_id=? ORDER BY id DESC",(parcel_id,))
            picks = db.execute("""SELECT started,finished,zone,outcome FROM station_picks
                WHERE parcel_id=? ORDER BY started DESC""",(parcel_id,))
            return dict(row, edits=[dict(e) for e in edits], picks=[dict(p) for p in picks])

    def photo(self, parcel_id):
        with self.connection() as db:
            row = db.execute("SELECT photo FROM station_scans WHERE parcel_id=?", (parcel_id,)).fetchone()
            return row[0] if row else None

    def resolve(self, parcel_id, username, version, zone, code, method, note):
        with self.connection(True) as db:
            row = db.execute("""SELECT p.tracking_code,p.zone,p.status,coalesce(s.version,0) AS version
                FROM parcels p LEFT JOIN station_scans s ON s.parcel_id=p.id WHERE p.id=?""", (parcel_id,)).fetchone()
            if not row:
                raise KeyError(parcel_id)
            if row["status"] != "MANUAL_REVIEW" or version != row["version"]:
                raise ValueError("Kiện đã được cập nhật. Đã tải lại kết quả mới nhất.")
            new_code = code or row["tracking_code"]
            db.execute("UPDATE parcels SET tracking_code=?,zone=?,status='RESOLVED' WHERE id=?",
                       (new_code,zone,parcel_id))
            db.execute("""INSERT INTO station_scans(parcel_id,event,version) VALUES(?,?,1)
                ON CONFLICT(parcel_id) DO UPDATE SET version=version+1""", (parcel_id, f"legacy-{parcel_id}"))
            db.execute("""INSERT INTO station_edits
                (parcel_id,username,at,method,old_code,new_code,old_zone,new_zone,note)
                VALUES(?,?,?,?,?,?,?,?,?)""",
                (parcel_id,username,time.time(),method,row["tracking_code"],new_code,row["zone"],zone,note))
        return self.detail(parcel_id)


class EventWriter:
    """One ordered queue keeps SQLite and image writes out of the motor control loop."""
    def __init__(self, history):
        self.history = history
        self.failed = False
        self.pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="station-log")
        with history.connection(True) as db:
            db.execute("UPDATE station_picks SET outcome='interrupted',finished=? WHERE outcome='pending'", (time.time(),))

    def submit(self, action, *args):
        def write():
            try:
                getattr(self.history, action)(*args)
            except Exception:
                self.failed = True
                logger.exception("Cannot persist station event %s", action)
        self.pool.submit(write)

    def close(self):
        self.pool.shutdown(wait=True)
