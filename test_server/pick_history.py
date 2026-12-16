"""Durable Auto attempts, confirmation photos, human reviews, and 1-2° pose tuning."""
from __future__ import annotations

import json
import math
import time
from collections import defaultdict

from test_server.teach import MAX_OFFSET

VALID_RATINGS = ("good", "needs_tune", "bad")
RL_KERNEL_RADIUS = 36.0
RL_KERNEL_SIGMA = 18.0
RL_KERNEL_REG = 0.35

# Physically ordered 1-2° micro-adjustments on (S0, S1, S2, S3):
# 1° single-axis & coupled-reach first, then 1° diagonal, then 2° steps.
AUTO_TUNE_DELTAS = (
    (1, 0, 0, 0), (-1, 0, 0, 0),
    (0, 0, 0, 1), (0, 0, 0, -1),
    (0, 0, 1, 1), (0, 0, -1, -1),
    (0, 0, 1, 0), (0, 0, -1, 0),
    (0, 1, 0, 0), (0, -1, 0, 0),
    (1, 0, 0, 1), (1, 0, 0, -1),
    (-1, 0, 0, 1), (-1, 0, 0, -1),
    (1, 0, 1, 1), (-1, 0, 1, 1),
    (1, 0, -1, -1), (-1, 0, -1, -1),
    (2, 0, 0, 0), (-2, 0, 0, 0),
    (0, 0, 0, 2), (0, 0, 0, -2),
    (0, 0, 1, 2), (0, 0, -1, -2),
    (0, 0, 2, 2), (0, 0, -2, -2),
    (0, 0, 2, 0), (0, 0, -2, 0),
    (0, 2, 0, 0),
)


def normalize_delta(delta) -> list[int] | None:
    if delta is None:
        return None
    if not isinstance(delta, (list, tuple)) or len(delta) != 4:
        raise ValueError("Độ lệch tinh chỉnh cần đúng 4 giá trị cho S0–S3.")
    clean = []
    for value in delta:
        if isinstance(value, bool) or not isinstance(value, int) or not -2 <= value <= 2:
            raise ValueError("Mỗi khớp chỉ được tinh chỉnh trong khoảng -2° đến +2°.")
        clean.append(value)
    return clean if any(clean) else None


def superseded(approved, reviews):
    """A later miss at the same grip/lift pair also invalidates an old approval."""
    return any(
        ((r["rating"] in ("bad", "needs_tune")) or (not r["rating"] and r["feedback"] == -1))
        and (r["reviewed_at"] or r["at"]) > (approved["reviewed_at"] or approved["at"])
        and r["pose"] == approved["pose"] and r["above_pose"] == approved["above_pose"]
        and math.dist((r["x"], r["y"]), (approved["x"], approved["y"])) <= MAX_OFFSET
        for r in reviews
    )


