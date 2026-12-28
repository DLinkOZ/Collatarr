# Collatarr

Shows what's tagged, and what isn't, across your Plex movie, TV and music libraries.

> **Early version.** It works, but it's new and has had little testing outside one Plex server. Please report anything that looks wrong.

Collatarr is **read-only**. It only sends GET requests to Plex and can't change your libraries.

## What it shows

- **Overview:** counts per library of titles with no collection, no labels, no genres, no match, missing details, multiple files or locked fields
- **Library:** every title with its path, collections, labels, genres and issues, with filters, search, a poster view and CSV export
- **Collections, Labels, Genres:** each one with its title count, including empty and single-title collections
- **Incomplete:** film series where you own some of the released films but not all (needs a free TMDB key)

## Install

You need Docker with Compose, and your [Plex token](https://support.plex.tv/articles/204059436-finding-an-authentication-token-x-plex-token/).

1. Copy the service from [`compose.yaml`](compose.yaml) into your compose file. Set `PLEX_URL` to your server's LAN address, and `PUID`/`PGID` to the user that should own `/config`.
2. Put `PLEX_TOKEN=...` in the `.env` file next to your compose file. All the optional settings are listed in [`.env.example`](.env.example); add any you want under `environment:`.
3. Run `docker compose up -d collatarr` and open `http://<docker-host>:7171`.
4. In **Settings**, select **Discover libraries**, switch off any you don't want, then select **Scan libraries**.

To update: `docker compose pull collatarr && docker compose up -d collatarr`

To build it yourself instead: `docker build -t collatarr .`

## Good to know

- **Keep it on your LAN.** There's no login unless you set `COLLATARR_PASSWORD`, and it's sent unencrypted unless you put HTTPS in front.
- **TV is tracked per show and music per artist.** The path is the folder, not each episode or track.
- **"No collection" counts smart collections as collections.** A title that's only in a smart collection isn't listed as missing one.
- **Home-video libraries** that use Plex's personal media agent aren't reported as unmatched.
- **With a TMDB key set,** the TMDB IDs of your films are sent to themoviedb.org to look up series. Nothing else leaves your network.
- Results are as fresh as the last scan. If a library fails to scan, its previous results stay.
- **"Multiple files" covers movies only.** It means one Plex entry with several versions, or one version split into parts. The same film listed twice in Plex isn't flagged.

## Develop

```sh
pip install -r requirements.txt pytest
python -m pytest
```

`tests/fake_plex.py` is a stand-in Plex server, so you don't need a real one.

## License

[MIT](LICENSE). Collatarr isn't affiliated with Plex, Radarr or Sonarr. It uses the TMDB API but is not endorsed or certified by TMDB.
