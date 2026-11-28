"""Equipment review state machine. Every irreversible local transition is transactional."""

import hashlib
import io
import json
import os
import re
import sqlite3
import uuid
from contextlib import closing, contextmanager
from pathlib import Path

from PIL import Image, ImageOps

MAX_UPLOAD = 2 * 1024 * 1024
MAX_PIXELS = 4_000_000
SCHEMA = """
CREATE TABLE IF NOT EXISTS cases (
  id TEXT PRIMARY KEY, request_key TEXT NOT NULL UNIQUE, payload_sha TEXT NOT NULL,
  equipment TEXT NOT NULL, notes TEXT NOT NULL, consent INTEGER NOT NULL CHECK (consent=1),
  image BLOB NOT NULL, image_sha TEXT NOT NULL, upload_sha TEXT NOT NULL,
  width INTEGER NOT NULL, height INTEGER NOT NULL,
  status TEXT NOT NULL CHECK (status IN ('received','review','approved','quarantined')),
  current_revision INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS revisions (
  case_id TEXT NOT NULL REFERENCES cases(id), number INTEGER NOT NULL, report TEXT NOT NULL,
  PRIMARY KEY (case_id, number)
);
CREATE TABLE IF NOT EXISTS approvals (
  case_id TEXT NOT NULL, revision INTEGER NOT NULL, reviewer TEXT NOT NULL,
  revoked INTEGER NOT NULL DEFAULT 0 CHECK (revoked IN (0,1)), pdf BLOB NOT NULL, pdf_sha TEXT NOT NULL,
  PRIMARY KEY (case_id, revision), FOREIGN KEY (case_id, revision) REFERENCES revisions(case_id, number)
);
CREATE TABLE IF NOT EXISTS receipts (
  case_id TEXT NOT NULL, revision INTEGER NOT NULL, id TEXT NOT NULL UNIQUE,
  status TEXT NOT NULL CHECK (status IN ('delivered','sending','uncertain')),
  PRIMARY KEY (case_id, revision), FOREIGN KEY (case_id, revision) REFERENCES approvals(case_id, revision)
);
CREATE TABLE IF NOT EXISTS installation (id TEXT NOT NULL UNIQUE);
"""


class Problem(ValueError):
    def __init__(self, message, status=400):
        super().__init__(message)
        self.status = status


def digest(data):
    return hashlib.sha256(data).hexdigest()


def field(value, label, maximum, lines=1):
    value = value.replace("\r\n", "\n").replace("\r", "\n").strip()
    if not 1 <= len(value) <= maximum or len(value.splitlines()) > lines or any(not (32 <= ord(c) <= 126 or c == "\n") for c in value):
        raise Problem(f"Enter {label} using up to {maximum} ASCII characters and {lines} line(s).")
    return value


def normalize_image(data):
    if not data or len(data) > MAX_UPLOAD:
        raise Problem("Choose a JPEG or PNG image of up to 2 MiB.", 413 if data else 400)
    try:
        with Image.open(io.BytesIO(data), formats=("JPEG", "PNG")) as image:
            if image.width * image.height > MAX_PIXELS or getattr(image, "n_frames", 1) != 1:
                raise Problem("Choose a still image of up to 4 megapixels.")
            image.load()
            pixels = ImageOps.exif_transpose(image).convert("RGB")
            result = io.BytesIO()
            pixels.save(result, "JPEG", quality=90, optimize=True)
            return result.getvalue(), pixels.size
    except (OSError, SyntaxError, Image.DecompressionBombError) as exc:
        raise Problem("The upload is not a readable JPEG or PNG.") from exc


def report_pdf(case, revision, report):
    """Build a PDF with the canonical JPEG's exact bytes and a searchable report."""
    from textwrap import wrap

    def literal(value):
        return value.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")

    width, height = case["width"], case["height"]
    lines = [f"Equipment review  |  Revision {revision}", f"Case {case['id']}", ""]
    for line in report.splitlines():
        lines.extend(wrap(line, 83) or [""])
    scale = min(500 / width, 265 / height, (680 - 13 * len(lines)) / height)
    content = ("BT /F1 10 Tf 13 TL 50 750 Td " +
               " ".join(f"({literal(line)}) Tj T*" for line in lines) +
               f" ET\nq {width * scale:.3f} 0 0 {height * scale:.3f} 50 55 cm /Photo Do Q\n").encode("ascii")

    def stream(data, options=b""):
        return b"<< /Length " + str(len(data)).encode() + b" " + options + b" >>\nstream\n" + data + b"\nendstream"

    image_options = (f"/Type /XObject /Subtype /Image /Width {width} /Height {height} "
                     "/ColorSpace /DeviceRGB /BitsPerComponent 8 /Filter /DCTDecode").encode()
    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        (b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Contents 4 0 R "
         b"/Resources << /Font << /F1 5 0 R >> /XObject << /Photo 6 0 R >> >> >>"),
        stream(content),
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Courier >>",
        stream(case["image"], image_options),
    ]
    result = bytearray(b"%PDF-1.4\n%\xe2\xe3\xcf\xd3\n")
    offsets = [0]
    for number, obj in enumerate(objects, 1):
        offsets.append(len(result))
        result.extend(f"{number} 0 obj\n".encode() + obj + b"\nendobj\n")
    xref = len(result)
    result.extend(f"xref\n0 {len(offsets)}\n0000000000 65535 f \n".encode())
    for offset in offsets[1:]:
        result.extend(f"{offset:010d} 00000 n \n".encode())
    result.extend(f"trailer\n<< /Size {len(offsets)} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n".encode())
    return bytes(result)


