"""API web de Plex Mover."""
import base64
import binascii
import logging
import os
import secrets
import time
from contextlib import asynccontextmanager

import httpx
from fastapi import FastAPI, HTTPException, Request, Response
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from . import db, ratings, worker
from .config import settings
from .planner import PlanError, build_plan, space_errors
from . import plex as plexmod
from .plex import catalog, find_item

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
STATIC = os.path.join(os.path.dirname(__file__), "static")

@asynccontextmanager
async def lifespan(_app: FastAPI):
    db.init()
    db.purge()
    worker.start()
    yield


app = FastAPI(title="Plex Mover", lifespan=lifespan)


# ---------------------------------------------------------------- contraseña opcional

def _authorized(header: str | None) -> bool:
    if not header or not header.lower().startswith("basic "):
        return False
    try:
        user, _, pwd = base64.b64decode(header[6:]).decode("utf-8").partition(":")
    except (binascii.Error, UnicodeDecodeError):
        return False
    return (secrets.compare_digest(user.encode(), settings.auth_user.encode())
            and secrets.compare_digest(pwd.encode(), settings.auth_password.encode()))


@app.middleware("http")
async def basic_auth(request: Request, call_next):
    if settings.auth_password and request.url.path != "/api/health" \
            and not _authorized(request.headers.get("authorization")):
        return Response("Hace falta usuario y contraseña", status_code=401,
                        headers={"WWW-Authenticate": 'Basic realm="Plex Mover", charset="UTF-8"'})
    return await call_next(request)


def _plex_error(e: Exception) -> HTTPException:
    return HTTPException(502, f"No se pudo hablar con Plex: {e}")


# ---------------------------------------------------------------- estado y bibliotecas

@app.get("/api/health")
def health():
    """Para el healthcheck de Docker: no depende de que Plex responda."""
    return {"ok": True}


@app.get("/api/status")
def status():
    servers = []
    for srv in plexmod.servers.values():
        info = {"id": srv.id, "ok": False}
        try:
            ident = srv.identity()
            info.update(ok=True, name=srv.name, version=ident.get("version"))
        except Exception as e:  # noqa: BLE001
            info.update(name=srv.name, error=str(e))
        servers.append(info)
    ok = [s for s in servers if s["ok"]]
    return {"tmdb": bool(settings.tmdb_key), "omdb": bool(settings.omdb_key),
            "plex": bool(ok), "all_ok": len(ok) == len(servers),
            "server": ", ".join(s["name"] for s in ok), "version": ok[0]["version"] if len(ok) == 1 else None,
            "servers": servers,
            "error": "; ".join(f"{s['name']}: {s['error']}" for s in servers if not s["ok"]) or None}


@app.get("/api/sections")
def sections():
    """Bibliotecas de todos los servidores Plex y, al final, las carpetas de destino de DEST_FOLDERS."""
    secs, errors = plexmod.sections()
    if not secs and errors:
        raise HTTPException(502, "No se pudo hablar con Plex: " + "; ".join(errors))
    secs += plexmod.folders()
    for s in secs:
        srv = plexmod.server(s["key"])
        s["local"] = [srv.to_local(p) for p in s["locations"]]
        s["accessible"] = [os.path.isdir(p) for p in s["local"]]
    return secs


@app.get("/api/sections/{key}/items")
def items(key: str, refresh: bool = False):
    if plexmod.is_folder(key):
        raise HTTPException(404, "Es una carpeta sin Plex: no tiene catálogo")
    try:
        return catalog(key, force=refresh)
    except KeyError:
        raise HTTPException(404, "Biblioteca no encontrada")
    except Exception as e:  # noqa: BLE001
        raise _plex_error(e)


class RatingsReq(BaseModel):
    section: str
    keys: list[str]


