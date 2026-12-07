"""Motor de movimientos: cola persistente que se ejecuta en el servidor y sobrevive a reinicios."""
import errno
import json
import logging
import os
import shutil
import threading
import time

from . import db
from .config import settings
from .planner import PART_SUFFIX, VIDEO_EXT, is_junk, same_file
from . import plex as plexmod
from .plex import invalidate

log = logging.getLogger("plexmover.worker")
# Subcarpetas que se pueden borrar al limpiar una carpeta de origen vacía (nunca #recycle u otras con datos)
CLEANUP_DIRS = {"@eaDir", ".AppleDouble"}
_wake = threading.Event()


class Cancelled(Exception):
    pass


class Collision(Exception):
    pass


def wake() -> None:
    _wake.set()


def _chown(path: str) -> None:
    if settings.puid is None and settings.pgid is None:
        return
    try:
        os.chown(path, settings.puid if settings.puid is not None else -1,
                 settings.pgid if settings.pgid is not None else -1)
    except OSError:
        pass


def _makedirs(path: str) -> None:
    missing = []
    p = path
    while not os.path.isdir(p):
        missing.append(p)
        parent = os.path.dirname(p)
        if parent == p:
            break
        p = parent
    for d in reversed(missing):
        try:
            os.mkdir(d)
            _chown(d)
        except FileExistsError:
            pass


def _free_name(path: str) -> str:
    """'Peli.mkv' -> 'Peli (1).mkv'. El nuevo nombre base no lo usa ningún fichero de la carpeta
    (ni 'Peli (1).es.srt'), para que los subtítulos y demás acompañantes puedan seguir al vídeo."""
    d, name = os.path.split(path)
    stem, ext = os.path.splitext(name)
    try:
        existing = os.listdir(d)
    except OSError:
        existing = []
    n = 1
    while True:
        cand_stem = f"{stem} ({n})"
        cand = os.path.join(d, cand_stem + ext)
        if not os.path.lexists(cand) and not any(e.startswith(cand_stem + ".") for e in existing):
            return cand
        n += 1


def _fsync_dir(path: str) -> None:
    """Asegura en disco el renombrado antes de borrar el original (si el sistema de ficheros lo permite)."""
    try:
        fd = os.open(path, os.O_RDONLY)
    except OSError:
        return
    try:
        os.fsync(fd)
    except OSError:
        pass
    finally:
        os.close(fd)


def _is_video(path: str) -> bool:
    return os.path.splitext(path)[1].lower() in VIDEO_EXT


