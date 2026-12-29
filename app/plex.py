"""Read-only Plex client. It has no method that sends anything but GET."""
from urllib.parse import urlsplit

import httpx

PAGE = 200
BATCH = 40
# Plex library type -> the "type" number for its top-level items
ITEM_TYPES = {"movie": 1, "show": 2, "artist": 8}


class PlexError(Exception):
    """A problem worth showing to the user as-is. Never contains the token."""


def truthy(value):
    return value in (True, 1, "1", "true")


def clean_url(text, example="http://192.168.1.50:32400"):
    """Tidy a typed or pasted server address, such as one copied from Plex Web."""
    text = text.strip()
    try:
        parts = urlsplit(text if "://" in text else "http://" + text)
        port = f":{parts.port}" if parts.port else ""
        host = parts.hostname
    except ValueError:
        host = None
    if not host or parts.scheme not in ("http", "https") or "@" in parts.netloc or any(c.isspace() for c in text):
        raise PlexError(f"That isn't a valid server address. Use something like {example}.")
    host = f"[{host}]" if ":" in host else host
    path = parts.path.rstrip("/")
    return f"{parts.scheme}://{host}{port}{'' if path.startswith('/web') else path}"


class PlexClient:
    def __init__(self, url, token, verify=True, transport=None):
        if not url or not token:
            raise PlexError("Plex isn't set up yet. Add your server in Settings.")
        self.http = httpx.AsyncClient(
            base_url=url.rstrip("/"),
            headers={
                "X-Plex-Token": token,
                "X-Plex-Client-Identifier": "collatarr",
                "X-Plex-Product": "Collatarr",
                "Accept": "application/json",
            },
            timeout=httpx.Timeout(60, connect=10),
            verify=verify,
            transport=transport,
        )

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_):
        await self.http.aclose()

    async def raw(self, path, params=None):
        try:
            res = await self.http.get(path, params=params)
        except httpx.TimeoutException:
            raise PlexError("Plex took too long to answer.") from None
        except (httpx.HTTPError, httpx.InvalidURL) as err:
            raise PlexError(f"Couldn't reach Plex ({type(err).__name__}). Check the server address.") from None
        if res.status_code == 401:
            raise PlexError("Plex rejected the token. Check the token in Settings.")
        if res.status_code == 404:
            raise PlexError("Plex has nothing at that address or ID.")
        if res.status_code >= 400:
            raise PlexError(f"Plex returned an error (HTTP {res.status_code}).")
        return res

    async def get(self, path, params=None):
        res = await self.raw(path, params)
        try:
            return res.json()["MediaContainer"]
        except (ValueError, KeyError, TypeError):
            raise PlexError("The server answered, but not like Plex does. Check the server address.") from None

    async def paged(self, path, params=None):
        """Every entry from a list endpoint, whether or not it honours paging."""
        out, seen = [], set()
        while True:
            page = await self.get(
                path,
                {**(params or {}), "X-Plex-Container-Start": len(out), "X-Plex-Container-Size": PAGE},
            )
            fresh = [m for m in page.get("Metadata", []) if m["ratingKey"] not in seen]
            if not fresh:
                return out
            seen.update(m["ratingKey"] for m in fresh)
            out += fresh
            total = page.get("totalSize")
            if total is not None and len(out) >= int(total):
                return out

    async def machine_id(self):
        return (await self.get("/identity")).get("machineIdentifier", "")

    async def libraries(self):
        found = (await self.get("/library/sections")).get("Directory", [])
        return [
            {
                "key": int(d["key"]),
                "title": d.get("title", ""),
                "type": d["type"],
                "agent": d.get("agent", ""),
            }
            for d in found
            if d.get("type") in ITEM_TYPES
        ]

    async def library_by_id(self, key):
        """Look up one library directly, for libraries discovery doesn't list."""
        page = await self.get(
            f"/library/sections/{int(key)}/all",
            {"X-Plex-Container-Start": 0, "X-Plex-Container-Size": 1},
        )
        kind = page.get("viewGroup")
        if kind not in ITEM_TYPES:
            raise PlexError("That library isn't a movie, TV or music library.")
        return {
            "key": int(key),
            "title": page.get("librarySectionTitle") or page.get("title1") or f"Library {key}",
            "type": kind,
            "agent": "",
        }

    async def item_keys(self, library_key, kind):
        items = await self.paged(f"/library/sections/{library_key}/all", {"type": ITEM_TYPES[kind]})
        return [int(m["ratingKey"]) for m in items]

    async def details(self, keys):
        """Full records. Plex's list view leaves out labels and trims genres."""
        path = "/library/metadata/" + ",".join(map(str, keys))
        try:
            return (await self.get(path, {"includeGuids": 1})).get("Metadata", [])
        except PlexError:
            if len(keys) == 1:
                raise
        # One bad item can fail a batch, so retry one at a time.
        out = []
        for key in keys:
            out += (await self.get(f"/library/metadata/{key}", {"includeGuids": 1})).get("Metadata", [])
        return out

    async def collections(self, library_key):
        return await self.paged(f"/library/sections/{library_key}/collections")

    async def collection_items(self, collection_key):
        items = await self.paged(f"/library/collections/{collection_key}/children")
        return [int(m["ratingKey"]) for m in items]
