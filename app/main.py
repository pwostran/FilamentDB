"""FilamentDB web app: filament calibration history for 3D printers."""
import os
from contextlib import asynccontextmanager
import secrets
import sqlite3
import asyncio
import gzip
import shutil
import tempfile
import time
from datetime import date, datetime
from pathlib import Path

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, HTMLResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from markupsafe import Markup
from starlette.middleware.sessions import SessionMiddleware

from . import db
from .db import LEVELS, MEAS_COLS, P2_COLS, SIDES, compute_flow, get_db

BASE = Path(__file__).parent
SECRET = os.environ.get("FILAMENTDB_SECRET") or secrets.token_hex(32)

@asynccontextmanager
async def lifespan(_app):
    db.init_db()
    yield


app = FastAPI(title="FilamentDB", docs_url=None, redoc_url=None, openapi_url=None,
              lifespan=lifespan)
app.add_middleware(SessionMiddleware, secret_key=SECRET, session_cookie="filamentdb",
                   max_age=60 * 60 * 24 * 14, same_site="lax",
                   https_only=os.environ.get("FILAMENTDB_HTTPS_ONLY", "0") == "1")
app.mount("/static", StaticFiles(directory=BASE / "static"), name="static")
templates = Jinja2Templates(directory=BASE / "templates")
# ?v=<mtime> on static links so browsers fetch fresh CSS/JS after each update
STATIC_V = int(max(p.stat().st_mtime for p in (BASE / "static").iterdir()))
templates.env.globals.update(SIDES=SIDES, LEVELS=LEVELS, STATIC_V=STATIC_V)


def mdy(iso):
    """Stored as YYYY-MM-DD (sorts correctly); shown as MM/DD/YYYY."""
    try:
        y, m, d = str(iso).split("-")
        return f"{m}/{d}/{y}"
    except (ValueError, TypeError):
        return iso


templates.env.filters["mdy"] = mdy
templates.env.filters["num"] = lambda v: ("%g" % v) if isinstance(v, (int, float)) else v


def swatch_svg(hexes, transparent=False, cls="swatch"):
    """Color dot as a small SVG: exact pie slices for dual/tri colors and a clean outline
    (CSS conic gradients render ragged slice edges in Firefox)."""
    import math
    hexes = [h for h in hexes if h] or ["CCCCCC"]
    op = ' fill-opacity=".6"' if transparent else ""
    parts = []
    if transparent:   # checkerboard underneath so it reads as see-through
        parts.append('<circle cx="10" cy="10" r="9.5" fill="url(#fdb-chk)"/>')   # defined in base.html
    if len(hexes) == 1:
        parts.append(f'<circle cx="10" cy="10" r="9.5" fill="#{hexes[0]}"{op}/>')
    else:
        n, r = len(hexes), 9.5
        start = -45 if n == 2 else -90          # dual: diagonal split, tri: first slice at the top
        for i, h in enumerate(hexes):
            a0 = math.radians(start + i * 360 / n)
            a1 = math.radians(start + (i + 1) * 360 / n)
            x0, y0 = 10 + r * math.cos(a0), 10 + r * math.sin(a0)
            x1, y1 = 10 + r * math.cos(a1), 10 + r * math.sin(a1)
            large = 1 if 360 / n > 180 else 0
            parts.append(f'<path d="M10 10L{x0:.3f} {y0:.3f}A{r} {r} 0 {large} 1 {x1:.3f} {y1:.3f}Z" '
                         f'fill="#{h}"{op}/>')
    parts.append('<circle cx="10" cy="10" r="9.5" fill="none" stroke="#000" stroke-opacity=".28" '
                 'stroke-width="1"/>')
    return Markup(f'<svg class="{cls}" width="20" height="20" viewBox="0 0 20 20" '
                  f'aria-hidden="true">{"".join(parts)}</svg>')


def swatch(f, cls="swatch"):
    keys = f.keys()
    hexes = [f["color_hex"]] + [f[k] for k in ("color_hex2", "color_hex3") if k in keys]
    return swatch_svg(hexes, bool(f["transparent"]), cls)


templates.env.globals["swatch"] = swatch


# ---------------------------------------------------------------- helpers
class LoginRequired(Exception):
    pass


@app.exception_handler(LoginRequired)
async def _login_redirect(request: Request, exc):
    return RedirectResponse("/login", status_code=303)


def current_user(request: Request, admin=False, edit=False):
    uid = request.session.get("uid")
    if not uid:
        raise LoginRequired()
    with get_db() as c:
        u = c.execute("SELECT * FROM users WHERE id=? AND active=1", (uid,)).fetchone()
    if not u:
        request.session.clear()
        raise LoginRequired()
    if admin and not u["is_admin"]:
        raise HTTPException(403, "Admins only")
    if edit and u["view_only"]:
        raise HTTPException(403, "Your account is view only")
    return u


def csrf_token(request: Request):
    if "csrf" not in request.session:
        request.session["csrf"] = secrets.token_urlsafe(24)
    return request.session["csrf"]


async def form_data(request: Request):
    form = await request.form()
    if form.get("csrf") != request.session.get("csrf"):
        raise HTTPException(400, "Form expired, go back and reload the page")
    return form


def render(request, name, user=None, **ctx):
    flash = request.session.pop("flash", None)
    return templates.TemplateResponse(request, name, {
        "user": user, "csrf": csrf_token(request), "flash": flash, **ctx})


