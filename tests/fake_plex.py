"""A small stand-in for Plex and TMDB, for tests and local development.

Run it on its own:  uvicorn tests.fake_plex:app --port 32499   (token: test-token)
"""
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, Response

TOKEN = "test-token"
SECTIONS = [
    {"key": "1", "title": "Movies", "type": "movie", "agent": "tv.plex.agents.movie"},
    {"key": "2", "title": "TV Shows", "type": "show", "agent": "tv.plex.agents.series"},
    {"key": "3", "title": "Home Videos", "type": "movie", "agent": "com.plexapp.agents.none"},
    {"key": "4", "title": "Photos", "type": "photo", "agent": "com.plexapp.agents.none"},
    {"key": "5", "title": "Music", "type": "artist", "agent": "tv.plex.agents.music"},
]
HIDDEN = {"key": "9", "title": "Hidden Movies", "type": "movie"}


def tags(*names):
    return [{"tag": n} for n in names]


def video(key, section, title, year=None, path="", **extra):
    base = {"ratingKey": str(key), "section": section, "title": title, "guid": f"plex://movie/{key}",
            "summary": "A summary.", "contentRating": "PG", "thumb": f"/library/metadata/{key}/thumb/1",
            "Media": [{"Part": [{"file": path or f"/media/movies/{title} ({year})/{title}.mkv"}]}]}
    if year:
        base["year"] = year
    base.update(extra)
    return {k: v for k, v in base.items() if v is not None}


def show(key, title, year, **extra):
    return video(key, "2", title, year, Media=None, Location=[{"path": f"/media/tv/{title}"}], **extra)


ITEMS = [
    video(101, "1", "Harbor Lights", 2001, Genre=tags("Drama", "Mystery", "Crime"), Label=tags("Family"), Guid=[{"id": "imdb://tt1"}, {"id": "tmdb://1001"}]),
    video(102, "1", "Harbor Lights: Low Tide", 2004, Genre=tags("Drama"), Guid=[{"id": "tmdb://1002"}], Field=[{"name": "title", "locked": True}, {"name": "genre", "locked": "1"}, {"name": "summary", "locked": False}]),
    video(103, "1", "The Quiet Orbit", 2016, titleSort="Quiet Orbit", Genre=tags("Science Fiction"), Label=tags("4K", "Family"), Guid=[{"id": "tmdb://1003"}]),
    video(104, "1", "home_rip_final", None, "/media/movies/home_rip_final.avi", guid="local://104", summary="", contentRating=None, thumb=None),
    video(105, "1", "<img src=x onerror=alert(1)>", 1999, Genre=tags("Sci-Fi")),
    video(106, "1", "=SUM(1,1)", 2010, "/media/movies/100%_real.mkv", Genre=tags("Comedy")),
    video(107, "1", "Two Cuts", 2012, Genre=tags("Drama"), Media=[{"Part": [{"file": "/media/movies/Two Cuts/4k.mkv"}]}, {"Part": [{"file": "/media/movies/Two Cuts/1080p.mkv"}]}]),
    video(108, "1", "Old Epic", 1962, Genre=tags("Drama"), Media=[{"Part": [{"file": "/media/movies/Old Epic/cd1.avi"}, {"file": "/media/movies/Old Epic/cd2.avi"}]}]),
    show(201, "Northbound", 2019, Genre=tags("Drama"), Label=tags("Family")),
    show(202, "Kitchen Table Physics", 2021),
    video(301, "3", "Beach 2019", None, "/media/home/beach.mp4", guid="local://301", summary="", contentRating=None),
    video(501, "5", "The Lanterns", None, guid="plex://artist/501", contentRating=None, Media=None, Location=[{"path": "/media/music/The Lanterns"}], Genre=tags("Folk")),
    video(901, "9", "Secret Film", 2000),
] + [video(1000 + n, "1", f"Filler {n:03}", 1980 + n % 40, Genre=tags("Drama")) for n in range(450)]
COLLECTIONS = [
    {"ratingKey": "701", "section": "1", "title": "Harbor Lights", "smart": None, "items": ["101", "102"]},
    {"ratingKey": "702", "section": "1", "title": "Recent Sci-Fi", "smart": "1", "items": ["103"]},
    {"ratingKey": "703", "section": "1", "title": "Someday", "smart": None, "items": []},
    {"ratingKey": "704", "section": "2", "title": "Comfort Shows", "smart": None, "items": ["201"]},
]

app = FastAPI()
app.state.methods = []
app.state.fail_sections = set()
app.state.fail_batches = False


@app.middleware("http")
async def check(request: Request, call_next):
    app.state.methods.append(request.method)
    if request.headers.get("x-plex-token") != TOKEN:
        return Response("Unauthorized", 401)
    return await call_next(request)


def container(**values):
    return JSONResponse({"MediaContainer": values})