class PickHistory:
    def __init__(self, store):
        self.store = store

    def initialize(self):
        with self.store.connection() as db:
            db.execute("""CREATE TABLE IF NOT EXISTS pick_attempts (
                id TEXT PRIMARY KEY, camera TEXT NOT NULL, group_name TEXT NOT NULL,
                at REAL NOT NULL, x INTEGER NOT NULL, y INTEGER NOT NULL,
                outcome TEXT NOT NULL, feedback INTEGER NOT NULL, detail TEXT NOT NULL)""")
            db.execute("""CREATE INDEX IF NOT EXISTS pick_by_camera
                ON pick_attempts(camera,group_name,at DESC)""")
            db.execute("""CREATE TABLE IF NOT EXISTS pick_attempt_photos (
                attempt_id TEXT NOT NULL, kind TEXT NOT NULL,
                captured_at REAL NOT NULL, jpeg BLOB NOT NULL,
                PRIMARY KEY (attempt_id, kind))""")
            db.execute("""CREATE TABLE IF NOT EXISTS pick_reviews (
                attempt_id TEXT PRIMARY KEY, rating TEXT NOT NULL,
                delta TEXT, note TEXT NOT NULL DEFAULT '',
                reviewed_at REAL NOT NULL)""")

    def recover(self):
        """Run only at server startup, before accepting commands."""
        self.initialize()
        with self.store.connection() as db:
            db.execute("""UPDATE pick_attempts SET outcome='interrupted', feedback=0,
                detail=json_set(detail,'$.message','Máy chủ ngắt trước khi xác nhận kết quả.')
                WHERE outcome='pending'""")
            # Import verified samples created by older versions, once per sample.
            for row in db.execute("""SELECT id,camera,group_name,x,y,metadata FROM samples
                    WHERE id LIKE 'auto-%' AND id NOT IN (SELECT id FROM pick_attempts)"""):
                meta = json.loads(row["metadata"])
                trial = meta.get("trial") or {}
                if trial.get("source") != "auto" or not trial.get("finished_at"):
                    continue
                info = dict(pose=meta["pose"], above_pose=trial["lift_pose"], zone=trial.get("zone"),
                            method=trial.get("method"), samples=trial.get("parents", []),
                            message="Mẫu Auto đã xác nhận trước khi có nhật ký.", imported=True)
                db.execute("INSERT INTO pick_attempts VALUES (?,?,?,?,?,?,?,?,?)",
                           (row["id"], row["camera"], row["group_name"], trial["finished_at"],
                            row["x"], row["y"], "success", 1, json.dumps(info)))

    def record(self, trial, outcome, message, feedback=0):
        photos, photo_stage = ({}, None)
        if outcome != "pending" and hasattr(trial, "photos"):
            photos, photo_stage = trial.photos()
        detail = dict(**trial.prediction, zone=trial.zone, message=message,
                      alignment=trial.alignment, measured_center=trial.measured_center,
                      checks={k: v for k, v in trial.status().items() if isinstance(v, bool)},
                      capture_mode="preclose", photo_stage=photo_stage, photos=sorted(photos.keys()),
                      visual_checks=trial.visual.trace if getattr(trial, "visual", None) else [],
                      finished_at=None if outcome == "pending" else time.time())
        with self.store.connection(timeout=.05) as db:
            db.execute("""INSERT INTO pick_attempts VALUES (?,?,?,?,?,?,?,?,?)
                ON CONFLICT(id) DO UPDATE SET outcome=excluded.outcome,
                feedback=excluded.feedback, detail=excluded.detail
                WHERE pick_attempts.outcome='pending'""",
                (trial.key, trial.vision.ref["camera"], trial.vision.ref["group_name"],
                 trial.stamp, *trial.center, outcome, feedback, json.dumps(detail, ensure_ascii=False)))
            if outcome != "pending" and photos:
                for kind, (captured_at, jpeg) in photos.items():
                    db.execute("INSERT OR REPLACE INTO pick_attempt_photos VALUES (?,?,?,?)",
                               (trial.key, kind, captured_at, jpeg))

    def photo(self, attempt_id: str, kind: str = "confirm") -> bytes | None:
        self.initialize()
        with self.store.connection() as db:
            row = db.execute(
                "SELECT jpeg FROM pick_attempt_photos WHERE attempt_id=? AND kind=?",
                (attempt_id, kind),
            ).fetchone()
            if row:
                return row["jpeg"]
            if kind == "confirm":
                # A missing pre-close photo must never look like a valid one.
                detail = db.execute("SELECT detail FROM pick_attempts WHERE id=?", (attempt_id,)).fetchone()
                if detail and json.loads(detail[0]).get("capture_mode") == "preclose":
                    return None
                for fallback in ("before", "after"):
                    row = db.execute(
                        "SELECT jpeg FROM pick_attempt_photos WHERE attempt_id=? AND kind=?",
                        (attempt_id, fallback),
                    ).fetchone()
                    if row:
                        return row["jpeg"]
                sample = db.execute("SELECT jpeg FROM samples WHERE id=?", (attempt_id,)).fetchone()
                if sample:
                    return sample["jpeg"]
        return None

    def set_review(self, attempt_id: str, rating: str | None, *, delta=None, note: str = "") -> dict:
        self.initialize()
        if rating is not None and rating != "" and rating not in VALID_RATINGS:
            raise ValueError("Mức đánh giá không hợp lệ. Chọn good, needs_tune hoặc bad.")
        clean_delta = None
        if rating in ("needs_tune", "bad"):
            clean_delta = normalize_delta(delta)
        clean_note = (note or "").strip()[:240]
        with self.store.connection() as db:
            row = db.execute("SELECT id, outcome FROM pick_attempts WHERE id=?", (attempt_id,)).fetchone()
            if not row:
                raise KeyError("Không tìm thấy lượt gắp này trong lịch sử.")
            if row["outcome"] == "pending":
                raise ValueError("Chờ lượt gắp hoàn tất rồi mới đánh giá.")
            if not rating:
                db.execute("DELETE FROM pick_reviews WHERE attempt_id=?", (attempt_id,))
                return {"attempt_id": attempt_id, "review": None}
            now = time.time()
            db.execute(
                "INSERT OR REPLACE INTO pick_reviews VALUES (?,?,?,?,?)",
                (attempt_id, rating, json.dumps(clean_delta) if clean_delta else None, clean_note, now),
            )
            return {
                "attempt_id": attempt_id,
                "review": dict(rating=rating, delta=clean_delta, note=clean_note, reviewed_at=now),
            }

    def get_attempt(self, attempt_id: str) -> dict | None:
        self.initialize()
        with self.store.connection() as db:
            row = db.execute(
                """SELECT p.*, r.rating, r.delta, r.note, r.reviewed_at
                   FROM pick_attempts p
                   LEFT JOIN pick_reviews r ON r.attempt_id = p.id
                   WHERE p.id=?""",
                (attempt_id,),
            ).fetchone()
            if not row:
                return None
            kinds = [r["kind"] for r in db.execute(
                "SELECT kind FROM pick_attempt_photos WHERE attempt_id=? ORDER BY kind",
                (attempt_id,),
            )]
            has_sample = bool(db.execute("SELECT 1 FROM samples WHERE id=?", (attempt_id,)).fetchone())
        detail = json.loads(row["detail"])
        if has_sample and "confirm" not in kinds and detail.get("capture_mode") != "preclose":
            kinds = ["confirm", *kinds]
        review = None
        if row["rating"]:
            review = dict(
                rating=row["rating"],
                delta=json.loads(row["delta"]) if row["delta"] else None,
                note=row["note"] or "",
                reviewed_at=row["reviewed_at"],
            )
        return {
            **detail,
            "id": row["id"], "camera": row["camera"], "group_name": row["group_name"],
            "at": row["at"], "center": [row["x"], row["y"]],
            "outcome": row["outcome"], "feedback": row["feedback"],
            "photos": kinds, "has_photo": bool(kinds), "review": review,
        }

    def page(self, uid, group, before=None, limit=40):
        with self.store.connection() as db:
            counts = dict(db.execute("""SELECT outcome,count(*) FROM pick_attempts
                WHERE camera=? AND group_name=? GROUP BY outcome""", (uid, group)))
            review_rows = db.execute("""SELECT COALESCE(r.rating,'unreviewed'), count(*)
                FROM pick_attempts p LEFT JOIN pick_reviews r ON r.attempt_id = p.id
                WHERE p.camera=? AND p.group_name=? AND p.outcome != 'pending'
                GROUP BY COALESCE(r.rating,'unreviewed')""", (uid, group)).fetchall()
            review_counts = {k: v for k, v in review_rows}
            rows = db.execute("""SELECT p.rowid, p.*, r.rating, r.delta, r.note, r.reviewed_at
                FROM pick_attempts p
                LEFT JOIN pick_reviews r ON r.attempt_id = p.id
                WHERE p.camera=? AND p.group_name=? AND (? IS NULL OR
                (p.at, p.rowid) < (SELECT at, rowid FROM pick_attempts WHERE rowid=?))
                ORDER BY p.at DESC, p.rowid DESC LIMIT ?""", (uid, group, before, before, limit + 1)).fetchall()
            shown = rows[:limit]
            ids = [r["id"] for r in shown]
            photo_map = defaultdict(list)
            sample_photos = set()
            if ids:
                placeholders = ",".join("?" * len(ids))
                for pr in db.execute(
                    f"SELECT attempt_id, kind FROM pick_attempt_photos WHERE attempt_id IN ({placeholders}) ORDER BY kind",
                    ids,
                ):
                    photo_map[pr["attempt_id"]].append(pr["kind"])
                for sr in db.execute(
                    f"SELECT id FROM samples WHERE id IN ({placeholders}) AND jpeg IS NOT NULL",
                    ids,
                ):
                    sample_photos.add(sr["id"])
        entries = []
        for r in shown:
            detail = json.loads(r["detail"])
            kinds = list(photo_map.get(r["id"], []))
            if r["id"] in sample_photos and "confirm" not in kinds and detail.get("capture_mode") != "preclose":
                kinds = ["confirm", *kinds]
            review = None
            if r["rating"]:
                review = dict(
                    rating=r["rating"],
                    delta=json.loads(r["delta"]) if r["delta"] else None,
                    note=r["note"] or "",
                    reviewed_at=r["reviewed_at"],
                )
            entries.append({
                **detail,
                "id": r["id"], "at": r["at"], "center": [r["x"], r["y"]], "outcome": r["outcome"],
                "feedback": r["feedback"],
                "photos": kinds, "has_photo": bool(kinds), "review": review,
            })
        return dict(
            counts=counts, review_counts=review_counts, entries=entries,
            next=rows[limit - 1]["rowid"] if len(rows) > limit else None,
        )

    def scores(self, uid, group):
        with self.store.connection() as db:
            return list(db.execute("""SELECT p.x, p.y,
                json_extract(p.detail,'$.pose') grip,
                json_extract(p.detail,'$.above_pose') lift,
                sum(CASE WHEN r.rating='good' THEN 1
                         WHEN r.rating IN ('bad','needs_tune') THEN 0
                         WHEN p.feedback=1 THEN 1 ELSE 0 END),
                sum(CASE WHEN r.rating='bad' THEN 1
                         WHEN r.rating='good' THEN 0
                         WHEN p.feedback=-1 THEN 1 ELSE 0 END)
                FROM pick_attempts p
                LEFT JOIN pick_reviews r ON r.attempt_id = p.id
                WHERE p.camera=? AND p.group_name=? AND (p.feedback!=0 OR r.rating IS NOT NULL)
                GROUP BY p.x, p.y, grip, lift""", (uid, group)))

    def rejected_sample_ids(self, uid, group) -> set[str]:
        """Return auto-learned sample IDs explicitly rated needs_tune or bad so they never poison interpolation."""
        with self.store.connection() as db:
            rows = db.execute(
                """SELECT p.id FROM pick_attempts p
                   JOIN pick_reviews r ON r.attempt_id = p.id
                   WHERE p.camera=? AND p.group_name=? AND r.rating IN ('needs_tune','bad')""",
                (uid, group),
            ).fetchall()
        return {r["id"] for r in rows}

    def reviews(self, uid, group) -> list[dict]:
        with self.store.connection() as db:
            rows = db.execute("""SELECT p.id, p.x, p.y, p.at, p.outcome, p.feedback, p.detail,
                r.rating, r.delta, r.note, r.reviewed_at
                FROM pick_attempts p
                LEFT JOIN pick_reviews r ON r.attempt_id = p.id
                WHERE p.camera=? AND p.group_name=? AND (r.rating IS NOT NULL OR p.feedback=-1)
                ORDER BY COALESCE(r.reviewed_at, p.at) DESC, p.rowid DESC""", (uid, group)).fetchall()
        items = []
        for r in rows:
            detail = json.loads(r["detail"])
            pose = detail.get("pose")
            above = detail.get("above_pose")
            if not pose or not above:
                continue
            items.append(dict(
                id=r["id"], x=r["x"], y=r["y"], at=r["at"],
                outcome=r["outcome"], feedback=r["feedback"], method=detail.get("method"),
                photo_stage=detail.get("photo_stage"),
                pose=pose, above_pose=above,
                base_pose=detail.get("base_pose"),
                base_above_pose=detail.get("base_above_pose"),
                rating=r["rating"],
                delta=json.loads(r["delta"]) if r["delta"] else None,
                note=r["note"] or "",
                reviewed_at=r["reviewed_at"],
            ))
        return items

    def all_attempts(self, uid, group) -> list[dict]:
        with self.store.connection() as db:
            rows = db.execute("""SELECT p.*, r.rating, r.delta, r.note, r.reviewed_at
                FROM pick_attempts p
                LEFT JOIN pick_reviews r ON r.attempt_id = p.id
                WHERE p.camera=? AND p.group_name=? AND p.outcome != 'pending'
                ORDER BY p.at DESC, p.rowid DESC""", (uid, group)).fetchall()
            photo_map = defaultdict(list)
            for pr in db.execute(
                """SELECT ph.attempt_id, ph.kind FROM pick_attempt_photos ph
                   JOIN pick_attempts p ON p.id = ph.attempt_id
                   WHERE p.camera=? AND p.group_name=? ORDER BY ph.kind""",
                (uid, group),
            ):
                photo_map[pr["attempt_id"]].append(pr["kind"])
            sample_photos = {
                sr["id"] for sr in db.execute(
                    "SELECT id FROM samples WHERE camera=? AND group_name=? AND jpeg IS NOT NULL",
                    (uid, group),
                )
            }
        result = []
        for r in rows:
            detail = json.loads(r["detail"])
            kinds = list(photo_map.get(r["id"], []))
            if r["id"] in sample_photos and "confirm" not in kinds and detail.get("capture_mode") != "preclose":
                kinds = ["confirm", *kinds]
            review = None
            if r["rating"]:
                review = dict(
                    rating=r["rating"],
                    delta=json.loads(r["delta"]) if r["delta"] else None,
                    note=r["note"] or "",
                    reviewed_at=r["reviewed_at"],
                )
            result.append({
                **detail,
                "id": r["id"], "at": r["at"], "center": [r["x"], r["y"]],
                "outcome": r["outcome"], "feedback": r["feedback"],
                "photos": kinds, "has_photo": bool(kinds), "review": review,
            })
        return result

    def build_report_profile(self, uid: str, group: str, vision) -> dict:
        """Compile the best human-verified calibration profile ready for the report/production server."""
        self.initialize()
        attempts = self.all_attempts(uid, group)
        reviews = self.reviews(uid, group)
        outcomes = defaultdict(int)
        review_counts = {"good": 0, "needs_tune": 0, "bad": 0, "unreviewed": 0}
        for a in attempts:
            outcomes[a["outcome"]] += 1
            key = a["review"]["rating"] if a["review"] else "unreviewed"
            review_counts[key] = review_counts.get(key, 0) + 1

        # Evaluate each calibration point using the live review/tuning logic so the
        # report profile captures every human-approved 1-2° refinement.
        best_points = []
        approved_points = 0
        for p in vision.points:
            center = p["center_px"]
            base_result = dict(pose=list(p["pose"]), above_pose=list(p["above_pose"]),
                               samples=[p["id"]], method="point")
            refined = apply_review_adjustment(base_result, center, vision.points, reviews)
            local = [a for a in attempts if math.dist(a["center"], center) <= MAX_OFFSET]
            stats = dict(
                success=sum(1 for a in local if a["outcome"] == "success"),
                failed=sum(1 for a in local if a["outcome"] == "failed"),
                good=sum(1 for a in local if a["review"] and a["review"]["rating"] == "good"),
                needs_tune=sum(1 for a in local if a["review"] and a["review"]["rating"] == "needs_tune"),
                bad=sum(1 for a in local if a["review"] and a["review"]["rating"] == "bad"),
            )
            status = refined.get("review_status") or (
                "needs_tune" if refined.get("method") == "review_tuned"
                else "good" if stats["good"] > 0 and stats["needs_tune"] == 0 and stats["bad"] == 0
                else "unreviewed"
            )
            if status == "approved":
                status = "good"
            if status == "good":
                approved_points += 1
            best_pose = refined["pose"] if status == "good" else list(p["pose"])
            best_above = refined["above_pose"] if status == "good" else list(p["above_pose"])
            changed = best_pose != p["pose"] or best_above != p["above_pose"]
            best_points.append(dict(
                id=p["id"],
                center_px=list(center),
                pose=best_pose,
                above_pose=best_above,
                source="human_approved" if changed else (p.get("trial", {}).get("source") or "manual"),
                original_pose=list(p["pose"]),
                original_above_pose=list(p["above_pose"]),
                adjustment=[b - o for b, o in zip(best_pose[:4], p["pose"][:4])] if changed else [0, 0, 0, 0],
                review_status=status,
                approved_attempt_id=refined.get("review_source") if status == "good" else None,
                pending_tuned_pose=refined["pose"] if refined.get("method") == "review_tuned" else None,
                stats=stats,
            ))

        # Collect distinct human-approved overrides (including spots not coinciding with an existing sample).
        approved_overrides = []
        seen_override = set()
        for r in reviews:
            if r["rating"] != "good":
                continue
            pair = tuple(r["pose"] + r["above_pose"])
            if superseded(r, reviews):
                continue
            key = (r["x"], r["y"], pair)
            if key in seen_override:
                continue
            seen_override.add(key)
            approved_overrides.append(dict(
                attempt_id=r["id"],
                center_px=[r["x"], r["y"]],
                pose=r["pose"],
                above_pose=r["above_pose"],
                base_pose=r["base_pose"],
                adjustment=[r["pose"][j] - r["base_pose"][j] for j in range(4)] if r["base_pose"] else [0, 0, 0, 0],
                note=r["note"],
                reviewed_at=r["reviewed_at"],
            ))
            # If this human-approved spot has no nearby point in best_points (e.g. a new point
            # or one whose old poisoned auto sample was excluded), include it in best_points.
            if not any(math.dist(bp["center_px"], (r["x"], r["y"])) <= MAX_OFFSET for bp in best_points):
                best_points.append(dict(
                    id=r["id"],
                    center_px=[r["x"], r["y"]],
                    pose=r["pose"],
                    above_pose=r["above_pose"],
                    source="human_approved",
                    original_pose=r["base_pose"] or r["pose"],
                    original_above_pose=r["base_above_pose"] or r["above_pose"],
                    adjustment=[r["pose"][j] - r["base_pose"][j] for j in range(4)] if r["base_pose"] else [0, 0, 0, 0],
                    review_status="good",
                    approved_attempt_id=r["id"],
                    pending_tuned_pose=None,
                    stats=dict(success=1, failed=0, good=1, needs_tune=0, bad=0),
                ))
                approved_points += 1

        # Identify unresolved needs_tune / bad reviews that do not yet have a newer nearby 'good' review.
        unresolved = []
        for r in reviews:
            if r["rating"] not in ("needs_tune", "bad"):
                continue
            resolved = any(
                g["rating"] == "good"
                and math.dist((g["x"], g["y"]), (r["x"], r["y"])) <= MAX_OFFSET
                and (g["reviewed_at"] or 0) >= (r["reviewed_at"] or 0)
                for g in reviews
            )
            if not resolved:
                unresolved.append(dict(
                    attempt_id=r["id"], center_px=[r["x"], r["y"]],
                    rating=r["rating"], pose=r["pose"], note=r["note"],
                ))

        warnings = []
        if unresolved:
            warnings.append(
                f"Còn {len(unresolved)} điểm được đánh giá Chưa đủ tốt/Không đạt chưa có lần gắp Đạt chuẩn thay thế."
            )
        if review_counts["good"] == 0:
            warnings.append("Chưa có lượt gắp nào được người dùng xác nhận Đạt chuẩn.")

        ref = vision.ref
        return dict(
            version=1,
            exported_at=time.time(),
            camera_uid=uid,
            group_name=group,
            frame_size=list(vision.setup.frame_size),
            belt_speed_pct=getattr(vision, "AUTO_BELT_SPEED_PCT", 75),
            fixed_poses=dict(
                home=list(vision.HOME),
                waypoint=list(vision.WAYPOINT),
                drop=list(vision.DROP),
                open_angle=vision.WAYPOINT[5],
            ),
            reference=dict(
                marks=json.loads(ref["marks"]) if ref and ref["marks"] else None,
                aruco=json.loads(ref["aruco"]) if ref and "aruco" in ref.keys() and ref["aruco"] else None,
            ),
            summary=dict(
                total_points=len(best_points),
                approved_points=approved_points,
                approved_overrides=len(approved_overrides),
                total_attempts=len(attempts),
                outcomes=dict(outcomes),
                reviews=review_counts,
                unresolved_count=len(unresolved),
                ready_for_report=len(unresolved) == 0 and review_counts["good"] > 0,
                warnings=warnings,
            ),
            best_points=best_points,
            approved_overrides=approved_overrides,
            rl_policy=dict(
                kernel=dict(radius=RL_KERNEL_RADIUS, sigma=RL_KERNEL_SIGMA, reg=RL_KERNEL_REG),
                experiences=[
                    dict(
                        attempt_id=ov["attempt_id"],
                        center_px=ov["center_px"],
                        pose=ov["pose"],
                        above_pose=ov["above_pose"],
                        base_pose=ov["base_pose"] or ov["pose"],
                        delta=ov["adjustment"],
                        reward=1.0,
                    )
                    for ov in approved_overrides
                ],
            ),
            unresolved=unresolved,
            attempts=attempts,
        )


