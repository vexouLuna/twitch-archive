# Public API reference

[← README](../README.md)

This is what the frontend uses: reads only, but for [chat reports](#chat-reports). The output is compatible with the old Feathers API. Tests replay 61 responses captured from the old API, and they match field for field (ignoring the added fields below).

**Every route here is legacy.** The Feathers routes (`/vods`, `/games`, `/emotes`: camelCase, `{total, limit, skip, data}`, `$limit`/`$sort` queries, `{name, message, code, className}` errors) and `/v1/*` (camelCase, `{error: true, msg}` errors) keep their shapes for the sites that read them, and grow only fields those sites ask for. A new public route follows the workspace's wire conventions, [`.conventions/API.md`](../.conventions/API.md): snake_case, UTC times ending in `Z`, `{items, next_cursor}`, problem details.

| Route | Notes |
|---|---|
| `GET /vods` | Feathers envelope `{total, limit, skip, data}`. |
| `GET /vods/:id` | Single vod, or a 404 in the Feathers error format. |
| `GET /emotes?vod_id=` | `data[0]` has `ffz_emotes`, `bttv_emotes` (BTTV globals included), `7tv_emotes`, and `global_emotes` (`{"7tv": [...], "bttv": [...], "ffz": [...]}`, each `{id, code}`, 7TV also `flags`) with `global_emotes_source` (`captured` or `backfilled`) and `global_emotes_at`. The three `global_*` fields are `null` until the VOD is backfilled. |
| `GET /streams`, `/streams/:id`, `/emotes/:id` | Read-only. |
| `GET /v1/vods/:id/comments?content_offset_seconds=N` | Chat replay. 200-row buckets plus a `cursor`. |
| `GET /v1/vods/:id/comments?cursor=...` | Next page. |
| `GET /v2/badges` | `{channel: [...], global: [...]}` in the Helix `chat/badges` format, cached for 1h. |
| `GET /healthz` | `{"ok": true}` while the process answers (liveness; the container's `HEALTHCHECK`). No dependency checks. |
| `GET /readyz` | `{"ok": true}` once the database responds too, else 503 with `{"ok": false, "error": "database: <type>"}`. Point uptime monitors here. |

**Additions for the new sites.** The old API never had these; they only add routes and fields, so the old frontend is unaffected.

| Route / field | Notes |
|---|---|
| `GET /v1/games-played` | `[{name, gameId, image, imageTemplate, vods, chapters, seconds, watchableSeconds, lastPlayed}]`, one entry per game across all VODs' chapters. `vods` counts VODs (not chapters), `chapters` counts chapters, `seconds` is the game's total streamed time (the sum of its chapters' `end`, rounded to whole seconds; an `end` that is missing or not a number counts as 0), `watchableSeconds` the same without restricted (DMCA-cut) chapters, `lastPlayed` is the `createdAt` of the newest VOD with the game; `name`, `gameId` and `image` come from its most recent chapter. Grouped by `gameId`, else by name; chapters without a category are one entry named `No category` with `gameId: null`. Sorted by `vods` desc, `lastPlayed` desc, `name`. Cached like `/vods`. |
| `GET /v1/status` | `{live, stream, vod}`. Live: `stream` is `{id, started_at, title, game: {name, gameId, image, imageTemplate} \| null}` and `vod` is the VOD row of that stream (`null` until the worker has created it). Offline: `stream` is `null` and `vod` is the latest VOD. `vod` has the usual `/vods` fields. Live state comes from `streams.is_live`; title and category from Helix when credentials are set, else from the VOD's title and last chapter. Cached for 45 s. |
| `GET /v1/emotes/third-party` | `{"7tv": [...], "bttv": [...], "ffz": [...], "failed": [...]}`, each item `{id, code, provider}`: global plus channel emotes for `ARCHIVE_TWITCH_ID` from the providers' APIs (a channel emote replaces a global one with the same code). Build image URLs from the CDNs: `cdn.7tv.app/emote/{id}/1x.webp`, `cdn.betterttv.net/emote/{id}/1x`, `cdn.frankerfacez.com/emote/{id}/1`. A provider that failed is named in `failed` (its list holds whatever part loaded). Cached for 6 h, or 5 min when something failed. |
| `GET /v1/previews/:youtubeId/:k.jpg` | Sheet `k` of an upload's seek-bar previews (see [Seek-bar previews](admin-api.md#seek-bar-previews); the layout is in the upload's `youtube[].preview`). 404 unless a VOD the API shows lists that upload. `Cache-Control: public, max-age=31536000, immutable`. Not rate limited. The api container reads the sheets from the data dir, mounted read-only. |
| `GET /v1/site/tags` | `{tags: [{name, label, drawn, color, shape, width, height, rotate, text, textColor, textSize, textX, textY, textRotate, pattern, patternColor, patternSize, page, pageLabel, homeCard}]}`: how the site shows each VOD tag, in order (see [Site tags](admin-api.md#site-tags)); 404 until it was saved once (the site then uses its defaults). `Cache-Control: public, max-age=60`. |
| `GET /v1/site/options` | `{homeCards, cards, playDefault}`: the site's own options (`homeCards` is `cards` in the old shape, until every site reads `cards`; see [Site options](admin-api.md#site-options)); the defaults while never saved. `Cache-Control: public, max-age=60`. |
| `GET /v1/site/tags/:name.svg` | A tag's shape: the cleaned SVG as `image/svg+xml`, with `Content-Security-Policy: default-src 'none'; style-src 'unsafe-inline'; sandbox` and `X-Content-Type-Options: nosniff`. `Cache-Control: public, max-age=31536000, immutable` when `?v=` is the current hash (as in the list's `shape`), `max-age=60` otherwise. 404 when the tag has no shape. Not rate limited. |
| `youtube[].preview` | On uploads that have seek-bar previews: `{v, interval, w, h, cols, rows, count}`; absent otherwise. |
| `youtube[].gaps` | On `live` uploads whose recording missed part of the VOD (ad breaks, an early end): `[[at, seconds], ...]`, sorted, `at` in seconds into that upload. VOD time jumps `seconds` ahead at `at`. Absent otherwise. The upload's delay is `duration − Σ part durations − Σ gaps − Σ cuts`. See "Ad breaks in live recordings" under [Recipes](admin-api.md#recipes). |
| `chapters[].imageTemplate` | On every chapter in `/vods` (and in `vod`s embedded elsewhere): the box art with `{width}x{height}` in place of the stored `40x53`, like Helix's `box_art_url`. `image` is unchanged. |
| `chapters[].length` | Same value as `end`, which holds the chapter's length in seconds, not its end time. |
| `duration_seconds` | On each VOD next to `duration` (`"HH:MM:SS"`), as a number. Only present when `duration` is. |
| `chapters[].kind` | `"gap"` on the cut a merge puts between two VODs of one broadcast (named `Technical difficulties`, `restricted: true`); absent on every other chapter. `/v1/games-played` leaves gap chapters out. |
| `/v1/vods/:id/comments?source=` | `auto` (the default): doomtp-bot's chat (`bot_logs`) when the VOD has it, at least 90% as many rows as the replay, otherwise the Twitch replay (`logs`). `replay` or `bot` force one. A bot page's `cursor` stays on the bot's chat. Every comment has `source` (`"bot"` or `"replay"`). Bot comments also have `kind` (`message` or `notice`: subs, gifts, raids, redemptions…), `user_id`, `user_login`, `message_type`, `deleted_at` and `cleared_at` (removed by a moderator; only with a bot key), and `bot`, the bot's entry (reward, bits, reply parent, mentions, notice details). `message`, `user_badges` and `user_color` have the replay's shape, except that a GIF sent with Twitch's GIF picker is a fragment with `gif: {id, url, still, title}`: the GIPHY id, the animated GIF, its still first frame (`giphy_s.gif`) and the text Twitch shows for it without the brackets (or `null`); `text` stays that text, for sites that don't draw GIFs. Only GIPHY's CDN is linked; a GIF without a GIPHY id is plain text. No size is given (neither Twitch nor the bot has it). An offset page (`?content_offset_seconds=`) also has `sources: {"replay": n, "bot": n}`, the chat rows each has for the VOD, so a site can offer only the ones that exist. A chat the VOD has no rows of, or none at or after the offset, answers an empty page (`{"comments": [], "sources": {...}}`), not an error; the same for a cursor past the last page (`{"comments": []}`). ||
| `merged_into` | `{id, offset}` on a VOD merged into another one; absent otherwise. Send old links to `/vods/<id>?t=<offset + t>`. `/vods` lists and search leave these VODs out unless the query has `$merged=true`; `GET /vods/:id` still answers. Their `/v1/vods/:id/comments` is an empty page (`{"comments": []}`): the rows are the other VOD's now. `/v1/games-played` and `/v1/status` leave them out too. |
| hidden VODs | A VOD hidden from the admin dashboard answers like a missing one: `/vods` and `/games` lists leave it and its rows out (even with `$merged=true`), `GET /vods/:id`, `/games/:id` and `/emotes/:id` are 404, its `/v1/vods/:id/comments` is a 404 (the same 404 as a VOD that doesn't exist), and `/v1/games-played` and `/v1/status` leave it out. **Except** while a shown synthetic VOD plays it (directly, or through hidden synthetic VODs): that one needs it, so `GET /vods/:id`, its rows and its chat still answer, and its JSON has `hidden: true` and `superseded_by` (when exactly one shown synthetic VOD plays it directly: send links there) or `appears_in` (two or more: the site lists them). A merge's or split's sources are such VODs, and still count in `/v1/games-played` and `/v1/status` (ADR 0005). |
| `$tag` on `/vods` | Without `$tag` or a `tags` filter, `/vods` lists the VODs with no tag but `vods` (what older sites call plain VODs). `$tag=<tag>` lists that tag's (`vods` for every VOD, merges and splits included), `$tag=*` all of them. `$superseded=true` is accepted and does nothing. |
| `$cut` on `/vods` | `$cut=false` leaves out the VODs cut in full (they have chapters and every one is `restricted`: nothing is left to play), within the query, so `total` and paging count only what is left. Left out, or any other value, they are listed. An older API ignores the parameter. |

**Query syntax (Feathers):** `$limit`, `$skip`, `$sort[field]=1|-1` and `$select[]=field`. Field filters accept `$ne`, `$in`, `$nin`, `$lt`, `$lte`, `$gt`, `$gte`, `$like`, `$notLike`, `$iLike` and `$notILike`, and can be combined with `$or`/`$and`. `chapters[name]=text` does a case-insensitive substring match on chapter names. `chapters[name][$eq]=text` matches a chapter name exactly (case-sensitive), `chapters[gameId]=id` matches a chapter's gameId exactly, and `chapters[gameId]=null` finds VODs with an uncategorised chapter (the `No category` entry of `/v1/games-played`). Each matches when any chapter matches; several combine with AND. On `/vods`, `firstLiveAt` and `lastLiveAt` take `$lt`, `$lte`, `$gt` and `$gte` (ISO times; without a zone, UTC): a synthetic VOD's `synthetic.firstLiveAt`/`lastLiveAt`, a regular VOD's `createdAt` for both, and a synthetic VOD with no live span matches neither. They combine with the other filters, `$tag`, paging and `$sort` like any field, and `total` counts what they matched. Unknown fields and filters on JSON columns return 400. POST, PUT, PATCH and DELETE return 405.

Examples: `/vods?$limit=20&$sort[createdAt]=-1`, `/vods?title[$iLike]=%25zelda%25`, `/vods?createdAt[$gte]=2025-01-01&createdAt[$lte]=2025-02-01`, `/vods?chapters[name]=Twilight`, `/vods?chapters[gameId]=368205`, `/vods?lastLiveAt[$gte]=2025-01-01&lastLiveAt[$lt]=2025-02-01`.

**Differences from the old API:** `$select` now works (it used to return a 500), `/v2/badges` now works, and the `chapters[name]` input is escaped and combines with other filters.

Rate limit: 20 requests per 5 s per IP on `/vods`, `/v1/*` (except `/v1/previews/*` and `/v1/site/tags/*`) and `/v2/*`. Responses carry `X-RateLimit-*` headers, and a request over the limit gets a 429.

## Chat reports

**`POST /api/v2/chat-reports`** is the one write: a viewer reports a chat message, with no account. It follows the wire conventions (snake_case, problem details, `X-Request-ID`). CORS allows any origin.

```json
{"vod_id": "2345678901", "offset_seconds": 1834.2, "source": "replay", "message_id": "6f1c…", "reason": "spam", "note": "same link every minute"}
```

- `vod_id`: the VOD the viewer is watching. Hidden VODs answer like missing ones (but for one a shown synthetic VOD plays, as for chat).
- `offset_seconds`: where in that VOD, ≥ 0 and at most the VOD's `duration` + 60 s.
- `source` and `message_id`: the comment's `source` (`replay` or `bot`) and `id`, as `/v1/vods/:id/comments` gives them. Who sent it and what it said are read from that row, never taken from the request.
- `reason`: one of `spam`, `harassment`, `hate`, `sexual`, `violence`, `other`.
- `note`: optional, at most 500 characters (trimmed).

Any other field is a 422. The answer is a bare **204**, also when the same address already reported the same message (the repeat is dropped). Refusals: 422 `invalid` (with `errors`), 422 `offset_out_of_range`, 404 `vod_not_found`, 404 `message_not_found`, 429 `rate_limited` (with `Retry-After`). Each address gets 5 requests per 10 minutes, counted per api process; every request counts, valid or not. The address (from `ARCHIVE_API_TRUSTED_PROXIES`, as for the rate limit) is stored with the report and dropped after 90 days; admins read the reports at [`/api/v2/chat-reports`](admin-api.md#chat-reports).
