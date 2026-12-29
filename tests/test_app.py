import csv
import io
import os
import sqlite3
import subprocess
import sys
import time

import httpx
import pytest
from fastapi.testclient import TestClient

from app.main import create_app
from tests import fake_plex


@pytest.fixture
def make(tmp_path):
    fake_plex.app.state.methods.clear()
    fake_plex.app.state.fail_sections.clear()
    fake_plex.app.state.fail_batches = False
    fake_plex.radarr.state.name = "Radarr"
    fake_plex.radarr.state.movies.clear()
    fake_plex.radarr.state.changes.clear()
    clients = []

    def build(**env):
        settings = {"CONFIG_DIR": str(tmp_path), "PLEX_URL": "http://plex", "PLEX_TOKEN": "test-token",
                    "TMDB_API_KEY": "abc", **env}
        app = create_app(settings, httpx.ASGITransport(fake_plex.app), httpx.ASGITransport(fake_plex.tmdb),
                         httpx.ASGITransport(fake_plex.radarr))
        client = TestClient(app)
        client.__enter__()
        clients.append(client)
        return client

    yield build
    for client in clients:
        client.__exit__(None, None, None)


def scan(client):
    assert client.post("/api/scan").status_code == 202
    for _ in range(400):
        state = client.get("/api/status").json()["scan"]
        if not state["running"]:
            return state
        time.sleep(0.02)
    raise AssertionError("scan never finished")


def titles(client, **params):
    return [i["title"] for i in client.get("/api/items", params={"limit": 500, **params}).json()["items"]]


def test_discovery_skips_photos_and_keeps_choices(make):
    c = make()
    assert [l["title"] for l in c.post("/api/libraries/discover").json()] == ["Home Videos", "Movies", "Music", "TV Shows"]
    c.put("/api/libraries/3", json={"enabled": False})
    libs = {l["title"]: l for l in c.post("/api/libraries/discover").json()}
    assert libs["Home Videos"]["enabled"] == 0 and libs["Movies"]["enabled"] == 1


def test_manual_library(make):
    c = make()
    assert any(l["title"] == "Hidden Movies" and l["manual"] for l in c.post("/api/libraries", json={"key": 9}).json())
    assert scan(c)["errors"] == []
    assert titles(c, library=9) == ["Secret Film"]
    assert c.post("/api/libraries", json={"key": 55}).status_code == 502
    assert c.post("/api/libraries", json={"key": 4}).status_code == 502  # photos
    assert c.post("/api/libraries", json={"key": -1}).status_code == 422


def test_full_scan_and_reports(make):
    c = make()
    assert scan(c)["errors"] == []
    over = {l["title"]: l for l in c.get("/api/overview").json()}
    movies = over["Movies"]
    assert movies["total"] == 458  # spans several Plex pages
    assert movies["no_collection"] == 455
    assert movies["no_label"] == 456
    assert (movies["no_genre"], movies["unmatched"], movies["gaps"], movies["locked"]) == (1, 1, 1, 1)
    assert over["Home Videos"]["unmatched"] == 0  # personal media is never matched
    assert over["Music"]["gaps"] == 0
    assert titles(c, check="no_collection", library=2) == ["Kitchen Table Physics"]
    assert titles(c, check="unmatched") == ["home_rip_final"]
    assert titles(c, label="Family") == ["Harbor Lights", "Northbound", "The Quiet Orbit"]
    assert titles(c, collection=701) == ["Harbor Lights", "Harbor Lights: Low Tide"]
    item = c.get("/api/items", params={"q": "Low Tide"}).json()["items"][0]
    assert item["lock"] == ["genre", "title"] and item["path"].endswith("Low Tide.mkv")
    show = c.get("/api/items", params={"q": "Northbound"}).json()["items"][0]
    assert show["path"] == "/media/tv/Northbound"


def test_collections_and_tags(make):
    c = make()
    scan(c)
    got = {x["title"]: (x["smart"], x["size"]) for x in c.get("/api/collections").json()}
    assert got == {"Comfort Shows": (0, 1), "Harbor Lights": (0, 2), "Recent Sci-Fi": (1, 1), "Someday": (0, 0)}
    labels = {x["tag"]: x["size"] for x in c.get("/api/tags/label").json()}
    assert labels == {"4K": 1, "Family": 3}
    family = next(x for x in c.get("/api/tags/label").json() if x["tag"] == "Family")
    assert [(l["title"], l["size"]) for l in family["libraries"]] == [("Movies", 2), ("TV Shows", 1)]


