import httpx
from strands import tool


# Every tool here is a thin call to the bot's own internal API, scoped to exactly one
# guild's queue: never shell, file, or generic network access. guild_id is fixed by this
# factory (called once per session, from the original Discord interaction on the Node
# side) and is never an argument the model can set itself, so even a successful prompt
# injection can't redirect a tool call at another server's queue.
def make_tools(guild_id: str, bot_api_url: str):
    client = httpx.Client(base_url=f"{bot_api_url}/guilds/{guild_id}", timeout=30.0)

    @tool
    def search_youtube(query: str, max_results: int = 5) -> list[dict]:
        """Search YouTube for candidate tracks. Read-only, does not change the queue.
        For more than a handful of separate songs (e.g. building a radio-style pool),
        use search_youtube_batch instead; it's much faster.

        Args:
            query: What to search for, e.g. "Kanye West Ultralight Beam".
            max_results: How many candidates to return (max 10).

        Returns:
            A list of candidates, each with title, url, duration (seconds, often null;
            search results are song-first and don't always carry duration up front), and
            channel.
        """
        resp = client.post("/search", json={"query": query, "maxResults": max_results})
        resp.raise_for_status()
        return resp.json()["results"]

    @tool
    def search_youtube_batch(queries: list[str]) -> list[dict]:
        """Search YouTube for many songs at once, one round trip instead of one per
        song. Use this whenever you need more than ~5 distinct tracks (e.g. building a
        large radio-style pool), passing one specific song title per query (max 30).
        Read-only, does not change the queue.

        Args:
            queries: Specific song searches, e.g. ["Kanye West Stronger",
                "Kanye West Gold Digger", "Kanye West Flashing Lights"]. One real song
                per entry, not a broad topic; pick the actual songs yourself first.

        Returns:
            A list with one entry per query: {"query": ..., "matches": [...]}. A query
            with no good match returns an empty matches list; just skip it.
        """
        resp = client.post("/search/batch", json={"queries": queries}, timeout=60.0)
        resp.raise_for_status()
        return resp.json()["results"]

    @tool
    def get_queue() -> dict:
        """Get the full current state of this server's queue: the currently playing
        track, the upcoming queue in order, whether playback is paused, and the loop
        mode. Call this whenever you need to know what's actually happening before
        deciding what to do (e.g. don't blindly resume; check "paused" first).

        Returns:
            An object with "current" (track or null), "tracks" (upcoming, in order),
            "paused" (bool), and "loopMode" ("off", "track", or "queue").
        """
        resp = client.get("/queue")
        resp.raise_for_status()
        return resp.json()

    @tool
    def add_tracks(tracks: list[dict], position: str = "next") -> str:
        """Add one or more tracks to the queue. Use results from search_youtube; never
        invent a url. To replace the whole queue, call clear_queue first, then this.

        Important: clear_queue only empties what's queued behind the currently playing
        track. It does not stop that track. A plain "play X" already means the default,
        position="next" — it lines X up right after whatever's currently playing, it does
        not interrupt it. Only use position="now" when the user is explicit that playback
        should change immediately (e.g. "play X right now", "skip to X", "clear the queue
        and play X").

        Args:
            tracks: Tracks to enqueue, each with "url", "title", and optionally "duration".
            position: "next" (default) to play right after the current track finishes,
                "end" to add after everything currently queued, or "now" to skip whatever's
                currently playing and start these immediately.

        Returns:
            A short confirmation of how many tracks were added, and whether playback
            actually switched to them now. Trust this over your own assumption.
        """
        resp = client.post(
            "/queue/add",
            json={"tracks": tracks, "requestedBy": "assistant", "position": position},
        )
        resp.raise_for_status()
        data = resp.json()
        if data.get("startedNow"):
            return f"Added {data['added']} track(s), playback switched to them now."
        return f"Added {data['added']} track(s)."

    @tool
    def remove_tracks(indices: list[int]) -> str:
        """Remove specific tracks from the upcoming queue by position.

        Args:
            indices: Zero-based positions in the upcoming queue to remove (see get_queue).

        Returns:
            A short confirmation of what was removed.
        """
        resp = client.post("/queue/remove", json={"indices": indices})
        resp.raise_for_status()
        return f"Removed {len(resp.json()['removed'])} track(s)."

    @tool
    def move_track(from_index: int, to_index: int) -> str:
        """Reorder the upcoming queue by moving one track to a new position, e.g. to
        play something sooner or later without removing and re-adding it.

        Args:
            from_index: Zero-based current position of the track to move (see get_queue).
            to_index: Zero-based position to move it to (0 = play next).

        Returns:
            A short confirmation, or a note if from_index was out of range.
        """
        resp = client.post("/queue/move", json={"from": from_index, "to": to_index})
        if resp.status_code == 400:
            return "That position doesn't exist in the queue."
        resp.raise_for_status()
        return "Moved."

    @tool
    def clear_queue() -> str:
        """Remove everything from the upcoming queue. Does not stop the currently
        playing track or disconnect from voice.

        Returns:
            A short confirmation of how many tracks were cleared.
        """
        resp = client.post("/queue/clear")
        resp.raise_for_status()
        return f"Cleared {resp.json()['cleared']} track(s) from the queue."

    @tool
    def shuffle_queue() -> str:
        """Shuffle the order of the upcoming queue.

        Returns:
            A short confirmation.
        """
        client.post("/queue/shuffle").raise_for_status()
        return "Shuffled the queue."

    @tool
    def skip_current(count: int = 1) -> str:
        """Skip the currently playing track and move to the next one. Pass count > 1 to
        skip several at once (the current track plus the next count-1 queued ones are
        all skipped over), e.g. count=3 to jump past the next two upcoming tracks too.

        Args:
            count: How many tracks to skip past, including the current one. Default 1.

        Returns:
            A short confirmation, or a note if nothing was playing.
        """
        resp = client.post("/queue/skip", json={"count": count})
        if resp.status_code == 409:
            return "Nothing is currently playing."
        resp.raise_for_status()
        return "Skipped." if count <= 1 else f"Skipped {count} tracks."

    @tool
    def pause_playback() -> str:
        """Pause the currently playing track.

        Returns:
            A short confirmation, or a note if nothing was playing.
        """
        resp = client.post("/queue/pause")
        if resp.status_code == 409:
            return "Nothing is currently playing."
        resp.raise_for_status()
        return "Paused."

    @tool
    def resume_playback() -> str:
        """Resume a paused track.

        Returns:
            A short confirmation, or a note if nothing was playing.
        """
        resp = client.post("/queue/resume")
        if resp.status_code == 409:
            return "Nothing is currently playing."
        resp.raise_for_status()
        return "Resumed."

    @tool
    def add_radio_artist(name: str) -> str:
        """Add an artist to this server's saved radio rotation. Takes effect immediately
        if radio mode is currently on; the live queue gets topped up with their songs
        without interrupting what's playing. If radio mode is off, this just saves the
        artist for the next time someone runs /radio on. This does not start radio itself
        or touch voice; you have no tool for that, tell the user to run /radio on.

        Args:
            name: Artist name, e.g. "Kanye West".

        Returns:
            A short confirmation.
        """
        resp = client.post("/radio/artists", json={"artist": name})
        resp.raise_for_status()
        return f"Added {name!r} to the radio rotation."

    @tool
    def remove_radio_artist(name: str) -> str:
        """Remove an artist from this server's saved radio rotation. Takes effect
        immediately if radio mode is currently on; their not-yet-played songs are pulled
        from the live queue (whatever's currently playing finishes normally).

        Args:
            name: Artist name to remove, matched case-insensitively.

        Returns:
            A short confirmation.
        """
        resp = client.post("/radio/artists/remove", json={"artist": name})
        resp.raise_for_status()
        return f"Removed {name!r} from the radio rotation."

    @tool
    def list_radio_artists() -> list[str]:
        """List the artists currently in this server's saved radio rotation.

        Returns:
            The artist names, in the order they were added.
        """
        resp = client.get("/radio/artists")
        resp.raise_for_status()
        return resp.json()["artists"]

    @tool
    def set_loop_mode(mode: str) -> str:
        """Set the loop mode for the queue.

        Args:
            mode: One of "off", "track" (repeat the current track), or "queue" (repeat
                the whole queue once it finishes).

        Returns:
            A short confirmation.
        """
        resp = client.post("/queue/loop", json={"mode": mode})
        resp.raise_for_status()
        return f"Loop mode set to {mode}."

    tools = [
        search_youtube,
        search_youtube_batch,
        get_queue,
        add_tracks,
        remove_tracks,
        move_track,
        clear_queue,
        shuffle_queue,
        skip_current,
        pause_playback,
        resume_playback,
        set_loop_mode,
        add_radio_artist,
        remove_radio_artist,
        list_radio_artists,
    ]
    return tools, client
