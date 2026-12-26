#!/usr/bin/env python3
"""Fetch a YouTube transcript, tidy it, and check an edited English version.

    yt_transcript.py fetch  <link | id | video, audio or caption file> [--out DIR]
    yt_transcript.py finish <source.md> <english.md> [--timestamps]
                            [--format md docx pdf]

``fetch`` writes a source file whose paragraphs carry markers such as
``[12|03:45]``. An editor (normally Claude) punctuates or translates each
paragraph and keeps the marker. ``finish`` uses the markers to prove that no
paragraph was lost, lists figures that changed, and writes the reading copy.

Exit codes: 0 done, 1 bad input or failed check, 3 YouTube unreachable or
refusing this connection, 4 the video has no captions.
"""

import argparse
import html
import json
import re
import sys
import unicodedata
from collections import Counter
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import documents
from speech import MEDIA

EXIT_BAD, EXIT_BLOCKED, EXIT_NO_CAPTIONS = 1, 3, 4


LANGUAGES = {
    "en": "English",
    "hi": "Hindi",
    "gu": "Gujarati",
    "mr": "Marathi",
    "pa": "Punjabi",
    "bn": "Bengali",
    "ta": "Tamil",
    "te": "Telugu",
    "kn": "Kannada",
    "ml": "Malayalam",
    "ur": "Urdu",
    "und": "not identified",
}


class ToolError(Exception):
    def __init__(self, message, code=EXIT_BAD):
        super().__init__(message)
        self.code = code


# --------------------------------------------------------------------- input


def video_id(source):
    """Return the 11-character video id in a link (or a bare id), else None."""
    source = source.strip().strip("<>").replace("\\", "")
    if re.fullmatch(r"[\w-]{11}", source):
        return source
    if "://" not in source:
        source = "https://" + source
    url = urlparse(source)
    host = (url.hostname or "").lower()
    parts = [p for p in url.path.split("/") if p]
    candidate = None
    if host == "youtu.be":
        candidate = parts[0] if parts else None
    elif re.fullmatch(r"(.+\.)?youtube(-nocookie)?\.com", host):
        if parts[:1] == ["watch"]:
            candidate = parse_qs(url.query).get("v", [None])[0]
        elif len(parts) > 1 and parts[0] in ("shorts", "live", "embed", "v"):
            candidate = parts[1]
    return candidate if candidate and re.fullmatch(r"[\w-]{11}", candidate) else None


def is_english(code):
    return (code or "").lower().split("-")[0] == "en"


def choose_track(tracks, wanted=None):
    """Pick from [{'code', 'auto'}]: the most reliable wording comes first.

    Human English captions, then English speech recognition, then human captions
    in the spoken language, then its speech recognition, then anything else.
    """
    if wanted:
        tracks = [t for t in tracks if t["code"].lower() == wanted.lower()]
        if not tracks:
            raise ToolError(f"No caption track '{wanted}' on this video.")
        return min(tracks, key=lambda t: t["auto"])
    spoken = {t["code"].split("-")[0] for t in tracks if t["auto"]}

    def rank(t):
        if is_english(t["code"]):
            return 1 if t["auto"] else 0
        if t["auto"]:
            return 3
        return 2 if t["code"].split("-")[0] in spoken else 4

    return min(tracks, key=rank)


def fetch_with_api(vid, wanted):
    from youtube_transcript_api import (
        NoTranscriptFound,
        TranscriptsDisabled,
        YouTubeTranscriptApi,
    )

    try:
        found = list(YouTubeTranscriptApi().list(vid))
    except (NoTranscriptFound, TranscriptsDisabled):
        raise ToolError("This video has no captions.", EXIT_NO_CAPTIONS)
    tracks = [
        {"code": t.language_code, "auto": t.is_generated, "handle": t} for t in found
    ]
    if not tracks:
        raise ToolError("This video has no captions.", EXIT_NO_CAPTIONS)
    track = choose_track(tracks, wanted)
    segments = [(s.start, s.duration, s.text) for s in track["handle"].fetch()]
    return track, tracks, segments, {}


class QuietLogger:
    """Failures are reported once, by fetch_video."""

    def debug(self, message):
        pass

    warning = error = debug


