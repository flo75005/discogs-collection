"""discogs_collection — a lightweight, dependency-free Discogs client focused on
*your own* record collection and wantlist.

Search your collection with typo-tolerant, accent-insensitive matching, look up
marketplace prices, inspect releases, and manage your wantlist, using only the
Python standard library.

Configuration via environment variables:
    DISCOGS_TOKEN       your personal Discogs API token (Settings > Developers)
    DISCOGS_USERNAME    your Discogs username
    DISCOGS_USER_AGENT  optional; Discogs requires a User-Agent string
    DISCOGS_CACHE_FILE  optional; collection cache path (default: XDG cache dir)

Example:
    import discogs_collection as dc
    hits, total = dc.find_in_collection("hybrid theory")
    print(total, "match(es)")

Every function that talks to Discogs raises DiscogsError when it cannot give a
reliable answer, so "not found" is never confused with "could not check".
"""
import difflib
import json
import os
import pathlib
import re
import sys
import time
import unicodedata
import urllib.error
import urllib.parse
import urllib.request
import warnings

__version__ = "1.0.0"
__all__ = [
    "DiscogsError",
    "collection_items",
    "collection_count",
    "find_in_collection",
    "search_database",
    "release_details",
    "price_for_release",
    "wantlist_items",
    "add_to_wantlist",
    "remove_from_wantlist",
    "add_to_collection",
    "remove_from_collection",
]

API = "https://api.discogs.com"
CACHE_TTL = 6 * 3600  # collections rarely change fast enough to warrant fresher data
MAX_RETRIES = 3  # retries after an HTTP 429 (rate limit)
_WORD_RATIO = 0.75  # how close a mistyped word must be to count as a match


class DiscogsError(Exception):
    """Discogs could not be queried: configuration, network or API error."""


# ----------------------------------------------------------------------------- config
def _env(name):
    value = os.environ.get(name)
    if not value:
        raise DiscogsError(
            f"missing environment variable {name} (see the README for configuration)"
        )
    return value


def _user_path():
    return "/users/" + urllib.parse.quote(_env("DISCOGS_USERNAME"), safe="")


def _user_agent():
    # Discogs rejects requests without a User-Agent. Override via DISCOGS_USER_AGENT.
    return os.environ.get("DISCOGS_USER_AGENT") or f"discogs-collection/{__version__}"


def _cache_file():
    override = os.environ.get("DISCOGS_CACHE_FILE")
    if override:
        return pathlib.Path(override)
    base = os.environ.get("XDG_CACHE_HOME") or os.path.expanduser("~/.cache")
    return pathlib.Path(base) / "discogs_collection" / "collection.json"


# ----------------------------------------------------------------------------- HTTP
def _request(method, path, params=None, body=None, timeout=15):
    """Send one authenticated request and return the decoded JSON (or {})."""
    url = API + path
    if params:
        url += "?" + urllib.parse.urlencode(params)
    headers = {
        "User-Agent": _user_agent(),
        "Authorization": f"Discogs token={_env('DISCOGS_TOKEN')}",
    }
    data = None
    if body is not None:
        data = json.dumps(body).encode()
        headers["Content-Type"] = "application/json"

    for attempt in range(MAX_RETRIES + 1):
        req = urllib.request.Request(url, data=data, method=method, headers=headers)
        try:
            with urllib.request.urlopen(req, timeout=timeout) as response:
                raw = response.read()
            return json.loads(raw.decode()) if raw else {}
        except urllib.error.HTTPError as e:
            if e.code == 429 and attempt < MAX_RETRIES:
                time.sleep(_retry_delay(e, attempt))
                continue
            hints = {
                401: " (check DISCOGS_TOKEN)",
                404: " (not found)",
                429: " (rate limit, try again in a minute)",
            }
            if e.code == 404 and path.startswith("/users/"):
                hints[404] = " (user or entry not found, check DISCOGS_USERNAME)"
            raise DiscogsError(f"Discogs returned HTTP {e.code}{hints.get(e.code, '')}") from e
        except (OSError, ValueError) as e:  # network failure or unreadable response
            raise DiscogsError(f"could not reach Discogs: {e}") from e


def _retry_delay(error, attempt):
    try:
        return min(float(error.headers["Retry-After"]), 60.0)
    except (KeyError, TypeError, ValueError):
        return 5.0 * 2 ** attempt


def _paginate(path, key):
    """Yield every entry of a paginated endpoint; raise rather than truncate."""
    page = 1
    while True:
        d = _request("GET", path, {"per_page": 100, "page": page})
        yield from d.get(key, [])
        if page >= d.get("pagination", {}).get("pages", 1):
            return
        page += 1


# ----------------------------------------------------------------------------- formatting
def _artist_names(artists):
    # Discogs disambiguates homonyms with a number: "Nirvana (2)".
    names = [re.sub(r" \(\d+\)$", "", a["name"]) for a in artists or []]
    return ", ".join(names) or "?"