def redirect(url, request=None, flash=None):
    if request is not None and flash:
        request.session["flash"] = flash
    return RedirectResponse(url, status_code=303)


def num(v):
    v = (v or "").strip().replace(",", ".")
    if not v:
        return None
    try:
        return float(v)
    except ValueError:
        raise HTTPException(400, f"Not a number: {v}")


def txt(v):
    v = (v or "").strip()
    return v or None


def hexcolor(v):
    v = (v or "").strip().lstrip("#").upper()
    return v if len(v) == 6 and all(ch in "0123456789ABCDEF" for ch in v) else None


def lookups(c):
    return {
        "printers": c.execute("SELECT * FROM printer_models ORDER BY name").fetchall(),
        "nozzles": c.execute("SELECT * FROM nozzles ORDER BY diameter_mm, material").fetchall(),
        "lines": c.execute("SELECT * FROM product_lines ORDER BY brand, name").fetchall(),
        "default_wall_offset": db.default_wall_offset(c),
        "colors": [r[0] for r in c.execute(
            "SELECT DISTINCT color FROM filaments ORDER BY color COLLATE NOCASE")],
    }


def color_options(c):
    """Colors for the search box: ones already used (with their hex) first, then built-ins."""
    from .colors import COLORS, looks_transparent
    seen, out = set(), []
    for r in c.execute("""SELECT f.color, f.color_hex, f.color_hex2, f.color_hex3,
                                 MAX(f.transparent) AS t,
                                 MIN(pl.brand || ' ' || pl.name) AS line, COUNT(*) AS n
                          FROM filaments f JOIN product_lines pl ON pl.id = f.product_line_id
                          WHERE f.color_hex IS NOT NULL
                          GROUP BY f.color COLLATE NOCASE, f.color_hex, f.color_hex2, f.color_hex3
                          ORDER BY f.color COLLATE NOCASE"""):
        key = (r["color"].lower(), r["color_hex"])
        if key not in seen:
            seen.add(key)
            where = r["line"] + (f" +{r['n'] - 1}" if r["n"] > 1 else "")
            hs = [h for h in (r["color_hex"], r["color_hex2"], r["color_hex3"]) if h]
            out.append({"n": r["color"], "h": r["color_hex"], "hs": hs, "t": bool(r["t"]),
                        "mine": where})
    for name, hx in COLORS:
        if (name.lower(), hx) not in seen:
            out.append({"n": name, "h": hx, "t": looks_transparent(name), "mine": False})
    return out


LATEST_SQL = """
SELECT f.*, pl.brand, pl.name AS line_name,
       cal.id AS cal_id, cal.flow_ratio, cal.pressure_advance, cal.nozzle_temp, cal.calibrated_on,
       cal.retraction_length, cal.retraction_speed, cal.max_volumetric_speed, cal.flow_raw, cal.verified,
       noz.diameter_mm AS nozzle_size, noz.material AS nozzle_material,
       (SELECT COUNT(*) FROM calibrations x WHERE x.filament_id = f.id) AS runs,
       pl.default_nozzle_temp, pl.default_pressure_advance
FROM filaments f
JOIN product_lines pl ON pl.id = f.product_line_id
LEFT JOIN calibrations cal ON cal.id = COALESCE(
    (SELECT id FROM calibrations c2 WHERE c2.filament_id = f.id AND c2.nozzle_id = f.show_nozzle_id
     ORDER BY c2.calibrated_on IS NULL, c2.calibrated_on DESC, c2.id DESC LIMIT 1),
    (SELECT id FROM calibrations c3 WHERE c3.filament_id = f.id
     ORDER BY c3.calibrated_on IS NULL, c3.calibrated_on DESC, c3.id DESC LIMIT 1))
LEFT JOIN nozzles noz ON noz.id = cal.nozzle_id
"""


# ---------------------------------------------------------------- auth
def complete_login(request, user_id):
    request.session.clear()            # new session on every login
    request.session["uid"] = user_id


@app.get("/login", response_class=HTMLResponse)
def login_page(request: Request):
    return render(request, "login.html")


@app.post("/login")
async def login(request: Request):
    form = await form_data(request)
    with get_db() as c:
        u = c.execute("SELECT * FROM users WHERE username=? AND active=1",
                      (form.get("username", "").strip(),)).fetchone()
    if not u or not db.verify_password(form.get("password", ""), u["password_hash"]):
        await asyncio.sleep(0.5)       # slow down password guessing a little
        return redirect("/login", request, "Wrong username or password")
    complete_login(request, u["id"])
    return redirect("/")


@app.post("/logout")
async def logout(request: Request):
    await form_data(request)
    request.session.clear()
    return redirect("/login")


# ---------------------------------------------------------------- account
@app.get("/account", response_class=HTMLResponse)
def account(request: Request):
    u = current_user(request)
    return render(request, "account.html", u)


@app.post("/account")
async def account_save(request: Request):
    u = current_user(request)
    form = await form_data(request)
    if not db.verify_password(form.get("current", ""), u["password_hash"]):
        return redirect("/account", request, "Current password is wrong")
    new = form.get("new", "")
    if len(new) < 8 or new != form.get("confirm"):
        return redirect("/account", request, "New passwords must match and be 8+ characters")
    with get_db() as c:
        c.execute("UPDATE users SET password_hash=? WHERE id=?", (db.hash_password(new), u["id"]))
    return redirect("/account", request, "Password changed")