def test_incomplete_ignores_unreleased(make):
    c = make()
    scan(c)
    [row] = c.get("/api/incomplete").json()
    assert (row["owned"], row["total"], [m["title"] for m in row["missing"]]) == (2, 3, ["Harbor Lights: Landfall"])
    assert [(i["title"], i["library"]) for i in row["have"]] == [("Harbor Lights", "Movies"), ("Harbor Lights: Low Tide", "Movies")]
    assert len(c.get("/api/incomplete", params={"library": 1}).json()) == 1
    assert c.get("/api/incomplete", params={"library": 3}).json() == []


def test_search_treats_wildcards_literally(make):
    c = make()
    scan(c)
    assert titles(c, q="100%_real") == ["=SUM(1,1)"]
    assert titles(c, q="%%") == []


def test_csv_neutralises_formulas(make):
    c = make()
    scan(c)
    res = c.get("/api/items.csv", params={"library": 1})
    rows = list(csv.reader(io.StringIO(res.text.lstrip("\ufeff"))))
    assert len(rows) == 459 and any(r[0] == "'=SUM(1,1)" for r in rows)


def test_only_ever_reads_from_plex(make):
    c = make()
    c.post("/api/libraries", json={"key": 9})
    scan(c)
    assert c.get("/api/poster/101").status_code == 200
    assert set(fake_plex.app.state.methods) == {"GET"}


def test_failed_library_keeps_old_data(make):
    c = make()
    scan(c)
    fake_plex.app.state.fail_sections.add("1")
    state = scan(c)
    assert len(state["errors"]) == 1 and state["errors"][0].startswith("Movies:")
    over = {l["title"]: l for l in c.get("/api/overview").json()}
    assert over["Movies"]["total"] == 458 and over["Movies"]["error"]


def test_batch_failure_falls_back(make):
    c = make()
    fake_plex.app.state.fail_batches = True
    assert scan(c)["errors"] == []
    assert c.get("/api/items").json()["total"] == 462


def test_bad_token_and_missing_config(make):
    assert "token" in scan(make(PLEX_TOKEN="wrong"))["errors"][0]
    c = make(PLEX_URL="")
    res = c.post("/api/libraries/discover")
    assert res.status_code == 502 and "Settings" in res.json()["detail"]


def test_password(make):
    c = make(COLLATARR_PASSWORD="hunter")
    assert c.get("/").status_code == 401
    assert c.get("/", headers={"Authorization": "Basic %%%"}).status_code == 401
    assert c.get("/", auth=("admin", "nope")).status_code == 401
    assert c.get("/", auth=("admin", "hunter")).status_code == 200
    assert c.get("/api/health").status_code == 200


def test_token_never_reaches_the_browser(make):
    c = make()
    scan(c)
    for path in ("status", "settings", "libraries", "overview", "items", "collections"):
        assert "test-token" not in c.get("/api/" + path).text


def test_multiple_files(make):
    c = make()
    scan(c)
    assert titles(c, check="multi_file") == ["Old Epic", "Two Cuts"]
    assert titles(c, check="versions") == ["Two Cuts"]
    assert titles(c, check="split") == ["Old Epic"]
    item = c.get("/api/items", params={"check": "split"}).json()["items"][0]
    assert item["path"].split("\n") == ["/media/movies/Old Epic/cd1.avi", "/media/movies/Old Epic/cd2.avi"]


def test_upgrade_keeps_existing_data(make, tmp_path):
    c = make()
    scan(c)
    db = sqlite3.connect(tmp_path / "collatarr.db")
    for column in ("versions", "parts"):
        db.execute(f"ALTER TABLE items DROP COLUMN {column}")
    db.commit()
    db.close()
    c = make()
    assert c.get("/api/items").json()["total"] == 462
    assert titles(c, check="multi_file") == []
    scan(c)
    assert len(titles(c, check="multi_file")) == 2


def put(client, url="http://plex", token="", **extra):
    return client.put("/api/settings/plex", json={"url": url, "token": token, **extra})


def test_plex_server_set_up_in_the_app(make):
    c = make(PLEX_URL="", PLEX_TOKEN="")
    assert not c.get("/api/status").json()["configured"]
    assert put(c).status_code == 422  # no token anywhere yet
    res = put(c, " plex/web/index.html#!/ ", " test-token ")
    assert res.status_code == 200 and "test-token" not in res.text
    assert res.json()["url"] == "http://plex" and res.json()["libraries"] == 4
    assert scan(c)["errors"] == []
    again = make(PLEX_URL="", PLEX_TOKEN="")  # survives a restart
    assert again.get("/api/status").json()["configured"]