class Store:
    def __init__(self, directory, *, create=True):
        directory = Path(directory)
        if create:
            directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        if directory.is_symlink() or not directory.is_dir() or directory.stat().st_mode & 0o077:
            raise ValueError("Choose a private installation data directory.")
        self.path = directory / "cases.sqlite3"
        try:
            if not create:
                raise FileExistsError
            descriptor = os.open(self.path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            os.close(descriptor)
        except FileExistsError:
            if self.path.is_symlink() or not self.path.is_file() or self.path.stat().st_mode & 0o077:
                raise ValueError("The installation database must be a private regular file.")
        with self.transaction(write=create) as db:
            if create:
                for statement in SCHEMA.strip().split(";"):
                    if statement.strip():
                        db.execute(statement)
            row = db.execute("SELECT id FROM installation").fetchone()
            self.identity = row["id"] if row else uuid.uuid4().hex
            if row is None:
                if not create:
                    raise ValueError("The installation identifier is missing.")
                db.execute("INSERT INTO installation VALUES (?)", (self.identity,))

    @contextmanager
    def transaction(self, *, write=True):
        db = sqlite3.connect(self.path, timeout=10)
        db.row_factory = sqlite3.Row
        try:
            db.execute("PRAGMA foreign_keys = ON")
            db.execute("BEGIN IMMEDIATE" if write else "BEGIN")
            yield db
            db.commit()
        except BaseException:
            db.rollback()
            raise
        finally:
            db.close()

    def receive(self, key, equipment, notes, consent, image):
        if not re.fullmatch(r"[a-zA-Z0-9_-]{16,100}", key):
            raise Problem("A valid request key is required.")
        if consent != "yes":
            raise Problem("Confirm that this is a synthetic submission before continuing.")
        equipment = field(equipment, "an equipment name", 70)
        notes = field(notes, "review notes", 500, lines=8)
        photo, (width, height) = normalize_image(image)
        upload_sha = digest(image)
        fingerprint = digest(json.dumps([equipment, notes, consent, upload_sha]).encode())
        with self.transaction() as db:
            previous = db.execute("SELECT id, payload_sha FROM cases WHERE request_key=?", (key,)).fetchone()
            if previous:
                if previous["payload_sha"] != fingerprint:
                    raise Problem("This request key was already used with different information.", 409)
                return previous["id"], False
            ident = uuid.uuid4().hex
            db.execute(
                """INSERT INTO cases (id, request_key, payload_sha, equipment, notes, consent, image,
                   image_sha, upload_sha, width, height, status) VALUES (?, ?, ?, ?, ?, 1, ?, ?, ?, ?, ?, 'received')""",
                (ident, key, fingerprint, equipment, notes, photo, digest(photo), upload_sha, width, height),
            )
            return ident, True

    @staticmethod
    def _case(db, ident):
        columns = "id,equipment,notes,image,image_sha,upload_sha,width,height,status,current_revision"
        case = db.execute(f"SELECT {columns} FROM cases WHERE id=?", (ident,)).fetchone()
        if case is None:
            raise Problem("Case not found.", 404)
        return case

    @staticmethod
    def _check_image(db, case):
        if case["status"] == "quarantined":
            return False
        if digest(case["image"]) != case["image_sha"]:
            db.execute("UPDATE cases SET status='quarantined' WHERE id=?", (case["id"],))
            db.execute("UPDATE approvals SET revoked=1 WHERE case_id=?", (case["id"],))
            return False
        return True

    def process(self, ident):
        with self.transaction() as db:
            case = self._case(db, ident)
            if not self._check_image(db, case) or case["status"] != "received":
                return
            report = (f"Equipment: {case['equipment']}\nCompleteness: equipment, notes, synthetic consent, edited image.\n"
                      f"Edited image: {case['width']} x {case['height']} pixels\n"
                      f"Stored image SHA-256: {case['image_sha']}\n\nReview notes\n{case['notes']}")
            db.execute("INSERT INTO revisions VALUES (?, 1, ?)", (ident, report))
            db.execute("UPDATE cases SET status='review', current_revision=1 WHERE id=?", (ident,))

    def recover(self):
        with self.transaction() as db:
            db.execute("UPDATE receipts SET status='uncertain' WHERE status='sending'")
            pending = [row["id"] for row in db.execute("SELECT id FROM cases WHERE status='received'")]
        for ident in pending:
            self.process(ident)

    def list_cases(self):
        with self.transaction(write=False) as db:
            return list(db.execute("SELECT id,equipment,status,current_revision FROM cases ORDER BY rowid DESC LIMIT 100"))

    def details(self, ident):
        with self.transaction() as db:
            case = self._case(db, ident)
            self._check_image(db, case)
            revisions = list(db.execute("SELECT number,report FROM revisions WHERE case_id=? ORDER BY number DESC", (ident,)))
            history = list(db.execute(
                """SELECT a.revision,a.reviewer,a.revoked,a.pdf_sha,r.id,r.status FROM approvals a
                   JOIN receipts r USING (case_id,revision) WHERE a.case_id=? ORDER BY a.revision DESC""", (ident,),
            ))
            return self._case(db, ident), revisions, history

    def _transition(self, db, ident, expected):
        case = self._case(db, ident)
        if not self._check_image(db, case):
            return None
        if case["status"] not in {"review", "approved"} or case["current_revision"] != expected:
            raise Problem("The case has changed. Reload it before taking this action.", 409)
        return case

    def revise(self, ident, expected, text):
        text = field(text, "a report", 1500, lines=12)
        with self.transaction() as db:
            if self._transition(db, ident, expected) is not None:
                db.execute("UPDATE approvals SET revoked=1 WHERE case_id=?", (ident,))
                db.execute("INSERT INTO revisions VALUES (?, ?, ?)", (ident, expected + 1, text))
                db.execute("UPDATE cases SET status='review', current_revision=? WHERE id=?", (expected + 1, ident))
                return
        raise Problem("This case is quarantined.", 409)

    def approve(self, ident, expected):
        with self.transaction() as db:
            case = self._transition(db, ident, expected)
            if case is not None:
                if case["status"] == "approved":
                    return
                text = db.execute("SELECT report FROM revisions WHERE case_id=? AND number=?", (ident, expected)).fetchone()["report"]
                pdf = report_pdf(case, expected, text)
                db.execute("INSERT INTO approvals VALUES (?, ?, ?, 0, ?, ?)",
                           (ident, expected, f"reviewer-{self.identity}", pdf, digest(pdf)))
                # The test sink is the receipt row itself, with the same commit as approval.
                db.execute("INSERT INTO receipts VALUES (?, ?, ?, 'delivered')",
                           (ident, expected, f"test-{ident}-{expected}"))
                db.execute("UPDATE cases SET status='approved' WHERE id=?", (ident,))
                return
        raise Problem("This case is quarantined.", 409)

    def download(self, ident, kind):
        with self.transaction() as db:
            case = self._case(db, ident)
            if self._check_image(db, case):
                if kind == "image":
                    return case["image"], case["image_sha"]
                if case["status"] == "approved":
                    approval = db.execute(
                        "SELECT pdf,pdf_sha FROM approvals WHERE case_id=? AND revision=? AND revoked=0",
                        (ident, case["current_revision"]),
                    ).fetchone()
                    if approval and digest(approval["pdf"]) == approval["pdf_sha"]:
                        return approval["pdf"], approval["pdf_sha"]
                    db.execute("UPDATE cases SET status='quarantined' WHERE id=?", (ident,))
                    db.execute("UPDATE approvals SET revoked=1 WHERE case_id=?", (ident,))
        raise Problem("Artifact unavailable.", 404)

    def snapshot(self, target):
        target = Path(target)
        fd = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        os.close(fd)
        with closing(sqlite3.connect(self.path)) as source, closing(sqlite3.connect(target)) as output:
            source.backup(output)
            if output.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
                raise ValueError("Backup failed SQLite integrity verification.")
        with target.open("rb") as backup:
            os.fsync(backup.fileno())

    def verify(self):
        with self.transaction(write=False) as db:
            if db.execute("PRAGMA integrity_check").fetchone()[0] != "ok" or db.execute("PRAGMA foreign_key_check").fetchone():
                raise ValueError("Database integrity verification failed.")
            images = {row["id"]: digest(row["image"]) for row in db.execute("SELECT id,image,image_sha FROM cases")
                      if digest(row["image"]) == row["image_sha"]}
            pdfs = {f"{row['case_id']}/{row['revision']}": digest(row["pdf"])
                    for row in db.execute("SELECT * FROM approvals") if digest(row["pdf"]) == row["pdf_sha"]}
            if len(images) != db.execute("SELECT count(*) FROM cases").fetchone()[0] or len(pdfs) != db.execute("SELECT count(*) FROM approvals").fetchone()[0]:
                raise ValueError("Stored artifact checksum mismatch.")
            return {"installation": self.identity, "images": images, "pdfs": pdfs}
