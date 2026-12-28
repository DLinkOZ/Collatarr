"""Collatarr web server."""
import asyncio
import base64
import csv
import io
import logging
import os
import secrets
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Optional

from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.responses import FileResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from .db import CHECKS, SORTS, Database
from .plex import PlexClient, PlexError
from .scan import Scanner

VERSION = "0.2.2"
STATIC = Path(__file__).parent / "static"
logging.basicConfig(level=logging.INFO)
logging.getLogger("httpx").setLevel(logging.WARNING)  # its INFO lines include URLs


class ManualLibrary(BaseModel):
    key: int = Field(gt=0)


class Toggle(BaseModel):
    enabled: bool


def cell(value):
    """Stop spreadsheets from running a title like '=cmd()' as a formula."""
    text = "" if value is None else str(value)
    return "'" + text if text[:1] in "=+-@\t\r" and text else text


def create_app(env=os.environ, plex_transport=None, tmdb_transport=None):
    db = Database(Path(env.get("CONFIG_DIR", "/config")) / "collatarr.db")
    verify = env.get("PLEX_VERIFY_SSL", "true").lower() != "false"
    make_plex = lambda: PlexClient(env.get("PLEX_URL", ""), env.get("PLEX_TOKEN", ""), verify, plex_transport)
    scanner = Scanner(db, make_plex, env.get("TMDB_API_KEY", "").strip(), tmdb_transport)
    hours = float(env.get("SCAN_INTERVAL_HOURS") or 0)
    password = env.get("COLLATARR_PASSWORD", "")
    login = f"{env.get('COLLATARR_USERNAME') or 'admin'}:{password}".encode()

    async def schedule():
        while True:
            await asyncio.sleep(hours * 3600)
            scanner.start()

    @asynccontextmanager
    async def lifespan(_):
        timer = asyncio.create_task(schedule()) if hours > 0 else None
        yield
        for task in (timer, scanner.task):
            if task:
                task.cancel()

    app = FastAPI(title="Collatarr", version=VERSION, lifespan=lifespan, docs_url=None, redoc_url=None)
    app.state.scanner = scanner

    @app.middleware("http")
    async def guard(request: Request, call_next):
        if password and request.url.path != "/api/health":
            scheme, _, sent = request.headers.get("authorization", "").partition(" ")
            try:
                given = base64.b64decode(sent) if scheme.lower() == "basic" else b""
            except ValueError:
                given = b""
            if not secrets.compare_digest(given, login):
                return Response("Sign in to Collatarr", 401, {"WWW-Authenticate": 'Basic realm="Collatarr"'})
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
        return {"version": VERSION, "scan": scanner.state, "tmdb": bool(scanner.tmdb_key),
                "configured": bool(env.get("PLEX_URL") and env.get("PLEX_TOKEN")),
                "machine_id": db.get_meta("machine_id")}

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
        if not db.set_enabled(key, body.enabled):
            raise HTTPException(404, "No such library")
        return db.libraries()

    @app.post("/api/scan", status_code=202)
    async def scan():
        if not scanner.start():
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