def test_docker_settings_are_copied_in_once(make):
    c = make(SCAN_INTERVAL_HOURS="12", COLLATARR_PASSWORD="old-password")
    assert c.get("/api/settings").status_code == 401
    c.auth = ("admin", "old-password")
    scan(c)
    got = c.get("/api/settings").json()
    assert got["plex"] == {"url": "http://plex", "verify": True, "has_token": True}
    assert got["tmdb"]["has_key"] and got["schedule"]["hours"] == 12 and "PLEX_TOKEN" in got["leftover"]
    # Removing them from Docker changes nothing.
    c = make(PLEX_URL="", PLEX_TOKEN="", TMDB_API_KEY="")
    c.auth = ("admin", "old-password")
    assert c.get("/api/items").json()["total"] == 462
    assert scan(c)["errors"] == []
    assert c.get("/api/settings").json()["leftover"] == []
    # What's saved in the app beats what's still in Docker.
    c.put("/api/settings/login", json={"enabled": False})
    c.put("/api/settings/tmdb", json={"key": ""})
    c = make(COLLATARR_PASSWORD="old-password")
    assert c.get("/api/settings").json()["login"]["enabled"] is False
    assert c.get("/api/settings").json()["tmdb"]["has_key"] is False


def test_tmdb_key_is_checked_before_saving(make):
    c = make(TMDB_API_KEY="")
    assert c.put("/api/settings/tmdb", json={"key": "bad-key"}).status_code == 502
    assert not c.get("/api/status").json()["tmdb"]
    assert c.put("/api/settings/tmdb", json={"key": " good-key "}).status_code == 200
    assert "good-key" not in c.get("/api/settings").text
    scan(c)
    assert len(c.get("/api/incomplete").json()) == 1


def test_schedule_counts_from_last_scan(make):
    c = make()
    due = c.app.state.scanner.due
    assert not due(time.time() + 10**9)  # off by default
    assert c.put("/api/settings/schedule", json={"hours": -1}).status_code == 422
    c.put("/api/settings/schedule", json={"hours": 6})
    scan(c)
    assert not due(time.time() + 5 * 3600)
    assert due(time.time() + 6 * 3600 + 5)


def test_login_set_in_the_app(make, tmp_path):
    c = make()
    for bad in ({"username": "a:b", "password": "long-enough"}, {"username": "pat", "password": "short"}):
        assert c.put("/api/settings/login", json={"enabled": True, **bad}).status_code == 422
    c.put("/api/settings/login", json={"enabled": True, "username": "sam", "password": "long-enough"})
    assert b"long-enough" not in (tmp_path / "collatarr.db").read_bytes()
    assert c.get("/api/items").status_code == 401 and "www-authenticate" not in c.get("/api/items").headers
    assert "www-authenticate" in c.get("/").headers
    for _ in range(2):
        assert c.get("/", auth=("sam", "long-enough")).status_code == 200
        assert c.get("/", auth=("sam", "wrong-password")).status_code == 401
        assert c.get("/", auth=("other", "long-enough")).status_code == 401
    c.put("/api/settings/login", json={"enabled": True, "username": "sam", "password": "new-password"}, auth=("sam", "long-enough"))
    assert c.get("/", auth=("sam", "long-enough")).status_code == 401
    done = subprocess.run([sys.executable, "-m", "app.login", "off"], env={**os.environ, "CONFIG_DIR": str(tmp_path)}, capture_output=True)
    assert done.returncode == 0 and c.get("/").status_code == 200


def test_saved_token_is_never_sent_to_a_new_address(make):
    c = make()
    put(c)
    fake_plex.app.state.methods.clear()
    assert put(c, "http://evil").status_code == 422
    assert put(c, "https://plex").status_code == 422
    assert fake_plex.app.state.methods == []
    assert c.get("/api/settings").json()["plex"]["url"] == "http://plex"


def test_bad_plex_settings_are_not_saved(make):
    c = make(PLEX_URL="", PLEX_TOKEN="")
    assert put(c, token="wrong").status_code == 502
    assert put(c, token="caf\u00e9").status_code == 422
    for url in ("", "ftp://plex", "http://", "http://a b", "http://u:p@plex", "http://plex:notaport", "http://[bad"):
        assert put(c, url, "test-token").status_code == 502, url
    assert not c.get("/api/status").json()["configured"]


def test_switching_servers_clears_old_results(make, tmp_path):
    c = make()
    scan(c)
    db = sqlite3.connect(tmp_path / "collatarr.db")
    db.execute("UPDATE meta SET value='another-server' WHERE name='machine_id'")
    db.commit()
    db.close()
    assert put(c, token="test-token").json()["switched"] is True
    assert c.get("/api/items").json()["total"] == 0
    assert len(c.get("/api/libraries").json()) == 4


def test_database_is_private(make, tmp_path):
    make()
    assert (tmp_path / "collatarr.db").stat().st_mode & 0o077 == 0


