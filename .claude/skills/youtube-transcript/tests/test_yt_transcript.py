import sys
from pathlib import Path

from types import SimpleNamespace as NS

import pytest

sys.path.insert(0, str(Path(__file__).parents[1] / "scripts"))
import speech
import yt_transcript as yt


@pytest.mark.parametrize(
    "link",
    [
        "https://www.youtube.com/watch?v=jNQXAC9IVRw",
        "https://www.youtube.com/watch?app=desktop&v=jNQXAC9IVRw&t=5s",
        "https://youtu.be/jNQXAC9IVRw?si=abc",
        "m.youtube.com/watch?v=jNQXAC9IVRw",
        "https://youtube.com/shorts/jNQXAC9IVRw",
        "https://www.youtube.com/live/jNQXAC9IVRw?feature=share",
        "https://www.youtube-nocookie.com/embed/jNQXAC9IVRw",
        "jNQXAC9IVRw",
    ],
)
def test_links(link):
    assert yt.video_id(link) == "jNQXAC9IVRw"


@pytest.mark.parametrize(
    "link",
    [
        "https://www.youtube.com/playlist?list=PL123",
        "https://notyoutube.com/watch?v=jNQXAC9IVRw",
        "https://example.com/watch?v=jNQXAC9IVRw",
    ],
)
def test_not_a_video(link):
    assert yt.video_id(link) is None


@pytest.mark.parametrize(
    "tracks, expected",
    [
        ([("hi", True), ("en", False)], ("en", False)),
        ([("en", True), ("en-GB", False)], ("en-GB", False)),
        ([("fr", False), ("hi", True), ("hi", False)], ("hi", False)),
        ([("fr", False), ("hi", True)], ("hi", True)),
    ],
)
def test_track_choice(tracks, expected):
    chosen = yt.choose_track([{"code": c, "auto": a} for c, a in tracks])
    assert (chosen["code"], chosen["auto"]) == expected


def test_tidy_keeps_meaning():
    raw = "[Music] >> um, so the the  duty &amp;#39;s 18% uh under section 16(2)(c) [inaudible]"
    assert yt.tidy(raw, True) == "so the duty 's 18% under section 16(2)(c) [inaudible]"
    assert yt.tidy("he had had that that uh-huh", True) == "he had had that that uh-huh"
    assert yt.tidy("um the the", False) == "um the the"


def test_rolling_vtt():
    vtt = (
        "WEBVTT\n\n00:00:00.000 --> 00:00:02.000\n \nhello<00:00:01.000><c> all</c>\n\n"
        "00:00:02.000 --> 00:00:02.010\nhello all\n \n\n"
        "00:00:02.010 --> 00:00:04.000\nhello all\nwelcome<c> back</c>\n"
    )
    assert [s[2] for s in yt.parse_file(vtt)] == ["hello all", "welcome back"]


def test_srt_and_pasted():
    srt = "1\n00:01:01,500 --> 00:01:03,000\nNo.\n\n2\n00:01:04,000 --> 00:01:05,000\nNo.\n"
    assert yt.parse_file(srt) == [(61.5, 1.5, "No."), (64.0, 1.0, "No.")]
    pasted = "### Chapter 1: Intro\n0:05\n5 seconds\nhello\n1:02:03 there\n"
    assert yt.parse_file(pasted) == [(5.0, 0, "hello"), (3723.0, 0, "there")]
    assert yt.parse_file("just words") == [(None, 0, "just words")]


def test_paragraphs_lose_nothing():
    segments = [(i * 2.0, 2.0, f"w{i} x{i} y{i}.") for i in range(200)]
    parts = yt.paragraphs(segments, True)
    assert len(parts) > 3
    assert (
        " ".join(t for _, t in parts).split()
        == " ".join(s[2] for s in segments).split()
    )


def test_compare():
    source = "[1|00:00] धारा १६ और 1,00,000\n\n[2|00:10] ठीक है\n"
    good = "[1|00:00] Section 16 and 100000\n\n[2|00:10] All right\n"
    assert yt.compare(source, good, False) == ([], [])
    errors, _ = yt.compare(source, "[1|00:00] Section 16 and 100000\n", False)
    assert "[2]" in errors[0]
    _, warnings = yt.compare(source, good.replace("16", "17"), False)
    assert "figures differ" in warnings[0]


def test_command_line(tmp_path, capsys):
    pasted = tmp_path / "talk.txt"
    pasted.write_text("0:00\num welcome to the the session\n0:04\non section 74\n")
    assert yt.main(["fetch", str(pasted), "--out", str(tmp_path)]) == 0
    source = tmp_path / "talk.source.md"
    assert "[1|00:00] welcome to the session on section 74" in source.read_text()
    english = tmp_path / "talk.english.md"
    english.write_text("[1|00:00] Welcome to the session on Section 74.\n")
    assert yt.main(["finish", str(source), str(english)]) == 0
    final = (tmp_path / "talk.transcript.md").read_text()
    assert final.endswith("\n\nWelcome to the session on Section 74.\n")
    english.write_text("nothing marked")
    assert yt.main(["finish", str(source), str(english)]) == 1
    assert yt.main(["fetch", "https://example.com/x"]) == 1


