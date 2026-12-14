# discogs-collection

**"Do I already own this record?" Ask your Discogs collection from the terminal.**

A small Python tool built around *your own* collection and wantlist. Type a
query from memory, typos and missing accents included, and get an answer. One
file, standard library only.

```console
$ discogs-collection have hybrid theorie
1 match(es):
  - Linkin Park — Hybrid Theory (2000) [Vinyl]
```

## Features

- **Forgiving search.** `bjork debut` finds *Björk — Début*; word order does
  not matter.
- **Fast.** Your collection is cached locally for 6 hours.
- **Honest.** If Discogs cannot be reached and there is no cached copy, you get
  an error, never a misleading "not in your collection".
- **Wantlist and market.** Add or remove wants, check the lowest asking price,
  read a tracklist.
- **No dependencies.** Easy to audit, easy to copy into your own project.

If you need the whole Discogs API (marketplace orders, lists, OAuth), use
[`python3-discogs-client`](https://github.com/joalla/discogs_client) instead.

## Install

Requires Python 3.9 or newer.

```bash
pip install git+https://github.com/flo75005/discogs-collection
```

You can also copy `discogs_collection.py` into your project.

## Configure

Create a personal token in **Discogs → Settings → Developers**, then:

```bash
export DISCOGS_TOKEN="your_token"
export DISCOGS_USERNAME="your_username"
```

Optional:

| Variable | Purpose |
|---|---|
| `DISCOGS_USER_AGENT` | identify your own application to Discogs |
| `DISCOGS_CACHE_FILE` | where to store the collection cache |

The tool does not read `.env` files by itself. To use one, start from
`.env.example` and load it with `set -a; source .env; set +a`.

## Command line

| Command | What it does |
|---|---|
| `discogs-collection have hybrid theory` | do you own it? |
| `discogs-collection count` | how many records you own |
| `discogs-collection search unknown pleasures` | search the public database |
| `discogs-collection info 1328` | genres, tracklist, community rating |
| `discogs-collection price 1328 --currency USD` | copies for sale and lowest price |
| `discogs-collection wantlist` | list your wantlist |
| `discogs-collection want 1328` | add to your wantlist |
| `discogs-collection unwant 1328` | remove from your wantlist |

Add `--refresh` to `have` or `count` right after buying records.

## Library

```python
import discogs_collection as dc

try:
    hits, total = dc.find_in_collection("hybrid theorie")
except dc.DiscogsError as e:
    print("Could not check:", e)
else:
    for it in hits:
        print(f"{it['artist']} — {it['title']} ({it['year']})")
```

| Function | Returns |
|---|---|
| `collection_items(force=False)` | full collection as light dicts |
| `collection_count(force=False)` | number of releases |
| `find_in_collection(query, limit=5, force=False)` | `(hits, total)` |
| `search_database(query, limit=5)` | public database search results |
| `release_details(release_id)` | title, artist, genres, tracklist, rating |
| `price_for_release(release_id, currency="EUR")` | number for sale and lowest price |
| `wantlist_items()` | your wantlist |
| `add_to_wantlist(release_id)` / `remove_from_wantlist(release_id)` | `None` |
| `add_to_collection(release_id, folder_id=1)` | `None` |
| `remove_from_collection(folder_id, release_id, instance_id)` | `None` |

All of them raise `DiscogsError` on failure. Rate-limited requests are retried
automatically.

## Your data

The token is read from the environment and sent only to `api.discogs.com`. The
cache holds your collection list, not your token.

## Development

```bash
python3 -m unittest discover -s tests
```

The tests run offline and need no Discogs account.

## License

MIT, see [LICENSE](LICENSE).

This application uses Discogs' API but is not affiliated with, sponsored or
endorsed by Discogs. "Discogs" is a trademark of Zink Media, LLC.
