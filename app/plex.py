"""Cliente mínimo de la API de Plex Media Server."""
import threading
import time

import httpx

from .config import settings

HEADERS = {
    "Accept": "application/json",
    "X-Plex-Product": "Plex Mover",
    "X-Plex-Client-Identifier": "plex-mover-homelab",
}


class Plex:
    def __init__(self) -> None:
        self.client = httpx.Client(
            base_url=settings.plex_url,
            headers={**HEADERS, "X-Plex-Token": settings.plex_token},
            timeout=httpx.Timeout(120, connect=10),
            verify=settings.plex_verify_tls,
        )

    def _get(self, path: str, **params) -> dict:
        r = self.client.get(path, params=params)
        r.raise_for_status()
        return r.json().get("MediaContainer", {})

    def identity(self) -> dict:
        return self._get("/")

    def sections(self) -> list[dict]:
        mc = self._get("/library/sections")
        out = []
        for d in mc.get("Directory", []):
            if d.get("type") not in ("movie", "show"):
                continue
            out.append({
                "key": str(d["key"]),
                "title": d.get("title"),
                "type": d.get("type"),
                "locations": [loc["path"] for loc in d.get("Location", [])],
            })
        return out

    def section(self, key: str) -> dict | None:
        return next((s for s in self.sections() if s["key"] == str(key)), None)

    def all(self, section: str, type_: int) -> list[dict]:
        """type: 1 película, 2 serie, 3 temporada, 4 episodio."""
        mc = self._get(f"/library/sections/{section}/all", type=type_, includeGuids=1)
        return mc.get("Metadata", [])

    def metadata(self, key: str) -> dict | None:
        md = self._get(f"/library/metadata/{key}", includeGuids=1).get("Metadata", [])
        return md[0] if md else None

    def children(self, key: str) -> list[dict]:
        return self._get(f"/library/metadata/{key}/children").get("Metadata", [])

    def refresh(self, section: str, plex_path: str | None = None) -> None:
        params = {"path": plex_path} if plex_path else {}
        self.client.get(f"/library/sections/{section}/refresh", params=params).raise_for_status()

    def thumb(self, url: str, w: int, h: int) -> tuple[bytes, str]:
        r = self.client.get("/photo/:/transcode", params={
            "url": url, "width": w, "height": h, "minSize": 1, "upscale": 1,
        }, headers={"Accept": "image/*"})
        r.raise_for_status()
        return r.content, r.headers.get("content-type", "image/jpeg")


plex = Plex()


# ---------------------------------------------------------------- catálogo

def _ids(item: dict) -> dict:
    ids = {}
    for g in item.get("Guid", []) or []:
        gid = g.get("id", "")
        scheme, _, val = gid.partition("://")
        if scheme in ("imdb", "tmdb", "tvdb") and val:
            ids[scheme] = val
    # Agentes antiguos: guid tipo com.plexapp.agents.imdb://tt123?lang=es
    legacy = item.get("guid", "")
    if "agents.imdb://" in legacy and "imdb" not in ids:
        ids["imdb"] = legacy.split("://")[1].split("?")[0]
    if "agents.themoviedb://" in legacy and "tmdb" not in ids:
        ids["tmdb"] = legacy.split("://")[1].split("?")[0]
    return ids


def _classify(image: str, value, out: dict) -> None:
    if value is None or not image:
        return
    try:
        v = float(value)
    except (TypeError, ValueError):
        return
    if image.startswith("imdb://"):
        out["imdb"] = round(v, 1)
    elif image.startswith("rottentomatoes://image.rating.ripe") or image.startswith("rottentomatoes://image.rating.rotten"):
        out["rt"] = round(v * 10)
    elif image.startswith("rottentomatoes://"):
        out["rt_audience"] = round(v * 10)
    elif image.startswith("themoviedb://"):
        out["tmdb"] = round(v, 1)


def plex_ratings(item: dict) -> dict:
    out: dict = {}
    _classify(item.get("ratingImage", ""), item.get("rating"), out)
    _classify(item.get("audienceRatingImage", ""), item.get("audienceRating"), out)
    for r in item.get("Rating", []) or []:
        _classify(r.get("image", ""), r.get("value"), out)
    return out


