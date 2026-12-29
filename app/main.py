"""Collatarr web server."""
import asyncio
import csv
import io
import json
import logging
import os
import time
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Optional

from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.responses import FileResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from .db import CHECKS, SORTS, Database
from .login import Gate, make_record
from .plex import PlexClient, PlexError, clean_url
from .radarr import RadarrClient
from .scan import Scanner

VERSION = "0.7.0"
STATIC = Path(__file__).parent / "static"
logging.basicConfig(level=logging.INFO)
logging.getLogger("httpx").setLevel(logging.WARNING)  # its INFO lines include URLs


class ManualLibrary(BaseModel):
    key: int = Field(gt=0)


class PlexServer(BaseModel):
    url: str = Field(max_length=500)
    token: str = Field("", max_length=500)
    verify: bool = True


class TmdbKey(BaseModel):
    key: str = Field(max_length=1000)


class RadarrServer(BaseModel):
    url: str = Field(max_length=500)
    key: str = Field("", max_length=200)
    root: str = Field("", max_length=1000)
    quality: int = Field(0, ge=0)
    search: bool = True


class AddFilm(BaseModel):
    root: str = Field(max_length=1000)
    quality: int = Field(gt=0)


class Schedule(BaseModel):
    hours: float = Field(ge=0, le=720)


class Login(BaseModel):
    enabled: bool
    username: str = Field("", max_length=100)
    password: str = Field("", max_length=200)


class Toggle(BaseModel):
    enabled: Optional[bool] = None
    incomplete: Optional[bool] = None


def cell(value):
    """Stop spreadsheets from running a title like '=cmd()' as a formula."""
    text = "" if value is None else str(value)
    return "'" + text if text[:1] in "=+-@\t\r" and text else text


OLD_ENV = ("PLEX_URL", "PLEX_TOKEN", "PLEX_VERIFY_SSL", "TMDB_API_KEY", "SCAN_INTERVAL_HOURS",
           "COLLATARR_USERNAME", "COLLATARR_PASSWORD")


def import_env(db, env):
    """Settings used to come from Docker. Copy in any that haven't been set in the app yet."""
    value = lambda name: (env.get(name) or "").strip()
    if value("PLEX_URL") and value("PLEX_TOKEN") and not db.has_meta("plex_url"):
        try:
            url = clean_url(value("PLEX_URL"))
        except PlexError:
            url = value("PLEX_URL")
        db.set_meta("plex_token", value("PLEX_TOKEN"))
        db.set_meta("plex_verify", "false" if value("PLEX_VERIFY_SSL").lower() == "false" else "true")
        db.set_meta("plex_url", url)
    if value("TMDB_API_KEY") and not db.has_meta("tmdb_key"):
        db.set_meta("tmdb_key", value("TMDB_API_KEY"))
    if value("SCAN_INTERVAL_HOURS") and not db.has_meta("scan_hours"):
        try:
            hours = Schedule(hours=float(value("SCAN_INTERVAL_HOURS"))).hours
        except ValueError:
            hours = 0
        db.set_meta("scan_hours", str(hours))
    if env.get("COLLATARR_PASSWORD") and not db.has_meta("login"):
        db.set_meta("login", make_record(env.get("COLLATARR_USERNAME") or "admin", env["COLLATARR_PASSWORD"]))


