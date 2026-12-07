"""Construye el plan de movimiento y detecta TODOS los conflictos antes de mover nada."""
import json
import os
import shutil
import time
import uuid

from . import db
from .config import settings
from . import plex as plexmod
from .plex import _parts

# Ficheros y carpetas que nunca se mueven: miniaturas de Synology, basura de macOS/Windows y copias a medias
JUNK_DIRS = {"@eaDir", "#recycle", "#snapshot", ".AppleDouble"}
JUNK_FILES = {".DS_Store", "Thumbs.db", "desktop.ini"}
PART_SUFFIX = ".plexmover-part"

VIDEO_EXT = {".mkv", ".mp4", ".avi", ".m4v", ".mov", ".wmv", ".ts", ".m2ts", ".mpg", ".mpeg", ".webm", ".flv", ".iso", ".vob"}


class PlanError(Exception):
    pass


def existing_ancestor(path: str) -> str:
    p = path
    while not os.path.exists(p):
        parent = os.path.dirname(p)
        if parent == p:
            break
        p = parent
    return p


def same_file(a: str, b: str) -> bool:
    """True si las dos rutas apuntan al mismo fichero físico (aunque se vea por montajes o enlaces distintos)."""
    try:
        return os.path.samefile(a, b)
    except OSError:
        return False


def same_device(a: str, b: str) -> bool:
    try:
        return os.stat(a).st_dev == os.stat(existing_ancestor(b)).st_dev
    except OSError:
        return False


def _root_for(path: str, roots: list[str]) -> str | None:
    best = None
    for r in roots:
        if path == r or path.startswith(r.rstrip("/") + "/"):
            if best is None or len(r) > len(best):
                best = r
    return best


def is_junk(name: str) -> bool:
    return name in JUNK_FILES or name.startswith("._") or name.endswith(PART_SUFFIX)


def _is_video(name: str) -> bool:
    return os.path.splitext(name)[1].lower() in VIDEO_EXT


def _files_for_unit(media_files: list[str], src_root: str) -> list[str]:
    """Si los vídeos están solos en su carpeta (p.ej. 'Season 02' o 'Película (2020)'), se mueve la carpeta
    entera (subtítulos, carátulas, nfo...). Si comparten carpeta con otros vídeos, solo el vídeo y sus
    ficheros hermanos con el mismo nombre base."""
    dirs = {os.path.dirname(f) for f in media_files}
    if len(dirs) == 1:
        d = dirs.pop()
        if d.rstrip("/") != src_root.rstrip("/"):
            all_files, videos = [], set()
            for base, subdirs, names in os.walk(d):
                subdirs[:] = [x for x in subdirs if x not in JUNK_DIRS]
                for n in names:
                    if is_junk(n):
                        continue
                    full = os.path.join(base, n)
                    all_files.append(full)
                    if _is_video(n):
                        videos.add(full)
            if videos <= set(media_files):
                return sorted(all_files)
    out = set()
    for f in media_files:
        out.add(f)
        d, name = os.path.split(f)
        stem = os.path.splitext(name)[0]
        try:
            for n in os.listdir(d):
                if n != name and n.startswith(stem + ".") and not _is_video(n) and not is_junk(n):
                    out.add(os.path.join(d, n))
        except OSError:
            pass
    return sorted(out)


def _media_files(srv, kind: str, key: str) -> tuple[str, list[str]]:
    if kind == "movie":
        md = srv.metadata(key)
        if not md:
            raise PlanError(f"El elemento {key} ya no existe en Plex")
        label = f"{md.get('title')} ({md.get('year')})" if md.get("year") else md.get("title")
        return label, [p["file"] for p in _parts(md) if p.get("file")]
    md = srv.metadata(key)
    if not md:
        raise PlanError(f"La temporada {key} ya no existe en Plex")
    label = f"{md.get('parentTitle')} · {md.get('title')}"
    files = [p["file"] for e in srv.children(key) for p in _parts(e) if p.get("file")]
    return label, files


def _dest_index(dst_section: dict) -> dict:
    idx = {"guid": {}, "season": {}}
    for it in plexmod.catalog(dst_section["key"])["items"]:
        if it["kind"] == "movie":
            if it.get("guid"):
                idx["guid"][it["guid"]] = it
        else:
            for s in it["seasons"]:
                if s.get("guid"):
                    idx["guid"][s["guid"]] = {**s, "show": it["title"]}
                idx["season"][((it["title"] or "").lower(), s.get("index"))] = {**s, "show": it["title"]}
    return idx