def _parts(item: dict) -> list[dict]:
    return [p for m in item.get("Media", []) or [] for p in m.get("Part", []) or []]


_cache: dict[str, tuple[float, dict]] = {}
_locks: dict[str, threading.Lock] = {}
_locks_guard = threading.Lock()
CACHE_TTL = 180


def _lock_for(section_key: str) -> threading.Lock:
    with _locks_guard:
        return _locks.setdefault(section_key, threading.Lock())


def invalidate(section: str | None = None) -> None:
    if section is None:
        _cache.clear()
    else:
        _cache.pop(str(section), None)


def catalog(section_key: str, force: bool = False) -> dict:
    """Catálogo de una biblioteca con caché. Si varias peticiones lo piden a la vez, solo una lo construye."""
    section_key = str(section_key)
    started = time.time()
    with _lock_for(section_key):
        hit = _cache.get(section_key)
        # Con force, vale un catálogo construido por otra petición mientras esta esperaba
        if hit and ((not force and started - hit[0] < CACHE_TTL) or (force and hit[0] >= started)):
            return hit[1]
        return _build_catalog(section_key)


def _build_catalog(section_key: str) -> dict:
    sec = plex.section(section_key)
    if not sec:
        raise KeyError(section_key)

    if sec["type"] == "movie":
        items = []
        for m in plex.all(section_key, 1):
            parts = _parts(m)
            vc, off = m.get("viewCount", 0), m.get("viewOffset", 0)
            items.append({
                "key": str(m["ratingKey"]), "kind": "movie",
                "title": m.get("title"), "year": m.get("year"),
                "thumb": m.get("thumb"), "guid": m.get("guid"),
                "state": "watched" if vc else ("partial" if off else "unwatched"),
                "size": sum(p.get("size", 0) for p in parts), "files": len(parts),
                "ids": _ids(m), "ratings": plex_ratings(m),
                "addedAt": m.get("addedAt"),
            })
    else:
        shows = {str(s["ratingKey"]): s for s in plex.all(section_key, 2)}
        sizes: dict[str, list[int]] = {}
        for e in plex.all(section_key, 4):
            parts = _parts(e)
            acc = sizes.setdefault(str(e.get("parentRatingKey")), [0, 0])
            acc[0] += sum(p.get("size", 0) for p in parts)
            acc[1] += len(parts)
        groups: dict[str, dict] = {}
        for s in plex.all(section_key, 3):
            show_key = str(s.get("parentRatingKey"))
            show = shows.get(show_key, {})
            g = groups.get(show_key)
            if g is None:
                g = groups[show_key] = {
                    "key": show_key, "kind": "show",
                    "title": show.get("title") or s.get("parentTitle"),
                    "year": show.get("year"), "thumb": show.get("thumb") or s.get("parentThumb"),
                    "guid": show.get("guid"), "ids": _ids(show), "ratings": plex_ratings(show),
                    "addedAt": show.get("addedAt"), "seasons": [],
                }
            leaf, viewed = s.get("leafCount", 0), s.get("viewedLeafCount", 0)
            size, files = sizes.get(str(s["ratingKey"]), [0, 0])
            g["seasons"].append({
                "key": str(s["ratingKey"]), "kind": "season",
                "index": s.get("index"), "title": s.get("title"),
                "thumb": s.get("thumb"), "guid": s.get("guid"),
                "leafCount": leaf, "viewed": viewed,
                "state": "watched" if leaf and viewed >= leaf else ("unwatched" if not viewed else "partial"),
                "size": size, "files": files,
            })
        items = list(groups.values())
        for g in items:
            g["seasons"].sort(key=lambda x: (x["index"] is None, x["index"] or 0))
            g["size"] = sum(x["size"] for x in g["seasons"])

    items.sort(key=lambda x: (x.get("title") or "").lower())
    data = {"section": sec, "items": items, "loadedAt": time.time()}
    _cache[section_key] = (time.time(), data)
    return data


def find_item(section_key: str, key: str) -> dict | None:
    for it in catalog(section_key)["items"]:
        if it["key"] == key:
            return it
        for s in it.get("seasons", []):
            if s["key"] == key:
                return s
    return None