def fetch_with_ytdlp(vid, wanted):
    import yt_dlp

    options = {"quiet": True, "no_warnings": True, "skip_download": True}
    options["logger"] = QuietLogger()
    # Captions are needed, not the video, so missing media formats are no error.
    options["ignore_no_formats_error"] = True
    with yt_dlp.YoutubeDL(options) as ydl:
        info = ydl.extract_info(
            f"https://www.youtube.com/watch?v={vid}", download=False
        )
        tracks = [
            {"code": code, "auto": False, "handle": formats}
            for code, formats in (info.get("subtitles") or {}).items()
            if code != "live_chat"
        ]
        # automatic_captions also lists machine translations; those carry tlang.
        for code, formats in (info.get("automatic_captions") or {}).items():
            formats = [f for f in formats if "tlang=" not in f.get("url", "")]
            if formats:
                tracks.append(
                    {
                        "code": code.removesuffix("-orig"),
                        "auto": True,
                        "handle": formats,
                    }
                )
        if not tracks:
            raise ToolError("This video has no captions.", EXIT_NO_CAPTIONS)
        track = choose_track(tracks, wanted)
        link = next((f["url"] for f in track["handle"] if f.get("ext") == "json3"), "")
        if not link:
            raise ToolError("yt-dlp returned no readable caption format.")
        data = json.loads(ydl.urlopen(link).read())
    segments = []
    for event in data.get("events", []):
        text = "".join(s.get("utf8", "") for s in event.get("segs", []))
        if text.strip():
            segments.append(
                (event["tStartMs"] / 1000, event.get("dDurationMs", 0) / 1000, text)
            )
    return track, tracks, segments, {k: info.get(k) for k in ("title", "channel")}


def video_details(vid):
    try:
        import requests

        reply = requests.get(
            "https://www.youtube.com/oembed",
            params={"url": f"https://www.youtube.com/watch?v={vid}", "format": "json"},
            timeout=15,
        )
        reply.raise_for_status()
        data = reply.json()
        return {"title": data.get("title"), "channel": data.get("author_name")}
    except Exception:
        return {}


def fetch_video(vid, wanted):
    failures, verdicts = [], []
    for name, fetcher in (
        ("youtube-transcript-api", fetch_with_api),
        ("yt-dlp", fetch_with_ytdlp),
    ):
        try:
            track, tracks, segments, details = fetcher(vid, wanted)
            if not segments:
                raise ToolError("the caption track came back empty")
            return track, tracks, segments, details or video_details(vid)
        except ImportError as e:
            failures.append(f"{name}: not installed ({e.name})")
        except Exception as e:
            verdicts.append(getattr(e, "code", None) == EXIT_NO_CAPTIONS)
            lines = [ln.strip() for ln in str(e).splitlines() if ln.strip()]
            reason = " ".join(lines)[:250] or type(e).__name__
            if "/sorry/" in str(e):
                reason = "YouTube is asking this connection to prove it is not a robot"
            failures.append(f"{name}: {type(e).__name__}: {reason}")
    # A refused lookup can also look like a video without captions, so that is
    # reported only when every method that ran agrees.
    no_captions = bool(verdicts) and all(verdicts)
    raise ToolError(
        "Could not get the captions.\n  " + "\n  ".join(failures),
        EXIT_NO_CAPTIONS if no_captions else EXIT_BLOCKED,
    )


def seconds(stamp):
    total = 0.0
    for part in stamp.replace(",", ".").split(":"):
        total = total * 60 + float(part)
    return total


