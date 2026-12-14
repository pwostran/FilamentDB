"""SQLite storage for FilamentDB."""
import hashlib
import hmac
import os
import secrets
import sqlite3
from contextlib import contextmanager

DB_PATH = os.environ.get("FILAMENTDB_DB", "/var/lib/filamentdb/filamentdb.sqlite3")

# Measurement columns, as measured on the calibration cube: 4 sides x bottom/middle/top
SIDES = (1, 2, 3, 4)
LEVELS = ("bottom", "middle", "top")
MEAS_COLS = [f"s{s}_{lv}" for s in SIDES for lv in LEVELS]
P2_COLS = [f"p2_{c}" for c in MEAS_COLS]     # optional second pass, same layout

# Columns added after the first release: (name, type). init_db adds any that are missing.
EXTRA_COLS = [(c, "REAL") for c in P2_COLS] + [
    ("flow_pass1", "REAL"),        # flow from pass 1 (flow_ratio = final flow)
    ("p2_print_flow", "REAL"),     # flow the pass-2 cube was printed at
    ("p2_avg_wall", "REAL"),
    ("max_volumetric_speed", "REAL"),   # mm³/s
    ("retraction_length", "REAL"),      # mm
    ("retraction_speed", "REAL"),       # mm/s
    ("flow_raw", "REAL"),              # final flow before the wall-offset correction
    ("wall_offset", "REAL"),           # mm used for the correction (NULL = none applied)
    ("verified", "INTEGER NOT NULL DEFAULT 0"),  # flow confirmed with a test print
]

DEFAULT_WALL_OFFSET = 0.005   # mm: calipers read walls a few microns wide (layer wobble)

SCHEMA = f"""
PRAGMA foreign_keys = ON;

CREATE TABLE IF NOT EXISTS users (
    id            INTEGER PRIMARY KEY,
    username      TEXT NOT NULL UNIQUE COLLATE NOCASE,
    password_hash TEXT NOT NULL,
    is_admin      INTEGER NOT NULL DEFAULT 0,
    view_only     INTEGER NOT NULL DEFAULT 0,   -- can look, can't change anything
    active        INTEGER NOT NULL DEFAULT 1,
    created_at    TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS printer_models (
    id    INTEGER PRIMARY KEY,
    name  TEXT NOT NULL UNIQUE COLLATE NOCASE,
    notes TEXT
);

CREATE TABLE IF NOT EXISTS nozzles (
    id          INTEGER PRIMARY KEY,
    diameter_mm REAL NOT NULL,
    material    TEXT NOT NULL,
    notes       TEXT,
    UNIQUE (diameter_mm, material)
);

-- A product line, e.g. brand "Sunlu", material "PLA", subtypes Plus + Silk.
-- name is the display label built from material + subtypes ("PLA Plus Silk").
CREATE TABLE IF NOT EXISTS product_lines (
    id                       INTEGER PRIMARY KEY,
    brand                    TEXT NOT NULL,
    name                     TEXT NOT NULL,
    material                 TEXT,
    default_nozzle_temp      REAL,
    default_pressure_advance REAL,
    notes                    TEXT,
    UNIQUE (brand, name)
);

CREATE TABLE IF NOT EXISTS filaments (
    id              INTEGER PRIMARY KEY,
    product_line_id INTEGER NOT NULL REFERENCES product_lines(id) ON DELETE CASCADE,
    color           TEXT NOT NULL,
    color_hex       TEXT,
    color_hex2      TEXT,                -- dual color
    color_hex3      TEXT,                -- tri color
    transparent     INTEGER NOT NULL DEFAULT 0,
    notes           TEXT,
    archived        INTEGER NOT NULL DEFAULT 0,
    created_at      TEXT NOT NULL DEFAULT (datetime('now')),
    UNIQUE (product_line_id, color)
);

-- Subtypes are tags: a line can be Matte + High Speed
CREATE TABLE IF NOT EXISTS subtypes (
    id         INTEGER PRIMARY KEY,
    name       TEXT NOT NULL UNIQUE COLLATE NOCASE,
    sort_order INTEGER NOT NULL DEFAULT 100
);
CREATE TABLE IF NOT EXISTS line_subtypes (
    line_id    INTEGER NOT NULL REFERENCES product_lines(id) ON DELETE CASCADE,
    subtype_id INTEGER NOT NULL REFERENCES subtypes(id) ON DELETE CASCADE,
    PRIMARY KEY (line_id, subtype_id)
);

-- Every calibration run is a new row; nothing is overwritten, so history is kept.
CREATE TABLE IF NOT EXISTS calibrations (
    id                INTEGER PRIMARY KEY,
    filament_id       INTEGER NOT NULL REFERENCES filaments(id) ON DELETE CASCADE,
    printer_model_id  INTEGER NOT NULL REFERENCES printer_models(id),
    nozzle_id         INTEGER NOT NULL REFERENCES nozzles(id),
    calibrated_on     TEXT,              -- YYYY-MM-DD (NULL = unknown)
    target_line_width REAL NOT NULL DEFAULT 0.48,
    {", ".join(f"{c} REAL" for c in MEAS_COLS)},
    avg_wall          REAL,
    flow_ratio        REAL,              -- final flow (pass 2 if done, else pass 1)
    pressure_advance  REAL,
    nozzle_temp       REAL,
    notes             TEXT,
    created_by        INTEGER REFERENCES users(id),
    created_at        TEXT NOT NULL DEFAULT (datetime('now'))
);
CREATE INDEX IF NOT EXISTS ix_cal_filament ON calibrations (filament_id, calibrated_on);
"""


