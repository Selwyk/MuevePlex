"""Construye el plan de movimiento y detecta TODOS los conflictos antes de mover nada."""
import json
import os
import shutil
import time
import uuid

from . import db
from .config import settings
from .plex import plex, _parts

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
            for base, _, names in os.walk(d):
                for n in names:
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
                if n != name and n.startswith(stem + ".") and not _is_video(n):
                    out.add(os.path.join(d, n))
        except OSError:
            pass
    return sorted(out)


def _media_files(kind: str, key: str) -> tuple[str, list[str]]:
    if kind == "movie":
        md = plex.metadata(key)
        if not md:
            raise PlanError(f"El elemento {key} ya no existe en Plex")
        label = f"{md.get('title')} ({md.get('year')})" if md.get("year") else md.get("title")
        return label, [p["file"] for p in _parts(md) if p.get("file")]
    md = plex.metadata(key)
    if not md:
        raise PlanError(f"La temporada {key} ya no existe en Plex")
    label = f"{md.get('parentTitle')} · {md.get('title')}"
    files = [p["file"] for e in plex.children(key) for p in _parts(e) if p.get("file")]
    return label, files


def _dest_index(dst_section: dict) -> dict:
    from .plex import catalog
    idx = {"guid": {}, "season": {}}
    for it in catalog(dst_section["key"])["items"]:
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
    src = plex.section(src_key)
    dst = plex.section(dst_key)
    if not src or not dst:
        raise PlanError("Biblioteca de origen o destino no encontrada")
    if src["type"] != dst["type"]:
        raise PlanError("Origen y destino deben ser del mismo tipo (películas o series)")
    if not selection:
        raise PlanError("No hay nada seleccionado")
    src_roots = [settings.to_local(p) for p in src["locations"]]
    dst_locs = [settings.to_local(p) for p in dst["locations"]]
    if not (0 <= dst_location < len(dst_locs)):
        raise PlanError("Ubicación de destino no válida")
    dst_root = dst_locs[dst_location]
    if not os.path.isdir(dst_root):
        raise PlanError(f"La carpeta de destino {dst_root} no es accesible desde el contenedor (revisa los volúmenes y PATH_MAP)")

    from .plex import catalog
    src_index: dict[str, dict] = {}
    for it in catalog(src["key"])["items"]:
        src_index[it["key"]] = it
        for s in it.get("seasons", []):
            src_index[s["key"]] = {**s, "show": it["title"]}
    dest_idx = _dest_index(dst)
    errors: list[str] = []
    ops: list[dict] = []
    conflicts: list[dict] = []
    seen_dst: set[str] = set()
    items_summary = []

    for sel in selection:
        kind, key = sel["kind"], str(sel["key"])
        try:
            label, plex_files = _media_files(kind, key)
        except PlanError as e:
            errors.append(str(e))
            continue
        local_media = [settings.to_local(f) for f in plex_files]
        missing = [f for f in local_media if not os.path.isfile(f)]
        if not local_media:
            errors.append(f"{label}: Plex no devuelve ficheros")
            continue
        if missing:
            errors.append(f"{label}: no se encuentra en disco {missing[0]} (¿falta un volumen o PATH_MAP?)")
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
            if target in seen_dst:
                continue
            seen_dst.add(target)
            st = os.stat(f)
            op = {"item_key": key, "item_label": label, "src": f, "dst": target, "size": st.st_size,
                  "same_device": same_device(f, target), "conflict": None, "dup": dup_id}
            item_bytes += st.st_size
            if os.path.isdir(target):
                errors.append(f"{label}: en destino existe una carpeta con el nombre del fichero {target}")
            elif os.path.lexists(target):
                dst_st = os.stat(target)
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
        (job_id, time.time(), status, src["key"], src["title"], dst["key"], dst["title"], dst_root,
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