# ---------------------------------------------------------------- dashboard
@app.get("/", response_class=HTMLResponse)
def index(request: Request, archived: int = 0):
    u = current_user(request)
    with get_db() as c:
        rows = c.execute(LATEST_SQL + " WHERE f.archived <= ? ORDER BY f.color",
                         (archived,)).fetchall()
        lines = c.execute("SELECT * FROM product_lines ORDER BY brand COLLATE NOCASE, "
                          "material, id").fetchall()
        tags = {ln["id"]: db.line_subtypes(c, ln["id"]) for ln in lines}
        needs_setup = not (c.execute("SELECT 1 FROM printer_models").fetchone()
                           and c.execute("SELECT 1 FROM nozzles").fetchone())
        all_tags = [r["name"] for r in c.execute(
            """SELECT DISTINCT s.name, s.sort_order FROM subtypes s
               JOIN line_subtypes ls ON ls.subtype_id = s.id ORDER BY s.sort_order, s.name""")]
    # Brand + material card  ->  one section per subtype combination  ->  colors
    groups, by_line = {}, {}
    for ln in lines:
        key = (ln["brand"], ln["material"] or ln["name"])
        g = groups.setdefault(key, {"brand": key[0], "material": key[1], "lines": []})
        entry = {"line": ln, "tags": tags[ln["id"]], "items": []}
        g["lines"].append(entry)
        by_line[ln["id"]] = entry
    for g in groups.values():   # Basic lines first, then by number of subtypes / name
        g["lines"].sort(key=lambda e: (db.BASIC not in e["tags"], len(e["tags"]),
                                       " ".join(e["tags"]).lower()))
    for r in rows:
        by_line[r["product_line_id"]]["items"].append(r)
    return render(request, "index.html", u, groups=list(groups.values()), all_tags=all_tags,
                  archived=archived, needs_setup=needs_setup)


# ---------------------------------------------------------------- product lines
def _line_form(request, u, c, line=None):
    return render(request, "line_form.html", u, line=line,
                  line_tags=db.line_subtypes(c, line["id"]) if line else [db.BASIC],
                  subtypes=c.execute("SELECT * FROM subtypes ORDER BY sort_order, name").fetchall(),
                  materials=[r[0] for r in c.execute(
                      "SELECT DISTINCT material FROM product_lines WHERE material IS NOT NULL "
                      "ORDER BY material")],
                  brands=[r[0] for r in c.execute(
                      "SELECT DISTINCT brand FROM product_lines ORDER BY brand")])


@app.get("/lines/new", response_class=HTMLResponse)
def line_new(request: Request):
    u = current_user(request, edit=True)
    with get_db() as c:
        return _line_form(request, u, c)


@app.get("/lines/{lid}/edit", response_class=HTMLResponse)
def line_edit(request: Request, lid: int):
    u = current_user(request, edit=True)
    with get_db() as c:
        line = c.execute("SELECT * FROM product_lines WHERE id=?", (lid,)).fetchone()
        if not line:
            raise HTTPException(404)
        return _line_form(request, u, c, line)


@app.post("/lines/save")
async def line_save(request: Request):
    current_user(request, edit=True)
    f = await form_data(request)
    brand, material = txt(f.get("brand")), (txt(f.get("material")) or "").upper()
    if not brand or not material:
        raise HTTPException(400, "Brand and material are required")
    tags = list(f.getlist("subtypes"))
    for extra in (f.get("new_subtypes") or "").split(","):
        if extra.strip():
            tags.append(extra.strip())
    tags = list(dict.fromkeys(tags))  # de-dupe, keep order
    vals = (num(f.get("default_nozzle_temp")), num(f.get("default_pressure_advance")),
            txt(f.get("notes")))
    with get_db() as c:
        lid = int(f["id"]) if f.get("id") else None
        match, created = db.find_or_create_line(c, brand, material, tags)
        if lid is None and not created:
            return redirect(f"/lines/{match}/edit", request,
                            "That brand / material / subtype combination already exists")
        if lid is not None and match != lid:
            if created:  # editing: we just made a duplicate row for the new combo; drop it
                c.execute("DELETE FROM product_lines WHERE id=?", (match,))
            else:
                return redirect(f"/lines/{lid}/edit", request,
                                "Another line already has that brand / material / subtypes")
        lid = lid or match
        c.execute("UPDATE product_lines SET brand=?, default_nozzle_temp=?, "
                  "default_pressure_advance=?, notes=? WHERE id=?", (brand, *vals, lid))
        db.set_line_type(c, lid, material, tags)
        name = c.execute("SELECT name FROM product_lines WHERE id=?", (lid,)).fetchone()[0]
    return redirect("/", request, f"Saved {brand} {name}")


