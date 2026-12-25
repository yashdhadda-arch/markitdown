"""Speech recognition for saved lectures, on this computer, with Whisper.

The recording is recognised in stretches of about ten minutes. Each finished
stretch is saved, so a long lecture can be stopped and carried on later.
"""

import json
import os
import sys
import time

# Use the plain model download: the other kind needs one more host, and hangs if a
# firewall blocks it. This has to be set before faster_whisper is imported.
os.environ.setdefault("HF_HUB_DISABLE_XET", "1")

RATE = 16000
STRETCH = 600  # seconds
MEDIA = set(
    ".mp4 .mkv .mov .avi .webm .m4v .wmv .flv .mpg .mpeg .3gp .ts "
    ".mp3 .m4a .m4b .wav .aac .ogg .oga .opus .flac .wma .amr .aif .aiff .mka .mpga".split()
)
UNCLEAR = "[unclear]"


def load_model(name):
    import ctranslate2
    from faster_whisper import WhisperModel

    if ctranslate2.get_cuda_device_count():
        return WhisperModel(name, device="cuda", compute_type="float16")
    return WhisperModel(name, device="cpu", compute_type="int8")


def cut_points(audio, stretch=STRETCH, search=30):
    """Split at the quietest moment near each boundary, not inside a word."""
    import numpy as np

    points, frame = [0], int(0.3 * RATE)
    while len(audio) - points[-1] > (stretch + search) * RATE:
        end = points[-1] + stretch * RATE
        window = audio[end - search * RATE : end]
        window = window[: len(window) // frame * frame].reshape(-1, frame)
        quietest = int(np.argmin((window.astype("float64") ** 2).mean(axis=1)))
        points.append(end - search * RATE + quietest * frame + frame // 2)
    return points + [len(audio)]


def marked_text(segment):
    """The segment's words, with doubtful passages and figures marked."""
    words = segment.words or []
    text = "".join(
        (
            f"{w.word} {UNCLEAR}"
            if w.probability < 0.5 and any(c.isdigit() for c in w.word)
            else w.word
        )
        for w in words
    )
    text = (text or segment.text).strip()
    doubtful = segment.avg_logprob < -1.0 or segment.compression_ratio > 2.4
    if doubtful and not text.endswith(UNCLEAR):
        text += f" {UNCLEAR}"
    return text


def missed_speech(speech, spans, shortest=2.0):
    """Stretches of speech, in seconds, that no recognised word covers."""
    missed = []
    for start, end in speech:
        at = start
        for a, b in sorted(spans) + [(end, end)]:
            a, b = min(max(a, start), end), min(b, end)
            if a - at >= shortest:
                missed.append((at, a))
            at = max(at, b)
    return missed


def recognise(model, clip, options):
    """Transcribe one stretch, listening again to any speech that was skipped."""
    from faster_whisper.vad import VadOptions, get_speech_timestamps

    found, info = model.transcribe(clip, vad_filter=True, **options)
    found = list(found)
    segments = [(s.start, s.end - s.start, marked_text(s)) for s in found]
    spans = [
        # A word stretched over a gap would hide it.
        (w.start, min(w.end, w.start + 1.5))
        for s in found
        for w in (s.words or [s])
    ]
    speech = [
        (t["start"] / RATE, t["end"] / RATE)
        for t in get_speech_timestamps(clip, VadOptions(min_silence_duration_ms=500))
    ]
    for start, end in missed_speech(speech, spans):
        part = clip[max(0, int((start - 0.2) * RATE)) : int((end + 0.2) * RATE)]
        again, _ = model.transcribe(part, **{**options, "language": info.language})
        text = " ".join(marked_text(s) for s in again).strip()
        segments.append((start, end - start, text or UNCLEAR))
    return sorted(segments), info.language


def transcribe(path, progress, language=None, model_name="large-v3", terms=None):
    """Return (segments, language, seconds of audio)."""
    from faster_whisper import decode_audio

    settings = [path.name, path.stat().st_size, language, model_name, terms]
    done = []
    if progress.exists():
        done = [json.loads(ln) for ln in progress.read_text("utf-8").splitlines()]
        if not done or done[0] != settings:
            done = []
    if not done:
        progress.write_text(json.dumps(settings) + "\n", "utf-8")
    finished = done[1:]

    audio = decode_audio(str(path), sampling_rate=RATE)
    if not len(audio):
        raise ValueError("the file has no sound track")
    points = cut_points(audio)
    total, began, model = len(audio) / RATE, time.time(), None
    for i in range(len(finished), len(points) - 1):
        model = model or load_model(model_name)
        offset = points[i] / RATE
        # One language is fixed for the whole lecture: judged afresh for each
        # stretch, Hinglish would flip between Hindi, Urdu and English.
        known = language or next(
            (f["language"] for f in finished if f["segments"]), None
        )
        options = {
            "language": known,
            "language_detection_segments": 8,
            "beam_size": 5,
            "word_timestamps": True,
            # One retry when the text looks looped; the default is five, and slow.
            "temperature": [0.0, 0.4],
            # Stops one misheard phrase from being repeated down the lecture.
            "condition_on_previous_text": False,
            "hotwords": terms,
        }
        found, spoken = recognise(model, audio[points[i] : points[i + 1]], options)
        segments = [[round(a + offset, 2), round(d, 2), t] for a, d, t in found]
        finished.append({"language": spoken, "segments": segments})
        with progress.open("a", encoding="utf-8") as f:
            f.write(json.dumps(finished[-1], ensure_ascii=False) + "\n")
        print(
            f"Listened to {points[i + 1] / RATE / 60:.1f} of {total / 60:.1f} minutes "
            f"({time.time() - began:.0f}s so far)",
            file=sys.stderr,
            flush=True,
        )
    segments = [tuple(s) for f in finished for s in f["segments"]]
    spoken = next((f["language"] for f in finished if f["segments"]), language)
    return segments, spoken or "und", total
