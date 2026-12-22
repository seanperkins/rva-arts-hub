# Instagram, newsletter and flyer ingestion

Instagram is never scraped or logged into. Events arrive through three channels, all of which only **stage** candidates in `data/inbox/pending_events.json` (git-ignored). Nothing is published until you approve it.

| Channel | Command | Needs |
|---|---|---|
| Bio-link hubs | `python3 scripts/ingest_biolinks.py` | `data/biolink_watchlist.json` |
| Newsletters | `python3 scripts/ingest_newsletters.py --eml-dir DIR` or `--jmap` | `FASTMAIL_API_TOKEN` for `--jmap` |
| Flyer images | `python3 scripts/ingest_flyers.py` or the upload server | `MLX_BASE_URL`, `MLX_MODEL` |

Each accepts `--dry-run`.

## Review

```bash
python3 scripts/review_inbox.py list
python3 scripts/review_inbox.py approve ID
python3 scripts/review_inbox.py approve ID --set address="200 W Marshall St, Richmond, VA 23220"
python3 scripts/review_inbox.py approve --all-high
python3 scripts/review_inbox.py reject ID
```

`!` lines block approval until fixed with `--set`. `?` lines are warnings: check them against the source. `--all-high` approves only bio-link and code-parsed newsletter entries scoring 0.8 or more with no `!` or `?` lines. Flyers and model-read newsletters are always approved one at a time. A link on a flyer is kept only if it points to a known ticketing host.

Approval appends to `scenes/manual-events.json`. Commit and push that file to publish. A rejected event is not queued again under the same title on that date; a different title at the same venue and time still is. One flyer or message queues at most 20 events, and the run reports how many were left out. A model reads only the first 12,000 characters of a newsletter; the run reports how many it did not read.

## Bio-link watchlist

Add an entry per venue or producer, with the hub URL from their Instagram bio:

```json
{"id": "my-venue", "name": "My Venue", "handle": "myvenue",
 "hubUrl": "https://linktr.ee/myvenue", "scene": "comedy",
 "location": "My Venue", "address": "1 E Main St, Richmond, VA 23219"}
```

Hubs must be on `linktr.ee`, `beacons.ai`, `campsite.bio` or `bio.site`. Only outbound links to known ticketing hosts are followed. Set `location` and `address` only for venues, because they fill in events that omit them. The seeded `burlesque-right-meow` URL comes from the burlesque calendar's sources and has not been fetched by this tool yet (`"verified": false`).

## Fastmail newsletters

1. In Fastmail, create an alias for signups (Settings, My email addresses) and a folder such as `RVA Events`.
2. Add a rule that files mail to the alias into that folder.
3. Create a **read-only** API token (Settings, Privacy & Security, API tokens) and export it as `FASTMAIL_API_TOKEN`.
4. Subscribe venue lists with the alias, then run:

```bash
python3 scripts/ingest_newsletters.py --jmap --mailbox "RVA Events" --dry-run
```

`--mailbox` or `--to ALIAS` is required, so the whole inbox is never read. Without Fastmail, save messages as `.eml` files and use `--eml-dir`. With `MLX_BASE_URL` set, mail text is sent to that model; point it only at a machine you control, or pass `--no-llm`.

## Flyer inbox on breezy

Use a checkout of its own, not the clone that `scripts/update_native.py` manages: approving edits `scenes/manual-events.json`, and that script refuses a tree with non-data changes.

1. Run an OpenAI-compatible vision server, for example `mlx_vlm.server --port 8080`.
2. Copy `scripts/launchd/com.rva-arts-hub.flyer-inbox.plist` to `~/Library/LaunchAgents/`, `chmod 600` it, and fill in `FLYER_INBOX_TOKEN` (`openssl rand -hex 32`), `MLX_BASE_URL` and `MLX_MODEL`.
3. `launchctl bootstrap gui/$(id -u) ~/Library/LaunchAgents/com.rva-arts-hub.flyer-inbox.plist`
4. The server listens on `127.0.0.1:8787` only. Publish it to your tailnet with HTTPS: `tailscale serve --bg 8787`.
5. Check `https://breezy.<tailnet>.ts.net/healthz` from your phone.
6. Review on breezy with `scripts/review_inbox.py`, then commit and push.

`MLX_BASE_URL` may use plain `http` only for loopback, private-network and tailnet hosts. A refused upload with a large image can show as a connection error instead of the status code, because the server does not read bodies it refuses.

Images wait in `data/inbox/flyers/` while the model is unreachable and are retried every five minutes. Finished ones move to `processed/`, unusable ones to `failed/`.

## iOS Share Sheet shortcut

Generate and sign a ready-to-import `.shortcut` file on macOS (it prompts for your URL and token on import via native Shortcuts Setup Questions — no secrets are committed):

```bash
python3 scripts/build_ios_shortcut.py \
  --url "https://breezy.<your-tailnet>.ts.net/v1/flyer" \
  --out data/inbox/Send-to-RVA-Arts-Hub.shortcut \
  --sign
```

Open `data/inbox/Send-to-RVA-Arts-Hub.shortcut` on your Mac (it syncs via iCloud to iPhone) or AirDrop it straight to your iPhone.

Or build it manually:

1. New Shortcut, enable **Show in Share Sheet**, accept **Images**.
2. Add **Convert Image** to JPEG (iPhone photos are HEIC, which is refused).
3. Add **Get Contents of URL**:
   - URL: `https://breezy.<tailnet>.ts.net/v1/flyer`
   - Method: `POST`
   - Headers: `Authorization` = `Bearer <your token>`; optionally `X-RVA-Handle` and `X-RVA-Scene`
   - Request body: **File** = the converted image
4. Add **Show Notification** with the response.

Take a screenshot of the Instagram post, then share it to the shortcut. A `202` response means it was saved. Uploads are limited to 10 MB. Sharing the same image again with a different handle or scene replaces its pending entries. If the new reading finds nothing new, they are kept and the image goes to `failed/`.