def parse_file(text):
    """Read SRT, WebVTT, or text copied from YouTube's transcript panel."""
    text = text.lstrip("\ufeff").replace("\r\n", "\n")
    clock = r"(?:\d+:)?\d{1,2}:\d{2}"
    cue = re.compile(rf"^\s*({clock}[.,]\d+)\s*-->\s*({clock}[.,]\d+)")
    segments = []
    if re.search(cue.pattern, text, re.M):
        previous = []
        for block in re.split(r"\n[ \t]*\n", text):
            lines = block.split("\n")
            at = next((i for i, ln in enumerate(lines) if cue.match(ln)), None)
            if at is None:
                continue
            start, end = map(seconds, cue.match(lines[at]).groups())
            body = [re.sub(r"<[^>]+>", "", ln).strip() for ln in lines[at + 1 :]]
            body = [ln for ln in body if ln]
            # Automatic captions scroll: a cue opens with the lines already shown.
            overlap = next(
                (
                    n
                    for n in range(min(len(previous), len(body)), 0, -1)
                    if previous[-n:] == body[:n]
                ),
                0,
            )
            # Two separate people can say the same line, so only YouTube-style
            # rolling WebVTT is collapsed.
            fresh = body[overlap:] if text.startswith("WEBVTT") else body
            if fresh:
                segments.append((start, end - start, " ".join(fresh)))
            previous = body or previous
        return segments
    start = None
    for line in text.split("\n"):
        line = line.strip()
        if re.match(r"^#+\s*Chapter \d+:", line):
            continue
        stamp = re.match(rf"^[\[(]?({clock})[\])]?(?=\s|$)\s*(.*)$", line)
        if stamp:
            start, line = seconds(stamp.group(1)), stamp.group(2)
        spoken_clock = r"(\d+ (hours?|minutes?|seconds?)(, )?)+"
        if line and not (start is not None and re.fullmatch(spoken_clock, line)):
            segments.append((start, 0, line))
    return segments


# ------------------------------------------------------------------ tidying

SOUND = re.compile(
    r"[\[(]\s*(?:music|applause|laughter|laughs?|cheering|संगीत|प्रशंसा|तालियां|हंसी)"
    r"(?:\s+(?:playing|music))?\s*[\])]",
    re.I,
)
FILLER = re.compile(r"(?<![\w-])(?:u+m+|u+h+|uhm|erm)(?![\w-])[,.…]*\s*", re.I)
# Only words that are never doubled on purpose ("had had" and "that that" are).
STUTTER = re.compile(
    r"\b(the|a|an|i|to|and|of|in|is|we|so|it|for|but)(?:,?\s+\1\b)+", re.I
)


def tidy(text, english):
    text = html.unescape(html.unescape(text))
    text = re.sub(r"[\u200b\u2060\ufeff]", "", text).replace("\u00a0", " ")
    text = re.sub(r"\[\s*__\s*\]", "[word masked by YouTube]", text)
    text = SOUND.sub(" ", text)
    text = re.sub(r"[♪♫]+", " ", text)
    text = re.sub(r"(?:^|\s)>>+\s*", " ", text)
    if english:
        text = FILLER.sub("", text)
        text = STUTTER.sub(r"\1", text)
    text = re.sub(r"\s+", " ", text)
    return re.sub(r" ([,.;:?!])(?=\s|$)", r"\1", text).strip()


def paragraphs(segments, english, target=90, limit=170):
    """Group caption fragments, breaking at sentence ends, pauses or speakers."""
    result, words, start, end = [], [], None, None

    def flush():
        nonlocal words
        text = tidy(" ".join(words), english)
        if text:
            result.append((start, text))
        words = []

    for at, duration, text in segments:
        if words:
            paused = at is not None and end is not None and at - end > 1.5
            closed = words[-1].endswith((".", "?", "!", "।"))
            new_speaker = text.lstrip().startswith((">>", "&gt;&gt;"))
            full = len(words) >= target and (closed or paused)
            if new_speaker or full or len(words) >= limit:
                flush()
        if not words:
            start = at
        words += text.split()
        end = None if at is None else at + duration
    flush()
    return result


def clock(at):
    at = int(at)
    h, m, s = at // 3600, at % 3600 // 60, at % 60
    return f"{h}:{m:02}:{s:02}" if h else f"{m:02}:{s:02}"


# ----------------------------------------------------------------- checking

MARKER = re.compile(r"^\[(\d+)(?:\|([\d:]+))?\][ \t]*", re.M)


def read_marked(text):
    """Split a marked file into (header, {number: (clock, text)}, order)."""
    hits = list(MARKER.finditer(text))
    header = text[: hits[0].start()] if hits else text
    items, order = {}, []
    for i, hit in enumerate(hits):
        stop = hits[i + 1].start() if i + 1 < len(hits) else len(text)
        number = int(hit.group(1))
        order.append(number)
        items[number] = (hit.group(2), text[hit.end() : stop].strip())
    return header, items, order


def figures(text):
    text = "".join(
        str(unicodedata.digit(c)) if c.isdigit() and not c.isascii() else c
        for c in unicodedata.normalize("NFKC", text)
    )
    found = re.findall(r"\d+(?:[.,]\d+)*", text)
    return Counter(f.replace(",", "") for f in found)