def connect():
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA journal_mode = WAL")
    return conn


@contextmanager
def get_db():
    conn = connect()
    try:
        yield conn
        conn.commit()
    finally:
        conn.close()


def init_db():
    os.makedirs(os.path.dirname(DB_PATH) or ".", exist_ok=True)
    with get_db() as db:
        db.executescript(SCHEMA)
        have = {r["name"] for r in db.execute("PRAGMA table_info(calibrations)")}
        for col, typ in EXTRA_COLS:
            if col not in have:
                db.execute(f"ALTER TABLE calibrations ADD COLUMN {col} {typ}")
        db.execute("CREATE TABLE IF NOT EXISTS app_settings (key TEXT PRIMARY KEY, value TEXT)")
        db.execute("INSERT OR IGNORE INTO app_settings VALUES ('wall_offset', ?)",
                   (str(DEFAULT_WALL_OFFSET),))
        if "wall_offset" not in {r["name"] for r in db.execute("PRAGMA table_info(nozzles)")}:
            db.execute("ALTER TABLE nozzles ADD COLUMN wall_offset REAL")   # NULL = use the default
        if "show_nozzle_id" not in {r["name"] for r in db.execute("PRAGMA table_info(filaments)")}:
            # which nozzle's latest calibration the home screen shows (NULL = latest of any nozzle)
            db.execute("ALTER TABLE filaments ADD COLUMN show_nozzle_id INTEGER")
        # Per filament *and* nozzle wall offset (no row = use the nozzle's offset)
        db.execute("""CREATE TABLE IF NOT EXISTS filament_nozzle_offsets (
            filament_id INTEGER NOT NULL REFERENCES filaments(id) ON DELETE CASCADE,
            nozzle_id   INTEGER NOT NULL REFERENCES nozzles(id) ON DELETE CASCADE,
            wall_offset REAL NOT NULL,
            PRIMARY KEY (filament_id, nozzle_id))""")
        user_cols = {r["name"] for r in db.execute("PRAGMA table_info(users)")}
        if "view_only" not in user_cols:
            db.execute("ALTER TABLE users ADD COLUMN view_only INTEGER NOT NULL DEFAULT 0")
        fil_cols = {r["name"] for r in db.execute("PRAGMA table_info(filaments)")}
        if "transparent" not in fil_cols:
            db.execute("ALTER TABLE filaments ADD COLUMN transparent INTEGER NOT NULL DEFAULT 0")
            from .colors import looks_transparent
            for r in db.execute("SELECT id, color FROM filaments").fetchall():
                if looks_transparent(r["color"]):
                    db.execute("UPDATE filaments SET transparent=1 WHERE id=?", (r["id"],))
        if "color_hex2" not in fil_cols:
            db.execute("ALTER TABLE filaments ADD COLUMN color_hex2 TEXT")
            db.execute("ALTER TABLE filaments ADD COLUMN color_hex3 TEXT")
            from .colors import parse_multicolor
            for r in db.execute("SELECT id, color FROM filaments").fetchall():
                hexes = parse_multicolor(r["color"])
                if hexes:
                    hexes += [None] * (3 - len(hexes))
                    db.execute("UPDATE filaments SET color_hex=?, color_hex2=?, color_hex3=? "
                               "WHERE id=?", (*hexes, r["id"]))
        line_cols = {r["name"] for r in db.execute("PRAGMA table_info(product_lines)")}
        if "material" not in line_cols:
            db.execute("ALTER TABLE product_lines ADD COLUMN material TEXT")
        for name, order in DEFAULT_SUBTYPES:
            db.execute("INSERT OR IGNORE INTO subtypes (name, sort_order) VALUES (?,?)",
                       (name, order))
        # One-time split of old names like "PLA+ Matte" into material + subtype tags
        for ln in db.execute("SELECT id, name FROM product_lines WHERE material IS NULL").fetchall():
            material, tags = parse_line_name(ln["name"])
            set_line_type(db, ln["id"], material, tags)
        # Lines with no subtype at all become "Basic"
        for ln in db.execute("""SELECT id, material FROM product_lines pl WHERE material IS NOT NULL
                                AND NOT EXISTS (SELECT 1 FROM line_subtypes ls
                                                WHERE ls.line_id = pl.id)""").fetchall():
            set_line_type(db, ln["id"], ln["material"], [BASIC])