@app.post("/settings/subtypes")
async def admin_subtypes(request: Request):
    current_user(request, admin=True)
    f = await form_data(request)
    with get_db() as c:
        if f.get("action") == "rename" and txt(f.get("name")):
            sid = int(f["id"])
            try:
                c.execute("UPDATE subtypes SET name=?, sort_order=? WHERE id=?",
                          (txt(f.get("name")), int(num(f.get("sort_order")) or 100), sid))
            except sqlite3.IntegrityError:
                return redirect("/settings", request, "A subtype with that name already exists")
            for (lid,) in c.execute("SELECT line_id FROM line_subtypes WHERE subtype_id=?",
                                    (sid,)).fetchall():
                ln = c.execute("SELECT material FROM product_lines WHERE id=?", (lid,)).fetchone()
                db.set_line_type(c, lid, ln[0], db.line_subtypes(c, lid))
        elif f.get("action") == "delete":
            sid = int(f["id"])
            used = c.execute("SELECT COUNT(*) FROM line_subtypes WHERE subtype_id=?",
                             (sid,)).fetchone()[0]
            if used:
                return redirect("/settings", request,
                                f"Can't delete: {used} product line(s) use this subtype. "
                                "Remove it from those lines first.")
            c.execute("DELETE FROM subtypes WHERE id=?", (sid,))
            return redirect("/settings", request, "Subtype deleted")
        elif f.get("action") == "add" and txt(f.get("name")):
            c.execute("INSERT OR IGNORE INTO subtypes (name, sort_order) VALUES (?,?)",
                      (txt(f.get("name")), int(num(f.get("sort_order")) or 100)))
    return redirect("/settings", request, "Subtypes saved")


# ---------------------------------------------------------------- filaments
@app.get("/filaments/new", response_class=HTMLResponse)
def filament_new(request: Request, line: int = 0):
    u = current_user(request, edit=True)
    with get_db() as c:
        return render(request, "filament_form.html", u, filament=None, line_id=line,
                      color_opts=color_options(c), **lookups(c))


@app.get("/filaments/{fid}/edit", response_class=HTMLResponse)
def filament_edit(request: Request, fid: int):
    u = current_user(request, edit=True)
    with get_db() as c:
        fil = c.execute("SELECT * FROM filaments WHERE id=?", (fid,)).fetchone()
        if not fil:
            raise HTTPException(404)
        return render(request, "filament_form.html", u, filament=fil,
                      line_id=fil["product_line_id"], color_opts=color_options(c), **lookups(c))


@app.post("/filaments/save")
async def filament_save(request: Request):
    current_user(request, edit=True)
    f = await form_data(request)
    extra = [h for h in (hexcolor(f.get("color_hex2")), hexcolor(f.get("color_hex3"))) if h]
    extra += [None] * (2 - len(extra))
    vals = (int(f["product_line_id"]), txt(f.get("color")), hexcolor(f.get("color_hex")),
            *extra, 1 if f.get("transparent") else 0, txt(f.get("notes")),
            1 if f.get("archived") else 0)
    if not vals[1]:
        raise HTTPException(400, "Color name is required")
    with get_db() as c:
        try:
            if f.get("id"):
                fid = int(f["id"])
                c.execute("""UPDATE filaments SET product_line_id=?, color=?, color_hex=?,
                             color_hex2=?, color_hex3=?, transparent=?, notes=?, archived=?
                             WHERE id=?""", (*vals, fid))
            else:
                fid = c.execute("""INSERT INTO filaments (product_line_id, color, color_hex,
                                   color_hex2, color_hex3, transparent, notes, archived)
                                   VALUES (?,?,?,?,?,?,?,?)""", vals).lastrowid
        except sqlite3.IntegrityError:
            return redirect(request.headers.get("referer", "/"), request,
                            f"That product line already has a color called {vals[1]}")
    return redirect(f"/filaments/{fid}", request, "Filament saved")


@app.get("/filaments/{fid}", response_class=HTMLResponse)
def filament_detail(request: Request, fid: int):
    u = current_user(request)
    with get_db() as c:
        fil = c.execute(LATEST_SQL + " WHERE f.id=?", (fid,)).fetchone()
        if not fil:
            raise HTTPException(404)
        cals = c.execute("""
            SELECT cal.*, pm.name AS printer, n.diameter_mm, n.material AS nozzle_material,
                   us.username
            FROM calibrations cal
            JOIN printer_models pm ON pm.id = cal.printer_model_id
            JOIN nozzles n ON n.id = cal.nozzle_id
            LEFT JOIN users us ON us.id = cal.created_by
            WHERE cal.filament_id=?
            ORDER BY cal.calibrated_on IS NULL, cal.calibrated_on DESC, cal.id DESC""",
                         (fid,)).fetchall()
    # Group the history: printer -> nozzle -> calibrations.
    # cals are newest-first, so the most recently used printer / nozzle comes first.
    printers = {}
    for r in cals:
        pg = printers.setdefault(r["printer_model_id"], {"name": r["printer"], "nozzles": {}})
        label = f'{r["diameter_mm"]:g} mm {r["nozzle_material"]}'
        pg["nozzles"].setdefault(r["nozzle_id"], {"label": label, "cals": []})["cals"].append(r)
    printers = [{"name": p["name"], "nozzles": list(p["nozzles"].values())}
                for p in printers.values()]
    n_nozzles = len({r["nozzle_id"] for r in cals})
    if len(printers) > 1:
        mode = "printer"            # Printer -> Nozzle -> calibrations
    elif n_nozzles > 1:
        mode = "nozzle"             # one printer: Nozzle -> calibrations
    else:
        mode = "flat"               # one printer, one nozzle: a single table

    latest = None                   # say where "Current flow" comes from when it's ambiguous
    shown = next((r for r in cals if r["id"] == fil["cal_id"]), None)
    if shown and mode != "flat":
        r = shown
        latest = f'{r["diameter_mm"]:g} mm {r["nozzle_material"]}'
        if mode == "printer":
            latest = f'{r["printer"]} · {latest}'
    with get_db() as c:
        outdated = sum(1 for _ in db.recalc_rows(c, fid))
    show_opts = []                  # nozzles this color has calibrations for, newest first
    for r in cals:
        if r["nozzle_id"] not in [o[0] for o in show_opts]:
            show_opts.append((r["nozzle_id"], f'{r["diameter_mm"]:g} mm {r["nozzle_material"]}'))
    return render(request, "filament.html", u, f=fil, cals=cals, mode=mode,
                  printers=printers, latest_nozzle=latest, outdated=outdated, show_opts=show_opts)