class JobRunner:
    def __init__(self, job: dict) -> None:
        self.job = job
        self.c = db.conn()
        self.done_bytes = job["done_bytes"] or 0
        self.last_flush = 0.0
        self.window: list[tuple[float, int]] = []
        self.cancel_flag = False
        # Vídeos renombrados por «Mantener ambos»: carpeta destino -> {nombre base original: nombre base nuevo}
        self.renamed: dict[str, dict[str, str]] = {}

    def cancelled(self) -> bool:
        r = self.c.execute("SELECT cancel_requested FROM jobs WHERE id=?", (self.job["id"],)).fetchone()
        return bool(r and r[0])

    def progress(self, n: int, current: str | None = None, force: bool = False) -> None:
        self.done_bytes += n
        now = time.time()
        self.window.append((now, n))
        self.window = [w for w in self.window if now - w[0] < 5]
        if force or now - self.last_flush > 0.7:
            span = max(now - self.window[0][0], 0.5) if self.window else 1
            speed = sum(w[1] for w in self.window) / span
            sets, args = "done_bytes=?, speed=?", [self.done_bytes, speed]
            if current is not None:
                sets += ", current_file=?"
                args.append(current)
            self.c.execute(f"UPDATE jobs SET {sets} WHERE id=?", (*args, self.job["id"]))
            self.c.commit()
            self.last_flush = now
            self.cancel_flag = self.cancelled()

    # --- movimiento de un fichero -------------------------------------------
    def move(self, src: str, dst: str, overwrite: bool, same_dev: bool) -> None:
        if os.path.lexists(dst) and same_file(src, dst):
            # Mismo fichero visto por dos rutas: «sobrescribir» borraría la única copia
            raise OSError("Origen y destino son el mismo fichero físico: no se mueve para no perderlo")
        _makedirs(os.path.dirname(dst))
        if same_dev:
            try:
                if overwrite:
                    os.replace(src, dst)
                else:
                    # link + unlink: falla si el destino existe -> nunca sobrescribe
                    try:
                        os.link(src, dst)
                    except FileExistsError:
                        raise Collision()
                    except OSError as e:
                        if e.errno == errno.EXDEV:
                            raise
                        # El sistema de ficheros no admite enlaces duros (p. ej. SMB): renombrado normal
                        if os.path.lexists(dst):
                            raise Collision()
                        os.rename(src, dst)
                    else:
                        try:
                            os.unlink(src)
                        except OSError as e:
                            # Deshacemos el enlace para no dejar el fichero en las dos bibliotecas
                            try:
                                os.unlink(dst)
                            except OSError:
                                pass
                            raise OSError(f"No se pudo borrar el original ({e.strerror or e}); "
                                          "no se ha movido") from e
                self.progress(os.path.getsize(dst), force=True)
                return
            except OSError as e:
                if e.errno != errno.EXDEV:
                    raise
                # Mismo disco "aparente" pero montajes distintos: copiamos
        self.copy(src, dst, overwrite)

    def copy(self, src: str, dst: str, overwrite: bool) -> None:
        tmp = dst + PART_SUFFIX
        chunk = settings.chunk_mb * 1024 * 1024
        copied = 0
        try:
            with open(src, "rb") as fi, open(tmp, "wb") as fo:
                while True:
                    buf = fi.read(chunk)
                    if not buf:
                        break
                    fo.write(buf)
                    copied += len(buf)
                    self.progress(len(buf))
                    if self.cancel_flag:
                        raise Cancelled()
                fo.flush()
                os.fsync(fo.fileno())
            if os.path.getsize(tmp) != os.path.getsize(src):
                raise OSError("El tamaño copiado no coincide con el original")
            try:
                os.utime(tmp, (os.stat(src).st_atime, os.stat(src).st_mtime))
            except OSError:
                pass
            _chown(tmp)
            if overwrite:
                os.replace(tmp, dst)
            else:
                if os.path.lexists(dst):
                    raise Collision()
                os.rename(tmp, dst)
            _fsync_dir(os.path.dirname(dst))
        except BaseException:
            self.done_bytes -= copied
            try:
                os.remove(tmp)
            except OSError:
                pass
            raise
        try:
            os.remove(src)
        except OSError as e:
            self.done_bytes -= copied
            if overwrite:
                # La versión antigua del destino ya se ha sustituido: no se puede deshacer
                raise OSError(f"Copiado, pero no se pudo borrar el original ({e.strerror or e}): "
                              "el fichero está ahora en origen y en destino") from e
            # Deshacemos la copia: el original sigue intacto en origen
            try:
                os.remove(dst)
            except OSError:
                pass
            raise OSError(f"No se pudo borrar el original ({e.strerror or e}); se ha deshecho la copia") from e

    # --- trabajo completo ----------------------------------------------------
    def run(self) -> None:
        jid = self.job["id"]
        c = self.c
        decisions = {r["id"]: r["decision"] for r in c.execute("SELECT id, decision FROM conflicts WHERE job_id=?", (jid,))}
        ops = [dict(r) for r in c.execute("SELECT * FROM ops WHERE job_id=? ORDER BY seq", (jid,))]
        moved_src_dirs: set[str] = set()
        refresh_dst: set[str] = set()
        refresh_src: set[str] = set()
        outcome = "done"
        failed_stems: set[str] = set()   # vídeos que no se movieron: sus acompañantes se quedan con ellos
        failed_dirs: set[str] = set()    # carpetas con algún vídeo sin mover (los extras de carpeta se quedan)
        self.job_video_stems = {os.path.splitext(o["src"])[0] for o in ops
                                if os.path.splitext(o["src"])[1].lower() in VIDEO_EXT}
        try:
            for op in ops:
                if op["status"] == "done":
                    # Movido en una ejecución anterior (p. ej. antes de un reinicio): reescanear igualmente
                    final = op["final_dst"] or op["dst"]
                    moved_src_dirs.add(os.path.dirname(op["src"]))
                    refresh_src.add(os.path.dirname(op["src"]))
                    refresh_dst.add(os.path.dirname(final))
                    if _is_video(op["src"]) and final != op["dst"]:
                        self._remember_rename(op["dst"], final)
                    continue
                if op["status"] in ("skipped", "failed"):
                    continue
                if self.cancel_flag or self.cancelled():
                    raise Cancelled()
                decision = decisions.get(op["conflict_id"]) if op["conflict_id"] else None
                dup_decision = decisions.get(op["dup_conflict_id"]) if op["dup_conflict_id"] else None
                if decision == "skip" or dup_decision == "skip":
                    c.execute("UPDATE ops SET status='skipped' WHERE id=?", (op["id"],))
                    self.progress(op["size"], force=True)
                    continue
                is_video = os.path.splitext(op["src"])[1].lower() in VIDEO_EXT
                src_dir, src_name = os.path.split(op["src"])
                if not is_video and src_dir in failed_dirs and self._stays_with_video(src_dir, src_name, failed_stems):
                    c.execute("UPDATE ops SET status='skipped', error=? WHERE id=?",
                              ("Se queda en origen junto a su vídeo, que no se pudo mover", op["id"]))
                    self.progress(op["size"], force=True)
                    c.commit()
                    continue
                dst = op["dst"]
                overwrite = decision == "overwrite"
                followed = None if is_video else self._follow_rename(dst)
                if followed:
                    # Su vídeo se renombró («Mantener ambos»): el acompañante lo sigue con el mismo nombre base
                    dst, overwrite = followed, False
                elif decision == "rename" and os.path.lexists(dst):
                    dst = _free_name(dst)
                    if is_video:
                        self._remember_rename(op["dst"], dst)
                c.execute("UPDATE ops SET status='running', final_dst=? WHERE id=?", (dst, op["id"]))
                self.progress(0, current=op["src"], force=True)
                try:
                    if not os.path.isfile(op["src"]):
                        raise OSError("El fichero de origen ya no existe")
                    if not overwrite and os.path.lexists(dst):
                        raise Collision()
                    self.move(op["src"], dst, overwrite, bool(op["same_device"]))
                    c.execute("UPDATE ops SET status='done' WHERE id=?", (op["id"],))
                    moved_src_dirs.add(os.path.dirname(op["src"]))
                    refresh_src.add(os.path.dirname(op["src"]))
                    refresh_dst.add(os.path.dirname(dst))
                except Collision:
                    if is_video:
                        failed_stems.add(os.path.splitext(op["src"])[0])
                        failed_dirs.add(src_dir)
                    outcome = "done_with_errors"
                    c.execute("UPDATE ops SET status='failed', error=? WHERE id=?",
                              ("Apareció un fichero en destino después de la comprobación: no se ha sobrescrito", op["id"]))
                    self.progress(op["size"], force=True)  # cuenta como procesado para que la barra llegue al 100 %
                except Cancelled:
                    c.execute("UPDATE ops SET status='pending' WHERE id=?", (op["id"],))
                    raise
                except OSError as e:
                    if is_video:
                        failed_stems.add(os.path.splitext(op["src"])[0])
                        failed_dirs.add(src_dir)
                    outcome = "done_with_errors"
                    c.execute("UPDATE ops SET status='failed', error=? WHERE id=?", (str(e), op["id"]))
                    self.progress(op["size"], force=True)
                c.commit()
        except Cancelled:
            outcome = "cancelled"

        self._cleanup_dirs(moved_src_dirs)
        self._refresh(self.job["src_section"], refresh_src)
        self._refresh(self.job["dst_section"], refresh_dst)
        invalidate(self.job["src_section"])
        invalidate(self.job["dst_section"])
        c.execute("UPDATE jobs SET status=?, finished_at=?, current_file=NULL, speed=0, done_bytes=? WHERE id=?",
                  (outcome, time.time(), self.done_bytes, jid))
        c.commit()

    def _remember_rename(self, old: str, new: str) -> None:
        d = os.path.dirname(old)
        old_stem = os.path.splitext(os.path.basename(old))[0]
        new_stem = os.path.splitext(os.path.basename(new))[0]
        self.renamed.setdefault(d, {})[old_stem] = new_stem

    def _follow_rename(self, dst: str) -> str | None:
        d, name = os.path.split(dst)
        for old, new in sorted(self.renamed.get(d, {}).items(), key=lambda kv: len(kv[0]), reverse=True):
            if name.startswith(old + "."):
                return os.path.join(d, new + name[len(old):])
        return None

    def _stays_with_video(self, src_dir: str, name: str, failed_stems: set[str]) -> bool:
        """Un acompañante se queda si es de un vídeo que falló, o si es un extra de carpeta (poster.jpg...)
        que no pertenece a ningún vídeo concreto y en la carpeta queda algún vídeo sin mover."""
        stems_here = [os.path.basename(st) for st in failed_stems if os.path.dirname(st) == src_dir]
        if any(name.startswith(st + ".") for st in stems_here):
            return True
        try:
            videos = [os.path.splitext(n)[0] for n in os.listdir(src_dir) if os.path.splitext(n)[1].lower() in VIDEO_EXT]
        except OSError:
            videos = []
        job_here = [os.path.basename(st) for st in self.job_video_stems if os.path.dirname(st) == src_dir]
        belongs_to_some_video = any(name.startswith(v + ".") for v in videos + stems_here + job_here)
        return not belongs_to_some_video

    def _cleanup_dirs(self, dirs: set[str]) -> None:
        """Borra carpetas de origen que hayan quedado vacías (sin subir más allá de la raíz de la biblioteca)."""
        try:
            sec = plexmod.section(self.job["src_section"])
            srv = plexmod.server(self.job["src_section"])
            roots = {srv.to_local(p).rstrip("/") for p in sec["locations"]} if sec else set()
        except Exception:  # noqa: BLE001
            roots = set()
        if not roots:
            return
        for d in sorted(dirs, key=len, reverse=True):
            p = d.rstrip("/")
            while p and p not in roots and any(p.startswith(r + "/") for r in roots):
                try:
                    leftovers = [n for n in os.listdir(p) if n not in CLEANUP_DIRS and not is_junk(n)]
                    if leftovers:
                        break
                    for n in os.listdir(p):
                        full = os.path.join(p, n)
                        if os.path.isdir(full):
                            shutil.rmtree(full)  # @eaDir de Synology y similares
                        else:
                            os.remove(full)
                    os.rmdir(p)
                except OSError:
                    break
                p = os.path.dirname(p)

    def _refresh(self, section: str, dirs: set[str]) -> None:
        # Reescaneo parcial: una llamada por carpeta de primer nivel (serie o película).
        # Una carpeta de DEST_FOLDERS no es de Plex: su Plex la verá en el próximo escaneo.
        if plexmod.is_folder(section):
            return
        try:
            sec = plexmod.section(section)
            srv, raw = plexmod.split(section)
        except Exception:  # noqa: BLE001
            return
        if not sec:
            return
        roots = [srv.to_local(p).rstrip("/") for p in sec["locations"]]
        targets = set()
        for d in dirs:
            root = next((r for r in roots if d == r or d.startswith(r + "/")), None)
            if not root:
                continue
            rel = os.path.relpath(d, root)
            top = root if rel == "." else os.path.join(root, rel.split(os.sep)[0])
            targets.add(top if os.path.isdir(top) else root)
        for t in targets:
            try:
                srv.refresh(raw, srv.to_plex(t))
            except Exception as e:  # noqa: BLE001
                log.warning("No se pudo reescanear %s: %s", t, e)