# Subtypes offered out of the box, in display order
BASIC = "Basic"   # used when a line has no other subtype; can be combined (Basic + Transparent)
DEFAULT_SUBTYPES = [(BASIC, 5), ("Plus", 10), ("2.0", 20), ("Matte", 30), ("Silk", 40),
                    ("Meta", 50), ("High Speed", 60)]
SUBTYPE_ALIASES = {"HS": "High Speed", "+": "Plus"}


def parse_line_name(name: str):
    """'PLA+ Matte' -> ('PLA', ['Plus', 'Matte']);  'PLA Matte HS' -> ('PLA', ['Matte', 'High Speed'])"""
    tokens = (name or "").split()
    if not tokens:
        return "", []
    first, tags = tokens[0], []
    if first.endswith("+") and len(first) > 1:
        first, tags = first[:-1], ["Plus"]
    for t in tokens[1:]:
        tags.append(SUBTYPE_ALIASES.get(t.upper(), SUBTYPE_ALIASES.get(t, t)))
    return first.upper(), tags or [BASIC]


def line_subtypes(db, line_id):
    return [r["name"] for r in db.execute(
        """SELECT s.name FROM line_subtypes ls JOIN subtypes s ON s.id = ls.subtype_id
           WHERE ls.line_id=? ORDER BY s.sort_order, s.name""", (line_id,))]


def set_line_type(db, line_id, material, tags):
    """Store material + subtype tags and rebuild the display name."""
    tags = list(tags) or [BASIC]
    db.execute("DELETE FROM line_subtypes WHERE line_id=?", (line_id,))
    for t in tags:
        db.execute("INSERT OR IGNORE INTO subtypes (name) VALUES (?)", (t,))
        sid = db.execute("SELECT id FROM subtypes WHERE name=?", (t,)).fetchone()[0]
        db.execute("INSERT OR IGNORE INTO line_subtypes VALUES (?,?)", (line_id, sid))
    name = " ".join([material] + line_subtypes(db, line_id))
    db.execute("UPDATE product_lines SET material=?, name=? WHERE id=?", (material, name, line_id))


def find_or_create_line(db, brand, material, tags, temp=None, pa=None):
    """Match an existing line by brand + material + exact subtype set, else create it."""
    tags = list(tags) or [BASIC]
    want = sorted(t.lower() for t in tags)
    for ln in db.execute("SELECT id FROM product_lines WHERE brand=? COLLATE NOCASE AND material=?",
                         (brand, material)).fetchall():
        if sorted(t.lower() for t in line_subtypes(db, ln["id"])) == want:
            return ln["id"], False
    lid = db.execute("""INSERT INTO product_lines (brand, name, material, default_nozzle_temp,
                        default_pressure_advance) VALUES (?,?,?,?,?)""",
                     (brand, f"__new{secrets.token_hex(4)}", material, temp, pa)).lastrowid
    set_line_type(db, lid, material, tags)
    return lid, True


def default_wall_offset(db):
    row = db.execute("SELECT value FROM app_settings WHERE key='wall_offset'").fetchone()
    try:
        return float(row["value"]) if row else DEFAULT_WALL_OFFSET
    except (TypeError, ValueError):
        return DEFAULT_WALL_OFFSET


def wall_offset_source(db, nozzle_id, filament_id=None):
    """(offset, where it came from). Most specific wins: filament > nozzle > default."""
    if filament_id is not None:
        row = db.execute("SELECT wall_offset FROM filament_nozzle_offsets WHERE filament_id=? AND nozzle_id=?",
                         (filament_id, nozzle_id)).fetchone()
        if row and row["wall_offset"] is not None:
            return row["wall_offset"], "filament"
    row = db.execute("SELECT wall_offset FROM nozzles WHERE id=?", (nozzle_id,)).fetchone()
    if row and row["wall_offset"] is not None:
        return row["wall_offset"], "nozzle"
    return default_wall_offset(db), "default"


def wall_offset_for(db, nozzle_id, filament_id=None):
    return wall_offset_source(db, nozzle_id, filament_id)[0]


def correct_flow(raw, offset, target):
    """corrected = raw x (1 + wall_offset / target_line_width)"""
    if raw is None:
        return None
    return raw * (1 + (offset or 0) / target)


