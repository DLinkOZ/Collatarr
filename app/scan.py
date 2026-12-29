"""Reads the enabled libraries from Plex, then optionally looks up franchises on TMDB."""
import asyncio
import json
import logging
import time

import httpx

from .plex import BATCH, PlexError, truthy

log = logging.getLogger("collatarr")
DAY = 86400


def normalize(raw, library):
    """Turn one full Plex record into a cache row."""
    names = lambda field: {t["tag"] for t in raw.get(field, []) if t.get("tag")}
    files = [p["file"] for m in raw.get("Media", []) for p in m.get("Part", []) if p.get("file")]
    # Files per version. TV and music are tracked by folder, so they have none.
    per_version = [sum(1 for p in m.get("Part", []) if p.get("file")) for m in raw.get("Media", [])]
    paths = files or [loc["path"] for loc in raw.get("Location", []) if loc.get("path")]
    guid = raw.get("guid", "")
    # Personal-media libraries use an agent that never matches, so that isn't a fault there.
    personal = library["agent"].endswith("agents.none")
    unidentified = not guid or guid.startswith(("local://", "com.plexapp.agents.none://"))
    tmdb = next((g["id"][7:] for g in raw.get("Guid", []) if g.get("id", "").startswith("tmdb://")), "")
    music = library["type"] == "artist"
    return {
        "key": int(raw["ratingKey"]),
        "library_key": library["key"],
        "title": raw.get("title", ""),
        "sort_title": raw.get("titleSort") or raw.get("title", ""),
        "year": raw.get("year"),
        "path": "\n".join(paths),
        "thumb": raw.get("thumb", ""),
        "tmdb_id": int(tmdb) if tmdb.isdigit() else None,
        "unmatched": int(unidentified and not personal),
        "no_poster": int(not raw.get("thumb")),
        "no_summary": int(not (raw.get("summary") or "").strip()),
        "no_rating": int(not music and not raw.get("contentRating")),
        "no_year": int(not music and not raw.get("year")),
        "versions": sum(1 for n in per_version if n),
        "parts": max(per_version, default=0),
        "tags": [("label", t) for t in names("Label")]
        + [("genre", t) for t in names("Genre")]
        + [("lock", f["name"]) for f in raw.get("Field", []) if f.get("name") and truthy(f.get("locked"))],
    }