def recover() -> None:
    """Al arrancar: lo que estaba en curso vuelve a la cola y se limpian copias a medias."""
    c = db.conn()
    rows = c.execute(
        "SELECT o.id, o.src, o.dst, o.final_dst, o.size, c.decision FROM ops o "
        "LEFT JOIN conflicts c ON c.id = o.conflict_id WHERE o.status='running'").fetchall()
    for r in rows:
        for p in {r["final_dst"], r["dst"]}:
            if p and os.path.exists(p + PART_SUFFIX):
                try:
                    os.remove(p + PART_SUFFIX)
                except OSError:
                    pass
        try:
            finished = _finish_interrupted(r)
        except OSError as e:
            log.warning("No se pudo completar al arrancar %s: %s", r["src"], e)
            finished = False
        status = "done" if finished else "pending"
        c.execute("UPDATE ops SET status=? WHERE id=?", (status, r["id"]))
    # done_bytes se recalcula con lo ya terminado
    for j in c.execute("SELECT id FROM jobs WHERE status='running'").fetchall():
        done = c.execute("SELECT COALESCE(SUM(size),0) FROM ops WHERE job_id=? AND status IN ('done','skipped','failed')",
                         (j["id"],)).fetchone()[0]
        c.execute("UPDATE jobs SET status='queued', done_bytes=?, current_file=NULL, speed=0 WHERE id=?", (done, j["id"]))
    c.commit()