def page(request, entries, **values):
    start = int(request.query_params.get("X-Plex-Container-Start", 0))
    size = int(request.query_params.get("X-Plex-Container-Size", 10**6))
    chunk = entries[start:start + size]
    return container(size=len(chunk), totalSize=len(entries), **values, **({"Metadata": chunk} if chunk else {}))


@app.get("/identity")
def identity():
    return container(machineIdentifier="fake-server")


@app.get("/library/sections")
def sections():
    return container(Directory=SECTIONS)


@app.get("/library/sections/{key}/all")
def section_items(key: str, request: Request):
    found = next((s for s in [*SECTIONS, HIDDEN] if s["key"] == key), None)
    if not found:
        return Response(status_code=404)
    if key in app.state.fail_sections:
        return Response(status_code=500)
    # Like the real thing, the list view leaves out labels and locks.
    slim = [{k: i[k] for k in ("ratingKey", "title")} for i in ITEMS if i["section"] == key]
    return page(request, slim, viewGroup=found["type"], librarySectionTitle=found["title"])


@app.get("/library/metadata/{keys}")
def metadata(keys: str):
    wanted = keys.split(",")
    if app.state.fail_batches and len(wanted) > 1:
        return Response(status_code=500)
    return container(Metadata=[i for i in ITEMS if i["ratingKey"] in wanted])


@app.get("/library/sections/{key}/collections")
def collections(key: str, request: Request):
    return page(request, [{k: v for k, v in c.items() if k != "items" and v} for c in COLLECTIONS if c["section"] == key])


@app.get("/library/collections/{key}/children")
def children(key: str, request: Request):
    found = next(c for c in COLLECTIONS if c["ratingKey"] == key)
    return page(request, [{"ratingKey": k} for k in found["items"]])


@app.get("/photo/:/transcode")
def photo(url: str):
    hue = int(url.split("/")[3]) * 47 % 360
    svg = f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 2 3"><rect width="2" height="3" fill="hsl({hue} 35% 35%)"/></svg>'
    return Response(svg, media_type="image/svg+xml")


tmdb = FastAPI()


@tmdb.get("/3/configuration")
def tmdb_configuration(api_key: str = ""):
    return Response(status_code=401 if api_key == "bad-key" else 200, content="{}")


@tmdb.get("/3/movie/{key}")
def tmdb_movie(key: int):
    if key == 1003:
        return Response(status_code=404)
    return {"id": key, "belongs_to_collection": {"id": 77}}


@tmdb.get("/3/collection/77")
def tmdb_collection():
    return {"id": 77, "name": "Harbor Lights Collection", "parts": [
        {"id": 1001, "title": "Harbor Lights", "release_date": "2001-05-01"},
        {"id": 1002, "title": "Harbor Lights: Low Tide", "release_date": "2004-05-01"},
        {"id": 1009, "title": "Harbor Lights: Landfall", "release_date": "2008-05-01"},
        {"id": 1010, "title": "Harbor Lights 4", "release_date": "2999-01-01"},
        {"id": 1011, "title": "Harbor Lights 5", "release_date": ""}]}


radarr = FastAPI()
radarr.state.name = "Radarr"
radarr.state.movies = []
radarr.state.changes = []


@radarr.middleware("http")
async def radarr_key(request: Request, call_next):
    if request.headers.get("x-api-key") != "radarrkey":
        return Response(status_code=401)
    if request.method != "GET":
        radarr.state.changes.append((request.method, request.url.path))
    return await call_next(request)


@radarr.get("/api/v3/system/status")
def radarr_status():
    return {"appName": radarr.state.name}


@radarr.get("/api/v3/rootfolder")
def radarr_roots():
    return [{"id": 1, "path": "/content/movies"}, {"id": 2, "path": "/content/kids"}]


@radarr.get("/api/v3/qualityprofile")
def radarr_profiles():
    return [{"id": 1, "name": "Any"}, {"id": 4, "name": "HD-1080p"}]


@radarr.get("/api/v3/movie")
def radarr_movies(tmdbId: int = 0):
    return [m for m in radarr.state.movies if not tmdbId or m["tmdbId"] == tmdbId]


@radarr.get("/api/v3/movie/lookup/tmdb")
def radarr_lookup(tmdbId: int):
    return {"title": "Harbor Lights: Landfall", "tmdbId": tmdbId, "year": 2008, "id": 0, "titleSlug": str(tmdbId)}


@radarr.post("/api/v3/movie", status_code=201)
async def radarr_add(request: Request):
    film = await request.json()
    if film["rootFolderPath"] not in ("/content/movies", "/content/kids"):
        return JSONResponse([{"propertyName": "RootFolderPath", "errorMessage": "Root folder does not exist"}], 400)
    radarr.state.movies.append({**film, "hasFile": False})
    return film