@app.post("/filaments/{fid}/show")
async def filament_show(request: Request, fid: int):
    """Pick which nozzle's calibration the home screen shows for this color."""
    current_user(request, edit=True)
    f = await form_data(request)
    nid = int(f["nozzle_id"]) if (f.get("nozzle_id") or "").isdigit() else None
    with get_db() as c:
        if nid is not None and not c.execute("SELECT 1 FROM nozzles WHERE id=?", (nid,)).fetchone():
            nid = None
        c.execute("UPDATE filaments SET show_nozzle_id=? WHERE id=?", (nid, fid))
    return redirect(f"/filaments/{fid}", request)


@app.post("/filaments/{fid}/recalculate")
async def filament_recalculate(request: Request, fid: int):
    current_user(request, edit=True)
    await form_data(request)
    with get_db() as c:
        changes = db.recalc_all(c, fid)
    n = len(changes)
    return redirect(f"/filaments/{fid}", request,
                    f"Updated {n} calibration{'s' if n != 1 else ''} with the current wall offset"
                    if n else "All calibrations already match the current wall offset")


# ---------------------------------------------------------------- calibrations
SLICER_FIELDS = ("max_volumetric_speed", "retraction_length", "retraction_speed")


def _cal_defaults(c, fid):
    """Prefill: last calibration of this filament, else product-line defaults."""
    last = c.execute("""SELECT * FROM calibrations WHERE filament_id=?
                        ORDER BY calibrated_on IS NULL, calibrated_on DESC, id DESC LIMIT 1""",
                     (fid,)).fetchone()
    line = c.execute("""SELECT pl.* FROM product_lines pl JOIN filaments f
                        ON f.product_line_id = pl.id WHERE f.id=?""", (fid,)).fetchone()
    return {
        "printer_model_id": last["printer_model_id"] if last else None,
        "nozzle_id": last["nozzle_id"] if last else None,
        "target_line_width": last["target_line_width"] if last else 0.48,
        "pressure_advance": (last["pressure_advance"] if last and last["pressure_advance"]
                             else line["default_pressure_advance"]),
        "nozzle_temp": (last["nozzle_temp"] if last and last["nozzle_temp"]
                        else line["default_nozzle_temp"]),
        # carried over from the last calibration, if it had them
        **{k: (last[k] if last else None) for k in SLICER_FIELDS},
        "calibrated_on": date.today().isoformat(),
    }


@app.get("/filaments/{fid}/calibrate", response_class=HTMLResponse)
def cal_new(request: Request, fid: int):
    u = current_user(request, edit=True)
    with get_db() as c:
        fil = c.execute(LATEST_SQL + " WHERE f.id=?", (fid,)).fetchone()
        if not fil:
            raise HTTPException(404)
        if not (c.execute("SELECT 1 FROM printer_models").fetchone()
                and c.execute("SELECT 1 FROM nozzles").fetchone()):
            return redirect("/settings" if u["is_admin"] else f"/filaments/{fid}", request,
                            "Add a printer model and a nozzle under Settings before calibrating")
        return render(request, "cal_form.html", u, f=fil, cal=_cal_defaults(c, fid), fil_offsets=db.filament_offsets(c, fid),
                      cal_id=None, **lookups(c))


@app.get("/calibrations/{cid}/edit", response_class=HTMLResponse)
def cal_edit(request: Request, cid: int):
    u = current_user(request, edit=True)
    with get_db() as c:
        cal = c.execute("SELECT * FROM calibrations WHERE id=?", (cid,)).fetchone()
        if not cal:
            raise HTTPException(404)
        fil = c.execute(LATEST_SQL + " WHERE f.id=?", (cal["filament_id"],)).fetchone()
        return render(request, "cal_form.html", u, f=fil, cal=dict(cal), cal_id=cid,
                      fil_offsets=db.filament_offsets(c, fil["id"]), **lookups(c))


def pa_shorthand(v):
    """PA / retraction length typed as digits only (6, 022) means 0.6 / 0.022; 1.6 and .6 stay as typed."""
    v = (v or "").strip()
    return "0." + v if v.isdigit() else v


