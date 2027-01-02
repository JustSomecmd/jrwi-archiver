"""JRWI archiver: keeps a private copy of the Just Roll With It members area."""

VERSION = "0.27.2"
NAME = "jrwi-archiver"
# The version of the API contract (docs/api.md) this archiver follows, and its optional parts by name, for /api/ping
CONTRACT = "0.44"
FEATURES = ["post_progress", "tags", "continue", "stop", "feed", "stats", "reparse", "podcast", "watched", "transcript",
            "transcript_jobs", "transcript_claims", "transcript_program",
            # v0.33, for the media coordinator (its plan's phase 0)
            "event_ids", "save_device", "youtube_progress", "next", "show_counts", "coordinator_token",
            # v0.34, the coordinator's phase 1
            "stream", "ta_seen", "job_events", "transcript_events", "files_changed",
            # v0.35, the coordinator's phase 3
            "progress_since", "rolled", "audio_image", "up_next", "site_look", "pinned_first", "youtube_choice",
            "transcript_parts", "feed_art", "search_text"]