def compare(source, english, source_is_english):
    """Return (errors, warnings). Errors mean that text was lost or misplaced."""
    _, before, wanted = read_marked(source)
    _, after, order = read_marked(english)
    errors, warnings = [], []
    if not wanted:
        return ["The source file has no paragraph markers."], []
    missing = [n for n in wanted if not after.get(n, ("", ""))[1]]
    extra = [n for n in after if n not in before]
    if missing:
        errors.append(f"Paragraphs missing or empty: {missing}")
    if extra:
        errors.append(f"Paragraphs not in the source: {extra}")
    if not (missing or extra) and order != wanted:
        errors.append("Paragraphs are repeated or out of order.")
    for n in wanted:
        if n in missing:
            continue
        old, new = before[n][1], after[n][1]
        lost, added = figures(old) - figures(new), figures(new) - figures(old)
        if lost or added:
            warnings.append(
                f"[{n}] figures differ: source {sorted(lost.elements())}, "
                f"English {sorted(added.elements())}"
            )
        ratio = len(new.split()) / max(len(old.split()), 1)
        if len(old.split()) >= 20 and ratio < (0.75 if source_is_english else 0.5):
            warnings.append(f"[{n}] much shorter than the source ({ratio:.0%})")
        if any(
            c.isalpha()
            and unicodedata.name(c, "").startswith(
                (
                    "DEVANAGARI",
                    "GUJARATI",
                    "BENGALI",
                    "TAMIL",
                    "TELUGU",
                    "GURMUKHI",
                    "KANNADA",
                    "MALAYALAM",
                    "ARABIC",
                    "CJK",
                    "CYRILLIC",
                    "HANGUL",
                )
            )
            for c in new
        ):
            warnings.append(f"[{n}] still has text that is not in English script")
    return errors, warnings


# ----------------------------------------------------------------- commands


def listen(path, args):
    try:
        import speech

        return speech.transcribe(
            path,
            args.out / f"{path.stem}.speech.jsonl",
            args.lang,
            args.model,
            args.terms,
        )
    except ImportError as e:
        raise ToolError(f"{e.name} is missing: install requirements-speech.txt")
    except Exception as e:
        raise ToolError(f"Could not transcribe {path.name}: {type(e).__name__}: {e}")


def command_fetch(args):
    vid, tracks, details = None, [], {}
    path = Path(args.source).expanduser()
    # A link never names an existing file, so look for the file first.
    args.out.mkdir(parents=True, exist_ok=True)
    if path.is_file() and path.suffix.lower() in MEDIA:
        segments, code, total = listen(path, args)
        name, kind = path.stem, f"speech recognition of the recording ({args.model})"
        details = {"title": args.title}
        last = segments[-1][0] if segments else 0
        print(f"Recording:  {clock(total)} long, last speech at {clock(last)}")
    elif path.is_file():
        segments = parse_file(path.read_text(encoding="utf-8", errors="replace"))
        code, kind, name = args.lang, "supplied file", path.stem
        details = {"title": args.title}
        if args.link:
            vid = video_id(args.link)
            if not vid:
                raise ToolError(f"Not a YouTube video link: {args.link}")
        if not code:
            letters = [c for _, _, t in segments for c in t if c.isalpha()]
            latin = sum(c.isascii() for c in letters)
            # Romanised Hindi also looks Latin; SKILL.md tells the editor to judge.
            code = "en" if letters and latin / len(letters) > 0.9 else "und"
    else:
        vid = video_id(args.source)
        if not vid:
            raise ToolError(
                f"Not a YouTube video link or an existing file: {args.source}"
            )
        track, tracks, segments, details = fetch_video(vid, args.lang)
        code, name = track["code"], vid
        kind = "speech recognition" if track["auto"] else "uploaded by the channel"
    english = is_english(code)
    parts = paragraphs(segments, english)
    if not parts:
        raise ToolError("No speech found.")
    header = [f"# {details.get('title') or name}", ""]
    if details.get("channel"):
        header.append(f"- Channel: {details['channel']}")
    if vid:
        header.append(f"- Video: https://www.youtube.com/watch?v={vid}")
    header += [f"- Captions: {code}, {kind}", ""]
    body = [
        f"[{n}|{clock(at)}] {text}" if at is not None else f"[{n}] {text}"
        for n, (at, text) in enumerate(parts, 1)
    ]
    target = args.out / f"{name}.source.md"
    target.write_text("\n".join(header) + "\n" + "\n\n".join(body) + "\n", "utf-8")
    auto = sorted({t["code"] for t in tracks if t["auto"]})
    print(f"Source:     {target}")
    print(f"Title:      {details.get('title') or '(unknown)'}")
    print(f"Captions:   {code}, {kind}")
    print(
        f"Length:     {len(parts)} paragraphs, "
        f"{sum(len(t.split()) for _, t in parts)} words"
    )
    print(
        f"Needs:      {'punctuation and tidying' if english else 'translation into English'}"
    )
    if tracks:
        listed = ", ".join(t["code"] + (" (auto)" if t["auto"] else "") for t in tracks)
        print(f"All tracks: {listed}")
    if english and len(auto) > 1:
        print(
            "Note:       several speech-recognition tracks. The English one may come "
            "from an automatic dub; if so, refetch with --lang for the spoken language."
        )