@app.post("/calibrations/save")
async def cal_save(request: Request):
    u = current_user(request, edit=True)
    f = await form_data(request)
    fid = int(f["filament_id"])
    target = num(f.get("target_line_width")) or 0.48
    nozzle_id = int(f["nozzle_id"])
    with get_db() as c:
        if "wall_offset" in f:          # this filament on this nozzle: blank = use the nozzle's
            fo = num(f.get("wall_offset"))
            if fo is not None and not 0 <= fo <= 0.05:
                return redirect(request.headers.get("referer", "/"), request,
                                "Wall offset must be between 0 and 0.05 mm")
            db.set_filament_offset(c, fid, nozzle_id, fo)
        offset = db.wall_offset_for(c, nozzle_id, fid)

    # Pass 1: raw = target / avg wall, corrected for walls reading a few microns wide
    meas = {col: num(f.get(col)) for col in MEAS_COLS}
    avg, raw1 = compute_flow(meas, target)
    measured = raw1 is not None
    flow1 = db.correct_flow(raw1, offset, target)
    if flow1 is None:
        raw1 = flow1 = num(f.get("flow_ratio_manual"))   # old typed-in flow: kept as is

    # Optional pass 2: cube printed at the pass-1 flow (or what was entered), measured again
    p2 = {col: num(f.get(col)) for col in P2_COLS}
    avg2, factor2 = compute_flow(p2, target, prefix="p2_")
    # the cube was printed at the flow you'd type into the slicer: the 4-decimal pass-1 value
    print_flow = num(f.get("p2_print_flow")) or (round(flow1, 4) if flow1 else None)
    if factor2 is not None and print_flow is None:
        return redirect(request.headers.get("referer", "/"), request,
                        "Pass 2 needs the flow it was printed at")
    if factor2 is not None:
        raw_final = print_flow * factor2
        final = db.correct_flow(raw_final, offset, target)
        measured = True
    else:
        raw_final, final = raw1, flow1

    extras = {k: num(f.get(k)) for k in SLICER_FIELDS}
    extras["retraction_length"] = num(pa_shorthand(f.get("retraction_length")))
    if final is None and num(f.get("pressure_advance")) is None and all(v is None for v in extras.values()):
        return redirect(request.headers.get("referer", "/"), request,
                        "Enter wall measurements, a flow ratio, pressure advance, or retraction / max volumetric speed")
    row = {
        "filament_id": fid,
        "printer_model_id": int(f["printer_model_id"]),
        "nozzle_id": nozzle_id,
        "calibrated_on": txt(f.get("calibrated_on")),
        "target_line_width": target,
        **meas,
        "avg_wall": avg,
        "flow_pass1": round(flow1, 4) if flow1 else None,
        **p2,
        "p2_print_flow": round(print_flow, 4) if factor2 is not None else None,
        "p2_avg_wall": avg2,
        "flow_ratio": round(final, 4) if final else None,          # corrected = recommended
        "flow_raw": round(raw_final, 4) if raw_final else None,
        "wall_offset": offset if measured else None,
        "pressure_advance": num(pa_shorthand(f.get("pressure_advance"))),
        "nozzle_temp": num(f.get("nozzle_temp")),
        **extras,
        "notes": txt(f.get("notes")),
        "verified": 1 if f.get("verified") else 0,
    }
    with get_db() as c:
        if f.get("id"):
            sets = ", ".join(f"{k}=?" for k in row)
            c.execute(f"UPDATE calibrations SET {sets} WHERE id=?", (*row.values(), int(f["id"])))
            msg = "Calibration updated"
        else:
            row["created_by"] = u["id"]
            cols = ", ".join(row)
            c.execute(f"INSERT INTO calibrations ({cols}) VALUES ({','.join('?' * len(row))})",
                      tuple(row.values()))
            # a new calibration is what you're printing with now: home screen goes back to the latest
            c.execute("UPDATE filaments SET show_nozzle_id=NULL WHERE id=?", (fid,))
            msg = f"Calibration saved, flow {row['flow_ratio']}" if row["flow_ratio"] else "Saved"
    return redirect(f"/filaments/{fid}", request, msg)


@app.post("/calibrations/{cid}/delete")
async def cal_delete(request: Request, cid: int):
    current_user(request, admin=True)
    await form_data(request)
    with get_db() as c:
        cal = c.execute("SELECT filament_id FROM calibrations WHERE id=?", (cid,)).fetchone()
        if not cal:
            raise HTTPException(404)
        c.execute("DELETE FROM calibrations WHERE id=?", (cid,))
    return redirect(f"/filaments/{cal['filament_id']}", request, "Calibration deleted")


# ---------------------------------------------------------------- admin
@app.get("/admin", include_in_schema=False)
def admin_old():
    return RedirectResponse("/settings", status_code=301)   # old address


@app.get("/settings", response_class=HTMLResponse)
def settings(request: Request):
    u = current_user(request, admin=True)
    with get_db() as c:
        users = c.execute("SELECT * FROM users ORDER BY username").fetchall()
        subtypes = c.execute("""SELECT s.*, (SELECT COUNT(*) FROM line_subtypes ls
                                WHERE ls.subtype_id = s.id) AS used
                                FROM subtypes s ORDER BY sort_order, name""").fetchall()
        used_p = dict(c.execute("SELECT printer_model_id, COUNT(*) FROM calibrations "
                                "GROUP BY printer_model_id").fetchall())
        used_n = dict(c.execute("SELECT nozzle_id, COUNT(*) FROM calibrations "
                                "GROUP BY nozzle_id").fetchall())
        return render(request, "settings.html", u, users=users, subtypes=subtypes,
                      used_p=used_p, used_n=used_n, wall_offset=db.default_wall_offset(c),
                      outdated=sum(1 for _ in db.recalc_rows(c)),
                      **lookups(c))