def prefer_verified(result, center, points, scores):
    """Rank only known alternatives within the existing snap tolerance."""
    if not scores:
        return result
    evidence = defaultdict(lambda: [0., 0., 0])
    for x, y, grip, lift, hits, misses in scores:
        distance = math.dist((x, y), center)
        if distance <= MAX_OFFSET:
            weight = 1 / (1 + (distance / 4) ** 2)
            tally = evidence[tuple(json.loads(grip) + json.loads(lift))]
            tally[0] += weight * hits
            tally[1] += weight * misses
            if distance <= MAX_OFFSET / 2:
                tally[2] += hits
    base = tuple(result["pose"] + result["above_pose"])
    hits, misses, _ = evidence[base]
    correcting_miss = misses > 0 and hits <= misses
    # When no miss is known, only resolve rounding jitter in an untested
    # estimate using repeated successes very close to this registered center.
    if not correcting_miss and (hits or result["method"] == "nearest_snap" or len(result["samples"]) == 1):
        return result
    best = (hits + 1) / (hits + misses + 2)
    for p in sorted(points, key=lambda p: math.dist(p["center_px"], center)):
        if math.dist(p["center_px"], center) > MAX_OFFSET:
            break
        pair = tuple(p["pose"] + p["above_pose"])
        good, bad, local_hits = evidence[pair]
        if not correcting_miss and (local_hits < 2 or bad or math.dist(p["center_px"], center) > MAX_OFFSET / 2):
            continue
        if good <= bad or max(abs(a - b) for a, b in zip(base, pair)) > (2 if correcting_miss else 1):
            continue
        score = (good + 1) / (good + bad + 2)
        if score > best:
            best = score
            result = dict(pose=p["pose"], above_pose=p["above_pose"], samples=[p["id"]],
                          method="verified_history")
    return result