# ----------------------------------------------------------------------------- cache
def _load_cache(max_age=CACHE_TTL):
    """Return the cached items for the current user, or None."""
    try:
        c = json.loads(_cache_file().read_text(encoding="utf-8"))
        if c["user"] != os.environ.get("DISCOGS_USERNAME"):
            return None
        if max_age is None or time.time() - c["ts"] < max_age:
            return c["items"]
    except (OSError, ValueError, KeyError, TypeError):
        pass  # a missing or unreadable cache is not an error
    return None


def _save_cache(user, items):
    try:
        path = _cache_file()
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(
            json.dumps({"user": user, "ts": time.time(), "items": items}),
            encoding="utf-8",
        )
    except OSError:
        pass  # caching is best-effort


def _clear_cache():
    try:
        _cache_file().unlink()
    except OSError:
        pass


# ----------------------------------------------------------------------------- collection
def _collection_entry(release):
    b = release.get("basic_information", {})
    return {
        "id": release["id"],
        "instance_id": release.get("instance_id"),
        "folder_id": release.get("folder_id", 1),
        "title": b.get("title", "?"),
        "artist": _artist_names(b.get("artists")),
        "year": b.get("year"),
        "formats": ", ".join(f["name"] for f in b.get("formats", [])),
    }


def collection_items(force=False):
    """Return the full collection as lightweight dicts, cached for 6h.

    Pass force=True to bypass the cache and refetch. If a refresh fails but an
    older cache exists, it is returned with a warning.
    """
    if not force:
        cached = _load_cache()
        if cached is not None:
            return cached
    path = _user_path() + "/collection/folders/0/releases"
    try:
        items = [_collection_entry(r) for r in _paginate(path, "releases")]
    except DiscogsError as e:
        stale = None if force else _load_cache(max_age=None)
        if stale is None:
            raise
        warnings.warn(f"{e}; using an outdated copy of your collection", stacklevel=2)
        return stale
    _save_cache(os.environ["DISCOGS_USERNAME"], items)
    return items


def collection_count(force=False):
    """Number of releases in your collection."""
    return len(collection_items(force))


def _normalize(text):
    """Lower-case, strip accents and punctuation: "Björk – Début" -> "bjork debut"."""
    decomposed = unicodedata.normalize("NFKD", text)
    plain = "".join(c for c in decomposed if not unicodedata.combining(c))
    return " ".join(re.findall(r"[^\W_]+", plain.casefold()))


def _word_score(word, candidates):
    if any(word in c for c in candidates):
        return 1.0
    return max(
        (difflib.SequenceMatcher(None, word, c).ratio() for c in candidates),
        default=0.0,
    )


def find_in_collection(query, limit=5, force=False):
    """Search your collection by artist and title.

    Returns (results truncated to `limit`, total number of matches). Exact
    phrase matches win. Otherwise every word of the query must match a word of
    the artist or title, tolerating typos.
    """
    q = _normalize(query)
    items = collection_items(force)
    if not q:
        return [], 0
    haystacks = [(_normalize(f"{it['artist']} {it['title']}"), it) for it in items]
    exact = [it for hay, it in haystacks if q in hay]
    if exact:
        return exact[:limit], len(exact)
    scored = []
    for hay, it in haystacks:
        candidates = hay.split()
        scores = [_word_score(word, candidates) for word in q.split()]
        if min(scores) >= _WORD_RATIO:
            scored.append((sum(scores) / len(scores), it))
    scored.sort(key=lambda x: -x[0])
    return [it for _, it in scored[:limit]], len(scored)


# ----------------------------------------------------------------------------- database
def search_database(query, limit=5):
    """Search the public Discogs release database."""
    d = _request("GET", "/database/search",
                 {"q": query, "type": "release", "per_page": limit})
    return [
        {
            "id": r.get("id"),
            "title": r.get("title", "?"),
            "year": r.get("year"),
            "format": ", ".join(r.get("format") or []),
            "genre": ", ".join(r.get("genre") or []),
        }
        for r in d.get("results", [])[:limit]
    ]


def release_details(release_id):
    """Title, artists, genres, tracklist and community figures of a release."""
    d = _request("GET", f"/releases/{int(release_id)}")
    community = d.get("community") or {}
    return {
        "title": d.get("title", "?"),
        "artist": _artist_names(d.get("artists")),
        "year": d.get("year"),
        "genres": ", ".join(d.get("genres") or []),
        "styles": ", ".join(d.get("styles") or []),
        "tracklist": [t["title"] for t in d.get("tracklist", []) if t.get("type_") == "track"],
        "rating": (community.get("rating") or {}).get("average"),
        "have": community.get("have"),
        "want": community.get("want"),
    }


def price_for_release(release_id, currency="EUR"):
    """Marketplace stats: number for sale and lowest listed price."""
    d = _request("GET", f"/marketplace/stats/{int(release_id)}", {"curr_abbr": currency})
    lowest = d.get("lowest_price")
    return {
        "num_for_sale": d.get("num_for_sale") or 0,
        "lowest_price": lowest["value"] if lowest else None,
        "currency": lowest["currency"] if lowest else currency,
    }