@app.post("/api/ratings")
def get_ratings(req: RatingsReq):
    found = []
    for k in req.keys[:60]:
        it = find_item(req.section, k)
        if it:
            found.append({"key": k, "kind": "movie" if it["kind"] == "movie" else "show",
                          "ids": it.get("ids", {}), "ratings": it.get("ratings", {})})
    return ratings.get_many(found)


@app.get("/api/thumb")
def thumb(u: str, w: int = 120, h: int = 180, s: str = plexmod.DEFAULT_SERVER):
    """s: biblioteca ("2:5") o servidor ("2") del que es la imagen."""
    if not u.startswith("/library/"):
        raise HTTPException(400)
    try:
        srv = plexmod.server(s)
        data, ctype = srv.thumb(u, min(w, 600), min(h, 900))
    except Exception:  # noqa: BLE001
        raise HTTPException(404)
    return Response(data, media_type=ctype, headers={"Cache-Control": "public, max-age=604800"})


# ---------------------------------------------------------------- explorador de disco

@app.get("/api/browse")
def browse(section: str, loc: int = 0, path: str = ""):
    try:
        sec = plexmod.section(section)
    except Exception as e:  # noqa: BLE001
        raise _plex_error(e)
    if not sec or not (0 <= loc < len(sec["locations"])):
        raise HTTPException(404, "Ubicación no encontrada")
    root = os.path.realpath(plexmod.server(section).to_local(sec["locations"][loc]))
    target = os.path.realpath(os.path.join(root, path.lstrip("/")))
    if target != root and not target.startswith(root + "/"):
        raise HTTPException(400, "Ruta fuera de la biblioteca")
    if not os.path.isdir(target):
        raise HTTPException(404, f"No se puede leer {target} desde el contenedor")
    entries = []
    with os.scandir(target) as it:
        for e in it:
            if e.name.startswith(".") or e.name == "@eaDir" or e.name.endswith(worker.PART_SUFFIX):
                continue
            try:
                st = e.stat()
            except OSError:
                continue
            is_dir = e.is_dir()
            entry = {"name": e.name, "dir": is_dir, "mtime": st.st_mtime, "size": None if is_dir else st.st_size}
            if is_dir:
                try:
                    entry["count"] = sum(1 for n in os.listdir(e.path) if not n.startswith(".") and n != "@eaDir")
                except OSError:
                    entry["count"] = None
            entries.append(entry)
    entries.sort(key=lambda x: (not x["dir"], x["name"].lower()))
    rel = os.path.relpath(target, root)
    return {"root": root, "path": "" if rel == "." else rel, "entries": entries}


# ---------------------------------------------------------------- planes y trabajos

class PlanReq(BaseModel):
    src: str
    dst: str
    dst_location: int = 0
    selection: list[dict]


@app.post("/api/plan")
def plan(req: PlanReq):
    try:
        job_id = build_plan(req.src, req.dst, req.dst_location, req.selection)
    except PlanError as e:
        raise HTTPException(400, str(e))
    except httpx.HTTPError as e:
        raise _plex_error(e)
    except OSError as e:
        raise HTTPException(500, f"Error leyendo el disco al comprobar: {e}")
    return job_detail(job_id)


def _job_row(r) -> dict:
    j = db.row(r)
    j["counts"] = worker.job_stats_json(j["id"])
    return j


@app.get("/api/jobs")
def jobs(limit: int = 30):
    c = db.conn()
    rows = c.execute(
        "SELECT * FROM jobs WHERE status NOT IN ('blocked','needs_decision','ready') OR created_at > ? "
        "ORDER BY created_at DESC LIMIT ?", (time.time() - 86400, limit)).fetchall()
    return [_job_row(r) for r in rows]