def build_plan(src_key: str, dst_key: str, dst_location: int, selection: list[dict]) -> str:
    src = plexmod.section(src_key)
    dst = plexmod.section(dst_key)
    if not src or not dst:
        raise PlanError("Biblioteca de origen o destino no encontrada")
    if src.get("folder"):
        raise PlanError("El origen tiene que ser una biblioteca de Plex")
    if not dst.get("folder") and src["type"] != dst["type"]:
        raise PlanError("Origen y destino deben ser del mismo tipo (películas o series)")
    if not selection:
        raise PlanError("No hay nada seleccionado")
    if src["key"] == dst["key"]:
        raise PlanError("Origen y destino son la misma biblioteca")
    src_srv, dst_srv = plexmod.server(src["key"]), plexmod.server(dst["key"])
    src_roots = [src_srv.to_local(p) for p in src["locations"]]
    dst_locs = [dst_srv.to_local(p) for p in dst["locations"]]
    if not (0 <= dst_location < len(dst_locs)):
        raise PlanError("Ubicación de destino no válida")
    dst_root = dst_locs[dst_location]
    if not os.path.isdir(dst_root):
        raise PlanError(f"La carpeta de destino {dst_root} no es accesible desde el contenedor (revisa los volúmenes y el PATH_MAP de ese servidor)")

    src_index: dict[str, dict] = {}
    for it in plexmod.catalog(src["key"])["items"]:
        src_index[it["key"]] = it
        for s in it.get("seasons", []):
            src_index[s["key"]] = {**s, "show": it["title"]}
    # En una carpeta sin Plex no se pueden detectar duplicados por contenido, solo ficheros con el mismo nombre
    dest_idx = {"guid": {}, "season": {}} if dst.get("folder") else _dest_index(dst)
    errors: list[str] = []
    ops: list[dict] = []
    conflicts: list[dict] = []
    seen_dst: dict[str, str] = {}  # destino -> origen
    items_summary = []

    for sel in selection:
        kind, key = sel["kind"], str(sel["key"])
        try:
            label, plex_files = _media_files(src_srv, kind, key)
        except PlanError as e:
            errors.append(str(e))
            continue
        local_media = [src_srv.to_local(f) for f in plex_files]
        missing = [f for f in local_media if not os.path.isfile(f)]
        if not local_media:
            errors.append(f"{label}: Plex no devuelve ficheros")
            continue
        if missing:
            errors.append(f"{label}: no se encuentra en disco {missing[0]} (¿falta un volumen o el PATH_MAP de ese servidor?)")
            continue
        root = _root_for(local_media[0], src_roots)
        if not root:
            errors.append(f"{label}: {local_media[0]} no está dentro de ninguna carpeta de la biblioteca de origen")
            continue

        # Duplicado de contenido: el mismo elemento ya existe en la biblioteca de destino
        dup_id = None
        info = src_index.get(key, {})
        dup = dest_idx["guid"].get(info.get("guid")) if info.get("guid") else None
        if not dup and kind == "season" and info.get("show"):
            dup = dest_idx["season"].get((info["show"].lower(), info.get("index")))
        if dup:
            dup_id = len(conflicts)
            conflicts.append({"kind": "duplicate", "item_key": key, "item_label": label, "detail": {
                "dest_title": dup.get("show", dup.get("title")) if kind == "season" else dup.get("title"),
                "dest_season": dup.get("title") if kind == "season" else None,
                "dest_files": dup.get("files"), "dest_size": dup.get("size"),
                "dest_leaf": dup.get("leafCount"),
            }})

        files = _files_for_unit(local_media, root)
        # Vídeos primero: si uno falla, sus acompañantes (subtítulos, nfo...) no se separan de él
        files.sort(key=lambda f: (not _is_video(f), f))
        item_bytes = 0
        for f in files:
            rel = os.path.relpath(f, root)
            target = os.path.join(dst_root, rel)
            if os.path.abspath(target) == os.path.abspath(f) or same_file(f, target):
                errors.append(f"{label}: origen y destino son el mismo fichero físico ({target}); "
                              "revisa que las bibliotecas no apunten a la misma carpeta por montajes distintos")
                continue
            prev = seen_dst.get(target)
            if prev is not None:
                if prev != f:
                    errors.append(f"{label}: {f} y {prev} irían al mismo destino {target}")
                continue
            seen_dst[target] = f
            try:
                st = os.stat(f)
            except OSError as e:
                errors.append(f"{label}: no se puede leer {f} ({e.strerror or e})")
                continue
            op = {"item_key": key, "item_label": label, "src": f, "dst": target, "size": st.st_size,
                  "same_device": same_device(f, target), "conflict": None, "dup": dup_id}
            item_bytes += st.st_size
            if os.path.isdir(target):
                errors.append(f"{label}: en destino existe una carpeta con el nombre del fichero {target}")
            elif os.path.islink(target) and not os.path.exists(target):
                errors.append(f"{label}: en destino hay un enlace simbólico roto con el mismo nombre: {target}")
            elif os.path.lexists(target):
                try:
                    dst_st = os.stat(target)
                except OSError as e:
                    errors.append(f"{label}: no se puede leer el fichero de destino {target} ({e.strerror or e})")
                    continue
                op["conflict"] = len(conflicts)
                conflicts.append({"kind": "exists", "item_key": key, "item_label": label, "detail": {
                    "src": f, "dst": target, "src_size": st.st_size, "dst_size": dst_st.st_size,
                    "src_mtime": st.st_mtime, "dst_mtime": dst_st.st_mtime,
                }})
            ops.append(op)
        items_summary.append({"key": key, "kind": kind, "label": label, "files": len(files), "size": item_bytes})

    # Espacio libre en destino (solo cuenta lo que hay que copiar entre discos)
    need: dict[int, int] = {}
    where: dict[int, str] = {}
    for op in ops:
        if not op["same_device"]:
            anc = existing_ancestor(op["dst"])
            dev = os.stat(anc).st_dev
            need[dev] = need.get(dev, 0) + op["size"]
            where[dev] = anc
    space = []
    for dev, bytes_needed in need.items():
        free = shutil.disk_usage(where[dev]).free
        space.append({"path": where[dev], "needed": bytes_needed, "free": free})
        if bytes_needed + settings.free_space_margin_gb * 1024**3 > free:
            errors.append(f"No hay espacio suficiente en destino: hacen falta {bytes_needed/1024**3:.1f} GB "
                          f"y hay {free/1024**3:.1f} GB libres (margen {settings.free_space_margin_gb:g} GB)")

    total = sum(o["size"] for o in ops)
    stats = {
        "items": len(items_summary), "files": len(ops), "bytes": total,
        "same_device_bytes": sum(o["size"] for o in ops if o["same_device"]),
        "copy_bytes": sum(o["size"] for o in ops if not o["same_device"]),
        "space": space,
        "conflicts_exists": sum(1 for c in conflicts if c["kind"] == "exists"),
        "conflicts_duplicate": sum(1 for c in conflicts if c["kind"] == "duplicate"),
    }
    if errors:
        status = "blocked"
    elif conflicts:
        status = "needs_decision"
    else:
        status = "ready"

    job_id = uuid.uuid4().hex[:12]
    c = db.conn()
    c.execute(
        "INSERT INTO jobs(id, created_at, status, src_section, src_title, dst_section, dst_title, dst_root, "
        "items_json, errors_json, stats_json, total_bytes) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
        (job_id, time.time(), status, src["key"], src["label"], dst["key"], dst["label"], dst_root,
         json.dumps(items_summary), json.dumps(errors), json.dumps(stats), total))
    conflict_ids = []
    for cf in conflicts:
        cur = c.execute("INSERT INTO conflicts(job_id, kind, item_key, item_label, detail_json) VALUES (?,?,?,?,?)",
                        (job_id, cf["kind"], cf["item_key"], cf["item_label"], json.dumps(cf["detail"])))
        conflict_ids.append(cur.lastrowid)
    for seq, op in enumerate(ops):
        c.execute(
            "INSERT INTO ops(job_id, seq, item_key, item_label, src, dst, size, same_device, conflict_id, dup_conflict_id) "
            "VALUES (?,?,?,?,?,?,?,?,?,?)",
            (job_id, seq, op["item_key"], op["item_label"], op["src"], op["dst"], op["size"], int(op["same_device"]),
             conflict_ids[op["conflict"]] if op["conflict"] is not None else None,
             conflict_ids[op["dup"]] if op["dup"] is not None else None))
    c.commit()
    return job_id


