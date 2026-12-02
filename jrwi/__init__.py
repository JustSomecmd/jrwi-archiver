"""JRWI archiver: keeps a private copy of the Just Roll With It members area."""

VERSION = "0.15.0"
NAME = "jrwi-archiver"
# The version of the API contract (docs/api.md) this archiver follows, and its optional parts by name, for /api/ping
CONTRACT = "0.33"
FEATURES = ["post_progress", "tags", "continue", "stop", "feed", "stats", "reparse", "podcast", "watched", "transcript",
            "transcript_jobs", "transcript_claims", "transcript_program",
            # v0.33, for the media coordinator (its plan's phase 0)
            "event_ids", "save_device", "youtube_progress", "next", "show_counts", "coordinator_token"]
