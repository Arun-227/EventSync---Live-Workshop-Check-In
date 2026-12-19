"""Idempotent synthetic seed data for EventSync - Live Workshop Check-In."""

from __future__ import annotations

import os
from datetime import timedelta

from werkzeug.security import generate_password_hash

from app.db import create_connection, init_db, utc_iso, utc_now, write_audit

SYNTHETIC_PARTICIPANTS = [
    ("Aarav N.", "2026-A"),
    ("Bhavna S.", "2026-A"),
    ("Charan K.", "2026-B"),
    ("Divya M.", "2026-B"),
    ("Eshwar P.", "2026-C"),
    ("Farhan A.", "2026-A"),
    ("Gayathri R.", "2026-AI"),
    ("Harish V.", "2026-B"),
    ("Ishita D.", "2026-AI"),
    ("Jagan T.", "2026-C"),
    ("Keerthana L.", "2026-A"),
    ("Lokesh B.", "2026-B"),
    ("Meera J.", "2026-AI"),
    ("Nikhil G.", "2026-C"),
    ("Oviya K.", "2026-A"),
    ("Pranav S.", "2026-B"),
    ("Qadir H.", "2026-C"),
    ("Ramya V.", "2026-AI"),
    ("Sanjay R.", "2026-A"),
    ("Tanvi M.", "2026-B"),
    ("Uday C.", "2026-C"),
    ("Varsha P.", "2026-AI"),
    ("Wasim F.", "2026-A"),
    ("Yamini N.", "2026-B"),
    ("Zoya K.", "2026-AI"),
    ("Aditi S.", "2026-A"),
    ("Bala K.", "2026-B"),
    ("Chitra R.", "2026-C"),
    ("Deepak M.", "2026-A"),
    ("Elango T.", "2026-B"),
    ("Fathima Z.", "2026-AI"),
    ("Gokul V.", "2026-C"),
    ("Hema L.", "2026-A"),
    ("Imran S.", "2026-B"),
    ("Janani P.", "2026-AI"),
    ("Kavin D.", "2026-C"),
    ("Lavanya G.", "2026-A"),
    ("Manoj R.", "2026-B"),
    ("Nandhini K.", "2026-AI"),
    ("Prakash B.", "2026-C"),
]


