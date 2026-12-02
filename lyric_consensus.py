"""Select one coherent timeline for the recording, preserving its word timing."""
from dataclasses import dataclass
from difflib import SequenceMatcher
import math
import re
from statistics import median
import unicodedata


def words(text):
    normalized = unicodedata.normalize("NFKD", text.casefold())
    normalized = "".join(c for c in normalized if not unicodedata.combining(c))
    return tuple(re.findall(r"[^\W_]+", normalized))


VERSION = re.compile(r"\b(remix(?:es)?|mix|edit|live|en vivo|en directo|sped up|slowed|acoustic|"
                     r"acustic[oa]|remaster(?:ed|izad[oa])?|version|radio cut|extended|rework|"
                     r"mashup|bootleg|nightcore|instrumental|karaoke|demo)\b")


def recording_match(track, result):
    """LRCLIB's fuzzy search must match the recording, including remix labels."""
    title, album = words(track.get("name", "")), words(track.get("album", ""))
    artist = words(track.get("primary_artist") or track.get("artist", "").split(",")[0])
    expected_artists = {candidate for candidate in (artist, words(track.get("artist", ""))) if candidate}
    try:
        actual_title = words(result.get("trackName") or result.get("name") or "")
        actual_artist = words(result.get("artistName") or "")
        actual_album = words(result.get("albumName") or "")
        length = float(result.get("duration"))
    except (AttributeError, ValueError, TypeError):
        return None
    duration = track.get("duration_ms", 0) / 1000
    if not title or actual_title != title or actual_artist not in expected_artists:
        return None
    if not duration or not math.isfinite(length) or abs(length - duration) > 2.5:
        return None
    # Some releases keep the original title and name the version in the album.
    if album != actual_album and any(VERSION.search(" ".join(value)) for value in (album, actual_album)):
        return None
    return (actual_album != album, abs(length - duration))


@dataclass
class Candidate:
    name: str
    origin: str
    lines: list
    timed: bool = True


def valid_timeline(lines, duration):
    if not lines or len(lines) > 600:
        return False
    times = [line.get("t") for line in lines]
    if any(not isinstance(t, (int, float)) or not math.isfinite(t) or t < 0 for t in times):
        return False
    if times != sorted(times) or (duration and times[-1] > duration + 1):
        return False
    return len(times) == 1 or times[0] < times[-1]


def alignment(left, right):
    def tokens_and_starts(candidate):
        tokens, starts = [], {}
        for line in candidate.lines:
            parts = words(line["text"])
            if parts:
                starts[len(tokens)] = line.get("t")
                tokens.extend(parts)
        return tokens, starts

    a, a_starts = tokens_and_starts(left)
    b, b_starts = tokens_and_starts(right)
    if not a or not b or max(len(a), len(b)) > 4000:
        return 0, []
    blocks = SequenceMatcher(None, a, b, autojunk=False).get_matching_blocks()
    ratio = 2 * sum(block.size for block in blocks) / (len(a) + len(b))
    # A catalog may wrap the same lyric differently. Compare clocks only at
    # shared line starts with at least two consecutive matching words.
    anchors = [(a_starts[i + k], b_starts[j + k]) for i, j, size in blocks
               for k in range(size - 1) if i + k in a_starts and j + k in b_starts]
    return ratio, anchors


def agrees(left, right):
    ratio, anchors = alignment(left, right)
    if ratio < .72 or len(anchors) < max(3, .35 * min(len(left.lines), len(right.lines))):
        return False
    span = max(left.lines[-1]["t"] - left.lines[0]["t"], right.lines[-1]["t"] - right.lines[0]["t"])
    if min(anchors[-1][i] - anchors[0][i] for i in (0, 1)) < .65 * span:
        return False
    gaps = [abs(a - b) for a, b in anchors]
    return median(gaps) <= .5 and sum(gap <= .85 for gap in gaps) >= .85 * len(gaps)


def select_timeline(candidates, duration):
    timed = [c for c in candidates if c.timed and valid_timeline(c.lines, duration)]
    if not timed:
        return [], "Sin letra sincronizada para esta versión"
    local = next((candidate for candidate in timed if candidate.origin == "local"), None)
    if local:
        return local.lines, local.name
    plain = [c for c in candidates if not c.timed and 0 < len(c.lines) <= 600]
    ranks = []
    # Providers can serve the same upstream catalog. Each origin gets one vote.
    for index, candidate in enumerate(timed):
        origins = {candidate.origin}
        for peer in timed:
            if peer.origin not in origins and agrees(candidate, peer):
                origins.add(peer.origin)
        text_matches = sum(alignment(candidate, peer)[0] >= .72 for peer in plain)
        word_fraction = sum(bool(line.get("words")) for line in candidate.lines) / len(candidate.lines)
        count = len(origins)
        ranks.append((count, word_fraction, text_matches, -index) if count > 1 else (count, 0, 0, -index))
    # Word timing breaks a tie between corroborated timelines. Without timed
    # agreement, prefer the providers identified by track ID over a fuzzy match.
    index = max(range(len(timed)), key=ranks.__getitem__)
    winner = timed[index]
    count = ranks[index][0]
    label = winner.name + (f" · {count} fuentes coinciden" if count > 1 else " · 1 fuente de tiempos")
    return winner.lines, label