class Scanner:
    def __init__(self, db, make_plex, tmdb_transport=None):
        self.db, self.make_plex = db, make_plex
        self.tmdb_transport = tmdb_transport
        self.task = None
        self.state = {"running": False, "step": "", "done": 0, "total": 0, "errors": []}

    def start(self, only=None):
        """Scan every enabled library, or just one."""
        if self.state["running"]:
            return False
        self.state = {"running": True, "step": "Connecting to Plex", "done": 0, "total": 0, "errors": []}
        if only is None:  # refreshing one library shouldn't put off the scheduled scan of the rest
            self.db.set_meta("last_scan", str(time.time()))
        self.task = asyncio.create_task(self.run(only))
        return True

    def due(self, now):
        """Whether a scheduled scan should start. Counts from the last scan, even across restarts."""
        hours = float(self.db.get_meta("scan_hours") or 0)
        return bool(hours and self.db.get_meta("plex_url") and not self.state["running"]
                    and now - float(self.db.get_meta("last_scan") or 0) >= hours * 3600)

    def step(self, text, total=0):
        self.state.update(step=text, done=0, total=total)

    async def discover(self):
        async with self.make_plex() as plex:
            found = await plex.libraries()
            machine = await plex.machine_id()
        await asyncio.to_thread(self.db.save_discovered, found)
        await asyncio.to_thread(self.db.set_meta, "machine_id", machine)

    async def run(self, only=None):
        try:
            await self.discover()
            async with self.make_plex() as plex:
                for lib in await asyncio.to_thread(self.db.libraries):
                    if not (lib["enabled"] and lib["available"]) or only not in (None, lib["key"]):
                        continue
                    try:
                        await self.scan_library(plex, lib)
                    except PlexError as err:
                        self.state["errors"].append(f"{lib['title']}: {err}")
                        await asyncio.to_thread(self.db.set_error, lib["key"], str(err))
            key = await asyncio.to_thread(self.db.get_meta, "tmdb_key")
            if key:
                await self.franchises(key)
        except PlexError as err:
            self.state["errors"].append(str(err))
        except Exception as err:
            log.exception("Scan failed")
            self.state["errors"].append(f"Unexpected error ({type(err).__name__}). See the container log.")
        finally:
            self.state.update(running=False, step="")

    async def scan_library(self, plex, lib):
        self.step(f"Listing {lib['title']}")
        keys = await plex.item_keys(lib["key"], lib["type"])
        self.step(f"Reading {lib['title']}", len(keys))
        items = []
        for start in range(0, len(keys), BATCH):
            chunk = keys[start:start + BATCH]
            items += [normalize(raw, lib) for raw in await plex.details(chunk)]
            self.state["done"] = start + len(chunk)
        found = await plex.collections(lib["key"])
        self.step(f"Reading collections in {lib['title']}", len(found))
        collections = []
        for c in found:
            members = await plex.collection_items(c["ratingKey"])
            collections.append({"key": int(c["ratingKey"]), "title": c.get("title", ""),
                                "smart": int(truthy(c.get("smart"))), "size": len(members), "members": members})
            self.state["done"] += 1
        await asyncio.to_thread(self.db.replace_library, lib["key"], items, collections)

    def tmdb_client(self, key):
        bearer = key.count(".") == 2  # v4 tokens are JWTs; v3 keys are plain hex
        return httpx.AsyncClient(
            base_url="https://api.themoviedb.org/3", timeout=30, transport=self.tmdb_transport,
            headers={"Authorization": f"Bearer {key}"} if bearer else {},
            params={} if bearer else {"api_key": key})

    async def check_tmdb(self, key):
        async with self.tmdb_client(key) as http:
            await self.tmdb(http, "/configuration")

    async def franchises(self, key):
        """TMDB answers are cached: 90 days per film, 14 days per franchise."""
        now = time.time()
        owned = await asyncio.to_thread(self.db.owned_movies, None, True)
        todo = owned - await asyncio.to_thread(self.db.fresh, "tmdb_movies", now - 90 * DAY)
        async with self.tmdb_client(key) as http:
            async def movie(i):
                data = await self.tmdb(http, f"/movie/{i}")
                return i, ((data or {}).get("belongs_to_collection") or {}).get("id"), now

            async def franchise(i):
                data = await self.tmdb(http, f"/collection/{i}") or {}
                parts = [{"id": p["id"], "title": p.get("title", ""), "date": p.get("release_date") or ""}
                         for p in data.get("parts", [])]
                return i, data.get("name", ""), json.dumps(parts), now

            await self.lookup("Checking franchises on TMDB", todo, movie, self.db.save_tmdb_movies)
            wanted = await asyncio.to_thread(self.db.franchise_ids, owned)
            todo = wanted - await asyncio.to_thread(self.db.fresh, "tmdb_collections", now - 14 * DAY)
            await self.lookup("Reading franchises from TMDB", todo, franchise, self.db.save_tmdb_collections)

    async def lookup(self, text, ids, fetch, save):
        ids = sorted(ids)
        self.step(text, len(ids))
        for start in range(0, len(ids), 10):
            rows = await asyncio.gather(*(fetch(i) for i in ids[start:start + 10]))
            await asyncio.to_thread(save, rows)
            self.state["done"] += len(rows)

    @staticmethod
    async def tmdb(http, path):
        for _ in range(4):
            try:
                res = await http.get(path)
            except httpx.HTTPError as err:
                raise PlexError(f"Couldn't reach TMDB ({type(err).__name__}).") from None
            if res.status_code == 429:
                wait = res.headers.get("retry-after", "")
                await asyncio.sleep(min(int(wait), 30) if wait.isdigit() else 2)
                continue
            if res.status_code == 404:
                return None
            if res.status_code == 401:
                raise PlexError("TMDB rejected the key. Check that you copied all of it.")
            if res.status_code >= 400:
                raise PlexError(f"TMDB returned an error (HTTP {res.status_code}).")
            return res.json()
        raise PlexError("TMDB is limiting requests. Scan again later to finish.")