# role -> (is_admin, view_only)
ROLES = {"admin": (1, 0), "editor": (0, 0), "viewer": (0, 1)}


@app.post("/settings/users")
async def admin_users(request: Request):
    me = current_user(request, admin=True)
    f = await form_data(request)
    action = f.get("action")
    with get_db() as c:
        if action == "add":
            name, pw = txt(f.get("username")), f.get("password", "")
            if not name or len(pw) < 8:
                return redirect("/settings", request, "Username required, password 8+ characters")
            is_admin, view_only = ROLES.get(f.get("role"), ROLES["editor"])
            try:
                c.execute("INSERT INTO users (username, password_hash, is_admin, view_only) "
                          "VALUES (?,?,?,?)", (name, db.hash_password(pw), is_admin, view_only))
            except Exception:
                return redirect("/settings", request, "That username already exists")
            return redirect("/settings", request, f"User {name} added")
        uid = int(f["id"])
        if uid == me["id"] and action in ("role", "toggle_active", "delete"):
            return redirect("/settings", request, "You can't disable, delete or change the role of your own account")
        if action == "role" and f.get("role") in ROLES:
            c.execute("UPDATE users SET is_admin=?, view_only=? WHERE id=?",
                      (*ROLES[f["role"]], uid))
        elif action == "toggle_active":
            c.execute("UPDATE users SET active = 1 - active WHERE id=?", (uid,))
        elif action == "delete":
            admins = c.execute("SELECT COUNT(*) FROM users WHERE is_admin=1 AND active=1 AND id<>?",
                               (uid,)).fetchone()[0]
            if uid == me["id"]:
                return redirect("/settings", request, "You can't delete yourself")
            if admins == 0:
                return redirect("/settings", request, "Can't delete the last admin")
            # Their calibrations stay; they just show no "By" name afterwards
            c.execute("UPDATE calibrations SET created_by=NULL WHERE created_by=?", (uid,))
            name = c.execute("SELECT username FROM users WHERE id=?", (uid,)).fetchone()
            c.execute("DELETE FROM users WHERE id=?", (uid,))
            return redirect("/settings", request, f"User {name[0] if name else ''} deleted")
        elif action == "reset":
            pw = f.get("password", "")
            if len(pw) < 8:
                return redirect("/settings", request, "Password must be 8+ characters")
            if "confirm" in f and pw != f.get("confirm"):
                return redirect("/settings", request, "Passwords didn't match, nothing changed")
            c.execute("UPDATE users SET password_hash=? WHERE id=?", (db.hash_password(pw), uid))
            name = c.execute("SELECT username FROM users WHERE id=?", (uid,)).fetchone()
            return redirect("/settings", request, f"Password reset for {name[0] if name else 'user'}")
    return redirect("/settings", request, "User updated")


def _admin_item(c, request, table, fk, label, action, item_id, values, sql_set):
    """Shared add / save / delete for printer models and nozzles."""
    try:
        if action == "add":
            cols = ", ".join(values)
            c.execute(f"INSERT INTO {table} ({cols}) VALUES ({','.join('?' * len(values))})",
                      tuple(values.values()))
            return f"{label} added"
        if action == "save":
            c.execute(f"UPDATE {table} SET {sql_set} WHERE id=?", (*values.values(), item_id))
            return f"{label} updated (its calibration history follows the new name)"
    except sqlite3.IntegrityError:
        return f"A {label.lower()} with that name already exists"
    if action == "delete":
        used = c.execute(f"SELECT COUNT(*) FROM calibrations WHERE {fk}=?", (item_id,)).fetchone()[0]
        if used:
            return (f"Can't delete: {used} calibration(s) use this {label.lower()}. "
                    "Rename it instead, or delete those calibrations first.")
        if c.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0] <= 1:
            return f"Can't delete the last {label.lower()}"
        c.execute(f"DELETE FROM {table} WHERE id=?", (item_id,))
        return f"{label} deleted"
    return "Nothing changed"


@app.post("/settings/printers")
async def admin_printers(request: Request):
    current_user(request, admin=True)
    f = await form_data(request)
    name = txt(f.get("name"))
    action = f.get("action", "add")
    if action != "delete" and not name:
        return redirect("/settings", request, "Printer model name is required")
    with get_db() as c:
        msg = _admin_item(c, request, "printer_models", "printer_model_id", "Printer model",
                          action, int(f.get("id") or 0),
                          {"name": name, "notes": txt(f.get("notes"))}, "name=?, notes=?")
    return redirect("/settings", request, msg)


@app.post("/settings/calibration")
async def settings_calibration(request: Request):
    current_user(request, admin=True)
    f = await form_data(request)
    off = num(f.get("wall_offset"))
    if off is None or not 0 <= off <= 0.05:
        return redirect("/settings", request, "Wall offset must be between 0 and 0.05 mm")
    with get_db() as c:
        c.execute("INSERT OR REPLACE INTO app_settings VALUES ('wall_offset', ?)", (str(off),))
    return redirect("/settings", request, f"Default wall offset set to {off:g} mm")


@app.post("/settings/recalculate")
async def settings_recalculate(request: Request):
    current_user(request, admin=True)
    await form_data(request)
    with get_db() as c:
        changes = db.recalc_all(c)
    if not changes:
        return redirect("/settings", request, "All calibrations already match the current wall offsets")
    moved = sum(1 for _, old, new in changes if old != new)
    return redirect("/settings", request,
                    f"Updated {len(changes)} calibration{'s' if len(changes) != 1 else ''} "
                    f"({moved} flow value{'s' if moved != 1 else ''} changed)")


