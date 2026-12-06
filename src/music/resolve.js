const { runYtDlpJson, runYtDlpJsonLines } = require('./ytdlp');
const { mapWithConcurrency } = require('./concurrency');
const { getDetails } = require('spotify-url-info')(fetch);

const SPOTIFY_RESOLVE_CONCURRENCY = 4;

function normalizeInput(input) {
  const trimmed = input.trim();
  if (/^https?:\/\//i.test(trimmed)) return trimmed;
  if (/^(www\.)?(youtube\.com|youtu\.be|m\.youtube\.com)\//i.test(trimmed)) {
    return `https://${trimmed}`;
  }
  return null;
}

function isPlaylistUrl(url) {
  try {
    const parsed = new URL(url);
    return parsed.pathname === '/playlist' && parsed.searchParams.has('list');
  } catch {
    return false;
  }
}

function isSpotifyUrl(url) {
  try {
    // Not spotify.link: those are Branch.io smart links, and spotify-uri can't parse them
    // (throws rather than failing cleanly). Real share links are open.spotify.com regardless.
    return new URL(url).hostname === 'open.spotify.com';
  } catch {
    return false;
  }
}

// Spotify has no third-party audio API, so a link resolves to its metadata (public embed
// page, no key needed) and plays the closest YouTube match. Uses plain search rather than
// searchYoutube's YTM-first path since only plain results carry duration to match against.
async function resolveSpotifyTrack({ artist, name, duration }) {
  const entries = await runYtDlpJsonLines(['--flat-playlist', `ytsearch5:${artist} ${name}`]);
  const candidates = mapFlatEntries(entries);
  if (candidates.length === 0) return null;
  if (duration == null) return candidates[0];
  const targetSeconds = duration / 1000;
  return candidates.reduce((best, c) =>
    Math.abs((c.duration ?? Infinity) - targetSeconds) < Math.abs((best.duration ?? Infinity) - targetSeconds)
      ? c
      : best,
  );
}

async function resolveSpotifyUrl(url) {
  const { preview, tracks } = await getDetails(url);

  if (tracks.length === 1) {
    const [t] = tracks;
    const match = await resolveSpotifyTrack(t);
    if (!match) throw new Error(`Couldn't find "${t.name}" on YouTube.`);
    const { track, streamInfo } = await extractTrack(match.url);
    return { type: 'track', track, streamInfo };
  }

  const resolved = await mapWithConcurrency(tracks, SPOTIFY_RESOLVE_CONCURRENCY, (t) =>
    resolveSpotifyTrack(t).catch((err) => {
      console.error(`[spotify] couldn't resolve "${t.name}":`, err.message);
      return null;
    }),
  );
  const found = resolved.filter(Boolean);
  if (found.length === 0) throw new Error("Couldn't find any of those tracks on YouTube.");
  return { type: 'playlist', title: preview.title, tracks: found };
}

function toTrack(info) {
  return {
    title: info.title || 'Unknown title',
    url: info.webpage_url || info.original_url || info.url,
    duration: info.duration ?? null,
  };
}

function toStreamInfo(info) {
  return { url: info.url, acodec: info.acodec, ext: info.ext, duration: info.duration ?? null };
}

// One extraction serves both the reply-embed metadata and the playable stream, so a
// single track isn't extracted twice.
async function extractTrack(url) {
  const info = await runYtDlpJson(['--no-playlist', '-f', 'bestaudio[acodec=opus]/bestaudio', url]);
  return { track: toTrack(info), streamInfo: toStreamInfo(info) };
}

// A plain video URL that also carries a `list=` param (played from within a playlist) is
// resolved with --no-playlist so /play always means "this one track" unless the link is a
// playlist URL itself (youtube.com/playlist?list=...).
async function resolveInput(input) {
  const url = normalizeInput(input);

  if (url && isSpotifyUrl(url)) return resolveSpotifyUrl(url);

  if (url && isPlaylistUrl(url)) {
    const entries = await runYtDlpJsonLines(['--flat-playlist', url]);
    const tracks = entries
      .filter((entry) => entry && entry.id)
      .map((entry) => ({
        title: entry.title || entry.id,
        url: `https://www.youtube.com/watch?v=${entry.id}`,
        duration: entry.duration ?? null,
      }));
    if (tracks.length === 0) throw new Error('Playlist is empty or unavailable.');
    return { type: 'playlist', title: entries[0]?.playlist_title, tracks };
  }

  // A direct video link always plays exactly what was linked: a full extraction of it,
  // no search involved. Free-text queries go through searchYoutube (song-first, see
  // below) instead of a plain ytsearch1, so "/play mettaton" lands on the actual song
  // rather than, say, a full boss-fight recording that happens to feature it.
  if (url) {
    const { track, streamInfo } = await extractTrack(url);
    return { type: 'track', track, streamInfo };
  }

  const [top] = await searchYoutube(input.trim(), 1);
  if (!top) throw new Error('No results found.');
  const { track, streamInfo } = await extractTrack(top.url);
  return { type: 'track', track, streamInfo };
}

// Resolves a track's playable stream just-in-time (current track, plus one prefetched
// ahead, see GuildQueue). Also backfills duration: YouTube Music's flat search results
// (see searchYoutube) don't carry it.
async function getStreamInfo(track) {
  return (await extractTrack(track.url)).streamInfo;
}

function mapFlatEntries(entries) {
  return entries
    .filter((entry) => entry && entry.id)
    .map((entry) => ({
      title: entry.title || entry.id,
      url: `https://www.youtube.com/watch?v=${entry.id}`,
      duration: entry.duration ?? null,
      channel: entry.channel || entry.uploader || null,
    }));
}

// music.youtube.com/search's `sp` param restricts results to one catalog section. These
// two values come from yt-dlp's YoutubeMusicSearchURLIE (its _SECTIONS map), not
// documented anywhere user-facing, just how that search page's own filter chips encode
// their state.
const YTM_SECTION_PARAM = {
  songs: 'EgWKAQIIAWoKEAoQAxAEEAkQBQ%3D%3D', // canonical entries, usually the audio-only official upload
  videos: 'EgWKAQIQAWoKEAoQAxAEEAkQBQ%3D%3D', // official music videos, still music, just no audio-only upload
};

// A bracketed group counts as an edit marker if it's made up entirely of these words in
// any combination ("Clean Edit", "Radio Edit Version", ...) -- bracket-gated so a bare
// title like Taylor Swift's "Clean" isn't mistaken for one.
const EDIT_MARKER_WORDS_RE = /^(?:clean|radio|censored|edit(?:ed)?|version)(?:[\s-]+(?:clean|radio|censored|edit(?:ed)?|version))*$/i;

function isEditedVersion(title) {
  const groups = title.match(/[([]([^)\]]+)[)\]]/g) || [];
  return groups.some((g) => EDIT_MARKER_WORDS_RE.test(g.slice(1, -1).trim()));
}

