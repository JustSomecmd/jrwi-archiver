# JRWI archiver API (contract v0.38)

This is the same text as the contract part of the integration docs in the user's "Multimedia Server" project, `claude/jrwi-archiver-integration-contract.md`; the index, `claude/jrwi-archiver-integration.md`, lists the other parts. Everything in it is in the service since 0.12.0.

**Changes since v0.1**
- **v0.3:** `sync` on items with both versions (the offset between the video and the audio, and whether it was checked), `duration` on the `video` and `audio` parts, and `/api/progress/{postId}` taking either post ID of an item. When the archiver isn't sure, it reports an offset of 0 rather than no `sync` at all, so positions are always shared. In the service since 0.4.0.
- **v0.4:** comments gain `pinned` and `link`. In the service since 0.2.0.
- **v0.5:** comment authors gain `badges`. In the service since 0.2.4.
- **v0.6:** the status's `progress` gains `current`. In the service since 0.2.5.
- **v0.7:** `/api/posts`, `/api/posts/{postId}` and `/api/posts/{postId}/comments` for single posts. Item `versions` gain `version`, `main`, `date`, `like_count` and `comment_count`. Comments gain `post_id`. In the service since 0.2.6.
- **v0.8:** comment authors gain `color`. In the service since 0.3.4.
- **v0.9:** progress for every post with a video or audio, with `position` in that post's own timeline (see Progress). Progress responses gain `post_id`. In the service since 0.4.0.
- **v0.10:** `youtube_id` on `GET /api/items` finds the items that embed a YouTube video, and items gain `progress` (see Item). In the service since 0.4.1.
- **v0.11:** items gain `season`, and the `episodes` tab is ordered by season, then episode. `PUT /api/progress` takes `updated_at`, for progress sent later (see Progress). A section on downloading audio for offline listening. In the service since 0.5.0.
- **v0.12:** items and posts gain `tabs`, every tab they're in, and `?tab=` lists everything in that tab, so one item can be in two tabs' lists; tab counts count it in each. Shows gain `image`, never empty; `poster` and `banner` are now the same picture, the show's own, or `null`. Shows can come from the site's tags, not only its menu. In the service since 0.6.0.
- **v0.13:** items and posts gain `places`, every show and tab they're in, and a show's lists and counts include the posts its tags place there from other shows. Shows gain `seasons` (with `GET /api/shows/{showId}`), and `GET /api/shows/{showId}/items` takes `?season=`. `season` is now also worked out when titles don't name it. In the service since 0.7.0.
- **v0.14:** items in a show's own Just Rolled With It have a `season` too, and the show's `episodes` and `aftershow` tabs each list their `seasons`, so `?tab=aftershow&season=2` gives a season's Just Rolled With It. In the service since 0.7.1.
- **v0.15:** `GET /api/items/{postId}/files`, `GET /api/posts/{postId}/files` and `GET /api/preview/<path>` (see Files and previews). A YouTube `video` gains `handed_over` when the item's archived video was deleted because TubeArchivist has it; posts gain `handed_over` and `removed_from_site`, and item `versions` gain `removed_from_site`. The event `video_handed_over`. `sync` on YouTube-only items can now be checked. A post whose video was handed over still takes video progress. Offline downloads keep the post's files. In the service since 0.9.0.
- **v0.16:** the status gains `step`, a stable name for what a check is doing, and `progress.unit`, what its count counts. `phase` and `detail` are now worded for people and can change between versions. In the service since 0.9.3.
- **v0.17:** the Tubedroid chat's suggestions 3 to 9. `GET /api/ping` gains `contract` and `features` (see Ping). Posts gain `progress` (see Post). `GET /api/tags`, and `tag` on `GET /api/posts` and `GET /api/items`, whose `q` now also finds the names of a post's tags. `GET /api/feed` (see Feed), `GET /api/continue` (see Continue watching), `POST /api/stop` and `GET /api/stats` (see Stats). In the service since 0.9.7.
- **v0.18:** comment authors gain `id`, the member's ID on the site (see Comment), and `GET /api/stats` counts commenters by it, with `id` on each of the top ten. In the service since 0.9.8.
- **v0.19:** items, posts and item `versions` gain `published_at`, the time of day they came out, from the site's private podcast feed (see Item). Files in a shared Google Drive folder a post links to are saved, and files and `documents` gain `folder`, where in that folder each is (see File). In the service since 0.10.0.
- **v0.20:** the Tubedroid chat's suggestions 10 and 11. `POST /api/reparse` starts a re-read of saved pages, and `GET /api/podcast` and `POST /api/podcast/read` give the podcast feed's state and read it now (see Podcast feed). Feature names `reparse` and `podcast`. In the service since 0.10.1.
- **v0.21:** a change (`POST`, `PUT`, `PATCH`, `DELETE`) that a browser sends from a page on another site, as its `Origin` or `Referer` says, is refused with `403` (see General rules). Apps that send neither header, as Tubedroid's do, aren't affected. A reply's `date_text` is no longer the site's text twice over ("2d 2d"), and its `date` is worked out from it. In the service since 0.10.3.
- **v0.22:** when to mark an episode watched is a setting in the archiver (asked for by the user on 2026-11-22): a progress save may leave out `finished`, and the archiver then marks the episode watched itself once the save's position is close enough to the end of that version, by the setting (see Progress). The ping gains `watched_left`, the setting in seconds, and lists `watched`. Saves with `finished` work as before. In the service since 0.11.0.
- **v0.23:** timed transcripts (the Tubedroid chat's suggestion 12): `GET /api/transcript/{postId}` gives the episode's transcript as lines, each with its speaker and, once the archiver has timed it, when it's said, in that post's timeline (see Transcripts). Items and posts gain `transcript`, and the ping lists `transcript`. The status gains `background`, for timing transcripts between checks. In the service since 0.12.0.
- **v0.24:** hearing on another computer (asked for by the user on 2026-11-23): `GET /api/transcripts/jobs`, `GET /api/transcripts/jobs/{postId}` and `POST /api/transcripts/jobs/{postId}` hand an episode's sound out to be heard elsewhere and take back the words heard (see Hearing on another computer). Feature name `transcript_jobs`. In the service since 0.14.0.
- **v0.25:** `GET /api/transcripts/jobs?all=true` hands out every episode whose transcript has been read and that has sound, timed or not (asked for by the user on 2026-11-23, to time them all again with a larger model), with `left_out` for those it can't and why; jobs gain `timed_with`, `found`, `source` and `heard_with`. A result now replaces the timing in use only when it found at least as many of the transcript's words, and the answer gains `replaced`, `before` and each try's `compare_in_use`. In the service since 0.14.1.
- **v0.26:** an episode with no archived audio or video whose video is on YouTube (only on YouTube, or handed over) is heard from TubeArchivist's copy, on the server and on another computer: its job's `sound` has `source` `tubearchivist` and the address `GET /api/transcripts/sound/{postId}`, the sound track copied out of that copy (asked about by the user on 2026-11-23, as no Wonderlust episode could be heard). A job's `sound` gains `source`, and `left_out` says when TubeArchivist isn't connected or doesn't have the video. In the service since 0.14.2.
- **v0.27:** the transcript's answer gains `timeline`, which timeline its times are in: `audio`, `video` (the item's video, archived or on YouTube) or `youtube`. The YouTube post of an episode whose archived video is kept (not handed over) gets its lines in its own timeline, `youtube`, once the archiver has lined the two videos up through TubeArchivist's copy (the Tubedroid chat's suggestion 13, 2026-11-23); until then, and when they can't be lined up, in the archived video's, `video`, as before. Lines heard from an archived video that has since been handed over are moved by the gap the hand-over measured, until the episode is heard again from the YouTube video. In the service since 0.14.8. Since 0.14.9 a YouTube `video` gains `size`, the size of TubeArchivist's copy, and its `duration` comes from TubeArchivist when the site gives none (it never seems to), once TubeArchivist is connected and has the video; both are asked at each check.
- **v0.28:** for computers hearing episodes (the Winchivist chat's asks, 2026-11-24). A job can be claimed before it's heard (`POST /api/transcripts/jobs/{postId}/claim`, for 30 minutes unless renewed), so the server's own timing and other computers leave it alone; jobs gain `claimed`, who is hearing them and until when, the server's own hearing included. `GET /api/transcripts/program` gives the PC program with the API token, and the ping gives its version (`pc_program`), as does each job (`program`). A job's `archiver` is the archiver's version again (from 0.14.5 to 0.14.9 it was `2`, the version of how transcripts are read). Feature names `transcript_claims` and `transcript_program`. The PC program (1.4) claims each episode it hears, prints its progress as JSON lines with `--json`, and replaces itself with the archiver's copy with `update`. In the service since 0.14.10.
- **v0.29:** the transcript's answer gains `shift`: how many seconds later the episode's lines are shown, set by hand on its admin page for an episode whose lines run a little early or late (0 when not set); the lines come already moved. Also since 0.14.11, a line that begins after a pause starts where its first word likely begins, as the speech model often starts such a word early (it's moved half a second at most), and words not heard at the start of a line count at the episode's own pace of speech; every transcript is matched again by itself to its words already heard. In the service since 0.14.11.
- **v0.30:** the status gains `update`: whether a newer version of the archiver has been published, which the archiver asks GitHub's container registry once a day, with what changed (see Status). `null` when that's switched off in the archiver's Settings. In the service since 0.14.12.
- **v0.31:** an episode's YouTube version can be one the archiver found in TubeArchivist, for an episode the site hasn't posted on YouTube (asked for by the user on 2026-11-29): the members-only post itself then carries the YouTube embed (in `embeds`, and `?youtube_id=` finds it), so after the hand-over the item's `video.post_id` and the post's `handed_over.post_id` are that post (see Item). Nothing else changes shape. In the service since 0.14.14.
- **v0.32:** jobs gain `sound_changed`, `true` when the episode is timed but from a sound other than its sound now, which an app would otherwise work out from `timed` with `timed_with` `null` (the Winchivist chat's ask 4d). TubeArchivist's copy of a video is now told by its YouTube video and length as well as its size: TubeArchivist writes tags into a file again when it refreshes the video, with its "Embed metadata" setting on, which changes the file's size and not its sound. So `timed_with`, `found`, `source` and `heard_with` count what was heard from the same YouTube video of the same length (within 2 seconds) before its size changed, and the server doesn't hear it again (reported for all of Wonderlust on 2026-11-30). In the service since 0.14.17.
- **v0.33:** the archiver's part of the media coordinator's phase 0 (`claude/coordinator-plan.md`). Events gain `id`, and `GET /api/events?after=<id>` gives the events after one, which misses none made in the same second as it (see Events). Progress saves take `device` and `player`, and give them back (see Progress). The YouTube post of an episode whose archived video is kept takes and gives positions in the YouTube video's own timeline, once the gap between the two has been measured, as its transcript does since v0.27. `GET /api/items/{postId}/next` gives the item after an item in its show's tab. `GET /api/stats` gains `shows`, items per show and tab with how many were started and watched. A second API token, for the coordinator, made and taken back on the Settings page. Feature names `event_ids`, `save_device`, `youtube_progress`, `next`, `show_counts` and `coordinator_token`. In the service since 0.15.0.
- **v0.34:** the archiver's part of the media coordinator's phase 1. `GET /api/stream`, server-sent events: the archiver's events as they're recorded, each with its `id` (and `Last-Event-ID` to carry on from one), then progress saves and the status of checks and background work as they come (see The stream). `POST /api/tubearchivist/seen`: TubeArchivist has these videos, new or changed, so the archiver looks at them now rather than at its next check (see TubeArchivist's new videos). New event types: `files_changed` (what the archiver changed in Jellyfin's folder, for the coordinator to pass to Jellyfin), `transcript_changed`, and `job_waiting`, `job_claimed`, `job_released` and `job_timed` for computers hearing episodes; events gain `data` (see Event). Feature names `stream`, `ta_seen`, `files_changed`, `transcript_events` and `job_events`. In the service since 0.16.0.
- **v0.35:** the archiver's part of the media coordinator's phase 3. `GET /api/progress?since=<time>` gives every episode whose progress was saved at or after a time, with its place in every version's own timeline, for the coordinator to catch up after a restart or a dropped stream (see Progress). Feature name `progress_since`. In the service since 0.17.0.
- **v0.36:** Just Rolled With It matched to its episodes (asked for by the user on 2026-12-12). Items and posts gain `rolled`, the Rolled items about an episode, and `covers`, the episodes a Rolled item is about (see Item). `GET /api/items/{postId}/after` gives an episode's Rolled and the next episode at once, for asking "Watch the Rolled, or go on?" when it ends (see Just Rolled With It); `GET /api/rolled` lists every match; `PUT /api/items/{postId}/covers` sets a Rolled's episodes, as the admin page's Rolled editor does. The event `rolled_changed`. Feature name `rolled`. In the service since 0.18.0.
- **v0.37:** a picture for audio players (asked for by the user on 2026-12-12, as the picture the site gives an audio post is usually small). The user can set one per show on the admin page; the item's and post's `audio` gain `image`, the picture to show while the audio plays: the show's when set, else the audio post's own (see Item). Shows gain `audio_image`, the show's picture for audio players or `null` (see Show). The podcast feed gives each episode that picture too. Feature name `audio_image`. In the service since 0.19.0.
- **v0.38:** Up next (the Tubedroid chat's suggestion 14, with the rules the user picked on 2026-12-13). `GET /api/up-next` gives, for each show with a finished episode, what comes next: the Just Rolled With It meant to follow the last episode finished, or the next episode (see Up next). `POST /api/up-next/hide` takes a show out until one of its episodes is played again, and `DELETE /api/up-next/hide` puts it back. The web app's Home has the same row, under Continue watching. Feature name `up_next`. In the service since 0.20.0.
- **v0.39:** the site's look for the apps (asked for by the user on 2026-12-19): `GET /api/site` gives the site's logo and the picture the site lays under its pages (a dice pattern on JRWI's), with how the site places it, so an app's JRWI pages can show the same (see The site's look). Feature name `site_look`. In the service since 0.22.0.
- **v0.40:** pinned posts head the feed (asked for by the user on 2026-12-26): `GET /api/feed` lists the posts the site has pinned first, whichever way it's sorted, as the web app's Home does, and `GET /api/posts` and `GET /api/items` do the same with `pinned_first=true`. An item's or post's `pinned` now goes back to `false` at the first check after the site unpins it (see Pinned posts). Feature name `pinned_first`. In the service since 0.23.0.
- **v0.41:** an episode with several YouTube videos (asked for by the user on 2026-12-26, for Apotheosis #1, whose first post embeds an unlisted video TubeArchivist can't get and whose later post embeds the public re-upload): the item's `video` is the one it plays, picked by the user on its admin page or else by the archiver: one TubeArchivist has, then the closest in length to the episode's archived video or audio, then the newest. Before, it was the first post's, playable or not. The posts of its other YouTube videos take and give positions and transcript lines in their own timeline once the archiver has lined them up with the one played (see Several YouTube videos). An episode whose YouTube videos TubeArchivist can't get has its re-upload found in TubeArchivist. The event `youtube_changed`. Feature name `youtube_choice`. In the service since 0.24.0.
- **v0.42:** times within a long turn (the Tubedroid chat's suggestion 16, asked for by the user on 2026-12-27): a transcript line of 12 spoken words or more is cut at its sentences and paragraphs into `parts`, each with its own `start` and `end` and where in `text` it begins (`from`, in UTF-16 units), so a player can light up the part being said and play from it (see Transcripts). Lines without them are as before. Every timed transcript is matched again to its words already heard, with nothing heard again. Feature name `transcript_parts`. In the service since 0.25.0.
- **v0.43:** each audio episode's own picture from the site's podcast feed (asked for by the user on 2026-12-28, as the pictures the site gives audio posts are small): the archiver saves the picture the feed gives each episode (`itunes:image`), each picture once, and an item's or post's `audio.image` is that picture unless the show has its own picture for audio players (see Item). `GET /api/podcast` gains `art`. Feature name `feed_art`. In the service since 0.26.0.
- **v0.44:** searching what's said and written (the Tubedroid chat's suggestion 18, asked for by the user on 2027-01-02): `GET /api/search` finds the transcripts' lines and the comments with every word typed, in any order, or words in quotation marks in that order, each with the piece around it, what matched marked, and for a line its time (see Search). `around` on the comment lists gives the page with a comment's thread. Feature name `search_text`. In the service since 0.27.0.
- **Compatibility:** apps treat a missing `sync` as an offset of 0, and a missing part `duration` as unknown. A v0.1 server still works, with positions shared at the same timestamp. A missing `season` means season 1. A missing `tabs` means just `tab`; a missing `image` means `banner`, then `poster`. A missing `seasons` means one season; a missing `places` means only `show` with `tabs`. A missing `handed_over` or `removed_from_site` means no. Before 0.9.0 the files endpoints answer `404`; apps then use the item's `images`, `attachments` and `documents`. A missing `step` or `progress.unit` means apps show `phase` and `done` of `total`, as before. A ping without `features` (before 0.9.7) means none of v0.17's endpoints are there, and `tag` would be ignored. A missing `author.id` means it isn't known. A missing `published_at` or `folder` means `null`. A ping without `reparse` or `podcast` (before 0.10.1) means those endpoints aren't there. A ping without `watched` (before 0.11.0) means a save without `finished` counts as `finished: false`, so apps keep their own rule there. A missing `transcript` means no transcript; a missing `background` means nothing runs in the background. A ping without `transcript_claims` (before 0.14.10) means jobs can't be claimed and have no `claimed`; without `transcript_program`, the PC program is only on Admin > Transcripts, behind the web app's password. A missing `shift` means 0. A missing `update` means it isn't known whether a newer version is out. A missing `sound_changed` means `timed` with `timed_with` `null`, as before v0.32. A ping without `event_ids` (before 0.15.0) means events have no `id` and `after` is ignored; without `save_device`, saves have no `device` or `player`; without `youtube_progress`, a kept video's YouTube post takes positions in the archived video's timeline; without `next` or `show_counts`, those aren't there. A ping without `stream` (before 0.16.0) means there's no stream, and apps ask `GET /api/events` and `GET /api/status` as before; without `ta_seen`, the archiver learns of TubeArchivist's videos at its checks; without `files_changed`, `transcript_events` or `job_events`, those events aren't made. A missing `data` means the event carries nothing beyond its post and message. A ping without `progress_since` (before 0.17.0) means `GET /api/progress` without a post ID isn't there. A ping without `rolled` (before 0.18.0) means no Rolled is matched to an episode: a missing `rolled` or `covers` means `[]`, and `/after` isn't there. A missing `audio.image` (before 0.19.0) means the item's `thumbnail`; a missing `audio_image` means `null`. A ping without `up_next` (before 0.20.0) means there's no Up next. A ping without `site_look` (before 0.22.0) means `GET /api/site` isn't there. A ping without `search_text` (before 0.27.0, or on an archiver whose SQLite has no full-text index, which then answers `503`) means `GET /api/search` isn't there, and `around` is ignored. A ping without `feed_art` (before 0.26.0) means `audio.image` is the show's picture for audio players or the audio post's own, and `GET /api/podcast` has no `art`. A ping without `transcript_parts` (before 0.25.0), or a line without `parts`, means the line is timed as a whole. A ping without `youtube_choice` (before 0.24.0) means an item's `video` is its first post's YouTube video, whether TubeArchivist has it or not. A ping without `pinned_first` (before 0.23.0) means `GET /api/feed` is in date order only, with pinned posts where their dates put them, and `pinned_first` is ignored, so an app puts the posts with `pinned` first itself. Apps ignore event types they don't know.

**General rules**
- **Auth:** every request needs `Authorization: Token <key>` (or `Bearer <key>`). The token is on the web app's Settings page. Players that can't set headers can add `?token=<key>` to the address instead. Since v0.33 the Settings page can also make a second token, for the media coordinator, which works the same and can be made new or taken back without changing the apps' token.
- **Paths:** image, file, audio and video addresses in responses are paths such as `/files/...`, `/api/audio/...` or `/api/video/...`, relative to the server address. They take the same token.
- **Times** are ISO 8601 with a UTC offset. **Durations** are in seconds.
- **Errors** come back as `{"error": "message"}` with a 4xx or 5xx status.
- **Changes from other sites (v0.21):** a `POST`, `PUT`, `PATCH` or `DELETE` whose `Origin` (or, without one, `Referer`) is another address than the archiver's own, or `null`, gets `403`. Other services on the same server count as other sites. Apps don't send these headers, so they're not affected; a web page or WebView calling the API from its own address would be.
- **Lists** are paged: `?page=1&page_size=50` returns `{"items": [...], "page": 1, "page_size": 50, "total": 123}`. `page_size` goes up to 200.

## Endpoints

| Method and path | What it does |
|---|---|
| `GET /api/ping` | `{"name": "jrwi-archiver", "version": "0.27.0", "contract": "0.44", "features": [...]}` (Ping, below). Needs no token. |
| `GET /api/status` | Archiver state (below) |
| `POST /api/check` | Starts a check. `?full=true` reads the whole feed. `202` when started, `409` if one is running. |
| `POST /api/reparse` | (v0.20) Re-reads the saved pages with the current parsers, as the admin page's Re-read saved pages does: `202` with `{"started": true}`, or `409` when a check or a re-read is running. It runs as its own job, with `step` `reparse` in the status, and `POST /api/stop` stops it. |
| `POST /api/stop` | (v0.17) Stops the check, or the re-read of saved pages, that's running, as the admin page's Stop does: `202` with `{"stopping": true}`, or `409` when nothing is running. The status shows it running until it has stopped, then `last_result` is `stopped`. |
| `GET /api/podcast` | (v0.20) The site's podcast feed as the admin page's panel shows it, never with its address (Podcast feed, below) |
| `POST /api/podcast/read` | (v0.20) Reads the podcast feed now, as the panel's Read it now does: `202` with `{"reading": true}`, or `409` when no feed is set up. It reads in the background; `GET /api/podcast` shows the result a moment later. |
| `GET /api/stats` | (v0.17) The archive's own numbers: its last checks, its files by type, and its comments (Stats, below) |
| `GET /api/shows` | Shows that have items, in the site's menu order, then shows from the site's tags or added on the admin page, `other` last. `?include_empty=true` lists all of them. |
| `GET /api/shows/{showId}` | One show, with `tabs` and `seasons` |
| `GET /api/shows/{showId}/items?tab=episodes&season=2&order=desc` | Paged items in one tab: every item the show's tags place in it (v0.12, v0.13). `season` keeps one season of the show's own episodes (v0.13) or Just Rolled With It (v0.14). In `episodes`, items are ordered by season, then episode number, then upload date. Since 0.9.5 an item without a number sits after the numbered episode of its season that came out last before it. |
| `GET /api/items?q=&show=&tab=&kind=&tag=&youtube_id=&order=desc` | Paged search across everything. `pinned_first=true` (v0.40) puts pinned items first (Pinned posts, below). `q` looks in the title, the text and, since v0.17, the names of the tags. `kind` is `video`, `audio` or `post`. `tag` (v0.17) keeps one tag (Tags, below). `youtube_id` (v0.10) gives the items that embed that YouTube video (below). `show` includes items placed in that show from another. |
| `GET /api/latest?limit=20` | Newest items, for a home screen |
| `GET /api/continue?limit=12` | (v0.17) Episodes started and not finished, most recently played first (Continue watching, below). `limit` up to 50. |
| `GET /api/site` | (v0.39) The site's logo and background picture, with how the site places it (The site's look, below) |
| `GET /api/up-next?limit=12` | (v0.38) Per show, the next episode or the Rolled meant to follow the last one finished (Up next, below). `limit` up to 50. |
| `POST /api/up-next/hide` | (v0.38) Body `{"show": "riptide"}`: takes the show out of Up next until one of its episodes is played again |
| `DELETE /api/up-next/hide?show=` | (v0.38) Puts a show taken out by hand back in Up next |
| `GET /api/feed?q=&tag=&order=desc` | (v0.17) Paged posts as the web app's Home shows them, pinned posts first (v0.40), whole, with their first comments and progress (Feed, below). `page_size` 20 by default, up to 50. |
| `GET /api/tags` | (v0.17) `[{"name": "RIPTIDE", "count": 312}, ...]`: the site's tags on posts in the user's tier, by name (Tags, below) |
| `GET /api/items/{postId}` | Full item. Either post ID of a video/audio pair works. |
| `GET /api/items/{postId}/next?show=&tab=&kind=` | (v0.33) The item after this one in a show's tab (Next, below), or `null` after the last |
| `GET /api/items/{postId}/after?kind=` | (v0.36) An episode's Just Rolled With It and the next episode, for when it ends (Just Rolled With It, below) |
| `PUT /api/items/{postId}/covers` | (v0.36) Body `{"episodes": [postIds]}`: which episodes a Just Rolled With It item is about |
| `GET /api/rolled?show=` | (v0.36) Every Just Rolled With It item matched to episodes (Just Rolled With It, below) |
| `GET /api/items/{postId}/comments?page=&around=` | Threaded comments from every version of the item, paged by top-level comment. Each says which post it's on (`post_id`). `around` (v0.44), a comment's `id`, gives the page that has its thread, whatever `page` says. |
| `GET /api/items/{postId}/files` | (v0.15) `{"item_id": 300, "files": [...]}`: every file of all the item's versions (File, below) |
| `GET /api/posts?q=&show=&tab=&tag=&order=desc` | (v0.7) Paged single posts, every version listed on its own. Same filters as items, `pinned_first` too. Since v0.17 each has its `progress`. |
| `GET /api/posts/{postId}` | (v0.7) One post on its own: only its own text, likes, files, media and, since v0.17, progress |
| `GET /api/posts/{postId}/comments?page=&around=` | (v0.7) Only that post's comments; `around` as for an item's |
| `GET /api/search?q=&in=transcripts&show=&order=best&item=` | (v0.44) The transcripts' lines, by episode, or the comments with the words typed (Search, below) |
| `GET /api/posts/{postId}/files` | (v0.15) `{"post_id": 299, "files": [...]}`: only that post's files |
| `GET /api/preview/<path>` | (v0.15) What's inside a file under `/files/<path>` (Preview, below). `?page=N` gives page N of a PDF as a PNG. |
| `GET /api/audio/{postId}` | The audio file, with HTTP range support |
| `GET /api/video/{postId}` | The video file, with HTTP range support. This is a fallback; Jellyfin is the main way to play video. |
| `GET /api/progress/{postId}` | `{"post_id": 300, "position": 1234.5, "duration": 11712, "finished": false, "updated_at": "...", "device": "Pixel", "player": "..."}`, in the timeline of the post in the address (see Progress) |
| `GET /api/progress?since=<time>&limit=` | (v0.35) Every episode whose progress was saved at or after a time, with every version's place (Progress, below) |
| `PUT /api/progress/{postId}` | Body `{"position": 1234.5, "duration": 11712, "finished": false}`, plus `updated_at` for progress sent later (v0.11). Since v0.22 `finished` can be left out, for the archiver to decide (see Progress). Saves progress for any video or audio post, in that post's own timeline. Returns the same as `GET`: what the archive holds after the save. |
| `GET /api/transcript/{postId}` | (v0.23) The episode's transcript as lines, timed in this post's timeline once the archiver has timed it (Transcripts, below). `404` when it has none. |
| `GET /api/transcripts/jobs?all=` | (v0.24) Episodes whose transcript isn't timed yet, as jobs for another computer to hear (Hearing on another computer, below); since v0.25 `all=true` gives every episode, timed or not |
| `GET /api/transcripts/jobs/{postId}` | (v0.24) One episode's job, timed or not |
| `GET /api/transcripts/sound/{postId}` | (v0.26) The sound of an episode heard from TubeArchivist's copy, copied out of it (Hearing on another computer, below) |
| `POST /api/transcripts/jobs/{postId}` | (v0.24) The words another computer heard, one result per model: matched, recorded, the best kept |
| `POST /api/transcripts/jobs/{postId}/claim` | (v0.28) Claims an episode before hearing it, or renews a claim; `409` when someone else is hearing it (Claims, below) |
| `DELETE /api/transcripts/jobs/{postId}/claim?claim=` | (v0.28) Lets go of a claim |
| `GET /api/transcripts/program` | (v0.28) The PC program, `jrwi_hear.py`, as Admin > Transcripts hands it out (The PC program, below) |
| `GET /api/events?since=<time>` | New items, hand-overs and failures since a time (default: the last 24 hours) |
| `GET /api/events?after=<id>` | (v0.33) The events after the one with that `id`, oldest first, up to 1,000 at a time (Events, below) |
| `GET /api/stream` | (v0.34) Server-sent events: events as they're recorded, progress saves and status as they come (The stream, below) |
| `POST /api/tubearchivist/seen` | (v0.34) TubeArchivist has these videos, new or changed: looked at now (TubeArchivist's new videos, below) |
| `GET /api/problems` | Posts that couldn't be fully saved |
| `GET /api/feed.xml?token=<key>` | Private podcast RSS of all audio |
| `GET /files/<path>` | Images, thumbnails, attachments, documents |

Item lists leave out posts above the user's tier. Add `include_locked=true` to include them; they'll have `"locked": true` and no media.

**Ping (v0.17):** what the archiver has, so apps can ask for only that, once per session:

```json
{"name": "jrwi-archiver", "version": "0.27.0", "contract": "0.44",
 "features": ["post_progress", "tags", "continue", "stop", "feed", "stats", "reparse", "podcast", "watched",
              "transcript", "transcript_jobs", "transcript_claims", "transcript_program", "event_ids", "save_device",
              "youtube_progress", "next", "show_counts", "coordinator_token", "stream", "ta_seen", "job_events",
              "transcript_events", "files_changed", "progress_since", "rolled", "audio_image",
              "up_next", "site_look", "pinned_first", "youtube_choice", "transcript_parts",
              "feed_art", "search_text"],
 "watched_left": 120.0, "pc_program": "1.5"}
```

- **`contract`:** the version of this contract the archiver follows.
- **`features`:** a name for each optional part it has: `post_progress` (`progress` on posts), `tags` (`GET /api/tags` and `tag`), `continue` (`GET /api/continue`), `stop` (`POST /api/stop`), `feed` (`GET /api/feed`), `stats` (`GET /api/stats`), since v0.20 `reparse` (`POST /api/reparse`) and `podcast` (`GET /api/podcast` and `POST /api/podcast/read`), since v0.22 `watched` (the archiver marks episodes watched, below), since v0.23 `transcript` (`GET /api/transcript`), since v0.24 `transcript_jobs` (hearing on another computer), and since v0.28 `transcript_claims` (claims on jobs) and `transcript_program` (`GET /api/transcripts/program`), and since v0.33 `event_ids` (`id` and `after` on events), `save_device` (`device` and `player` on progress), `youtube_progress` (a kept video's YouTube post in its own timeline), `next` (`GET /api/items/{postId}/next`), `show_counts` (`shows` in the stats) and `coordinator_token` (a second token), and since v0.34 `stream` (`GET /api/stream`), `ta_seen` (`POST /api/tubearchivist/seen`), `files_changed`, `transcript_events` and `job_events` (those events), and since v0.35 `progress_since` (`GET /api/progress?since=`), and since v0.36 `rolled` (Just Rolled With It matched to episodes), and since v0.37 `audio_image` (`audio.image` and the show's `audio_image`), and since v0.38 `up_next` (`GET /api/up-next`), and since v0.39 `site_look` (`GET /api/site`), and since v0.40 `pinned_first` (pinned posts first in the feed, and `pinned_first` on lists), and since v0.41 `youtube_choice` (an episode with several YouTube videos plays the one picked, and the others keep their own timeline), and since v0.42 `transcript_parts` (`parts` on a long transcript line), and since v0.43 `feed_art` (episodes' pictures from the podcast feed as `audio.image`), and since v0.44 `search_text` (`GET /api/search`, and `around` on the comment lists). Later optional parts get names of their own, and apps ignore names they don't know.
- **`watched_left` (v0.22):** how many seconds before the end of a version an episode counts as watched, from the archiver's Settings (2 minutes unless changed; 0 means at the very end). See Progress.
- **`pc_program` (v0.28):** the version of the PC program this archiver hands out, such as `"1.5"`.

**Next (v0.33):** `GET /api/items/{postId}/next` gives the item that follows this one in its show's tab, in the tab's own order oldest first (for episodes, by season and number), as an item with `progress`, or `null` after the last one. Any post ID of the item works.
- **Another place:** `show` and `tab` pick another show's tab the item is placed in (its `places`); by default its own `show` and main `tab`. An item that isn't in the tab asked for gets `404`.
- **`kind=video`** (or `audio`) skips items without one, so a player goes to the next thing it can play.
- **Locked items** are skipped unless `include_locked=true`, as in the lists.

**Just Rolled With It (v0.36):** which episodes each Just Rolled With It is about, matched by the user on the admin page (a show's page, then "Match Just Rolled With It to episodes"), so an app can offer an episode's Rolled when it ends. One Rolled can be about several episodes, such as "Empty Graves [CASE FILE 1 & 2]", and an episode can have more than one Rolled. Nothing is matched until the user does it; the editor only suggests.
- **On items and posts:** `rolled`, the IDs of the Rolled items about the episode, oldest first, and `covers`, the IDs of the episodes a Rolled item is about, in episode order. Both are `[]` when there's none, and are the same on every version of the item.
- **`GET /api/items/{postId}/after`:** what can follow an episode, in one request:

```json
{"item_id": 300,
 "rolled": [{ /* Item (in lists), with its progress */ "id": 297, "covers": [289, 300], "after_this": true }],
 "next": { /* Item, or null */ }}
```

  - **`rolled`:** the episode's Rolled items, as in lists, with `progress`. `after_this` is `true` when this episode is the last the Rolled is about, so the Rolled is meant to be watched now; for a Rolled about #13 to #15, it's `true` after #15 and `false` after #13 and #14, where an app goes on to the next episode without asking. Locked and gone Rolled are left out unless `include_locked=true`.
  - **`next`:** the next episode in the show's Episodes that has a video or audio, as `GET /api/items/{postId}/next?tab=episodes` gives it (with `kind` passed on), skipping posts that only carry an episode's number, such as an art scene; `null` after the last, or when the item isn't an episode.
  - An app asks when an episode ends: "Watch Just Rolled With It, or go on to #136?", with the Rolled whose `after_this` is `true`.
- **`GET /api/rolled?show=riptide`:** every match, `{"links": [{"rolled": 297, "episodes": [289, 300]}]}`, oldest Rolled first, for an app that keeps them. `show` keeps the matches with the Rolled or one of its episodes in that show.
- **`PUT /api/items/{postId}/covers`** with `{"episodes": [289, 298]}`: makes a Rolled item about exactly these episodes, any post of each; `[]` clears them. It answers `{"item_id": 297, "covers": [289, 300]}`; `400` for anything but up to 100 post IDs, a post that doesn't exist, the Rolled itself, or (since 0.18.1) another Just Rolled With It.
- **`rolled_changed`:** the event recorded when a Rolled's episodes change, by the editor or the API (see Event).

**The stream (v0.34):** `GET /api/stream` is a server-sent events stream (`text/event-stream`), for the media coordinator and for apps while they run, in place of asking `GET /api/events` and `GET /api/status` again and again.

```
retry: 3000

event: ready
data: {"last_id": 1412}

id: 1413
event: job_claimed
data: {"id": 1413, "type": "job_claimed", "at": "…", "post_id": 300, "title": "…", "message": "Being heard by LAPTOP", "data": {"item_id": 300, "by": "LAPTOP", "until": "…"}}

event: progress
data: {"item_id": 300, "post_id": 298, "position": 1234.5, "duration": 11695, "finished": false, "updated_at": "…", "device": "Pixel", "player": "…"}

event: status
data: { /* Status, as GET /api/status */ }

: keep-alive
```

- **The token goes in `Authorization`,** as for any other request (a browser's `EventSource` can't send it; `?token=` works too, but puts it in the address).
- **`ready`** comes first, with the newest event's `id` at that moment.
- **Events** (Event, below) come with their `id` as the SSE `id:` line and their `type` as the SSE `event:` name, the whole event as JSON on the `data:` line, as `GET /api/events` gives it.
- **Carrying on:** a client that reconnects sends `Last-Event-ID: <id>`, as SSE clients do, and gets every event after it first. Events are kept, so nothing is missed however long it was away.
- **`progress`:** each progress save as it's made, by an app or the web app: the item, and what `PUT /api/progress` answered (the place in the timeline of the post it was saved to, with `device` and `player`). These aren't kept and have no `id`; a client that was away reads `GET /api/progress/{postId}` for what it needs. The media coordinator copies them to Jellyfin and TubeArchivist, reading each version's own place, and skips those it made itself by their `device`.
- **`status`:** the Status (as `GET /api/status`) whenever what a check or the background is doing changes, at most every 2 seconds. Not kept, no `id`.
- **Keep-alive:** a comment line every 15 seconds when nothing else is sent.
- **The stream ends after 10 minutes** (or after `?seconds=`, if fewer), and the client reconnects with `Last-Event-ID`.
- **At most 16 streams** are open at once; past that it answers `503`, and the client asks `GET /api/events` instead.

**TubeArchivist's new videos (v0.34):** `POST /api/tubearchivist/seen` with `{"videos": [{"youtube_id": "JRWI136ytAA", "change": "new"}, {"youtube_id": "KEEPERytBB", "change": "changed"}]}`, or `{"youtube_ids": ["JRWI136ytAA"]}` for new ones, tells the archiver that TubeArchivist has these videos: just downloaded (`new`), or changed, such as by a reindex that rewrote the file (`changed`). The media coordinator sends every video it sees downloaded, and the reindexes it asks for.
- **Any YouTube ID:** up to 200 at a time. The archiver answers `202` with `{"queued": 2, "check_running": false}` straight away and looks at them in the background, never alongside a check (a check looks at them anyway).
- **What it does with them:** a video that's an episode's YouTube version gets its length and TubeArchivist's size asked again, and its episode is handed over (or its gap measured) as at a check. A new upload on one of the shows' channels is matched to the archived episode it may be (see "Found in TubeArchivist"). An episode heard from TubeArchivist's copy asks about its sound again when it's next needed. Other videos are left alone.
- **The archiver's own checks** still ask TubeArchivist, for what nobody told it about: TubeArchivist's API can't list videos by when they were refreshed.

**Tags (v0.17):**
- **`GET /api/tags`:** the site's tags that archived posts in the user's tier carry, with how many such posts carry each, sorted by name whatever the capitals, as the web feed's tag picker lists them.
- **`tag`** on `GET /api/posts`, `GET /api/items` and `GET /api/feed`: one tag by its name, capitals not minding (`?tag=riptide` is `RIPTIDE`). Posts carry it themselves; items by their main post's tags, so an item is found by the tags of its `id` post. A tag no post carries gives no posts.
- **`q`** on the same three also finds posts by the names of their tags, as the web feed's search does, and can go with `tag`: `?tag=RIPTIDE&q=Blue` gives only Riptide posts with "Blue" somewhere.

**Continue watching (v0.17):** `GET /api/continue?limit=12` gives the web app's Continue watching row, in its order and by its rules: episodes 10 seconds or more in, not finished and not at their end, the one played most recently first, each item once, locked items left out.

```json
{"items": [{"item": { /* Item (in lists) */ },
            "progress": {"post_id": 288, "position": 1234.5, "duration": 11695, "finished": false,
                         "updated_at": "2026-11-21T00:12:00+00:00"}}]}
```

- **`item`:** the item as in lists, with its own `progress` in its main post's timeline.
- **`progress`:** in the timeline of the version played last; its `post_id` says which version that was. The web app's card opens that version, and resumes there.

**Up next (v0.38):** `GET /api/up-next?limit=12` gives the web app's Up next row, in its order and by its rules, which the user picked on 2026-12-13:

```json
{"items": [{"show": "riptide", "reason": "next", "item": { /* Item (in lists), with its progress */ },
            "after": 289, "version": "audio", "post_id": 298, "last_watched": "2026-12-13T10:02:00+00:00"}]}
```

- **Which shows:** every show with at least one finished episode of its own (the episode's `show`); its Episodes are then gone through in order, posts its tags place there from other shows included, as the tab lists them. Only Episodes count, with their Just Rolled With It; extras, one-shots and other tabs don't.
- **What's next in a show:** what follows the last episode finished, in the show's Episodes order (by season and number), wherever earlier ones stand: episodes skipped before it are left behind. When a Just Rolled With It is meant to follow that episode (it's the last the Rolled is about, as `after_this` in Just Rolled With It) and isn't watched, the Rolled is next (`reason` `rolled`); once it's watched, or when there's none, the next episode is (`reason` `next`). Posts that only carry an episode's number, such as an art scene, aren't episodes here.
- **Left out:** a show whose next thing is started (10 seconds or more in, not finished), as that's in Continue watching; a show that's caught up, until a new episode is archived; and a show taken out by hand, until one of its episodes or Rolled is played again.
- **Locked episodes** (above the user's tier) are listed as they come, with the item's `locked` `true` and no `video` or `audio`, so the row shows there's an episode the user can't play. Episodes gone from the archive are skipped.
- **Order:** the show watched most recently first, by `last_watched`, the newest progress save on any of its episodes or their Rolled.
- **`item`:** the item as in lists, with `progress`. **`after`:** the item finished before it. **`version`:** `video` or `audio`, the version played last in the show when the item has it, else the one it has (`null` for a locked item), and **`post_id`:** that version's post, which the web app's card opens.
- **`POST /api/up-next/hide`** with `{"show": "riptide"}` takes the show out until one of its episodes or Rolled is played again (a progress save after it): `{"show": "riptide", "hidden": true}`, or `404` for a show that doesn't exist. `DELETE /api/up-next/hide?show=riptide` puts it back at once. The web app's cards have the same ×.
- **Keeping it current:** the list is worked out when asked, so an app asks again when its Home shows, and after a progress save, a `new_item` or a `rolled_changed` event on the stream.

**The site's look (v0.39):** `GET /api/site` gives what an app needs to dress its JRWI pages as the site and the web app are:

```json
{"logo": "/files/site/assets/0c1d2e3f4a5b6c7d.webp",
 "background": {"url": "/files/site/assets/9a8b7c6d5e4f3a2b.png", "width": 1024, "height": 1024,
                "repeat": "repeat", "position": "top center", "size": "contain",
                "source": "https://themes.fourthwall.com/.../bg-2.png?v=f6d00ab"},
 "background_on": true}
```

- **`logo`:** the site's logo, as the shows' `image` falls back to, or `null` before the first check.
- **`background`:** the picture the site lays under its members' pages, saved at each check from the script on the site's pages that sets it, or `null` when none has been saved. `url` takes the token like any file, and doesn't change while the picture doesn't (a new picture gets a new address), so an app can keep it. `width` and `height` are the picture's own, in pixels (`null` when they can't be read). `repeat`, `position` and `size` are how the site places it, as CSS writes them: on JRWI's, tiled from the top centre with each tile as large as fits the window (`contain`). The site lays it over its page colour, `#111320` (the web app's `--bg`), with posts see-through so it shows behind them. `source` is where the site has it.
- **`background_on`:** whether the web app shows it (its Settings' "The site's background pattern under these pages"); an app can follow it, or have its own switch.

**Pinned posts (v0.40):** the site pins a few posts to the top of its feed, and the archive does the same.
- **`pinned`** on items and posts says the site pins it now. A check reads it from the site's feed: a post the site shows as pinned is pinned, and a post pinned in the archive that the first page of the site's feed no longer shows as pinned is unpinned at that check, as the site shows its pinned posts first. Before v0.40 an unpinned post stayed `pinned` until a check read its card again.
- **`GET /api/feed`** and the web app's Home put pinned posts first, whichever way they're sorted and with any `q` or `tag`, newest first among themselves (oldest first with `order=asc`), then the rest. Paging goes on from there, so pinned posts are only on the first page.
- **`pinned_first=true`** on `GET /api/posts` and `GET /api/items` does the same for those lists. Without it they're in the order asked for, by date or, in a show's Episodes, by season and number, as a search or a show's list is expected to be.

**Feed (v0.17):** `GET /api/feed` pages through the archive's posts as the web app's Home does: every post on its own (as `/api/posts`), the site's pinned posts first (since v0.40), then newest first, or oldest first with `order=asc`, with `q`, `tag` and `include_locked` as on `/api/posts`. Each entry is the post as `GET /api/posts/{postId}` gives it (with `progress`), plus:
- **`top_comments`:** its first two comments as the web feed shows them, pinned ones first, then the most liked, as Comment objects with their replies.
- **`more_comments`:** `true` when it has more than those two; `/api/posts/{postId}/comments` gives them all.

Locked posts are left out unless `include_locked=true`. A page holds up to 50 posts.

**Stats (v0.17):** `GET /api/stats` gives what apps can't work out from posts and items:

```json
{"checks": [{"started": "2026-11-21T20:00:00+00:00", "finished": "2026-11-21T20:04:12+00:00",
             "result": "ok", "message": null, "new_items": 3, "archived": 5}],
 "files": [{"type": "pdf", "ext": ".pdf", "count": 312, "bytes": 1234567890}],
 "shows": [{"show": "riptide", "name": "Riptide", "items": 160,
            "tabs": {"episodes": {"items": 137, "started": 40, "watched": 35},
                     "extras": {"items": 23, "started": 2, "watched": 1}}}],
 "comments": {"total": 18234, "replies": 4012, "commenters": 812,
              "top": [{"id": "1234567", "name": "jazzyferin", "avatar": "/files/avatars/b4a56f4a9840a6bb.webp",
                       "badges": [], "color": "rgb(247, 221, 210)", "count": 120, "likes": 3400}]}}
```

- **`checks`:** the last 15 runs, newest first, as the admin page lists them. A check that's running has `result` `running` and `finished` `null`; otherwise `result` is as `last_result` in the status. A check the archiver couldn't finish because it stopped while the check ran (an update, a restart or a crash) has `result` `stopped`, with a `message` saying so, and `finished` when the archiver shut down or, if it was killed, when it started again. Since 0.10.6; before, such a check stayed `running` with `finished` `null` for good. `new_items` counts the items archived for the first time, `archived` every post saved, new or changed.
- **`files`:** the archive's files by type (as File `type`) and extension, as Admin > Files counts them: how many and how big. YouTube videos and Google links that couldn't be saved are counted with `ext` `YouTube` or `link`, and `bytes` 0.
- **`comments`:** every comment and reply in the archive (`total`), how many of them are replies, how many members commented, and the ten who commented most, with how many comments and the likes on them, in the shape of a Comment's `author`.
  - **Members (v0.18):** told apart by `author.id`, so a member who changed their name counts once. `name`, `avatar`, `badges` and `color` are as on their newest comment, so the name is the one they use now. A comment without an `id` (the user's own) goes with the member last seen with that name, or else counts by name, with `id` `null`. Before v0.18, members were told apart by name.
- **`shows` (v0.33):** items per show and tab, as `GET /api/shows/{id}/items?tab=` lists them: an item counts in each show and tab it's placed in, and once in the show's `items` however many of its tabs it's in. Locked and gone items aren't counted. `started` counts items played 10 seconds or more, or watched; `watched` those marked watched. `name` is `null` for `other`.

**Podcast feed (v0.20):** `GET /api/podcast` gives the state of the site's private podcast feed (see "The site's podcast feed"), as the admin page's Podcast feed panel shows it. The feed's address is never given, nor anything that could hold its key.

```json
{"set_up": true, "last_read": "2026-11-22T13:45:00+00:00", "ok": true, "error": null, "title": "JRWI Members",
 "count": 412, "matched": 398, "with_time": 398, "times_used": 398, "gone": 0, "every_minutes": 15,
 "last_trigger": {"at": "2026-11-22T11:02:00+00:00", "titles": ["Through the Fire | Riptide #136 (AUDIO ONLY)"]},
 "latest": [{"title": "Through the Fire | Riptide #136 (AUDIO ONLY)", "published": "2026-11-22T11:00:00+00:00",
             "post_id": 298, "duration": 11695}],
 "unmatched": [{"title": "Bonus: Tavern Talk", "published": "2026-11-01T16:00:00+00:00"}],
 "fields": [{"name": "enclosure", "count": 412}, {"name": "itunes:duration", "count": 412}],
 "art": {"given": 412, "saved": 410, "files": 37, "failed": 1}}
```

- **`set_up`:** whether the feed's address is in the archiver's Settings. When it's `false`, nothing else is given: `{"set_up": false}`.
- **`last_read`, `ok`, `error` and `title`:** when it was last read, whether that worked, the error if not (naming only the host), and the feed's title. All `null` before the first read.
- **`count`, `matched` and `with_time`:** the episodes in the feed, those that are posts in the archive, and those that say their time of day. `gone` counts episodes the feed listed once and no longer does; `times_used` the posts in the archive that have a `published_at` from it.
- **`every_minutes`:** how often it's read between checks, or `null` when reading it between checks is off (the setting is 0).
- **`last_trigger`:** the last check a new episode in it started, with the episodes' titles, or `null`.
- **`latest`:** its newest episodes, up to 10, newest first: `post_id` when it's matched to a post in the archive, else `null`, and `duration` in seconds when the feed gives one.
- **`unmatched`:** up to 20 episodes that aren't posts in the archive, newest first.
- **`fields`:** the fields its episodes carry, such as `itunes:duration`, with how many carry each, most common first, so it shows what the real feed holds.
- **`art` (v0.43):** the episodes' own pictures: how many episodes in the feed give one (`given`), how many of those are saved (`saved`), in how many files (`files`; episodes giving the same picture share one), and how many picture addresses couldn't be downloaded after three tries (`failed`). See Item for where they're used.
- **`POST /api/podcast/read`:** reads the feed at once, even when it said nothing changed last time, and starts a check when a new episode in it isn't in the archive, as Read it now does. It answers `202` straight away and reads in the background, so `GET /api/podcast` a few seconds later shows the result.

**Transcripts (v0.23):** many episodes link a transcript, a Google Doc saved as a PDF, with each speaker's name on a line of its own and no times. The archiver reads it into lines, and times them by hearing the episode once with a speech recognizer and matching the transcript's words to what it heard (see "Timed transcripts").

```json
{"post_id": 298, "aligned": true, "timeline": "audio", "shift": 0.0, "document": "/files/google-docs/Episode%20transcription%20here.%20%5B1RkmhusZ%5D.pdf",
 "lines": [{"start": 12.4, "end": 41.9, "speaker": "Zach",
            "text": "There's something wrong with this town and no one seems to notice. Or they do, and they won't say. ...",
            "parts": [{"start": 12.4, "end": 16.0, "from": 0}, {"start": 16.3, "end": 41.9, "from": 67}]},
           {"start": 42.1, "end": 42.6, "speaker": "Charlie", "text": "What?"},
           {"start": 43.0, "end": 43.0, "speaker": null, "text": "[laughter]"},
           {"start": null, "end": null, "speaker": "Condi", "text": "Okay."}]}
```

- **Which transcript:** a PDF, linked or attached, of any post of the item whose name says "transcript" or "transcription", the audio post's first. Any post of the item gives the same lines.
- **`lines`:** in the transcript's order, one per speaker's turn, as written, notes in brackets included. `speaker` is as the transcript writes it, player or character ("Lui", "Troy (Slimecicle)"), or `null` for a line that's a note of its own ("[laughter]") or a group's ("[all the players] Whoa!"). A turn of several paragraphs has them in `text` with a line break between.
- **`start` and `end`:** seconds in the timeline of the post in the address, as Progress is: the audio's as heard, and the video's moved by `sync.offset` (or the other way round when it was the video's sound that was heard). The line being said at a moment is the last one whose `start` has passed. A note gets the end of the line before it. A line none of whose words were heard sits right after the line before it, or, next to a gap longer than 10 seconds, where it can't be told which side it's on, gets `null` times; it's still shown, untimed.
- **`timeline` (v0.27):** which timeline `start` and `end` are in: `audio`, `video` (the item's video: the archived one, or the YouTube one when there's no archived video or it was handed over), or `youtube`, the YouTube post's own when the item's archived video is kept and the two have been lined up. A YouTube post whose gap to the archived video isn't known (yet) gets `video`: the archived video's timeline, which the YouTube upload can start a few seconds earlier or later than. A missing `timeline` (before v0.27) means the post's own, as the contract said.
- **`shift` (v0.29):** seconds the episode's lines are shown later than timed (earlier when below 0), set by hand on its admin page, from -30 to 30; `start` and `end` already include it. 0 for most episodes.
- **`aligned`:** `false` until the episode is timed, while timing is off in the archiver's Settings, or when the transcript turned out not to be this episode's (under 30% of its words heard); all times are `null` then, and the text can still be shown.
- **`parts` (v0.42):** on a timed line of 12 spoken words or more, where in it each part begins and when it's said, so a player can light up the part being said within its turn and play from a part.
  - **Cut** after the end of a sentence (`.`, `?`, `!` or `…`, with any closing quote or bracket, but not after an abbreviation such as "Mr." or an initial, nor inside a number) and at every paragraph. A part of fewer than 4 spoken words joins the one after it, or at the end of a paragraph the one before it, so "Okay. Yeah." doesn't flicker. A run of more than 40 words without a full stop is cut at the comma, dash or ellipsis nearest its middle, or with none before an "and", "but", "because" and the like. Notes in brackets stay with the sentence they're in.
  - **`from`:** where in `text` the part begins, in UTF-16 units, as JavaScript and Kotlin count (Python counts characters, which differ after an emoji). A part runs to the next part's `from`, or to the end of the text.
  - **`start` and `end`:** in the same timeline as the line's, moved as the line's are. Each comes from the part's own words matched to what was heard, its first and last, moved by the episode's pace for words not heard. A part none of whose words were heard joins the one before it (the first, the one after), so every part has a time of its own.
  - **What an app can count on:** at least two parts, in order; the first has `from` 0 and the line's `start`, and the last has the line's `end`; every `start` is a number, none before the one above it, and each `end` is at most the next part's `start`. A line whose `start` is `null`, a short line, and a line in a transcript not timed have no `parts`.
  - **Since 0.25.0** every timed transcript is matched again by itself to its words already heard, and sends `transcript_changed`; an episode whose sound changed since keeps its lines without parts until it's heard again.
- **`document`:** the PDF it was read from.
- **`transcript`** on items, posts and feed entries: `true` when this endpoint has lines for the item, so a player can show a transcript button without asking.
- **Size:** a three-hour episode's lines are about 250 KB of JSON, and much less compressed. Apps keep them with an offline download as they keep the post's other files.

**Hearing on another computer (v0.24):** hearing an episode is the slow part of timing its transcript, so another computer can do it and send back the words it heard; the archiver matches them to the transcript as it matches its own, so the lines come out the same way. The archiver's own PC program (`jrwi_hear.py`, downloaded from Admin > Transcripts) uses this; apps don't need to.

```json
{"item_id": 300, "title": "Through the Fire | Riptide #136", "lines": 3629, "timed": true,
 "timed_with": "small.en", "found": 0.794, "source": "server", "heard_with": ["small.en"], "sound_changed": false,
 "sound": {"post_id": 298, "timeline": "audio", "size": 187654321, "duration": 11695.0, "url": "/api/audio/298",
           "name": "Through the Fire.m4a", "source": "archive"},
 "hotwords": null, "archiver": "0.27.0", "program": "1.5", "claimed": null,
 "hearing": {"chunk": 600.0, "overlap": 10.0, "language": "en", "beam_size": 1, "word_timestamps": true,
             "vad_filter": true, "condition_on_previous_text": false}}
```

- **A job:** `GET /api/transcripts/jobs` lists the episodes whose transcript isn't timed yet, newest first (`limit`, 20 by default), as `{"jobs": [...], "left_out": [], "episodes": 142}`. With `all=true` (v0.25) it lists every episode whose transcript has been read and that has archived audio or video, timed or not (no limit unless one is given), and `left_out` lists the episodes with a transcript it can't hand out, each with `item_id`, `title` and `why` (no sound, or the transcript not read yet); `episodes` counts the episodes with a transcript. And `GET /api/transcripts/jobs/{postId}` gives one episode's, timed or not (any of its posts' IDs), or `404` when it has no read transcript or no archived audio or video. `sound` is what to hear, from its `url` with the token: the audio, or else the archived video, or else (v0.26) the sound of TubeArchivist's copy of the episode's YouTube video, for an episode only on YouTube or handed over, when TubeArchivist is connected and has it. That one has `source` `tubearchivist` (else `archive`), `timeline` `video` (the YouTube post's), and `url` `/api/transcripts/sound/{postId}`: the archiver copies the sound track out of TubeArchivist's file without converting it (Matroska), which takes a minute or two for a long episode before the download starts, and drops the copy once the episode is timed. Its `size` is TubeArchivist's file's, which says whether it's the same video, and the download's `Content-Length` the sound's. `hearing` says how the archiver hears (ten-minute pieces with ten seconds heard twice where they meet, keeping a piece's words from the middle of the overlap on), and `hotwords` words for the model to listen for, which since 0.14.7 is always `null`: the speakers' names given as hotwords made the models write the names out in a loop in place of what was said, losing up to 79% of an episode's speech. A program should hear with no hotwords when it's `null`.
- **What has heard it (v0.25):** `timed_with` is the model of the timing in use, `found` the share of the transcript's words it found and `source` where it was heard (`server` or `pc`), or all three `null` when it isn't timed from this sound. `heard_with` lists every model that has heard this sound and been matched, here or on another computer, so a program going through every episode can skip what a model has done. Since 0.14.7 only hearings made without hotwords count, so every episode heard before is heard once more. A file in the archive is the same sound while its size is; TubeArchivist's copy (`source` `tubearchivist`) also while it's the same YouTube video of the same length, within 2 seconds, as its size changes when TubeArchivist writes tags into it again (since 0.14.17). `sound_changed` (v0.32) is `true` when the episode is timed (`timed`), but from another sound than this one: its lines are still given, in the timeline they were heard in, until it's heard again.
- **The result:** `POST /api/transcripts/jobs/{postId}` with `{"item_id": 300, "sound_size": 187654321, "results": [{"model": "medium.en", "words": [[1.0, 1.3, "There"], ...], "until": 11695.0, "took": 410.2, "load": 3.1, "peak_mb": 2900, "device": "cuda", "batch": 16, "host": "...", "program": "1.0"}]}`: one result per model, up to six, each word as `[start, end, word]` in seconds of the sound. `sound_size` has to be the job's, or the answer is `409` (the sound changed since). The archiver matches each result, records every one (Admin > Transcripts, marked PC), keeps the one that found the most of the transcript's words (since v0.25 only when it found at least as many as the timing in use; otherwise that stays), and with two or more compares each with the first: of the lines both placed, how far apart their starts are (`median`, and `p90`, nine in ten within), the share `within_1s`, and how many lines each placed that the other didn't. It answers `{"item_id": 300, "used": "medium.en", "replaced": true, "before": {"model": "small.en", "source": "server", "found": 0.794, "at": "..."}, "tries": [{"model", "found", "placed", "unplaced", "took", "speed", "peak_mb", "error", "compare", "compare_in_use", "used"}, ...]}`: `used` is the model whose timing is in use afterwards, `replaced` whether it's a new one, `before` the timing that was in use (or `null`), and each try's `compare_in_use` how far its lines are from that timing's, as `compare` (v0.25), or `400` with an error for a result it can't use.
- **Claims (v0.28):** a computer about to hear an episode claims it, so the server's own timing and other computers don't hear it at the same time. `POST /api/transcripts/jobs/{postId}/claim` with `{"by": "LAPTOP-1", "minutes": 30}` (both can be left out: `by` names the computer for the admin page, `minutes` is 30 unless given, at most 240) answers `{"item_id": 300, "claim": "k3J9...", "by": "LAPTOP-1", "until": "2026-11-24T14:05:00+00:00"}`. Sending the same with `"claim": "k3J9..."` renews it from now, keeping the same ID; a claim that isn't renewed runs out at `until`. The answer is `409` with `{"error": "...", "claimed": {"by": "DESKTOP", "until": "..."}}` when another claim that hasn't run out has the episode, or `{"by": "server", "until": null}` while the archiver hears it itself; and `404` when the episode can't be heard. The words coming in (`POST /api/transcripts/jobs/{postId}`, from anyone) end every claim on the episode; `DELETE /api/transcripts/jobs/{postId}/claim?claim=k3J9...` lets go of one before that (`{"released": true}`, or `false` when it wasn't there). Every job, in the lists and on its own, has `claimed`: `{"by", "until"}` while someone is hearing it, else `null`; the claim's ID is only in the claim's own answer. The archiver's own timing skips claimed episodes, apart from one the user asks for on the admin page; Admin > Transcripts lists them under "Being heard now". A result is taken whoever claimed the episode, as before.
- **The PC program (v0.28):** `GET /api/transcripts/program` gives `jrwi_hear.py` as this archiver has it, with the token like any other request, so a program that runs it can fetch a new copy when the ping's `pc_program` (or a job's `program`) differs from its copy's. The answer has `X-Program-Version`, `ETag` and `Last-Modified`. The program's own `update` command uses it.
- **The program's output (program 1.4):** with `--json`, before or after the command, every line it prints is one JSON object, `{"event": "...", ...}`, and nothing else is printed on standard output; its other wording (without `--json`) can change between versions. Events, in the order they come: `start` (`program`, `command`); `message` (`text`: what it would have printed, for showing as it is); `newer_program` (`version`, `this`: the archiver has a newer program); `episode` (`item_id`, `title`, `duration`, `lines`, `n` and `of` when it knows how many, `models`); `claimed` (`item_id`, `by`, `until`: someone else is hearing it, so it's skipped); `claim` (`item_id`, `claim`, `until`: this computer has claimed it, so a program that stops this one by force can let go of it); `copying` (`item_id`: the archiver is copying TubeArchivist's sound first); `download` (`item_id`, `done` and `total` in bytes, at most twice a second); `downloaded` (`item_id`, `size`); `loading` (`item_id`, `model`); `hearing` (`item_id`, `model`, `done` and `total` pieces, `spent` and `left` in seconds); `heard` (`item_id`, `model`, `length`, `took`, `speed`, `words`); `sending` (`item_id`); `sent` (`item_id`, `used`, `replaced`, `before`, `tries`: the archiver's answer, each try with `model`, `found`, `placed`, `unplaced`, `took`, `speed`, `peak_mb`, `error`, `used`); `skipped` (`item_id`, `why`: the archiver couldn't take the words); `done` (`heard`, `skipped`, and for `run` `kept`, `took`); `updated` (`version`, `changed`); `error` (`message`), always the last line when it stops on an error. Each model is heard in a process of its own, whose events come on the same output. Programs ignore events and fields they don't know. Exit codes: 0 when done, 1 on an error, 2 for a command line it doesn't understand, and 3 when `compare` heard nothing because every episode it was given is being heard elsewhere. The archiver's address and token can come from `JRWI_SERVER` and `JRWI_TOKEN` in its environment; `JRWI_CLAIM` hands it a claim the program that starts it holds already, which it renews while hearing and leaves to its owner to let go of.
- **Feature names** `transcript_jobs` in the ping, and since v0.28 `transcript_claims` and `transcript_program`.

**Several YouTube videos (v0.41):** an episode can have more than one YouTube video: a post the site made first, embedding an unlisted video, and a later one embedding the public re-upload, as Apotheosis #1 has; or a re-upload the archiver found in TubeArchivist (below). Every one of them is a version of the item, on the post that embeds it.
- **The one it plays** is the item's `video` (with its `post_id`), which the item's sync with its audio, hand-overs and timed transcripts go by. It's the one the user picked on the episode's admin page; else one TubeArchivist has, over one it doesn't; then the one closest in length to the episode's archived video, or else its audio; then the newest upload. So it can change when TubeArchivist gets a video, or when the user picks one, and the event `youtube_changed` says when the user did.
- **The others stay playable.** Each is on its own post, as `versions` list them. Once TubeArchivist has both and the archiver has lined the two up through its copies (a few each check), positions saved to or read from that post are in that video's own timeline, and so are its transcript lines (`timeline` `youtube`), as for the YouTube post of a kept archived video (v0.27, v0.33). Until then they're in the played video's timeline.
- **Finding a re-upload:** when TubeArchivist can't get any of an episode's YouTube videos (an unlisted first upload, say), the archiver looks among the videos of the shows' channels in TubeArchivist for one with the same title, the site's way of writing it ("… | JRWI Apotheosis Episode 1 (Video)") counting the same as YouTube's ("… | Just Roll With It: Apotheosis #1"), as it does for an archived video since v0.31. It's added to the episode's first post as a YouTube embed marked found in TubeArchivist, and played as the one TubeArchivist has. The admin page can turn it down, and it isn't found again.
- **`video.duration`** of a YouTube video found in TubeArchivist, or of a post's second YouTube video, is TubeArchivist's length, as the post's own length is its first video's.

**Search (v0.44):** `GET /api/search?q=lighthouse keeper&in=transcripts` finds what's said in the transcripts (`in=transcripts`, by episode) or written in the comments (`in=comments`, each on its own). Posts are found with `q` on `/api/posts`, as before.

```json
{"q": "lighthouse keeper", "in": "transcripts", "near": false, "page": 1, "page_size": 20,
 "total": {"transcripts": 7, "comments": 12},
 "items": [{"item": { /* Item (in lists) */ }, "count": 4,
            "hits": [{"line": 212, "part": 1, "start": 4312.6, "speaker": "Zach", "near": false,
                      "text": "… the lighthouse keeper never comes down. He's been up there since …",
                      "marks": [[6, 16], [17, 23]]}]}]}
```

```json
{"q": "lighthouse", "in": "comments", "near": false, "page": 1, "page_size": 20,
 "total": {"transcripts": 7, "comments": 12},
 "items": [{"comment": { /* Comment, without replies */ }, "post": { /* Post (in lists) */ },
            "reply_to": {"id": "298:1016001", "author": { /* as on a Comment */ }, "text": "the first words of it"},
            "thread": "298:1016001", "near": false, "text": "…", "marks": [[0, 10]]}]}
```

- **What counts as found:** every word typed, anywhere in one turn of a transcript or one comment, in any order, whatever the capitals and accents ("cafe" finds "Café"). The last word may be unfinished, as it's searched while typing ("lighthouse kee"), unless a space follows it. Words in quotation marks are found only as written, those words in that order. What's typed is never read as a command (`-`, `*`, `NOT` and brackets are plain characters). The speaker of a line and the author of a comment aren't searched. Typing mistakes aren't forgiven.
- **`near`:** when nothing has every word, the lines (or comments) with the most of them are given, with `near` `true`, as a remembered line is often a word off.
- **`in`:** `transcripts` (the default) or `comments`. **`total`** has both counts whichever is asked for: episodes for transcripts, comments for comments, so an app can show both on its tabs from one request.
- **`order`:** `best` (the default: the best match first: since 0.27.1 a line or comment with the words as typed, next to each other in that order, then one with them close together, within 4 words, then the rest; those with the words as typed are equals, lines in the order they're said and comments oldest first, and episodes with more such lines come first (since 0.27.2), while the other two are each ordered by SQLite's bm25), `newest` or `oldest`, by the episode's date or the comment's. **`page`** and **`page_size`** (20, at most 50) page through episodes or comments. **`show`** keeps one show, its items placed from other shows included, as the lists do. Locked posts are left out unless `include_locked=true`.
- **Transcripts,** by episode: `item` as in lists and `count`, how many of its lines match. `hits` are the best three (by the same order as `best`), then put in the order they're said; with `item=<postId>` the search is kept to that episode and gives every hit in it, as the web app's "Show all lines in this episode" does. Short, common words ("I'm going to") can match dozens of lines in one episode, so an app shows `count` and offers the rest.
  - **`line`** is the hit's place in `lines` of `GET /api/transcript/{postId}`, and **`part`** its place in that line's `parts` (v0.42), the part the first match is in, or `null` for a line without parts. An app playing another version reads that version's lines and takes the same `line` and `part` from them.
  - **`start`** is the part's start, or the line's, in the timeline of the item's main post (the `id` of `item`), with the episode's `shift`, as `GET /api/transcript/{item id}` gives it. `null` when the line or the episode isn't timed; the line is found all the same.
- **Comments,** each on its own: `comment` as in the comment lists but without `replies`, and `post`, the post it's on, as `/api/posts` lists it. `reply_to` is the comment it answers (its `id`, `author` and first words), or `null`; `thread` is the top comment of its thread, the comment itself for one that answers nothing. To show it in place, `GET /api/posts/{post id}/comments?around={comment id}` gives the page with its thread.
- **`text` and `marks`:** `text` is the piece of the turn or comment around the first match, up to about 220 characters, with `…` where it's cut, as a turn can be paragraphs long. `marks` are where the matches are in `text`, as `[from, to]` in UTF-16 units, as `parts` count (Python counts characters, which differ after an emoji). Plain text, not HTML. An unfinished word is marked whole.
- **How it's kept:** SQLite's full-text index (FTS5), filled with a transcript's lines when it's read and with a post's comments when they're saved, and once with everything after the update to 0.27.0. Timing an episode again doesn't change it; the times are read from the lines when asked. An archiver whose SQLite has no FTS5 leaves `search_text` out of the ping and answers `503`.

**Finding an item by YouTube ID (v0.10):** `GET /api/items?youtube_id=CzZ13VPQOcw` lists the items with a post, of any version, that embeds that YouTube video: usually one item, or none. For a YouTube-only episode with one YouTube video, that item's `video.youtube_id` is the ID asked for; one with several (v0.41) is found by any of them, and its `video` is the one it plays. An item whose members-only video is archived and that also embeds the YouTube version is listed too, with `video` being the archived file; apps that only want YouTube-only items can check `video.youtube_id`. `/api/posts` takes `youtube_id` the same way, listing the posts themselves.

**Progress (v0.3 and v0.9):** the archive keeps one position and one watched state per item (decisions 8 and 9).
- **Any video or audio post:** `/api/progress/{postId}` works for every post with a video (archived or YouTube-only) or audio, including items with only a video.
- **Each post's own timeline:** `position` is in the timeline of the post whose ID is in the address. Send the video position to `video.post_id` and the audio position to `audio.post_id`. The archiver converts between the two with `sync.offset` and keeps the result between 0 and that version's `duration`, so reading either post ID gives the same moment in that version's timeline.
- **The item's `id`** is its video post when it has one, so a position sent there is a video position.
- **Still compatible:** apps that send the audio position to `audio.post_id`, as v0.3 described, work unchanged.
- **`finished`** is shared by both versions. `finished: true` is also how the apps record that the episode was watched through the video, so the podcast feed and the web app show it as played.
- **Watched near the end (v0.22):** a save that leaves out `finished` (or sends `null`) leaves it to the archiver: the episode is watched when the time left in that version, its `duration` less `position` (the save's `duration`, or the version's own), is at most `watched_left` seconds, or at most 5% of its length when that's shorter, so a ten-minute extra is marked in its last 30 seconds; and at most a second when `watched_left` is 0. Further back it's not watched, as with `finished: false`, so playing a watched episode again from earlier unmarks it, as it does now. Without a length to go by, the save keeps what the archive holds. The response's `finished` says what the archiver decided, so apps show that and pass it on (to Jellyfin, say), rather than marking it at a point of their own. `finished: true` or `false` in a save still decides it outright, for a watched button and for apps written before v0.22. Offline, apps can work it out the same way from the ping's `watched_left`, or leave `finished` out of the save sent later. The web app leaves it out since 0.11.0, and sends `true` when playback reaches the end.
- **Older saves:** progress saved before 0.4.0 (audio only, under the audio post) is read in the audio's timeline and moved to the item's record on the next save.
- **Responses** include `post_id`, the post whose timeline `position` is in.
- **Progress sent later (v0.11):** progress made offline, or held back for any reason, is sent with `updated_at`: when it was made, with a UTC offset. The archiver keeps whichever of the two is newer, so a late save can't undo listening or watching done since on another device or in the web app; when the archive's is newer, nothing changes and the response shows what it holds. A time later than the server's clock counts as now. Without `updated_at`, a save counts as made when it arrives, as before. A malformed time, or one without an offset, gets `400`.
- **The YouTube post of a kept video (v0.33):** when an episode's archived video is kept and its YouTube post's video has been lined up with it through TubeArchivist's copy (the same gap its transcript is moved by, v0.27), positions sent to and read from that YouTube post are in the YouTube video's own timeline, so they can go to TubeArchivist's copy as they are. Until then, and before v0.33, they're in the archived video's. After a hand-over the YouTube video is the item's video, so this is the same as the video's timeline.
- **Which device (v0.33):** a save can carry `device` (which device sent it, such as `"Pixel"`, or the media coordinator's own name for its saves) and `player` (which player on it, an ID the app makes each time a player opens). Each is a string, kept up to 64 characters, and given back in progress responses; `null` when the save that holds the place didn't say. Anything but a string or number gets `400` and changes nothing. The coordinator uses them to tell its own saves from apps' and to tell another player's save from this one's.
- **What changed since a time (v0.35):** `GET /api/progress?since=2026-12-02T16:00:00+00:00` (a time with an offset; `+` written `%2B` in the address) gives every episode whose progress was saved at or after it, oldest save first, up to `limit` (200 unless given, at most 500), for the media coordinator to catch up after a restart or a dropped stream (whose `progress` messages aren't kept):

```json
{"items": [{"item_id": 297, "post_id": 297, "position": 5.0, "duration": 20.0, "finished": false,
            "updated_at": "2026-12-02T16:03:11+00:00", "device": "Pixel", "player": "…",
            "versions": [{"post_id": 297, "version": "video", "position": 5.0, "duration": 20.0, "handed_over": false},
                         {"post_id": 295, "version": "youtube", "position": 8.0, "duration": 23.0, "handed_over": false},
                         {"post_id": 298, "version": "audio", "position": 3.0, "duration": 18.0, "handed_over": false}]}],
 "more": false, "next_since": "2026-12-02T16:03:11+00:00"}
```

  - Each item as `GET /api/progress/{item_id}` gives it, plus `versions`: its place in each version's own timeline, as `GET /api/progress/{post_id}` would give it, so the coordinator writes the archived video's place to Jellyfin and the YouTube post's to TubeArchivist without asking per version. `handed_over` is `true` on a members-only video post whose file was handed over to TubeArchivist; Jellyfin no longer has it, so its place goes to TubeArchivist's copy (the YouTube post's) instead.
  - `since` counts saves made at that very time too, so asking again with `next_since` gives the last ones again; a client skips what it has by `item_id` and `updated_at`. With `more` `true`, ask again with `next_since` for the rest.
  - A time later than now counts as now. A time without an offset, or not a time, gets `400`.
- **Handed-over videos (v0.15):** after a hand-over, `video.post_id` is the YouTube post, and positions are in the YouTube video's timeline (the archiver moved the saved ones). The members-only post's ID, which apps may still hold, keeps working for video positions too, in the YouTube video's timeline.

**Downloading for offline listening (v0.11):** what an app needs to keep an episode's audio on the device (decision 11).
- **The file:** `GET /api/audio/{audio.post_id}` (the item's `audio.url`), with `?token=` or the header. Downloads can resume: the server takes `Range` requests and answers `206`.
- **Checking it:** a whole download's `Content-Length` matches `audio.size`, and the response has `ETag`, `Last-Modified` and `Content-Type` (`audio.mime`). A different `audio.size` or `ETag` later means the archive downloaded the episode again, and the copy on the device can be replaced.
- **Its name:** `Content-Disposition` gives the archived file's name, made from the post's title; apps can just as well name the file by post ID.
- **Picture and text:** the item's `thumbnail`, `images`, `attachments` and `documents` are plain files under `/files/` that take the token the same way, and the item and comments JSON can be kept as they are.
- **The post's files (v0.15, decision 17):** an offline download keeps the files too. `GET /api/items/{postId}/files` (or the shown version's `/api/posts/{postId}/files`) lists them; keep every entry with `saved: true` whose `role` isn't `video` or `audio` (those download on their own) by its `url`, and its Preview JSON from `/api/preview/<path>` for spreadsheets, documents, text and zips, so the inspector works offline. PDFs can be drawn on the device (Android's `PdfRenderer`) or kept as their page PNGs.
- **Progress:** saved on the device while offline, then sent with `updated_at` (above) once the archiver can be reached.

**Files and previews (v0.15, decision 16):** for a file inspector.
- **Lists:** `GET /api/posts/{postId}/files` gives one post's files, in the order the web app lists them: video, audio, documents, attachments, pictures, thumbnail, then Google links that couldn't be saved. `GET /api/items/{postId}/files` gives every version's, the main post's first, each file once.
- **Opening a file:** `url` is where it is, with the token like any address. `type` says how to show it: `image`, `audio` and `video` are shown or played from `url`; `pdf`, `table`, `document`, `text` and `archive` have a `preview` address; `youtube` plays through TubeArchivist; `link` was never saved and only has `source`; `other` can only be downloaded.
- **Drive folders (v0.19):** a shared Google Drive folder a post links to is saved whole: every file in it and in its folders (up to 300 files, 5 folders deep), Google Docs in it as PDFs (Sheets as `.xlsx`), each listed as a `document` with `folder`, such as `"Campaign Maps/Old maps"`. A folder that isn't shared with everyone who has the link stays a `link` entry, and so do Google Forms in a folder, which can't be files.

## Objects

### Status

```json
{"running": true, "step": "posts", "phase": "Saving new and changed posts",
 "detail": "Through the Fire | Riptide #136 · downloading the video, 42% of ~4.1 GB",
 "progress": {"done": 2, "total": 12, "current": 0.42, "unit": "post"},
 "last_check_started": "2026-11-20T11:19:59+00:00", "last_check_finished": "2026-11-20T11:20:00+00:00",
 "next_check": "2026-11-20T15:29:00+00:00", "last_result": "ok", "message": null, "login_ok": true,
 "counts": {"items": 2104, "archived": 2001, "locked": 87, "problems": 3},
 "disk": {"archive_bytes": 912345678901, "free_bytes": 2345678901234},
 "update": {"version": "0.14.11", "latest": "0.14.12", "available": true, "checked": "2026-11-26T14:02:00+00:00",
            "notes": [{"version": "0.14.12", "text": "a notice when a new version is out; the image is scanned for known vulnerabilities (contract v0.30)"}]}}
```

- **`last_result`:** one of `ok`, `login_failed`, `blocked`, `error` or `stopped`.
- **`next_check`:** `null` when checks only run by hand.
- **`step` (v0.16):** what the check is doing, as a stable name for apps to act on: `starting`, `login`, `feed` (reading the members feed), `pages` (the site's own pages), `posts` (saving new and changed posts), `comments` (new comments on recent posts), `tubearchivist` (asking TubeArchivist about episodes now on YouTube), `line_up` (lining up video and audio), `finishing` (sorting posts and updating the Jellyfin folder), `reparse` (re-reading saved pages, its own job) or `idle`.
- **`phase` and `detail`:** the same in words, for showing as they are; the wording can change between versions. `phase` says what the check is doing, such as "Saving new and changed posts" or "Reading the whole members feed" on a full check. `detail` says which post or page, and what part of it: "Page 3: 60 posts read, 2 new", "Through the Fire | Riptide #136 · reading the post", "· downloading the video, 42% of ~4.1 GB", "· saving its comments". Since v0.16; before, they were shorter, such as "archiving posts".
- **`progress` (`current` since v0.6, `unit` since v0.16):** `done` of `total` in the current step. `unit` says what's counted: `post`, `episode` or `page`, or `null`. The one being worked on is number `done + 1`, so the web app shows "post 3 of 12". `current` is how far the file downloading now has got, from 0 to 1, or `null`. A bar can show `(done + current) / total`. When `total` is 0 the step has no known length yet, such as while reading the feed.
- **Re-reading saved pages** (`step` `reparse`) runs on its own, not as part of a check: by itself after an update that reads pages differently, before the next check, from the admin page, or since v0.20 with `POST /api/reparse`.
- **`update` (v0.30):** whether a newer version of the archiver is out, or `null` while looking for one is off in the archiver's Settings (on unless changed). `version` is this archiver's, `latest` the newest whose image has been published (`null` before the first look, a minute after the archiver starts), `available` whether it's newer than `version`, `checked` when the archiver last asked (once a day), and `notes` what changed in each version since this one, oldest first, from the titles of the archiver's release commits (empty when they couldn't be read). The web app shows the same on its admin page and next to its menu, and sends it once to the notification address in Settings. Apps can show it on their archiver page; updating stays the user's job, on the server.
- **`background` (v0.23):** work the archiver does in the background, now timing transcripts: `{"step": "transcripts", "phase": "Timing transcripts", "detail": "Paid In Blood | Riptide #134 · hearing, 42%", "progress": {...}}`, or `null`. It isn't a check: it doesn't set `running`, and Check now and `POST /api/check` work as ever. Since service 0.13.0 it carries on while a check runs, so `background` and `running: true` can come together; before, a check took over from it, and it carried on afterwards from where it was. `POST /api/stop` doesn't stop it; the admin page's Pause transcripts does, until the next check. When it runs is set in the archiver's Settings (by hand only, between set hours, or as soon as there's something new); the status only reports it.

### Show

```json
{"id": "prime-defenders", "name": "Prime Defenders", "description": "...",
 "poster": null, "banner": null, "image": "/files/site/assets/0d4c1b2a3e4f5a6b.webp",
 "item_count": 157, "latest": "2023-10-21T00:00:00+00:00", "audio_image": null,
 "tabs": [{"id": "episodes", "name": "Episodes", "count": 64,
           "seasons": [{"season": 1, "name": null, "count": 24}, {"season": 2, "name": null, "count": 40}]},
          {"id": "aftershow", "name": "Just Rolled With It", "count": 56,
           "seasons": [{"season": 1, "name": null, "count": 22}, {"season": 2, "name": null, "count": 34}]},
          {"id": "extras", "name": "Extras", "count": 52}],
 "seasons": [{"season": 1, "name": null, "count": 24}, {"season": 2, "name": null, "count": 40}]}
```

- **`image` (v0.12):** the picture to show for the show: its own picture, or the JRWI logo when it has none. Never `null` once the site's logo has been saved.
- **`audio_image` (v0.37):** the picture audio players show for the show's episodes, set by the user on the admin page (a picture of its own, the show's `image`, or the JRWI logo), or `null` when it's not set and each episode shows its own. Items carry it already as `audio.image`; it's here for a show page or an app that keeps shows.
- **`poster` and `banner`:** since v0.12 both are the show's own picture (see Show pictures), or `null` when it has none. Before v0.12 they could differ, and a show without either showed its newest thumbnail.
- **`tabs`:** only included in `GET /api/shows/{showId}`. A post in two tabs counts in both (v0.12), and posts from other shows that the site's tags place here count too (v0.13).
- **`seasons` on a tab (v0.14):** the `episodes` and `aftershow` tabs list the seasons of the show's own posts in them, with how many items each has and the season's `name` (`null` when its episodes don't share one). With more than one, apps can show a page per season (`?tab=aftershow&season=2`), as the web app does in place of one page for the tab, titled such as "Season 2: Empty Graves" and "Just Rolled With It: Season 2".
- **`seasons` on the show (v0.13):** only included in `GET /api/shows/{showId}`: the same list as the `episodes` tab's, kept for apps written for v0.13. One entry for a show with one season, none for a show without Episodes.
- **Tab ids**, in this order: `episodes`, `aftershow`, `extras`, `art`, `posts`. Tabs with nothing in them are left out.

### Item (in lists)

```json
{"id": 300, "title": "Through the Fire | Riptide #136", "date": "2026-11-07T00:00:00+00:00",
 "published_at": "2026-11-07T17:30:00+00:00",
 "show": "riptide", "tab": "episodes", "tabs": ["episodes"], "places": [{"show": "riptide", "tab": "episodes"}],
 "kind": "episode", "season": 1, "episode": 136, "pinned": true,
 "thumbnail": "/files/posts/300/thumbnail.webp", "duration": 11695,
 "video": {"post_id": 300, "jellyfin_path": "/media/jrwi/Riptide/Season 01/Riptide - S01E136 - Through the Fire [jrwi-300].mp4",
           "url": "/api/video/300", "height": 1080, "size": 4123456789, "duration": 11712},
 "audio": {"post_id": 298, "url": "/api/audio/298", "mime": "audio/mp4", "size": 187654321, "duration": 11695,
           "image": "/files/shows/riptide/override/5c2b9e0d1f3a4b6c.png"},
 "sync": {"offset": -17.2, "checked": true},
 "progress": {"post_id": 300, "position": 1234.5, "duration": 11712, "finished": false,
              "updated_at": "2026-11-21T00:12:00+00:00"},
 "comment_count": 12, "like_count": 469, "locked": false, "archived": true, "rolled": [297], "covers": []}
```

**Fields**
- **`id`:** the main post of the item. That's the video post when there is one, otherwise the audio post.
- **`show`:** the item's own show (see "In several shows").
- **`tabs` (v0.12):** every tab the item is in within its own show, in the tab order, from the main post's tags (see Tabs). `tab` is the main one of them, the one Jellyfin files it under.
- **`places` (v0.13):** every show and tab the item is in: its own show's `tabs` first, then other shows its tags name, such as `{"show": "prime-defenders", "tab": "extras"}` for UPP's first season.
- **`kind`:** one of `episode`, `video`, `audio`, `youtube`, `art` or `post`. `episode` is a video or audio whose main tab is `episodes`.
- **`season` (v0.11):** the season of an episode in its own show's `episodes` tab: named in the title or a tag, or since v0.13 worked out (see "Episode numbers and seasons"). Since v0.14 also the season of a post in its own show's `aftershow` tab. `null` for other posts, episodes without a number, and Just Rolled With It of a show without episodes. Seasons can each start again at episode 1, so apps show both, as the web app does with "S2 #1" for seasons after the first.
- **`date`:** the site only shows a date, so the time is midnight UTC. A post the site shows only by its age ("22h ago", as it does for the last day's posts) has the day that age counts back to from when the archiver downloaded it, and one whose date line can't be read the day it was downloaded, until the site shows its date, which then takes its place (since 0.14.16; 0.14.13 did the same for a time of day, "4:00 AM"; before, such a post had no date and sorted last).
- **`published_at` (v0.19):** when it came out, to the second, from the site's private podcast feed once it's set up in the archiver's Settings, or `null`. The feed only lists audio posts, so an item has its audio version's time when its main post has none of its own. `date` stays the site's date, and lists stay in the site's order; apps can show the time of day next to the date.
- **`transcript` (v0.23):** whether `GET /api/transcript/{id}` has lines for the item (see Transcripts).
- **`rolled` and `covers` (v0.36):** for an episode, the IDs of the Just Rolled With It items about it; for a Just Rolled With It item, the IDs of the episodes it's about, in episode order; `[]` otherwise (see Just Rolled With It).

**`video` takes one of two shapes, or is `null`:**
- **Archived file:** `{post_id, jellyfin_path, url, height, size, duration}`. `jellyfin_path` is the path as the archiver sees it. Match Jellyfin items on the `[jrwi-<post id>]` tag in the file name, not on the full path.
- **YouTube only:** `{post_id, youtube_id, youtube_url, duration, size}`. `duration` is the length the site shows, or else (since 0.14.9) TubeArchivist's; `size` (v0.27, since 0.14.9) is the size of TubeArchivist's copy, or missing when TubeArchivist isn't connected or doesn't have it. The video exists only as a YouTube embed. If TubeArchivist has that video ID, play it from there.
- **Handed over (v0.15):** the YouTube shape plus `"handed_over": {"at": "2026-11-28T10:02:11+00:00", "post_id": 286486}`, when the item had an archived video that was deleted because TubeArchivist has the same video (decision 15). `post_id` there is the members-only post the file belonged to. The Jellyfin episode is gone, so play it through TubeArchivist; a copy downloaded to the device through Jellyfin stays there until it's removed. Since v0.31 the YouTube version can be one the archiver found in TubeArchivist rather than a post on the site; the members-only post then carries it, so `video.post_id` is that post too, and positions sent there are in the YouTube video's timeline after the hand-over.

**`audio`** is `null` when there's no archived audio version. Its `image` (v0.37) is the picture to show while the audio plays, in an app's audio player, its lock screen and media notification, and with an offline download: the show's `audio_image` when the user set one, else (v0.43) the episode's own picture from the site's podcast feed (`itunes:image`, the audio post's or else another version's), else the audio post's own picture (the small one the site gives it), else the item's `thumbnail`. The feed's pictures are saved at the feed's reads (up to 60 new ones a read), each picture once: an address saved before isn't downloaded again, and a picture that comes out the same as one saved under another address shares its file, so `image` can be the same address on many episodes. A picture's address is never kept, as it can carry the feed's key. Apps use it in place of `thumbnail` for audio, and keep showing `thumbnail` for the video.

**`duration` on `video` and `audio` (v0.3):** that version's own length in seconds, or `null` when unknown. Archived files are measured when they're downloaded; for YouTube-only videos it's the length the site shows, if it shows one. The item's `duration` stays as it was.

**`sync` (v0.3):** `{"offset": <seconds>, "checked": <true or false>}` on every item with both a video (archived or YouTube-only) and an audio version.
- **Meaning:** `audio position = video position + offset`. In the example, the video has 17.2 seconds at the start that the audio doesn't, so 1:00:00 in the video is 59:42.8 in the audio.
- **`checked`:** `true` when the archiver compared the two versions and found the offset. `false` when it couldn't or wasn't sure, in which case the offset is 0. Since v0.15 YouTube-only videos can be checked too, through TubeArchivist's copy.
- **`null`** only when the item has just one version, and on single posts (`/api/posts`).
- **Apps** keep a carried-over position between 0 and the other version's `duration`.

**`progress` (v0.10):** the same object `GET /api/progress/{id}` returns for the item's `id`, so `position` is in the main post's timeline (the video's when there is one), or `null` when the item was never played. On items in `/api/shows/{showId}/items`, `/api/items` and `/api/latest`, and on the full item. Since v0.17 single posts have their own (see Post).

### Item (full)

The list fields, plus:

```json
{"body_html": "<p>...</p>", "body_text": "...", "original_url": "https://jrwishow.com/supporters/videos/...",
 "tags": ["RIPTIDE"], "access": "tiers",
 "images": [{"url": "/files/posts/290/images/01.webp"}],
 "attachments": [{"name": "Zombie Character Sheets.pdf", "url": "/files/posts/299/attachments/Zombie%20Character%20Sheets.pdf", "size": 1234567}],
 "links": [{"text": "Episode transcription here.", "url": "https://docs.google.com/..."}],
 "documents": [{"name": "Riptide 135 - Blue Jay [TRANSCRIPT] [1B_ZJmqV].pdf", "url": "/files/google-docs/...", "folder": null}],
 "embeds": [{"kind": "youtube", "url": "https://www.youtube.com/watch?v=CzZ13VPQOcw"}],
 "versions": [{"post_id": 300, "version": "video", "main": true, "title": "Through the Fire | Riptide #136",
               "url": "https://...", "date": "2026-11-07T00:00:00+00:00", "published_at": null,
               "like_count": 469, "comment_count": 12,
               "removed_from_site": null},
              {"post_id": 298, "version": "audio", "main": false, "title": "Through the Fire | Riptide #136 (AUDIO ONLY)",
               "url": "https://...", "date": "2026-11-07T00:00:00+00:00", "published_at": "2026-11-07T17:30:00+00:00",
               "like_count": 10, "comment_count": 1,
               "removed_from_site": null}],
 "problems": []}
```

- **`body_html`:** cleaned of scripts, with images pointing at the archived copies.
- **`attachments`, `documents` and `images`:** collected from every version of the item.
- **`documents`:** linked Google Docs, saved as PDFs, and since 0.5.0 files shared from Google Drive, under the name Drive gives them. Since v0.19 also the files in a linked Drive folder, with `folder` saying where in it each is; `null` for files linked on their own.
- **`versions` (fields beyond `post_id`, `title` and `url` since v0.7):** every post of the item, main post first, each with its own counts. `version` is `video` (members-only video), `audio`, `youtube`, or `null` for a post without either. `removed_from_site` (v0.15): when the archiver noticed the site no longer has that post, or `null`. `published_at` (v0.19): that post's own time from the podcast feed, or `null`.

### Post (v0.7)

A single post, never merged with its other versions. It has the same fields as an item, list or full, but only from this one post: its own `body_html`, `like_count`, `comment_count`, `tags`, `tabs`, `places`, files, and `video` or `audio` only if this post has them. Plus:

```json
{"id": 298, "version": "audio", "item_id": 300, "paired": true,
 "removed_from_site": null, "handed_over": null,
 "progress": {"post_id": 298, "position": 1217.3, "duration": 11695, "finished": false,
              "updated_at": "2026-11-21T00:12:00+00:00"}}
```

- **`version`:** which version of its episode this post is: `video`, `audio`, `youtube`, or `null`.
- **`item_id`:** the item it's grouped into. The same as `id` for a main post or a post on its own.
- **`paired`:** `true` when the item has other versions.
- **`removed_from_site` (v0.15):** when the archiver noticed that the site's feed no longer shows the post, such as a members-only episode taken down once its YouTube version is up, or `null`. The archive keeps the post.
- **`handed_over` (v0.15):** for a members-only post whose video was deleted because TubeArchivist has it: `{"at": "...", "youtube_id": "...", "youtube_url": "...", "post_id": 286882}`, where `post_id` is the post with the YouTube version. Its `video` is then `null`. Otherwise `null`.
- **`progress` (v0.17):** on a post with a video or audio, and on a handed-over one: the same object `GET /api/progress/{postId}` gives for the post's own `id`, so `position` is in this post's timeline, or `null` when the episode was never played. The archive keeps one record per episode (decisions 8 and 9), so every version shows the same moment, each in its own timeline. `null` on posts without either. In `/api/posts`, `/api/posts/{postId}` and `/api/feed`.
- **`transcript` (v0.23):** as on items: whether the item this post is in has a transcript.
- **`rolled` and `covers` (v0.36):** as on items, for the item this post is in.

### File (v0.15)

```json
{"name": "Zombie Character Sheets.pdf", "role": "attachment", "type": "pdf", "mime": "application/pdf",
 "size": 1234567, "url": "/files/posts/299/attachments/Zombie%20Character%20Sheets.pdf",
 "path": "posts/299/attachments/Zombie Character Sheets.pdf", "post_id": 299, "source": null, "saved": true,
 "preview": "/api/preview/posts/299/attachments/Zombie%20Character%20Sheets.pdf", "folder": null}
```

- **`role`:** where the file comes from: `video`, `audio`, `document` (a linked Google Doc or Drive file), `attachment`, `image` (a picture in the post), `thumbnail`, or `link` (a Google link that couldn't be saved: not shared with everyone who has the link, say).
- **`type`:** how to show it: `image`, `audio`, `video`, `pdf`, `table`, `document`, `text`, `archive`, `youtube`, `link` or `other`. Worked out from the name, and for a file without a usable name (Drive files saved as `.bin`) from what's in it.
- **`url`:** the file's address, or `null` when it isn't saved (`youtube`, `link`). For the video and audio it's `/api/video/{postId}` and `/api/audio/{postId}`.
- **`path`:** the file's path under `/files/`, for `/api/preview/<path>`, or `null` for the video and for what isn't saved.
- **`source`:** the address it was saved from: the Google Docs or Drive link for a document, the site's address for a picture, the YouTube address for `youtube`, the link for `link`. Otherwise `null`.
- **`folder` (v0.19):** for a file from a shared Drive folder the post links to, where it is in that folder, starting with the folder's own name (`"Campaign Maps/Old maps"`); otherwise `null`.
- **`saved`:** `false` for `youtube` and `link` entries, which aren't files in the archive.
- **`preview`:** the Preview address, for `pdf`, `table`, `document`, `text` and `archive`; `null` for the rest.
- **Extra fields:** `duration` on the video and audio, `youtube_id` on `youtube` entries.

### Preview (v0.15)

`GET /api/preview/<path>` always gives `name`, `type`, `mime`, `size` and `url`, plus by `type`:

```json
{"type": "pdf", "pages": 12, "page_url": "/api/preview/google-docs/Riptide%20135.pdf?page={n}"}
{"type": "table", "sheets": [{"name": "Party", "rows": [["Name", "Class"], ["Ferin", "Rogue"]], "truncated": false}]}
{"type": "document", "blocks": [{"kind": "heading", "level": 1, "text": "Session notes"},
                                {"kind": "paragraph", "text": "..."}, {"kind": "item", "text": "..."},
                                {"kind": "row", "cells": ["...", "..."]}]}
{"type": "text", "text": "...", "format": "subtitles", "truncated": false}
{"type": "archive", "entries": [{"name": "maps/harbour.png", "size": 1234, "folder": false}], "truncated": false}
```

- **`pdf`:** `page_url` with `{n}` replaced by a page number (from 1) gives that page as a PNG 1400 pixels wide. `page_url` is `null` when the pages can't be counted; show the PDF itself then.
- **`table`:** every sheet, cells as text, up to 500 rows and 60 columns; `truncated` when there's more.
- **`document`:** `.docx` and `.pptx`. Each slide of a `.pptx` starts with a heading "Slide N".
- **`text`:** up to 400,000 characters; `format` is `plain`, `markdown`, `subtitles`, `json` or `html` (shown as text, never as a page).
- **`note`:** on a `table`, `document` or `archive` that can't be read, or is too big to show; the file can still be downloaded.
- Other types give only the common fields.

### Comment

```json
{"id": "286486:1016036", "post_id": 286486,
 "author": {"id": "1234567", "name": "jazzyferin", "avatar": "/files/avatars/b4a56f4a9840a6bb.webp",
            "badges": [{"name": "4-month member", "icon": "🔥", "image": null},
                       {"name": "JRWiener", "icon": null, "image": "/files/badges/0c1d2e3f4a5b6c7d.webp"}],
            "color": "rgb(247, 221, 210)"},
 "date": "2026-11-07T00:00:00+00:00", "date_text": "13d",
 "body_html": "<p>for anyone not reading the description: ...</p>", "body_text": "for anyone not reading ...",
 "like_count": 327, "pinned": true, "link": "https://jrwishow.com/supporters/videos/...?cid=comment_...",
 "replies": [ /* comments */ ]}
```

- **Dates:** the site only shows how long ago a comment was posted ("13d"), so `date` is counted back from when that page was downloaded. The site shows older comments more roughly ("5mo"), so when a later download is rougher, the earlier, more exact `date` is kept. `date_text` is what the site showed for the `date` that's kept.
- **`pinned` (v0.4):** pinned comments come first, as on the site.
- **`link` (v0.4):** the comment's own address on the site, or `null`.
- **`author.id` (v0.18):** the member's ID on the site, as text: the same on all their comments and replies, on every post, even after they change their name, so apps can tell members apart and group a member's comments. It's read from the comment's Report form, so it's `null` on the user's own comments, which the site doesn't let them report. Comments saved before 0.9.8 get it when the saved pages are re-read, which 0.9.8 does by itself after the update, before its first check.
- **`author.avatar`:** `null` for members without a profile picture. The site shows their initial instead, and apps can do the same.
- **`author.badges` (v0.5):** the badges next to the name, in the site's order: the membership tier (an image, with the tier name as `name`), months as a member (an emoji `icon` and text) and `Verified` on verified accounts. Any of `name`, `icon` and `image` can be `null`. An empty list when there are none.
- **`author.color` (v0.8):** the CSS colour the site shows the name in, which follows the member's tier, such as `rgb(247, 221, 210)`, or `null`.
- **Fields that can be missing:** `date` and `like_count` are `null` when the site didn't show them.
- **Which comments:** every comment and reply, fetched from the site's comments endpoint with paging. For an item, they come from every version, starting with the main post's, newest first; `/api/posts/{postId}/comments` gives one post's only.
- **`post_id` (v0.7):** the post the comment was made on, so apps can show which version it belongs to.

### Event

```json
{"id": 1412, "type": "new_item", "at": "2026-11-20T11:19:30+00:00", "post_id": 300, "title": "Through the Fire | Riptide #136", "message": ""}
```

- **`id` (v0.33):** rises with each event. `GET /api/events?after=<id>` gives the events after it, oldest first, up to 1,000 at a time, so a reader keeps the last `id` it saw and asks again with it until the answer is empty. `since` compares times kept to the second, so a reader that passes the last event's `at` can miss another made in the same second; `after` can't.
- **`type`:** one of `new_item`, `video_handed_over` (v0.15), `check_failed` or `login_failed`, and since v0.34 `files_changed`, `transcript_changed`, `job_waiting`, `job_claimed`, `job_released` and `job_timed`, and since v0.36 `rolled_changed`, and since v0.41 `youtube_changed`. Apps ignore types they don't know.
- **`data` (v0.34):** what the event carries beyond its post and message, on the types below; missing on the others.
- **`rolled_changed` (v0.36):** a Just Rolled With It item's episodes changed: `{"item_id": 297, "covers": [289, 300], "before": []}`. `post_id` is the Rolled item. Apps that keep the matches read `covers`, and the episodes in `before` and `covers` have a new `rolled`.
- **`youtube_changed` (v0.41):** the user picked which YouTube video an episode plays, gave the choice back to the archiver, or turned down one found in TubeArchivist: `{"item_id": 85285, "youtube_id": "jeDNMmjBnCA", "choice": "use"}` (`choice` `use`, `auto` or `reject`). `post_id` is the item. Apps holding the item load it again for its new `video`.
- **`new_item`:** sent once per item, when it has finished archiving.
- **`video_handed_over` (v0.15):** an item's archived video was deleted because TubeArchivist has it (decision 15). `post_id` is the item's `id`; `message` names the YouTube ID. Apps holding that item can load it again.
- **`files_changed` (v0.34):** files the archiver created, changed or deleted in Jellyfin's folder, gathered while a check, a re-read or a hand-over ran: `{"all": false, "count": 2, "paths": [{"path": "Riptide/Season 01/Riptide - S01E136 - Through the Fire [jrwi-300].mp4", "change": "created"}, {"path": "Riptide", "change": "modified"}]}`. `path` is relative to Jellyfin's folder (the archiver's `/jrwi/videos`); a folder stands for its show's `tvshow.nfo` and art. `change` is `created`, `modified` (a video's `.nfo` was rewritten, or it was moved away and back) or `deleted`. Past 500 paths, `all` is `true` and `paths` empty: the whole folder changed. `post_id` is `null`. The media coordinator maps the paths to Jellyfin's own mount and passes them to Jellyfin's `POST /Library/Media/Updated`; until it does, Jellyfin's own scan finds them.
- **`transcript_changed` (v0.34):** an episode's transcript lines changed, so an app that keeps them can fetch them again: `{"item_id": 300, "why": "timed", "aligned": true}`. `why` is `read` (read again, with `lines`), `timed` (a new timing in use) or `shift` (moved on its admin page, with `shift`).
- **Job events (v0.34),** for computers hearing episodes (Hearing on another computer, above), each with `item_id`:
  - **`job_waiting`:** an episode has come to wait to be heard and nobody has claimed it: newly read, its sound changed, or a claim let go of or run out. The first time the archiver looks, after an update, it only notes what waits, so `GET /api/transcripts/jobs` is still where a computer starts.
  - **`job_claimed`:** someone claimed it (`by`, `until`), the server's own hearing included (`by` `server`, `until` `null`). Renewing a claim makes no event.
  - **`job_released`:** a claim was let go of (`by`), or the server stopped hearing it without a timing.
  - **`job_timed`:** it was heard (`model`, `source` `server` or `pc`, and `replaced`, whether its timing is now in use).
