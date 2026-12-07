import time

import httpx

from app import db, ratings


def cached_until(key):
    r = db.conn().execute("SELECT fetched_at FROM ratings_cache WHERE key=?", (key,)).fetchone()
    return r["fetched_at"]


def test_failed_lookup_is_retried_soon(monkeypatch):
    monkeypatch.setattr(ratings.settings, "omdb_key", "k")
    monkeypatch.setattr(ratings.settings, "tmdb_key", "")
    monkeypatch.setattr(ratings._http, "get", lambda *a, **k: httpx.Response(
        200, json={"Response": "False", "Error": "Request limit reached!"}))
    ratings.get_many([{"key": "1", "kind": "movie", "ids": {"imdb": "tt001"}, "ratings": {}}])
    ttl = ratings.settings.ratings_ttl_days * 86400
    age = time.time() - cached_until("movie:imdb:tt001")
    assert age > ttl - ratings.RETRY_FAILED_AFTER - 5      # caduca en ~1 h, no en 7 días


def test_not_found_is_cached_normally(monkeypatch):
    monkeypatch.setattr(ratings.settings, "omdb_key", "k")
    monkeypatch.setattr(ratings.settings, "tmdb_key", "")
    monkeypatch.setattr(ratings._http, "get", lambda *a, **k: httpx.Response(
        200, json={"Response": "False", "Error": "Incorrect IMDb ID."}))
    ratings.get_many([{"key": "2", "kind": "movie", "ids": {"imdb": "tt002"}, "ratings": {}}])
    assert time.time() - cached_until("movie:imdb:tt002") < 5


def test_good_lookup(monkeypatch):
    monkeypatch.setattr(ratings.settings, "omdb_key", "k")
    monkeypatch.setattr(ratings.settings, "tmdb_key", "")
    monkeypatch.setattr(ratings._http, "get", lambda *a, **k: httpx.Response(200, json={
        "Response": "True", "imdbRating": "7.5", "Ratings": [{"Source": "Rotten Tomatoes", "Value": "88%"}]}))
    out = ratings.get_many([{"key": "3", "kind": "movie", "ids": {"imdb": "tt003"}, "ratings": {}}])
    assert out["3"]["imdb"] == 7.5 and out["3"]["rt"] == 88