def space_errors(job_id: str) -> list[str]:
    """Antes de poner un trabajo en cola: ¿cabe lo que queda por copiar, sumando lo que ya hay en cola?
    El espacio se comprobó al planificar, pero puede haber pasado tiempo o haber otros trabajos esperando."""
    c = db.conn()
    rows = c.execute(
        "SELECT o.job_id, o.dst, o.size FROM ops o JOIN jobs j ON j.id = o.job_id "
        "LEFT JOIN conflicts cf ON cf.id = o.conflict_id LEFT JOIN conflicts dp ON dp.id = o.dup_conflict_id "
        "WHERE o.same_device = 0 AND o.status IN ('pending', 'running') "
        "AND (o.job_id = ? OR j.status IN ('queued', 'running')) "
        "AND COALESCE(cf.decision, '') != 'skip' AND COALESCE(dp.decision, '') != 'skip'",
        (job_id,)).fetchall()
    need: dict[int, int] = {}
    where: dict[int, str] = {}
    for r in rows:
        try:
            anc = existing_ancestor(r["dst"])
            dev = os.stat(anc).st_dev
        except OSError:
            continue
        need[dev] = need.get(dev, 0) + (r["size"] or 0)
        where.setdefault(dev, anc)
    errors = []
    margin = settings.free_space_margin_gb * 1024**3
    for dev, bytes_needed in need.items():
        free = shutil.disk_usage(where[dev]).free
        if bytes_needed + margin > free:
            errors.append(f"No hay espacio suficiente en {where[dev]}: entre este trabajo y los que ya están en cola "
                          f"hacen falta {bytes_needed/1024**3:.1f} GB y hay {free/1024**3:.1f} GB libres "
                          f"(margen {settings.free_space_margin_gb:g} GB)")
    return errors