def test_scan_one_library(make):
    c = make()
    scan(c)
    before = {l["key"]: l["scanned_at"] for l in c.get("/api/libraries").json()}
    last = c.app.state.scanner.db.get_meta("last_scan")
    time.sleep(1.1)  # scan times are stored to the second
    assert c.post("/api/scan", params={"library": 2}).status_code == 202
    while c.get("/api/status").json()["scan"]["running"]:
        time.sleep(0.02)
    after = {l["key"]: l["scanned_at"] for l in c.get("/api/libraries").json()}
    assert [k for k in after if after[k] != before[k]] == [2]
    assert c.get("/api/items").json()["total"] == 462
    assert c.app.state.scanner.db.get_meta("last_scan") == last
    c.put("/api/libraries/2", json={"enabled": False})
    assert c.post("/api/scan", params={"library": 2}).status_code == 404


def test_choose_libraries_for_incomplete(make, tmp_path):
    c = make()
    c.post("/api/libraries/discover")
    c.put("/api/libraries/1", json={"incomplete": False})
    scan(c)
    assert c.get("/api/incomplete").json() == []
    assert c.get("/api/incomplete", params={"library": 1}).json() == []
    db = sqlite3.connect(tmp_path / "collatarr.db")
    assert db.execute("SELECT COUNT(*) FROM tmdb_movies").fetchone()[0] == 0  # nothing sent to TMDB
    db.close()
    assert c.get("/api/items", params={"library": 1}).json()["total"] == 458  # still scanned
    c.post("/api/libraries/discover")
    c.put("/api/libraries/1", json={"enabled": True})
    assert next(l for l in c.get("/api/libraries").json() if l["key"] == 1)["incomplete"] == 0  # choice kept
    c.put("/api/libraries/1", json={"incomplete": True})
    scan(c)
    assert len(c.get("/api/incomplete").json()) == 1
    # An excluded library lists no series of its own, but its films still count as owned.
    db = sqlite3.connect(tmp_path / "collatarr.db")
    db.execute("UPDATE items SET library_key=3 WHERE key=102")
    db.commit()
    db.close()
    c.put("/api/libraries/3", json={"incomplete": False})
    [row] = c.get("/api/incomplete").json()
    assert (row["owned"], row["total"]) == (2, 3)
    assert c.put("/api/libraries/2", json={"incomplete": False}).status_code == 404  # TV


def test_upgrade_includes_every_library(make, tmp_path):
    c = make()
    scan(c)
    db = sqlite3.connect(tmp_path / "collatarr.db")
    db.execute("ALTER TABLE libraries DROP COLUMN incomplete")
    db.commit()
    db.close()
    assert len(make().get("/api/incomplete").json()) == 1


RADARR = {"url": "radarr:7878/", "key": "radarrkey", "root": "/content/movies", "quality": 4}


def test_radarr_settings(make):
    c = make()
    save = lambda **changes: c.put("/api/settings/radarr", json={**RADARR, **changes})
    assert c.get("/api/radarr/options").status_code == 502
    assert save(key="wrong").status_code == 502 and save(key="").status_code == 422
    fake_plex.radarr.state.name = "Whisparr"
    assert "Whisparr" in save().json()["detail"]
    fake_plex.radarr.state.name = "Radarr"
    assert not c.get("/api/status").json()["radarr"]
    assert save(root="/gone", quality=99).json() == {"ready": False}
    assert save(key="").json() == {"ready": True}
    assert save(key="", url="http://evil").status_code == 422  # a saved key never goes to a new address
    got = c.get("/api/settings")
    assert "radarrkey" not in got.text and got.json()["radarr"]["url"] == "http://radarr:7878"
    assert fake_plex.radarr.state.changes == []
    c.delete("/api/settings/radarr")
    assert not c.get("/api/status").json()["radarr"]


def test_add_missing_film_to_radarr(make):
    c = make()
    scan(c)
    c.put("/api/settings/radarr", json={**RADARR, "search": False})
    assert c.get("/api/radarr/movies").json() == {}
    add = lambda film, **changes: c.put(f"/api/radarr/movies/{film}", json={"root": "/content/kids", "quality": 4, **changes})
    assert add(1001).status_code == 422 and add(5).status_code == 422  # owned, or not listed
    assert "Root folder does not exist" in add(1009, root="/nope").json()["detail"]
    assert add(1009).json() == {"added": True}
    [film] = fake_plex.radarr.state.movies
    assert (film["rootFolderPath"], film["qualityProfileId"], film["monitored"]) == ("/content/kids", 4, True)
    assert film["addOptions"] == {"searchForMovie": False} and "id" not in film
    assert c.get("/api/radarr/movies").json() == {"1009": False}
    assert add(1009).json() == {"added": False} and len(fake_plex.radarr.state.movies) == 1
    assert {m for m, _ in fake_plex.radarr.state.changes} == {"POST"}