def _finish_interrupted(op) -> bool:
    """¿El movimiento llegó a hacerse antes del reinicio? Si es así, completa lo que falte y devuelve True."""
    src, dst = op["src"], op["final_dst"] or op["dst"]
    if not os.path.isfile(dst):
        return False
    if not os.path.lexists(src):
        # El origen ya no está y el destino sí: el renombrado o la copia terminaron
        return os.path.getsize(dst) == op["size"]
    if same_file(src, dst):
        # Se cortó entre link y unlink
        os.unlink(src)
        return True
    if op["decision"] == "overwrite":
        # No se puede saber si el destino es ya la copia nueva: se repite (el original sigue en origen)
        return False
    s, d = os.stat(src), os.stat(dst)
    if s.st_size == d.st_size and int(s.st_mtime) == int(d.st_mtime):
        # Copia completa (se le pone la fecha del original) y se cortó antes de borrar el original
        os.remove(src)
        return True
    return False


def loop() -> None:
    db.init()
    recover()
    c = db.conn()
    while True:
        r = c.execute("SELECT * FROM jobs WHERE status='queued' ORDER BY queued_at LIMIT 1").fetchone()
        if not r:
            _wake.wait(3)
            _wake.clear()
            continue
        job = dict(r)
        if job["cancel_requested"]:
            c.execute("UPDATE jobs SET status='cancelled', finished_at=? WHERE id=?", (time.time(), job["id"]))
            c.commit()
            continue
        c.execute("UPDATE jobs SET status='running', started_at=COALESCE(started_at, ?) WHERE id=?", (time.time(), job["id"]))
        c.commit()
        try:
            JobRunner(job).run()
        except Exception as e:  # noqa: BLE001
            log.exception("Trabajo %s falló", job["id"])
            c.execute("UPDATE jobs SET status='failed', message=?, finished_at=? WHERE id=?",
                      (str(e), time.time(), job["id"]))
            c.commit()


def start() -> None:
    threading.Thread(target=loop, name="mover", daemon=True).start()


def job_stats_json(job_id: str) -> dict:
    c = db.conn()
    out = {}
    for r in c.execute("SELECT status, COUNT(*) n FROM ops WHERE job_id=? GROUP BY status", (job_id,)):
        out[r["status"]] = r["n"]
    return out