# ----------------------------------------------------------------------------- wantlist
def wantlist_items():
    """Return your wantlist."""
    items = []
    for w in _paginate(_user_path() + "/wants", "wants"):
        b = w.get("basic_information", {})
        items.append({
            "id": w["id"],
            "title": b.get("title", "?"),
            "artist": _artist_names(b.get("artists")),
        })
    return items


def add_to_wantlist(release_id):
    _request("PUT", f"{_user_path()}/wants/{int(release_id)}", body={})


def remove_from_wantlist(release_id):
    _request("DELETE", f"{_user_path()}/wants/{int(release_id)}")


def add_to_collection(release_id, folder_id=1):
    """Add one copy of a release to a folder (1 is "Uncategorized")."""
    _request(
        "POST",
        f"{_user_path()}/collection/folders/{int(folder_id)}/releases/{int(release_id)}",
        body={},
    )
    _clear_cache()


def remove_from_collection(folder_id, release_id, instance_id):
    """Remove one copy. The three ids come from the collection_items() entries."""
    _request(
        "DELETE",
        f"{_user_path()}/collection/folders/{int(folder_id)}"
        f"/releases/{int(release_id)}/instances/{int(instance_id)}",
    )
    _clear_cache()


# ----------------------------------------------------------------------------- CLI
def _parser():
    import argparse

    p = argparse.ArgumentParser(
        prog="discogs-collection",
        description="Query your Discogs collection from the command line.",
    )
    p.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    sub = p.add_subparsers(dest="cmd", required=True, metavar="command")

    s = sub.add_parser("count", help="how many releases are in your collection")
    s.add_argument("--refresh", action="store_true", help="ignore the cache")
    s = sub.add_parser("have", help="do you own this? (typo-tolerant)")
    s.add_argument("query", nargs="+")
    s.add_argument("--refresh", action="store_true", help="ignore the cache")
    s = sub.add_parser("search", help="search the public Discogs database")
    s.add_argument("query", nargs="+")
    sub.add_parser("wantlist", help="list your wantlist")
    s = sub.add_parser("want", help="add a release to your wantlist")
    s.add_argument("release_id", type=int)
    s = sub.add_parser("unwant", help="remove a release from your wantlist")
    s.add_argument("release_id", type=int)
    s = sub.add_parser("price", help="marketplace price for a release id")
    s.add_argument("release_id", type=int)
    s.add_argument("--currency", default="EUR", help="default: %(default)s")
    s = sub.add_parser("info", help="details for a release id")
    s.add_argument("release_id", type=int)
    return p


def _run(args):
    if args.cmd == "count":
        print(f"{collection_count(args.refresh)} release(s)")
    elif args.cmd == "have":
        hits, total = find_in_collection(" ".join(args.query), force=args.refresh)
        if not total:
            print("not in your collection")
            return
        print(f"{total} match(es):")
        for it in hits:
            print(f"  - {it['artist']} — {it['title']} ({it.get('year') or '?'}) [{it['formats']}]")
    elif args.cmd == "search":
        results = search_database(" ".join(args.query))
        if not results:
            print("no results")
        for r in results:
            print(f"  #{r['id']} {r['title']} ({r.get('year') or '?'}) [{r['format']}]")
    elif args.cmd == "wantlist":
        items = wantlist_items()
        for w in items:
            print(f"  #{w['id']} {w['artist']} — {w['title']}")
        print(f"{len(items)} item(s)")
    elif args.cmd == "want":
        add_to_wantlist(args.release_id)
        print(f"#{args.release_id} added to your wantlist")
    elif args.cmd == "unwant":
        remove_from_wantlist(args.release_id)
        print(f"#{args.release_id} removed from your wantlist")
    elif args.cmd == "price":
        pr = price_for_release(args.release_id, args.currency)
        if pr["lowest_price"] is None:
            print("none for sale")
        else:
            print(f"{pr['num_for_sale']} for sale, lowest "
                  f"{pr['lowest_price']:.2f} {pr['currency']}")
    elif args.cmd == "info":
        d = release_details(args.release_id)
        print(f"{d['artist']} — {d['title']} ({d.get('year') or '?'})")
        print(f"  genres: {d['genres']}  styles: {d['styles']}")
        print(f"  rating: {d['rating']}  have: {d['have']}  want: {d['want']}")
        for t in d["tracklist"]:
            print(f"    · {t}")


def _main(argv=None):
    args = _parser().parse_args(argv)
    # Legacy Windows consoles cannot print every character found in record titles.
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(errors="replace")
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        try:
            _run(args)
            return 0
        except DiscogsError as e:
            print(f"error: {e}", file=sys.stderr)
            return 1
        finally:
            for w in caught:
                print(f"warning: {w.message}", file=sys.stderr)


if __name__ == "__main__":
    sys.exit(_main())