def _pose_valid(grip: list[int], lift: list[int]) -> bool:
    if len(grip) != 6 or len(lift) != 6:
        return False
    if not all(type(a) is int and 0 <= a <= 180 for a in (*grip, *lift)):
        return False
    if grip[4:] != [90, 96] or lift[4:] != [90, 96]:
        return False
    return grip[0] == lift[0] and grip != lift


def apply_review_adjustment(result, center, points, reviews):
    """RL-style self-correcting policy: exploit 'good' poses, generalize learned residuals, and explore ±1-2° on misses/needs_tune."""
    if not reviews:
        return result

    base_pose = list(result["pose"])
    base_above = list(result["above_pose"])
    base_pair = tuple(base_pose + base_above)

    grip_lo = [min(p["pose"][j] for p in points) for j in range(4)]
    grip_hi = [max(p["pose"][j] for p in points) for j in range(4)]
    lift_lo = [min(p["above_pose"][j] for p in points) for j in range(4)]
    lift_hi = [max(p["above_pose"][j] for p in points) for j in range(4)]

    def is_safe(cand_grip: list[int], cand_lift: list[int], *, explicit: bool) -> bool:
        if not _pose_valid(cand_grip, cand_lift):
            return False
        limit = 4 if explicit else 2
        if any(abs(cand_grip[j] - base_pose[j]) > limit or abs(cand_lift[j] - base_above[j]) > limit
               for j in range(4)):
            return False
        if explicit:
            return cand_grip[1] >= max(0, grip_lo[1] - 1) and cand_lift[1] >= max(0, lift_lo[1] - 1)
        # Automatic exploration never dips shoulder S1 below the lowest taught shoulder angle.
        if not (grip_lo[1] <= cand_grip[1] <= min(180, grip_hi[1] + 2)):
            return False
        if not (lift_lo[1] <= cand_lift[1] <= min(180, lift_hi[1] + 2)):
            return False
        for j in (0, 2, 3):
            if not (max(0, grip_lo[j] - 2) <= cand_grip[j] <= min(180, grip_hi[j] + 2)):
                return False
            if not (max(0, lift_lo[j] - 2) <= cand_lift[j] <= min(180, lift_hi[j] + 2)):
                return False
        return True

    local = [r for r in reviews if math.dist((r["x"], r["y"]), center) <= MAX_OFFSET]

    # local is ordered newest-first by COALESCE(reviewed_at, at).
    latest_rating: dict[tuple[int, ...], str] = {}
    latest_entry: dict[tuple[int, ...], dict] = {}
    rejected_pairs: set[tuple[int, ...]] = set()
    for r in local:
        pair = tuple(r["pose"] + r["above_pose"])
        if r["rating"]:
            if pair not in latest_rating:
                latest_rating[pair] = r["rating"]
                latest_entry[pair] = r
            if r["rating"] in ("needs_tune", "bad"):
                rejected_pairs.add(pair)
        elif r["feedback"] == -1:
            rejected_pairs.add(pair)

    # 1. Exploitation: prefer a local human-approved ('good') pose whose latest review here is still 'good'.
    approved_candidates = []
    for pair, rating in latest_rating.items():
        if rating != "good":
            continue
        grip, lift = list(pair[:6]), list(pair[6:])
        if not _pose_valid(grip, lift):
            continue
        if max(abs(a - b) for a, b in zip(pair[:4], base_pose[:4])) > 4:
            continue
        entry = latest_entry[pair]
        dist = math.dist((entry["x"], entry["y"]), center)
        # A successful nearby grasp can still push a cylinder when copied
        # across the belt. Keep a different pose within detection jitter.
        if (pair != base_pair and dist > 3) or superseded(entry, reviews):
            continue
        approved_candidates.append((-dist, entry["reviewed_at"] or entry["at"], pair, entry))

    if approved_candidates:
        approved_candidates.sort(reverse=True)
        _, _, best_pair, entry = approved_candidates[0]
        if best_pair == base_pair:
            return {**result, "review_status": "approved", "review_source": entry["id"]}
        grip, lift = list(best_pair[:6]), list(best_pair[6:])
        return dict(
            pose=grip,
            above_pose=lift,
            samples=result["samples"],
            method="human_approved",
            base_pose=base_pose,
            base_above_pose=base_above,
            adjustment=[grip[j] - base_pose[j] for j in range(4)],
            review_status="approved",
            review_source=entry["id"],
        )

    # 2. Generalization: apply learned Gaussian-weighted RL residual from nearby human-approved ('good') corrections.
    active = result
    if result.get("method") != "verified_history":
        regional = [r for r in reviews if r["rating"] == "good" and math.dist((r["x"], r["y"]), center) <= RL_KERNEL_RADIUS]
        if regional:
            weighted_sum = [0.0, 0.0, 0.0, 0.0]
            weight_total = 0.0
            has_nonzero = False
            sources = []
            seen_exp = set()
            for r in regional:
                pair = tuple(r["pose"] + r["above_pose"])
                # Copying a nearby approved pair is not a measured angle correction.
                if r.get("method") in {"human_approved", "visual_corrected"} or superseded(r, reviews):
                    continue
                exp_key = (r["x"], r["y"], pair)
                if exp_key in seen_exp:
                    continue
                seen_exp.add(exp_key)
                r_base = r["base_pose"] or r["pose"]
                r_delta = [r["pose"][j] - r_base[j] for j in range(4)]
                if any(r_delta):
                    has_nonzero = True
                dist = math.dist((r["x"], r["y"]), center)
                w = math.exp(-(dist * dist) / (2.0 * RL_KERNEL_SIGMA * RL_KERNEL_SIGMA))
                for j in range(4):
                    weighted_sum[j] += w * r_delta[j]
                weight_total += w
                sources.append(r["id"])
            if has_nonzero and weight_total > 0:
                rl_delta = [
                    max(-2, min(2, round(weighted_sum[j] / (weight_total + RL_KERNEL_REG))))
                    for j in range(4)
                ]
                if any(rl_delta):
                    cand_grip = [base_pose[j] + rl_delta[j] for j in range(4)] + [90, 96]
                    cand_lift = [base_above[j] + rl_delta[j] for j in range(4)] + [90, 96]
                    if tuple(cand_grip + cand_lift) not in rejected_pairs and is_safe(cand_grip, cand_lift, explicit=False):
                        active = dict(
                            pose=cand_grip,
                            above_pose=cand_lift,
                            samples=result["samples"],
                            method="rl_policy",
                            base_pose=base_pose,
                            base_above_pose=base_above,
                            adjustment=rl_delta,
                            review_source=sources[0],
                        )

    if not local:
        return active

    # 3. Exploration: if local human feedback ('needs_tune'/'bad') or an automatic miss invalidated the active pose,
    #    automatically explore a safe untried ±1-2° correction instead of repeating the failed/imperfect interpolation.
    active_pair = tuple(active["pose"] + active["above_pose"])
    human_triggers = []
    miss_triggers = []
    for r in local:
        r_pair = tuple(r["pose"] + r["above_pose"])
        if r["rating"] in ("needs_tune", "bad"):
            if r_pair == active_pair or r_pair == base_pair:
                human_triggers.append(r)
            elif active.get("method") != "verified_history":
                if r["base_pose"] == base_pose and (r["base_above_pose"] is None or r["base_above_pose"] == base_above):
                    human_triggers.append(r)
                elif r["delta"] and max(abs(r["pose"][j] - base_pose[j]) for j in range(4)) <= 1:
                    human_triggers.append(r)
        elif r["feedback"] == -1 and r_pair == active_pair and active.get("method") != "verified_history":
            miss_triggers.append(r)

    if not human_triggers and not miss_triggers:
        return active

    # If the RL policy already moved us onto an untried, non-rejected pose after a non-guided needs_tune, keep it.
    if active.get("method") == "rl_policy" and active_pair not in rejected_pairs:
        if not (human_triggers and human_triggers[0]["delta"]):
            return active

    trigger = human_triggers[0] if human_triggers else miss_triggers[0]
    tuned_method = "review_tuned" if human_triggers else "miss_tuned"

    # 3a. If the operator gave an explicit ±1-2° hint on the reviewed attempt, try it first.
    if trigger["delta"]:
        delta = trigger["delta"]
        cand_grip = [trigger["pose"][j] + delta[j] for j in range(4)] + [90, 96]
        cand_lift = [trigger["above_pose"][j] + delta[j] for j in range(4)] + [90, 96]
        pair = tuple(cand_grip + cand_lift)
        if pair not in rejected_pairs and is_safe(cand_grip, cand_lift, explicit=True):
            return dict(
                pose=cand_grip,
                above_pose=cand_lift,
                samples=result["samples"],
                method=tuned_method,
                base_pose=base_pose,
                base_above_pose=base_above,
                adjustment=[cand_grip[j] - base_pose[j] for j in range(4)],
                review_delta=list(delta),
                review_source=trigger["id"],
            )

    # 3b. Automatic safe ±1-2° exploration around the base interpolated pose.
    for delta in AUTO_TUNE_DELTAS:
        cand_grip = [base_pose[j] + delta[j] for j in range(4)] + [90, 96]
        cand_lift = [base_above[j] + delta[j] for j in range(4)] + [90, 96]
        pair = tuple(cand_grip + cand_lift)
        if pair in rejected_pairs:
            continue
        if is_safe(cand_grip, cand_lift, explicit=False):
            return dict(
                pose=cand_grip,
                above_pose=cand_lift,
                samples=result["samples"],
                method=tuned_method,
                base_pose=base_pose,
                base_above_pose=base_above,
                adjustment=list(delta),
                review_source=trigger["id"],
            )

    return {**active, "review_status": "exhausted", "review_source": trigger["id"]}