def create_app(env=os.environ, plex_transport=None, tmdb_transport=None, radarr_transport=None):
    db = Database(Path(env.get("CONFIG_DIR", "/config")) / "collatarr.db")

    import_env(db, env)
    leftover = [name for name in OLD_ENV if env.get(name)]
    gate = Gate()

    def plex_config():
        return {"url": db.get_meta("plex_url"), "token": db.get_meta("plex_token"),
                "verify": db.get_meta("plex_verify") != "false"}

    def make_plex(config=None):
        config = config or plex_config()
        return PlexClient(config["url"], config["token"], config["verify"], plex_transport)

    scanner = Scanner(db, make_plex, tmdb_transport)

    async def schedule():
        while True:
            await asyncio.sleep(60)
            if await asyncio.to_thread(scanner.due, time.time()):
                scanner.start()

    def radarr_config():
        return json.loads(db.get_meta("radarr") or "null") or {
            "url": "", "key": "", "root": "", "quality": 0, "search": True}

    def make_radarr(config):
        return RadarrClient(config["url"], config["key"], radarr_transport)

    radarr_cache = {"until": 0, "movies": {}}
    radarr_lock = asyncio.Lock()

    @asynccontextmanager
    async def lifespan(_):
        timer = asyncio.create_task(schedule())
        yield
        for task in (timer, scanner.task):
            if task:
                task.cancel()

    app = FastAPI(title="Collatarr", version=VERSION, lifespan=lifespan, docs_url=None, redoc_url=None)
    app.state.scanner = scanner

    @app.middleware("http")
    async def guard(request: Request, call_next):
        path = request.url.path
        if path != "/api/health":
            record = await asyncio.to_thread(db.get_meta, "login")
            if not await asyncio.to_thread(gate.allows, record, request.headers.get("authorization", "")):
                # The page handles this for its own calls, so only page loads make the browser ask.
                ask = {} if path.startswith("/api/") else {
                    "WWW-Authenticate": 'Basic realm="Collatarr", charset="UTF-8"'}
                return Response("Sign in to Collatarr", 401, ask)
        res = await call_next(request)
        res.headers["Content-Security-Policy"] = "default-src 'self'; frame-ancestors 'none'"
        res.headers["X-Content-Type-Options"] = "nosniff"
        res.headers.setdefault("Cache-Control", "no-cache")  # so updates show up without a hard refresh
        return res

    @app.exception_handler(PlexError)
    async def plex_error(_, err):
        return JSONResponse({"detail": str(err)}, 502)

    @app.get("/api/health")
    def health():
        return {"ok": True, "version": VERSION}

    @app.get("/api/status")
    def status():
        return {"version": VERSION, "scan": scanner.state, "tmdb": bool(db.get_meta("tmdb_key")), "radarr": bool(radarr_config()["key"]),
                "configured": bool(db.get_meta("plex_url")),
                "machine_id": db.get_meta("machine_id")}

    @app.get("/api/settings")
    def settings():
        """Everything Settings shows. Secrets are only ever reported as present or not."""
        config, login = plex_config(), db.get_meta("login")
        return {
            "plex": {"url": config["url"], "verify": config["verify"], "has_token": bool(config["token"])},
            "tmdb": {"has_key": bool(db.get_meta("tmdb_key"))},
            "radarr": {**{k: v for k, v in radarr_config().items() if k != "key"},
                       "has_key": bool(radarr_config()["key"])},
            "schedule": {"hours": float(db.get_meta("scan_hours") or 0)},
            "login": {"enabled": login not in ("", "off"),
                      "username": json.loads(login)["username"] if login not in ("", "off") else ""},
            "leftover": leftover,
        }

    @app.put("/api/settings/tmdb")
    async def save_tmdb(body: TmdbKey):
        key = body.key.strip()
        if key and not (key.isascii() and key.isprintable() and " " not in key):
            raise HTTPException(422, "That key has characters TMDB keys don't use. Copy it again.")
        if key:
            await scanner.check_tmdb(key)
        await asyncio.to_thread(db.set_meta, "tmdb_key", key)
        return {"has_key": bool(key)}

    @app.put("/api/settings/radarr")
    async def save_radarr(body: RadarrServer):
        current = await asyncio.to_thread(radarr_config)
        url, key = clean_url(body.url, "http://192.168.1.50:7878"), body.key.strip()
        if not key:
            # As with Plex, never send a saved key to a new address.
            if not current["key"] or url != current["url"]:
                raise HTTPException(422, "Enter the Radarr API key. It's needed again whenever the address changes.")
            key = current["key"]
        if not (key.isascii() and key.isalnum()):
            raise HTTPException(422, "That key has characters Radarr keys don't use. Copy it again.")
        config = {"url": url, "key": key, "root": body.root, "quality": body.quality, "search": body.search}
        async with make_radarr(config) as radarr:
            await radarr.check()
            options = await radarr.options()
        # A different server may not have the same folders and profiles.
        if config["root"] not in options["roots"]:
            config["root"] = ""
        if config["quality"] not in [p["id"] for p in options["profiles"]]:
            config["quality"] = 0
        await asyncio.to_thread(db.set_meta, "radarr", json.dumps(config))
        radarr_cache["until"] = 0
        return {"ready": bool(config["root"] and config["quality"])}

    @app.delete("/api/settings/radarr")
    def remove_radarr():
        db.set_meta("radarr", "")
        radarr_cache["until"] = 0
        return {"ok": True}

    @app.get("/api/radarr/options")
    async def radarr_options():
        config = await asyncio.to_thread(radarr_config)
        async with make_radarr(config) as radarr:
            return {**await radarr.options(), "root": config["root"], "quality": config["quality"],
                    "search": config["search"]}

    @app.get("/api/radarr/movies")
    async def radarr_movies():
        async with radarr_lock:
            if time.time() > radarr_cache["until"]:
                async with make_radarr(await asyncio.to_thread(radarr_config)) as radarr:
                    radarr_cache.update(movies=await radarr.movies(), until=time.time() + 60)
            return radarr_cache["movies"]

    @app.put("/api/radarr/movies/{tmdb_id}")
    async def add_to_radarr(tmdb_id: int, body: AddFilm):
        listed = {m["id"] for row in await asyncio.to_thread(db.incomplete) for m in row["missing"]}
        if tmdb_id not in listed:
            raise HTTPException(422, "That film isn't on the Incomplete page")
        config = await asyncio.to_thread(radarr_config)
        async with radarr_lock, make_radarr(config) as radarr:
            added = await radarr.add(tmdb_id, body.root, body.quality, config["search"])
            radarr_cache["movies"].setdefault(tmdb_id, False)
        return {"added": added}

    @app.put("/api/settings/schedule")
    def save_schedule(body: Schedule):
        db.set_meta("scan_hours", str(body.hours))
        return body

    @app.put("/api/settings/login")
    def save_login(body: Login):
        if not body.enabled:
            db.set_meta("login", "off")
            return {"enabled": False}
        username = body.username.strip()
        if not username or ":" in username:
            raise HTTPException(422, "Enter a username without a colon.")
        if len(body.password) < 8:
            raise HTTPException(422, "Use a password of at least 8 characters.")
        db.set_meta("login", make_record(username, body.password))
        return {"enabled": True}

    @app.put("/api/settings/plex")
    async def save_plex(body: PlexServer):
        if scanner.state["running"]:
            raise HTTPException(409, "Wait for the scan to finish before changing servers")
        current = await asyncio.to_thread(plex_config)
        url, token = clean_url(body.url), body.token.strip()
        if not token:
            # Never send a saved token to a new address: whoever changed it may not know the token.
            if not current["token"] or url != current["url"].rstrip("/"):
                raise HTTPException(422, "Enter the Plex token. It's needed again whenever the address changes.")
            token = current["token"]
        if not (token.isascii() and token.isprintable()) or " " in token:
            raise HTTPException(422, "That token has characters Plex tokens don't use. Copy it again.")
        async with make_plex({"url": url, "token": token, "verify": body.verify}) as plex:
            found = await plex.libraries()
            machine = await plex.machine_id()

        def save():
            before = db.get_meta("machine_id")
            switched = bool(before and machine and before != machine)
            if switched:
                db.forget_scans()
            for name, value in (("plex_url", url), ("plex_token", token), ("machine_id", machine),
                                ("plex_verify", "true" if body.verify else "false")):
                db.set_meta(name, value)
            db.save_discovered(found)
            return {"url": url, "switched": switched, "libraries": len(found)}

        return await asyncio.to_thread(save)

    @app.get("/api/libraries")
    def libraries():
        return db.libraries()

    @app.post("/api/libraries/discover")
    async def discover():
        await scanner.discover()
        return await asyncio.to_thread(db.libraries)

    @app.post("/api/libraries")
    async def add_library(body: ManualLibrary):
        async with make_plex() as plex:
            lib = await plex.library_by_id(body.key)
        await asyncio.to_thread(db.add_manual, lib)
        return await asyncio.to_thread(db.libraries)

    @app.put("/api/libraries/{key}")
    def toggle(key: int, body: Toggle):
        if body.enabled is not None and not db.set_enabled(key, body.enabled):
            raise HTTPException(404, "No such library")
        if body.incomplete is not None and not db.set_incomplete(key, body.incomplete):
            raise HTTPException(404, "No such movie library")
        return db.libraries()

    @app.post("/api/scan", status_code=202)
    async def scan(library: Optional[int] = None):
        if library is not None:
            libs = await asyncio.to_thread(db.libraries)
            if not any(l["key"] == library and l["enabled"] and l["available"] for l in libs):
                raise HTTPException(404, "That library isn't switched on in Settings")
        if not scanner.start(library):
            raise HTTPException(409, "A scan is already running")
        return scanner.state

    @app.get("/api/overview")
    def overview():
        return db.overview()

    def find(library, check, q, collection, label, genre, sort, desc, limit, offset):
        if check and check not in CHECKS:
            raise HTTPException(422, "Unknown filter")
        if sort not in SORTS:
            raise HTTPException(422, "Unknown sort")
        return db.items(library, check, q, collection, label, genre, sort, desc, limit, offset)

    @app.get("/api/items")
    def items(library: Optional[int] = None, check: Optional[str] = None, q: Optional[str] = None,
              collection: Optional[int] = None, label: Optional[str] = None, genre: Optional[str] = None,
              sort: str = "title", desc: bool = False,
              limit: int = Query(100, ge=1, le=500), offset: int = Query(0, ge=0)):
        return find(library, check, q, collection, label, genre, sort, desc, limit, offset)

    @app.get("/api/items.csv")
    def items_csv(library: Optional[int] = None, check: Optional[str] = None, q: Optional[str] = None,
                  collection: Optional[int] = None, label: Optional[str] = None, genre: Optional[str] = None,
                  sort: str = "title", desc: bool = False):
        rows = find(library, check, q, collection, label, genre, sort, desc, -1, 0)["items"]
        out = io.StringIO()
        writer = csv.writer(out)
        writer.writerow(["Title", "Year", "Library", "Path", "Collections", "Labels", "Genres",
                         "Unmatched", "No poster", "No summary", "No content rating", "No year", "Versions", "Parts", "Locked fields"])
        for r in rows:
            writer.writerow([cell(v) for v in (
                r["title"], r["year"], r["library"], r["path"], "; ".join(c["title"] for c in r["collections"]),
                "; ".join(r["label"]), "; ".join(r["genre"]),
                *("yes" if r[k] else "" for k in ("unmatched", "no_poster", "no_summary", "no_rating", "no_year")),
                r["versions"] or "", r["parts"] or "", "; ".join(r["lock"]))])
        return Response("\ufeff" + out.getvalue(), media_type="text/csv",
                        headers={"Content-Disposition": 'attachment; filename="collatarr.csv"'})

    @app.get("/api/collections")
    def collections():
        return db.collections()

    @app.get("/api/tags/{kind}")
    def tags(kind: str):
        if kind not in ("label", "genre", "lock"):
            raise HTTPException(404, "No such tag type")
        return db.tags(kind)

    @app.get("/api/incomplete")
    def incomplete(library: Optional[int] = None):
        return db.incomplete(library)

    @app.get("/api/poster/{key}")
    async def poster(key: int):
        thumb = await asyncio.to_thread(db.thumb, key)
        if not thumb or not thumb.startswith("/library/"):
            raise HTTPException(404, "No poster")
        async with make_plex() as plex:
            res = await plex.raw("/photo/:/transcode", {"url": thumb, "width": 240, "height": 360, "minSize": 1})
        kind = res.headers.get("content-type", "")
        if not kind.startswith("image/"):
            raise HTTPException(404, "No poster")
        return Response(res.content, media_type=kind, headers={"Cache-Control": "private, max-age=86400"})

    @app.get("/")
    def index():
        return FileResponse(STATIC / "index.html")

    app.mount("/static", StaticFiles(directory=STATIC), name="static")
    return app
