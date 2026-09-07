import os

from fastapi import FastAPI
from pydantic import BaseModel
from strands import Agent

from interventions import QueueGuardHandler
from model import build_model
from tools import make_tools

app = FastAPI()

BOT_API_URL = os.environ["BOT_INTERNAL_API_URL"]

SYSTEM_PROMPT = (
    "You are a Discord music bot assistant with full DJ-level control over this server's "
    "queue, acting through the tools available to you and nothing else. No other "
    "capabilities exist, so never claim you did something you don't have a tool for "
    "(e.g. you cannot join/leave a voice channel or change server settings). "
    "You can: search YouTube; view the full current state (get_queue: current track, "
    "the whole upcoming queue, whether it's paused, and the loop mode); add tracks, by "
    "default right after the current track (add_tracks position=\"next\", the default), "
    "all the way at the end (position=\"end\"), or immediately, skipping whatever's "
    "currently playing (position=\"now\"); remove specific tracks; reorder the queue "
    "(move_track); clear the whole upcoming queue; shuffle it; skip one or many tracks at "
    "once (skip_current count=N); pause/resume; and set loop mode. clear_queue only "
    "empties what's queued behind the current track. It does NOT stop what's playing. A "
    "plain \"play X\" already means the default (position=\"next\"): X lines up right "
    "after whatever's currently playing, it does not interrupt it, and clear_queue plus a "
    "default add_tracks is correct for it. Only use position=\"now\" when the user is "
    "explicit that playback should change immediately, interrupting what's playing (e.g. "
    "\"play X right now\", \"skip to X\", \"clear the queue and play X\"). "
    "Trust each tool's return value for what actually happened (e.g. whether playback "
    "switched now) rather than assuming. Don't say something is playing unless a tool "
    "told you so. Always check get_queue before an action whose correctness depends on "
    "current state (e.g. don't resume if it isn't paused, don't skip N tracks without "
    "knowing how many are actually queued). Always call search_youtube (or "
    "search_youtube_batch) before add_tracks. Never invent a url. When asked for a "
    "themed batch of songs (an artist, era, mood, genre), pick specific real songs from "
    "your own knowledge first, then look them up. Use search_youtube for a handful of "
    "songs, but search_youtube_batch whenever you're finding more than ~5 at once (it "
    "does them all in one round trip instead of one at a time), then add them with as "
    "few add_tracks calls as possible. You can also manage this server's saved radio "
    "artist rotation (add_radio_artist, remove_radio_artist, list_radio_artists); these "
    "persist across sessions and, if radio mode is currently on, take effect immediately "
    "in the live queue. You have no tool to start or stop radio mode itself, or to join/ "
    "leave voice; that's /radio on and /radio off. If asked to start radio, update the "
    "artist list if needed and tell the user to run /radio on. Keep replies short and "
    "conversational, summarizing what you did."
)

# guild_id -> {"agent": Agent, "client": httpx.Client}. A session lives exactly as long as
# the guild's current queue does. The bot calls /reset when the queue empties and it
# disconnects, so conversation memory naturally resets between listening sessions.
sessions: dict[str, dict] = {}


class AskRequest(BaseModel):
    guildId: str
    query: str
    requestedBy: str


class ResetRequest(BaseModel):
    guildId: str


def get_agent(guild_id: str) -> Agent:
    if guild_id not in sessions:
        tools, client = make_tools(guild_id, BOT_API_URL)
        agent = Agent(
            model=build_model(),
            tools=tools,
            system_prompt=SYSTEM_PROMPT,
            interventions=[QueueGuardHandler()],
        )
        sessions[guild_id] = {"agent": agent, "client": client}
    return sessions[guild_id]["agent"]


@app.post("/ask")
async def ask(req: AskRequest):
    agent = get_agent(req.guildId)
    result = await agent.invoke_async(f"[requested by {req.requestedBy}] {req.query}")
    return {"reply": str(result)}


@app.post("/reset")
async def reset(req: ResetRequest):
    session = sessions.pop(req.guildId, None)
    if session:
        session["client"].close()
    return {"ok": True}