def _effective_offsets(db):
    default = default_wall_offset(db)
    return {r["id"]: (r["wall_offset"] if r["wall_offset"] is not None else default)
            for r in db.execute("SELECT id, wall_offset FROM nozzles")}


def recalc_rows(db, filament_id=None):
    """Measured calibrations with what their corrected values should be under the current offsets
    (filament > nozzle > default). Yields (row, new_values) only where something would change."""
    offsets = _effective_offsets(db)
    fil_off = {(r["filament_id"], r["nozzle_id"]): r["wall_offset"]
               for r in db.execute("SELECT * FROM filament_nozzle_offsets")}
    sql, args = "SELECT * FROM calibrations", ()
    if filament_id is not None:
        sql, args = sql + " WHERE filament_id=?", (filament_id,)
    for r in db.execute(sql, args).fetchall():
        target = r["target_line_width"] or 0.48
        offset = fil_off.get((r["filament_id"], r["nozzle_id"]))
        if offset is None:
            offset = offsets.get(r["nozzle_id"], default_wall_offset(db))
        meas = {k: r[k] for k in MEAS_COLS}
        p2 = {f"p2_{k}": r[f"p2_{k}"] for k in MEAS_COLS}
        avg1, raw1 = compute_flow(meas, target)
        avg2, factor2 = compute_flow(p2, target, prefix="p2_")
        if raw1 is None and factor2 is None:
            continue                                   # typed-in flow only: nothing to recalculate
        flow1 = correct_flow(raw1, offset, target) if raw1 is not None else r["flow_pass1"]
        if factor2 is not None:
            # keep the flow the pass-2 cube was actually printed at
            pf = r["p2_print_flow"] or (round(flow1, 4) if flow1 else None)
            if not pf:
                continue
            raw_final = pf * factor2
            final = correct_flow(raw_final, offset, target)
        else:
            raw_final, final = raw1, flow1
        new = {"avg_wall": avg1, "p2_avg_wall": avg2,
               "flow_pass1": round(flow1, 4) if flow1 else None,
               "flow_raw": round(raw_final, 4), "flow_ratio": round(final, 4), "wall_offset": offset}
        if any(r[k] != v for k, v in new.items() if k not in ("avg_wall", "p2_avg_wall")):
            yield r, new


def recalc_all(db, filament_id=None):
    """Apply recalc_rows; returns a list of (id, old flow, new flow)."""
    changes = []
    for r, new in list(recalc_rows(db, filament_id)):
        db.execute(f"UPDATE calibrations SET {', '.join(f'{k}=?' for k in new)} WHERE id=?",
                   (*new.values(), r["id"]))
        changes.append((r["id"], r["flow_ratio"], new["flow_ratio"]))
    return changes


def compute_flow(meas: dict, target: float, prefix: str = ""):
    """Flow math: average of each side, average of sides, flow = target / avg.
    For pass 2 use prefix="p2_" and multiply the result by the flow it was printed at."""
    side_avgs = []
    for s in SIDES:
        vals = [meas.get(f"{prefix}s{s}_{lv}") for lv in LEVELS]
        vals = [v for v in vals if v]
        if vals:
            side_avgs.append(sum(vals) / len(vals))
    if not side_avgs:
        return None, None
    avg = sum(side_avgs) / len(side_avgs)
    return avg, (target / avg if avg else None)


# ---- passwords (stdlib scrypt, no extra dependencies) ----
def hash_password(pw: str) -> str:
    salt = secrets.token_bytes(16)
    h = hashlib.scrypt(pw.encode(), salt=salt, n=2**14, r=8, p=1)
    return f"scrypt${salt.hex()}${h.hex()}"


def verify_password(pw: str, stored: str) -> bool:
    try:
        _, salt, h = stored.split("$")
        calc = hashlib.scrypt(pw.encode(), salt=bytes.fromhex(salt), n=2**14, r=8, p=1)
        return hmac.compare_digest(calc.hex(), h)
    except (ValueError, TypeError):
        return False


def filament_offsets(db, filament_id):
    """{nozzle_id: offset} for the filament's own per-nozzle wall offsets."""
    return {r["nozzle_id"]: r["wall_offset"] for r in db.execute(
        "SELECT nozzle_id, wall_offset FROM filament_nozzle_offsets WHERE filament_id=?", (filament_id,))}


def set_filament_offset(db, filament_id, nozzle_id, offset):
    """offset None = go back to the nozzle's offset."""
    if offset is None:
        db.execute("DELETE FROM filament_nozzle_offsets WHERE filament_id=? AND nozzle_id=?",
                   (filament_id, nozzle_id))
    else:
        db.execute("INSERT OR REPLACE INTO filament_nozzle_offsets VALUES (?,?,?)",
                   (filament_id, nozzle_id, offset))