@app.post("/settings/nozzles")
async def admin_nozzles(request: Request):
    current_user(request, admin=True)
    f = await form_data(request)
    d, m = num(f.get("diameter_mm")), txt(f.get("material"))
    action = f.get("action", "add")
    if action != "delete" and not (d and m):
        return redirect("/settings", request, "Nozzle diameter and material are required")
    with get_db() as c:
        off = num(f.get("wall_offset"))           # blank = use the default
        if off is not None and not 0 <= off <= 0.05:
            return redirect("/settings", request, "Wall offset must be between 0 and 0.05 mm")
        msg = _admin_item(c, request, "nozzles", "nozzle_id", "Nozzle", action,
                          int(f.get("id") or 0),
                          {"diameter_mm": d, "material": m, "notes": txt(f.get("notes")),
                           "wall_offset": off},
                          "diameter_mm=?, material=?, notes=?, wall_offset=?")
    return redirect("/settings", request, msg)


# ---------------------------------------------------------------- backup / restore
MAX_RESTORE_BYTES = 1024 ** 3          # refuse uploads that unpack to more than 1 GB
KEEP_PRE_RESTORE = 5                   # safety copies kept in the data folder


def _data_dir():
    return Path(db.DB_PATH).resolve().parent


def _stamp():
    return datetime.now().strftime("%Y%m%d-%H%M%S")


def _snapshot(dest: Path):
    """Consistent copy of the live database (safe while the app is in use)."""
    src = db.connect()
    dst = sqlite3.connect(dest)
    try:
        src.backup(dst)
    finally:
        dst.close()
        src.close()


@app.get("/settings/backup")
def admin_backup(request: Request):
    current_user(request, admin=True)
    name = f"filamentdb-{_stamp()}.sqlite3.gz"
    with tempfile.TemporaryDirectory(dir=_data_dir()) as tmp:
        raw = Path(tmp) / "snap.sqlite3"
        _snapshot(raw)
        data = gzip.compress(raw.read_bytes(), compresslevel=6)
    return Response(data, media_type="application/gzip", headers={
        "Content-Disposition": f'attachment; filename="{name}"',
        "Cache-Control": "no-store"})


def _check_backup(path: Path):
    """Return an error message, or None if this looks like a usable FilamentDB database."""
    try:
        conn = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
        try:
            if conn.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
                return "The backup file is damaged (integrity check failed)"
            tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            if not {"users", "filaments", "calibrations", "product_lines"} <= tables:
                return "That file isn't a FilamentDB backup"
            if not conn.execute("SELECT 1 FROM users WHERE is_admin=1 AND active=1").fetchone():
                return "That backup has no active admin user, so nobody could sign in to it"
        finally:
            conn.close()
    except sqlite3.DatabaseError:
        return "That file isn't a FilamentDB backup (not a SQLite database)"
    return None


@app.post("/settings/restore")
async def admin_restore(request: Request):
    current_user(request, admin=True)
    form = await form_data(request)
    up = form.get("file")
    if not up or not getattr(up, "filename", ""):
        return redirect("/settings", request, "Choose a backup file first")
    data_dir = _data_dir()
    with tempfile.TemporaryDirectory(dir=data_dir) as tmp:
        upload, cand = Path(tmp) / "upload", Path(tmp) / "restore.sqlite3"
        with open(upload, "wb") as out:
            shutil.copyfileobj(up.file, out, 1024 * 1024)
        with open(upload, "rb") as fh:
            gz = fh.read(2) == b"\x1f\x8b"
        src = gzip.open(upload, "rb") if gz else open(upload, "rb")
        try:
            with src, open(cand, "wb") as out:
                total = 0
                while chunk := src.read(1024 * 1024):
                    total += len(chunk)
                    if total > MAX_RESTORE_BYTES:
                        return redirect("/settings", request, "Backup is too large")
                    out.write(chunk)
        except (OSError, EOFError):
            return redirect("/settings", request, "Couldn't unpack that file (damaged .gz?)")
        err = _check_backup(cand)
        if err:
            return redirect("/settings", request, err)
        # Safety copy of the current data, then copy the backup into the live database
        safe = data_dir / f"filamentdb.sqlite3.before-restore-{_stamp()}"
        _snapshot(safe)
        old = sorted(data_dir.glob("filamentdb.sqlite3.before-restore-*"))
        for p in old[:-KEEP_PRE_RESTORE]:
            p.unlink(missing_ok=True)
        srcc, dst = sqlite3.connect(cand), db.connect()
        try:
            srcc.backup(dst)
        finally:
            dst.close()
            srcc.close()
    db.init_db()                       # bring an older backup up to the current schema
    request.session.clear()            # user ids may differ in the restored data
    return redirect("/login", request,
                    f"Restored {up.filename}. Sign in with an account from that backup")


@app.get("/favicon.ico", include_in_schema=False)
def favicon():
    return FileResponse(BASE / "static" / "favicon.ico", media_type="image/x-icon",
                        headers={"Cache-Control": "public, max-age=604800"})


@app.get("/healthz")
def healthz():
    return {"ok": True}
