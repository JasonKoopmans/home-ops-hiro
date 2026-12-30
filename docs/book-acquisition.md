# Book downloads: Bookshelf, removed 2026-12-30

Read before adding an app that searches for and downloads books again.

## What happened

`default/bookshelf` (`ghcr.io/pennydreadful/bookshelf`, `hardcover-v0.4.20.129`, a fork of the retired Readarr) was removed
in #1518 and #1519. Search had stopped working and the owner downloads a book only now and then.

Checked 2026-12-28:

- **The pod was healthy and search was dead.** RSS sync ran normally and nothing alerted. Only the app's log showed it:
  `Search for '<query>' failed. Unable to communicate with metadata source`, after `Http request timed out`.
- **Cause: the default metadata server.** The `hardcover` image asks the free shared instance `hardcover.bookinfo.pro`, whose
  `/search` hung with no response, also from outside the cluster
  ([rreading-glasses#617](https://github.com/blampe/rreading-glasses/issues/617), reported hanging since 2026-11-26).
- Readarr was archived in 2025. `pennydreadful/bookshelf` was not archived, but its last commit was 2026-09-11.

## Options not taken

| Option | What was known |
|---|---|
| Self-host `rreading-glasses` and set `METADATA_URL` | Needs a Hardcover API token and Postgres. Last commit 2026-04; [#595](https://github.com/blampe/rreading-glasses/issues/595) reports empty searches on free-tier Hardcover accounts |
| Replace with [LazyLibrarian](https://gitlab.com/LazyLibrarian/LazyLibrarian) | Actively committed to, with several metadata sources (Google Books, OpenLibrary, Hardcover, Goodreads, DNB). **Not tried**, so its search quality is unknown. A short install video says it does not work with Prowlarr; unverified |
| Wait for the shared server | No date |

To try again: check those two issues first, and run one search against the metadata source before wiring anything.

## What was left behind

- The library, `media/books` on the `qbittorrent-downloads` volume (1 file, 4.6MB). That volume has local snapshots only.
- S3 backups of the deleted `bookshelf-config` volume (`pvc-b6e72eac-ec07-4363-b8ce-eb4294fda46a`), the newest scheduled one from
  2026-12-30 02:45 UTC. Nothing removes them
  ([gotchas-storage](gotchas-storage.md#backups-of-a-deleted-volume-stay-in-s3-until-someone-deletes-them)).
- Any app entry for Bookshelf in Prowlarr's own settings (Settings, Apps) lives in its database, not in Git; not checked.