def command_finish(args):
    source = args.source.read_text("utf-8")
    english = args.english.read_text("utf-8")
    header, _, _ = read_marked(source)
    code = re.search(r"^- Captions: ([\w-]+)", header, re.M)
    from_english = bool(code) and is_english(code.group(1))
    errors, warnings = compare(source, english, from_english)
    for line in warnings:
        print("CHECK ", line)
    for line in errors:
        print("ERROR ", line)
    if errors:
        raise ToolError("Reading copy not written. Fix the errors and run this again.")
    heading, items, order = read_marked(english)
    title = re.search(r"^# (.+)$", header, re.M).group(1).strip()
    details = [
        re.sub(
            r"^Captions: ([\w-]+), (.+)$",
            lambda m: f"Language: {LANGUAGES.get(m[1].split('-')[0], m[1])} ({m[2]})",
            line,
        )
        for line in re.findall(r"^- (.+)$", header, re.M)
    ]
    # A heading above the first paragraph of the English file is its title.
    own = re.search(r"^# (.+)$", heading, re.M)
    if own and own.group(1).strip() != title:
        details.insert(0, f"Original title: {title}")
        title = own.group(1).strip()
    if not from_english:
        details.append("Translated into English")
    doc = {
        "title": title,
        "details": details,
        "body": [
            (items[n][0] if args.timestamps else None, items[n][1]) for n in order
        ],
    }
    print(f"All {len(order)} paragraphs present; {len(warnings)} point(s) to check.")
    stem = args.source.name.removesuffix(".source.md").removesuffix(".md")
    for kind in dict.fromkeys(args.format):
        target = args.source.with_name(f"{stem}.transcript.{kind}")
        try:
            lost = documents.write(doc, target, kind)
        except ImportError as e:
            raise ToolError(f"{e.name} is missing: install requirements-documents.txt")
        if lost:
            print(f"CHECK  the PDF fonts cannot show: {' '.join(lost)}")
        print(f"Transcript: {target}")


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    commands = parser.add_subparsers(required=True)
    fetch = commands.add_parser("fetch", help="get captions and write the source file")
    fetch.add_argument(
        "source", help="YouTube link, video id, or a video, audio or caption file"
    )
    fetch.add_argument("--out", type=Path, default=Path("transcripts"))
    fetch.add_argument("--lang", help="caption track to use, or the file's language")
    fetch.add_argument("--link", help="for a file: the video it came from")
    fetch.add_argument("--title", help="for a file: the video's title")
    fetch.add_argument(
        "--model", default="large-v3", help="Whisper model for recordings"
    )
    fetch.add_argument("--terms", help="for a recording: names and terms to expect")
    fetch.set_defaults(run=command_fetch)
    finish = commands.add_parser("finish", help="check the English and write the copy")
    finish.add_argument("source", type=Path)
    finish.add_argument("english", type=Path)
    finish.add_argument("--timestamps", action="store_true")
    finish.add_argument(
        "--format", nargs="+", choices=documents.FORMATS, default=["md"]
    )
    finish.set_defaults(run=command_finish)
    args = parser.parse_args(argv)
    try:
        args.run(args)
    except ToolError as e:
        print(f"error: {e}", file=sys.stderr)
        return e.code
    except OSError as e:
        print(f"error: {e}", file=sys.stderr)
        return EXIT_BAD
    return 0


if __name__ == "__main__":
    sys.exit(main())