// Drops edited/clean uploads in favor of the original when both are in the results,
// without excluding them outright when that's all there is.
function preferOriginal(results) {
  const original = results.filter((r) => !isEditedVersion(r.title));
  return original.length > 0 ? original : results;
}

async function ytMusicSearch(query, maxResults, section) {
  const url = `https://music.youtube.com/search?q=${encodeURIComponent(query)}&sp=${YTM_SECTION_PARAM[section]}`;
  const fetchCount = Math.max(maxResults, 5); // headroom so there's something to prefer among
  const entries = await runYtDlpJsonLines(['--flat-playlist', '--playlist-end', String(fetchCount), url]);
  return preferOriginal(mapFlatEntries(entries)).slice(0, maxResults);
}

// Read-only multi-result search, used by /play, /radio's per-artist pool building, and the
// /ask agent's search tools. Prefers actual songs over incidental video content (a full
// boss-fight recording that happens to feature a song, a let's-play, a vlog) by searching
// YouTube Music's own catalog first, "Songs" section before "Videos". This isn't a
// heuristic filter applied after the fact; YouTube Music's index simply doesn't contain
// non-music video in the first place. Falls back to a regular YouTube search only if
// neither YTM section has anything, so a track genuinely outside Music's catalog (an
// obscure remix, ambience, etc.) still comes back instead of erroring out.
async function searchYoutube(query, maxResults = 5) {
  const capped = Math.max(1, Math.min(maxResults, 50));
  const trimmed = query.trim();

  for (const section of ['songs', 'videos']) {
    const results = await ytMusicSearch(trimmed, capped, section);
    if (results.length > 0) return results;
  }

  const fetchCount = Math.max(capped, 5);
  const entries = await runYtDlpJsonLines(['--flat-playlist', `ytsearch${fetchCount}:${trimmed}`]);
  return preferOriginal(mapFlatEntries(entries)).slice(0, capped);
}

module.exports = { resolveInput, getStreamInfo, searchYoutube };
