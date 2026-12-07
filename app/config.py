"""Configuración leída de variables de entorno."""
import os


def _parse_path_map(raw: str) -> list[tuple[str, str]]:
    """PATH_MAP="/ruta/en/plex:/ruta/en/contenedor,/otra:/otra" (como los volúmenes de Docker)."""
    pairs = []
    for chunk in (raw or "").replace(";", ",").split(","):
        chunk = chunk.strip()
        if not chunk:
            continue
        plex, sep, local = chunk.partition(":")
        if not sep:
            continue
        pairs.append((plex.rstrip("/") or "/", local.rstrip("/") or "/"))
    # Prefijos más largos primero
    pairs.sort(key=lambda p: len(p[0]), reverse=True)
    return pairs


class Settings:
    def __init__(self) -> None:
        self.plex_url = os.environ.get("PLEX_URL", "http://localhost:32400").rstrip("/")
        self.plex_token = os.environ.get("PLEX_TOKEN", "")
        self.tmdb_key = os.environ.get("TMDB_API_KEY", "").strip()
        self.omdb_key = os.environ.get("OMDB_API_KEY", "").strip()
        self.path_map = _parse_path_map(os.environ.get("PATH_MAP", ""))
        self.data_dir = os.environ.get("DATA_DIR", "/config")
        self.puid = int(os.environ["PUID"]) if os.environ.get("PUID") else None
        self.pgid = int(os.environ["PGID"]) if os.environ.get("PGID") else None
        self.chunk_mb = int(os.environ.get("COPY_CHUNK_MB", "8"))
        self.free_space_margin_gb = float(os.environ.get("FREE_SPACE_MARGIN_GB", "5"))
        self.ratings_ttl_days = int(os.environ.get("RATINGS_TTL_DAYS", "7"))
        # Contraseña opcional para la web (autenticación básica del navegador)
        self.auth_user = os.environ.get("AUTH_USER", "admin")
        self.auth_password = os.environ.get("AUTH_PASSWORD", "")
        self.jobs_keep_days = int(os.environ.get("JOBS_KEEP_DAYS", "90"))
        self.plex_verify_tls = os.environ.get("PLEX_VERIFY_TLS", "false").lower() == "true"

    def to_local(self, plex_path: str) -> str:
        for plex, local in self.path_map:
            if plex_path == plex or plex_path.startswith(plex + "/"):
                return local + plex_path[len(plex):]
        return plex_path

    def to_plex(self, local_path: str) -> str:
        for plex, local in sorted(self.path_map, key=lambda p: len(p[1]), reverse=True):
            if local_path == local or local_path.startswith(local + "/"):
                return plex + local_path[len(local):]
        return local_path


settings = Settings()
