"""Puntuaciones externas (TMDb y OMDb para IMDb y Rotten Tomatoes), con caché en SQLite."""
import json
import time
from concurrent.futures import ThreadPoolExecutor

import httpx

from . import db
from .config import settings

_http = httpx.Client(timeout=15)
_pool = ThreadPoolExecutor(max_workers=8)


def _tmdb(path: str, **params) -> dict:
    key = settings.tmdb_key
    headers = {}
    if len(key) > 40:  # token de lectura v4
        headers["Authorization"] = f"Bearer {key}"
    else:
        params["api_key"] = key
    r = _http.get(f"https://api.themoviedb.org/3{path}", params=params, headers=headers)
    r.raise_for_status()
    return r.json()


RETRY_FAILED_AFTER = 3600  # si una consulta falla (red, límite diario...), se reintenta en 1 h y no en días

# Respuestas de OMDb que significan «no hay datos», no un fallo
_OMDB_NOT_FOUND = ("not found", "incorrect imdb id")


def _fetch(kind: str, ids: dict) -> tuple[dict, bool]:
    """Devuelve (notas, completo). completo=False si alguna fuente falló y conviene reintentar pronto."""
    out: dict = {}
    complete = True
    imdb, tmdb = ids.get("imdb"), ids.get("tmdb")
    media = "movie" if kind == "movie" else "tv"
    if settings.tmdb_key:
        try:
            if not tmdb and imdb:
                found = _tmdb(f"/find/{imdb}", external_source="imdb_id")
                hits = found.get("movie_results" if media == "movie" else "tv_results") or []
                if hits:
                    tmdb = str(hits[0]["id"])
            if not tmdb and ids.get("tvdb") and media == "tv":
                found = _tmdb(f"/find/{ids['tvdb']}", external_source="tvdb_id")
                hits = found.get("tv_results") or []
                if hits:
                    tmdb = str(hits[0]["id"])
            if tmdb:
                d = _tmdb(f"/{media}/{tmdb}", append_to_response="external_ids")
                if d.get("vote_count"):
                    out["tmdb"] = round(float(d.get("vote_average", 0)), 1)
                out["tmdb_id"] = tmdb
                imdb = imdb or (d.get("external_ids") or {}).get("imdb_id") or d.get("imdb_id")
        except httpx.HTTPStatusError as e:
            if e.response.status_code != 404:
                complete = False
        except httpx.HTTPError:
            complete = False
    if settings.omdb_key and imdb:
        try:
            r = _http.get("https://www.omdbapi.com/", params={"i": imdb, "apikey": settings.omdb_key})
            d = r.json()
            if d.get("Response") != "True":
                # p. ej. "Request limit reached!" o clave no válida: no es que no haya notas
                if not any(x in str(d.get("Error", "")).lower() for x in _OMDB_NOT_FOUND):
                    complete = False
            else:
                if d.get("imdbRating") not in (None, "N/A"):
                    out["imdb"] = float(d["imdbRating"])
                for rt in d.get("Ratings", []):
                    if rt.get("Source") == "Rotten Tomatoes":
                        out["rt"] = int(rt["Value"].rstrip("%"))
        except (httpx.HTTPError, ValueError):
            complete = False
    if imdb:
        out["imdb_id"] = imdb
    return out, complete


def _cache_key(kind: str, ids: dict) -> str | None:
    for k in ("imdb", "tmdb", "tvdb"):
        if ids.get(k):
            return f"{kind}:{k}:{ids[k]}"
    return None


def get_many(items: list[dict]) -> dict[str, dict]:
    """items: [{key, kind, ids, ratings}] -> {key: ratings fusionadas}."""
    result: dict[str, dict] = {}
    todo = []
    c = db.conn()
    ttl = settings.ratings_ttl_days * 86400
    for it in items:
        merged = dict(it.get("ratings") or {})
        result[it["key"]] = merged
        if all(k in merged for k in ("imdb", "rt", "tmdb")):
            continue
        ck = _cache_key(it["kind"], it.get("ids") or {})
        if not ck:
            continue
        r = c.execute("SELECT data_json, fetched_at FROM ratings_cache WHERE key=?", (ck,)).fetchone()
        if r and time.time() - r["fetched_at"] < ttl:
            ext = json.loads(r["data_json"])
            for k, v in ext.items():
                merged.setdefault(k, v)
        elif settings.tmdb_key or settings.omdb_key:
            todo.append((it, ck))

    futures = [(it, ck, _pool.submit(_fetch, it["kind"], it.get("ids") or {})) for it, ck in todo]
    for it, ck, f in futures:
        try:
            ext, complete = f.result()
        except Exception:  # noqa: BLE001 - una puntuación que falla no debe romper el listado
            continue
        # Un resultado incompleto se guarda como si fuera antiguo, para que caduque en RETRY_FAILED_AFTER
        fetched_at = time.time() if complete else time.time() - ttl + RETRY_FAILED_AFTER
        c.execute("INSERT OR REPLACE INTO ratings_cache(key, data_json, fetched_at) VALUES (?,?,?)",
                  (ck, json.dumps(ext), fetched_at))
        for k, v in ext.items():
            result[it["key"]].setdefault(k, v)
    c.commit()
    return result