def test_doubtful_speech_is_marked():
    words = [NS(word=" Section", probability=0.9), NS(word=" 74", probability=0.3)]
    sure = NS(words=words, text="", avg_logprob=-0.2, compression_ratio=1.5)
    assert speech.marked_text(sure) == "Section 74 [unclear]"
    looped = NS(words=[], text=" same same", avg_logprob=-0.2, compression_ratio=3)
    assert speech.marked_text(looped) == "same same [unclear]"


def test_recording_is_cut_in_silence():
    np = pytest.importorskip("numpy")
    audio = np.ones(speech.RATE * 100, dtype="float32")
    audio[speech.RATE * 35 : speech.RATE * 36] = 0
    points = speech.cut_points(audio, stretch=40, search=10)
    assert points[0] == 0 and points[-1] == len(audio)
    assert speech.RATE * 35 <= points[1] <= speech.RATE * 36
    assert points == sorted(points)


def test_recording_resumes(tmp_path, monkeypatch):
    np = pytest.importorskip("numpy")
    whisper = pytest.importorskip("faster_whisper")
    video, progress = tmp_path / "talk.mp4", tmp_path / "talk.speech.jsonl"
    video.write_bytes(b"x")
    audio = np.zeros(speech.RATE * 1500, dtype="float32")
    monkeypatch.setattr(whisper, "decode_audio", lambda *a, **k: audio)
    calls = []

    class Model:
        def transcribe(self, clip, language, **options):
            calls.append(language)
            if len(calls) == 2:
                raise RuntimeError("stopped")
            said = NS(
                start=1.0,
                end=2.0,
                words=[],
                text="hi",
                avg_logprob=0,
                compression_ratio=1,
            )
            return [said], NS(language="hi")

    monkeypatch.setattr(speech, "load_model", lambda name: Model())
    with pytest.raises(RuntimeError):
        speech.transcribe(video, progress)
    segments, language, total = speech.transcribe(video, progress)
    assert calls == [None, "hi", "hi", "hi"]
    assert language == "hi" and total == 1500 and len(segments) == 3
    assert segments[1][0] > 500


def test_word_and_pdf(tmp_path):
    docx, pypdf = pytest.importorskip("docx"), pytest.importorskip("pypdf")
    pytest.importorskip("fpdf")
    source, english = tmp_path / "t.source.md", tmp_path / "t.english.md"
    source.write_text(
        "# जीएसटी\n\n- Captions: hi, supplied file\n\n[1|00:00] एक\n\n[2|00:09] दो\n"
    )
    english.write_text("# GST\n\n[1|00:00] Pay ₹5 & <go>.\n\n[2|00:09] Two.\n")
    command = ["finish", str(source), str(english), "--timestamps"]
    assert yt.main([*command, "--format", "md", "docx", "pdf"]) == 0
    word = [
        p.text for p in docx.Document(str(tmp_path / "t.transcript.docx")).paragraphs
    ]
    assert word[0] == "GST" and word[1] == "Original title: जीएसटी"
    assert word[-2:] == ["[00:00] Pay ₹5 & <go>.", "[00:09] Two."]
    pdf = pypdf.PdfReader(tmp_path / "t.transcript.pdf").pages[0].extract_text()
    assert "Pay ₹5 & <go>." in pdf and "Two." in pdf


def test_skipped_speech_is_found():
    spoken = [(0.0, 10.0), (12.0, 20.0)]
    assert speech.missed_speech(spoken, [(0, 10), (12, 20)]) == []
    assert speech.missed_speech(spoken, [(0, 9), (12, 14), (17, 20)]) == [(14, 17)]
    assert speech.missed_speech(spoken, [(12, 20)]) == [(0.0, 10.0)]
    assert speech.missed_speech(spoken, []) == spoken


def test_blocked_is_not_reported_as_no_captions(monkeypatch):
    def none(vid, wanted):
        raise yt.ToolError("This video has no captions.", yt.EXIT_NO_CAPTIONS)

    def blocked(vid, wanted):
        raise OSError("https://www.google.com/sorry/index")

    monkeypatch.setattr(yt, "fetch_with_ytdlp", none)
    for first, code in ((none, yt.EXIT_NO_CAPTIONS), (blocked, yt.EXIT_BLOCKED)):
        monkeypatch.setattr(yt, "fetch_with_api", first)
        with pytest.raises(yt.ToolError) as error:
            yt.fetch_video("x" * 11, None)
        assert error.value.code == code
