"""Adds films to Radarr. The only change it can make is adding a film; it never edits or deletes."""
import httpx

from .plex import PlexError


class RadarrClient:
    def __init__(self, url, key, transport=None):
        if not url or not key:
            raise PlexError("Radarr isn't set up yet. Add it in Settings.")
        self.http = httpx.AsyncClient(base_url=url, headers={"X-Api-Key": key}, transport=transport,
                                      timeout=httpx.Timeout(60, connect=5))

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_):
        await self.http.aclose()

    async def call(self, method, path, **kwargs):
        try:
            res = await self.http.request(method, "/api/v3" + path, **kwargs)
        except httpx.TimeoutException:
            raise PlexError("Radarr took too long to answer.") from None
        except (httpx.HTTPError, httpx.InvalidURL) as err:
            raise PlexError(f"Couldn't reach Radarr ({type(err).__name__}). Check its address.") from None
        if res.status_code == 401:
            raise PlexError("Radarr rejected the API key.")
        try:
            data = res.json()
        except ValueError:
            raise PlexError("The server answered, but not like Radarr does. Check the address, "
                            "including any URL base such as /radarr.") from None
        if res.status_code >= 400:
            faults = data if isinstance(data, list) else [data]
            reasons = [f.get("errorMessage") or f.get("message") for f in faults if isinstance(f, dict)]
            raise PlexError("Radarr said: " + ("; ".join(r for r in reasons if r) or f"HTTP {res.status_code}"))
        return data

    async def check(self):
        about = await self.call("GET", "/system/status")
        name = about.get("appName") if isinstance(about, dict) else None
        if name != "Radarr":
            raise PlexError(f"That's {name}, not Radarr." if name else "That doesn't look like Radarr.")

    async def options(self):
        roots = await self.call("GET", "/rootfolder")
        profiles = await self.call("GET", "/qualityprofile")
        return {"roots": sorted(r["path"] for r in roots),
                "profiles": [{"id": p["id"], "name": p["name"]} for p in profiles]}

    async def movies(self):
        """TMDB ID -> whether Radarr has the file, for every film in Radarr."""
        return {m["tmdbId"]: bool(m.get("hasFile")) for m in await self.call("GET", "/movie") if m.get("tmdbId")}

    async def add(self, tmdb_id, root, quality, search):
        """Add one film. Returns False if Radarr already had it."""
        if await self.call("GET", "/movie", params={"tmdbId": tmdb_id}):
            return False
        film = await self.call("GET", "/movie/lookup/tmdb", params={"tmdbId": tmdb_id})
        film.pop("id", None)
        film.pop("path", None)
        await self.call("POST", "/movie", json={
            **film, "tmdbId": tmdb_id, "rootFolderPath": root, "qualityProfileId": quality, "monitored": True,
            "minimumAvailability": "released", "addOptions": {"searchForMovie": search}})
        return True