@app.get("/api/jobs/{job_id}")
def job_detail(job_id: str):
    c = db.conn()
    r = c.execute("SELECT * FROM jobs WHERE id=?", (job_id,)).fetchone()
    if not r:
        raise HTTPException(404)
    j = _job_row(r)
    j["conflicts"] = [db.row(x) for x in c.execute("SELECT * FROM conflicts WHERE job_id=? ORDER BY id", (job_id,))]
    j["ops"] = [dict(x) for x in c.execute(
        "SELECT id, seq, item_label, src, dst, final_dst, size, same_device, conflict_id, dup_conflict_id, status, error "
        "FROM ops WHERE job_id=? ORDER BY seq", (job_id,))]
    return j


class DecisionsReq(BaseModel):
    decisions: dict[str, str]


VALID = {"exists": {"skip", "overwrite", "rename"}, "duplicate": {"skip", "proceed"}}


@app.post("/api/jobs/{job_id}/decisions")
def decide(job_id: str, req: DecisionsReq):
    c = db.conn()
    j = c.execute("SELECT status FROM jobs WHERE id=?", (job_id,)).fetchone()
    if not j:
        raise HTTPException(404)
    if j["status"] not in ("needs_decision", "ready"):
        raise HTTPException(409, "El trabajo ya no admite cambios")
    kinds = {str(r["id"]): r["kind"] for r in c.execute("SELECT id, kind FROM conflicts WHERE job_id=?", (job_id,))}
    for cid, dec in req.decisions.items():
        if cid not in kinds or dec not in VALID[kinds[cid]]:
            raise HTTPException(400, f"Decisión no válida para el conflicto {cid}")
        c.execute("UPDATE conflicts SET decision=? WHERE id=? AND job_id=?", (dec, int(cid), job_id))
    pending = c.execute("SELECT COUNT(*) FROM conflicts WHERE job_id=? AND decision IS NULL", (job_id,)).fetchone()[0]
    c.execute("UPDATE jobs SET status=? WHERE id=?", ("needs_decision" if pending else "ready", job_id))
    c.commit()
    return job_detail(job_id)


@app.post("/api/jobs/{job_id}/start")
def start(job_id: str):
    c = db.conn()
    j = c.execute("SELECT status FROM jobs WHERE id=?", (job_id,)).fetchone()
    if not j:
        raise HTTPException(404)
    if j["status"] != "ready":
        raise HTTPException(409, "Hay conflictos sin decidir o errores que impiden empezar")
    problems = space_errors(job_id)
    if problems:
        raise HTTPException(409, " ".join(problems))
    c.execute("UPDATE jobs SET status='queued', queued_at=? WHERE id=?", (time.time(), job_id))
    c.commit()
    worker.wake()
    return job_detail(job_id)


@app.post("/api/jobs/{job_id}/cancel")
def cancel(job_id: str):
    c = db.conn()
    j = c.execute("SELECT status FROM jobs WHERE id=?", (job_id,)).fetchone()
    if not j:
        raise HTTPException(404)
    if j["status"] in ("blocked", "needs_decision", "ready", "queued"):
        c.execute("UPDATE jobs SET status='cancelled', cancel_requested=1, finished_at=? WHERE id=?", (time.time(), job_id))
    elif j["status"] == "running":
        c.execute("UPDATE jobs SET cancel_requested=1 WHERE id=?", (job_id,))
    c.commit()
    return {"ok": True}


@app.delete("/api/jobs/{job_id}")
def forget(job_id: str):
    c = db.conn()
    j = c.execute("SELECT status FROM jobs WHERE id=?", (job_id,)).fetchone()
    if j and j["status"] in ("running", "queued"):
        raise HTTPException(409, "No se puede borrar un trabajo en curso")
    for t in ("ops", "conflicts"):
        c.execute(f"DELETE FROM {t} WHERE job_id=?", (job_id,))
    c.execute("DELETE FROM jobs WHERE id=?", (job_id,))
    c.commit()
    return {"ok": True}


# ---------------------------------------------------------------- web

app.mount("/static", StaticFiles(directory=STATIC), name="static")


@app.get("/")
def index():
    return FileResponse(os.path.join(STATIC, "index.html"), headers={"Cache-Control": "no-cache"})