def seed_database(db_path: str, *, force_if_empty: bool = True) -> bool:
    """Populate realistic synthetic EventSync records (>35 filled slots) if DB is empty."""
    init_db(db_path)
    conn = create_connection(db_path)
    try:
        count = conn.execute("SELECT COUNT(*) AS cnt FROM users").fetchone()["cnt"]
        if force_if_empty and count > 0:
            return False

        demo_password = os.environ.get("EVENTSYNC_DEMO_PASSWORD", "SyncDemo@2026")
        pw_hash = generate_password_hash(demo_password)
        now = utc_now()
        now_str = utc_iso(now)

        conn.execute("BEGIN IMMEDIATE;")

        # 1. Users — Arun sits at the top position as Lead Event Organizer
        users = [
            ("USR-ORG-01", "arun", "Arun · Lead Event Organizer", "organizer", "CSE", "2026"),
            ("USR-VOL-01", "kiosk_a", "Priya V. · Gate Kiosk-A", "volunteer", "IT", "2026"),
            ("USR-VOL-02", "kiosk_b", "Karthik R. · Gate Kiosk-B", "volunteer", "ECE", "2026"),
            ("USR-PAR-01", "maya_p", "Maya S.", "participant", "CSE", "2026-A"),
            ("USR-PAR-02", "rohan_p", "Rohan K.", "participant", "AI&DS", "2026-B"),
        ]
        for uid, uname, dname, role, dept, batch in users:
            conn.execute(
                """
                INSERT INTO users (id, username, display_name, role, department, batch, password_hash, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (uid, uname, dname, role, dept, batch, pw_hash, now_str),
            )

        # 2. Event chaired by Arun
        conn.execute(
            """
            INSERT INTO events (id, title, venue, organizer_id, status, created_at)
            VALUES (?, ?, ?, ?, 'active', ?)
            """,
            (
                "EVT-2026-01",
                "EventSync - Live Workshop Check-In · Cybernaut Tech Summit",
                "Innovation Block · Labs A/B/C/D",
                "USR-ORG-01",
                now_str,
            ),
        )

        # 3. Workshop Sessions + Capacities (41 filled slots out of 90 total seats)
        sessions = [
            ("SES-001", "Flask Concurrency & Atomic SQLite", "Lab A-102", "Arun (Chief Mentor)", "live", 25, 120),
            ("SES-002", "Zero-Trust RBAC & CSRF Hardening", "Hall B-204", "Dr. Kavya M.", "live", 26, 90),
            ("SES-003", "Real-Time SSE Telemetry Pipelines", "Studio C-301", "Prof. Vikram N.", "scheduled", 15, 120),
            ("SES-004", "Applied Token Security & Audit Lab", "Lab D-105", "Arun (Chief Mentor)", "live", 24, 120),
        ]
        for sid, title, room, inst, status, max_seats, ttl in sessions:
            conn.execute(
                """
                INSERT INTO workshop_sessions (
                    id, event_id, title, room, instructor,
                    starts_at, ends_at, status, token_ttl_seconds, created_at
                ) VALUES (?, 'EVT-2026-01', ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (sid, title, room, inst, now_str, utc_iso(now + timedelta(hours=3)), status, ttl, now_str),
            )
            conn.execute(
                "INSERT INTO capacities (session_id, max_seats, checked_in_count, updated_at) VALUES (?, ?, 0, ?)",
                (sid, max_seats, now_str),
            )

        # 4. Core Anchor Codes (preserved for predictable demos & automated checks)
        t_minus_5m = utc_iso(now - timedelta(minutes=5))
        t_plus_10m = utc_iso(now + timedelta(minutes=10))
        t_expired_20s = utc_iso(now - timedelta(seconds=20))

        core_codes = [
            ("PCD-0001", "SES-001", "USR-PAR-01", "STU-26-101", "Maya S.", "2026-A", "SYNC-M101-A1", "checked_in", t_minus_5m, t_plus_10m),
            ("PCD-0002", "SES-001", "USR-PAR-02", "STU-26-102", "Rohan K.", "2026-B", "SYNC-R102-B2", "active", now_str, t_plus_10m),
            ("PCD-0003", "SES-002", None, "STU-26-103", "Ananya T.", "2026-A", "SYNC-A103-C3", "active", now_str, t_plus_10m),
            ("PCD-0004", "SES-001", None, "STU-26-104", "Dev P.", "2026-C", "SYNC-EXP20-D4", "active", t_minus_5m, t_expired_20s),
        ]
        for cid, sid, puid, sref, alias, batch, tcode, status, iat, eat in core_codes:
            conn.execute(
                """
                INSERT INTO participant_codes (
                    id, session_id, participant_user_id, student_ref,
                    display_alias, batch, token_code, status, issued_at, expires_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (cid, sid, puid, sref, alias, batch, tcode, status, iat, eat),
            )

        conn.execute(
            """
            INSERT INTO checkins (
                id, session_id, participant_code_id, student_ref,
                checked_in_by, kiosk_id, idempotency_key, checked_in_at
            ) VALUES ('CHK-0001', 'SES-001', 'PCD-0001', 'STU-26-101', 'USR-VOL-01', 'KIOSK-A', 'seed-chk-0001', ?)
            """,
            (t_minus_5m,),
        )

        # 5. Bulk Fill 40 Additional Slots across SES-002 (22 seats) and SES-004 (18 seats) -> Total 41 Filled Slots!
        kiosk_cycle = [
            ("USR-VOL-01", "KIOSK-A"),
            ("USR-VOL-02", "KIOSK-B"),
            ("USR-ORG-01", "KIOSK-ARUN"),
        ]
        ses_counts = {"SES-001": 1, "SES-002": 0, "SES-003": 0, "SES-004": 0}

        for idx, (alias, batch) in enumerate(SYNTHETIC_PARTICIPANTS, start=1):
            pcd_num = idx + 4
            chk_num = idx + 1
            code_id = f"PCD-{pcd_num:04d}"
            chk_id = f"CHK-{chk_num:04d}"
            student_ref = f"STU-26-{104 + idx}"
            token_code = f"SYNC-{200 + idx:03d}X-W{idx % 10}"
            session_id = "SES-002" if idx <= 22 else "SES-004"
            checker_id, kiosk_id = kiosk_cycle[idx % len(kiosk_cycle)]
            ts_check = utc_iso(now - timedelta(minutes=45 - idx))
            ts_issue = utc_iso(now - timedelta(minutes=46 - idx))
            ts_exp = utc_iso(now - timedelta(minutes=43 - idx))

            conn.execute(
                """
                INSERT INTO participant_codes (
                    id, session_id, participant_user_id, student_ref,
                    display_alias, batch, token_code, status, issued_at, expires_at
                ) VALUES (?, ?, NULL, ?, ?, ?, ?, 'checked_in', ?, ?)
                """,
                (code_id, session_id, student_ref, alias, batch, token_code, ts_issue, ts_exp),
            )
            conn.execute(
                """
                INSERT INTO checkins (
                    id, session_id, participant_code_id, student_ref,
                    checked_in_by, kiosk_id, idempotency_key, checked_in_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (chk_id, session_id, code_id, student_ref, checker_id, kiosk_id, f"seed-chk-{chk_num:04d}", ts_check),
            )
            ses_counts[session_id] += 1

        # Add 2 extra active tokens in SES-004 for live scanning
        for extra_i, (alias, batch, tcode) in enumerate(
            [("Asha V.", "2026-A", "SYNC-LIVE-E5"), ("Varun T.", "2026-B", "SYNC-LIVE-F6")],
            start=45,
        ):
            conn.execute(
                """
                INSERT INTO participant_codes (
                    id, session_id, participant_user_id, student_ref,
                    display_alias, batch, token_code, status, issued_at, expires_at
                ) VALUES (?, 'SES-004', NULL, ?, ?, ?, ?, 'active', ?, ?)
                """,
                (f"PCD-{extra_i:04d}", f"STU-26-{150 + extra_i}", alias, batch, tcode, now_str, t_plus_10m),
            )

        # Reconcile capacities table
        for sid, cnt in ses_counts.items():
            conn.execute(
                "UPDATE capacities SET checked_in_count = ?, updated_at = ? WHERE session_id = ?",
                (cnt, now_str, sid),
            )

        # 6. Audit Entries
        write_audit(
            conn,
            actor_id="USR-ORG-01",
            actor_name="Arun · Lead Event Organizer",
            actor_role="organizer",
            action="EVENT_INITIALIZED",
            entity_type="event",
            entity_id="EVT-2026-01",
            old_state={"sessions": 0},
            new_state={"sessions": 4, "lead_organizer": "Arun", "filled_slots": sum(ses_counts.values())},
            result="SUCCESS",
            detail="Arun initialized EventSync workshop schedule with 41 verified attendance slots.",
            created_at=utc_iso(now - timedelta(minutes=50)),
        )
        write_audit(
            conn,
            actor_id="USR-VOL-01",
            actor_name="Priya V. · Gate Kiosk-A",
            actor_role="volunteer",
            action="CHECKIN_ACCEPTED",
            entity_type="checkin",
            entity_id="CHK-0001",
            old_state={"code_status": "active", "checked_in_count": 0},
            new_state={"code_status": "checked_in", "checked_in_count": 1, "kiosk_id": "KIOSK-A"},
            result="SUCCESS",
            detail="Checked in STU-26-101 (Maya S.) at KIOSK-A [1/25].",
            created_at=t_minus_5m,
        )
        write_audit(
            conn,
            actor_id="USR-VOL-02",
            actor_name="Karthik R. · Gate Kiosk-B",
            actor_role="volunteer",
            action="CHECKIN_ACCEPTED",
            entity_type="checkin",
            entity_id="CHK-0041",
            old_state={"code_status": "active", "checked_in_count": 17},
            new_state={"code_status": "checked_in", "checked_in_count": 18, "kiosk_id": "KIOSK-B"},
            result="SUCCESS",
            detail="Checked in STU-26-144 (Prakash B.) at KIOSK-B [18/24].",
            created_at=utc_iso(now - timedelta(minutes=2)),
        )

        conn.execute("COMMIT;")
        return True
    finally:
        conn.close()


if __name__ == "__main__":
    from dotenv import load_dotenv

    load_dotenv()
    target_db = os.environ.get("DATABASE_PATH", os.path.join("instance", "eventsync.db"))
    created = seed_database(target_db)
    print(f"Seeded EventSync database at {target_db}: {'created' if created else 'already populated'}")
