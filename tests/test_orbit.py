"""Mio ↔ Orbit (the download manager): fast-path routing, the spoken summaries, and the tools' guards."""
import asyncio

import pytest

from assistant import orbit, tools as tools_mod
from assistant.brain import fastpath
from assistant.tools import ToolBox


async def _no(*_):
    return False


def _stub(answer="ok"):
    box = ToolBox({"shell_allow": [], "shell_deny": []}, _no)
    box.called = []

    async def call(name, args, confirmed=False):
        box.called.append((name, args, confirmed))
        return answer
    box.call = call
    return box


@pytest.fixture(autouse=True)
def orbit_installed(monkeypatch):
    monkeypatch.setattr(orbit, "available", lambda: True)


@pytest.mark.parametrize("said,action", [
    ("what's downloading", "status"), ("Mio, how's my download going?", "status"), ("how are the downloads doing", "status"),
    ("is my download done yet", "status"), ("how long until the download is done", "status"),
    ("download status", "status"), ("how far along is the download", "status"),
    ("pause my downloads", "pause"), ("pause all downloads", "pause"), ("stop the download", "pause"),
    ("resume my downloads", "resume"), ("continue the downloads", "resume"), ("unpause downloads", "resume"),
    ("is my download safe", "checks"), ("is the latest download safe?", "checks"), ("did the download pass", "checks"),
    ("check my last download for viruses", "checks"),
])
def test_download_phrases_go_to_orbit(said, action):
    box = _stub("Nothing is downloading right now.")
    asyncio.run(fastpath.handle(said, box))
    assert box.called and box.called[0][0] == "downloads" and box.called[0][1]["action"] == action


@pytest.mark.parametrize("said", ["download the link I copied", "download what i copied", "download the link in my clipboard",
                                  "Mio, download the copied link please"])
def test_the_copied_link_downloads_without_a_second_question(said):
    box = _stub("Orbit is downloading ubuntu")
    result = asyncio.run(fastpath.handle(said, box))
    assert box.called == [("download_link", {"link": "clipboard"}, True)]
    assert result.reply == "Orbit is downloading ubuntu."


@pytest.mark.parametrize("said", ["pause the music", "resume", "open my downloads folder", "clean up my downloads",
                                  "download the new zen browser", "check my pc for viruses", "what is a download manager"])
def test_other_requests_dont_touch_orbit(said):
    box = _stub("ok")
    asyncio.run(fastpath.handle(said, box))
    assert not any(name in ("downloads", "download_link") for name, *_ in box.called)


def test_nothing_happens_without_orbit(monkeypatch):
    monkeypatch.setattr(orbit, "available", lambda: False)
    box = _stub()
    assert asyncio.run(fastpath._downloads("pause my downloads", box)) is None


TASKS = [
    {"id": "1", "name": "ubuntu-24.04-desktop-amd64.iso", "state": "Downloading", "progress": 0.42, "total": 6e9,
     "downloadRate": 12 * 1024 * 1024, "eta": 300, "checksum": "pending"},
    {"id": "2", "name": "song.mp3", "state": "Paused", "progress": 0.1, "total": 5e6},
    {"id": "3", "name": "tool.tar.gz", "state": "Completed", "progress": 1, "total": 3e6, "checksum": "match",
     "checks": {"scan": "clean", "signature": "good", "signer": "Jane Doe <jane@example.org>", "signatureKind": "openpgp"}},
    {"id": "4", "name": "setup.exe", "state": "Completed", "progress": 1, "total": 1e6,
     "checks": {"scan": "infected", "threat": "Win.Test.EICAR_HDB-1"}},
]


def test_status_reads_well():
    line = orbit.status_line({"downloadRate": 12 * 1024 * 1024}, TASKS)
    assert line == "ubuntu 24.04 desktop amd64 is at 42 percent, 12.0 MB/s, about 5 minutes left. 1 paused."
    assert orbit.status_line({}, TASKS[2:]) == "Nothing is downloading right now."
    two = orbit.status_line({"progress": 0.5, "eta": 3700, "downloadRate": 2048},
                            [TASKS[0], {**TASKS[1], "state": "Downloading", "progress": 0.5}])
    assert two.startswith("2 downloading, 50 percent done overall at 2 KB/s, about 1 hour 2 minutes left.")
    assert "The biggest is ubuntu 24.04 desktop amd64" in two


def test_checks_say_what_orbit_found():
    assert orbit.checks_line(TASKS[2]) == ("Tool: the virus scan found nothing; the publisher's signature checks out, "
                                          "signed by Jane Doe; the checksum matches.")
    bad = orbit.checks_line(TASKS[3])
    assert "Win.Test.EICAR_HDB-1" in bad and "Don't open it" in bad
    assert "didn't check anything special" in orbit.checks_line({"name": "x.bin", "state": "Completed"})
    assert orbit.latest_finished(TASKS)["id"] == "4"


def _box_with(monkeypatch, tasks, status=None):
    calls = []

    async def run(*args, timeout=15):
        calls.append(args)
        if args[0] == "list":
            return True, tasks
        if args[0] == "status":
            return True, status or {}
        return True, []
    monkeypatch.setattr(orbit, "run", run)
    return ToolBox({"shell_allow": [], "shell_deny": []}, _no), calls


def test_pause_only_touches_moving_downloads(monkeypatch):
    box, calls = _box_with(monkeypatch, TASKS)
    assert asyncio.run(box.call("downloads", {"action": "pause"})) == "paused ubuntu 24.04 desktop amd64"
    assert ("pause", "1") in calls
    assert asyncio.run(box.call("downloads", {"action": "resume", "which": "song"})) == "resumed song"
    assert asyncio.run(box.call("downloads", {"action": "pause", "which": "nonexistent thing"})).startswith("no download matches")


def test_checks_by_name(monkeypatch):
    box, _ = _box_with(monkeypatch, TASKS)
    assert "EICAR" in asyncio.run(box.call("downloads", {"action": "checks"}))
    assert "signature checks out" in asyncio.run(box.call("downloads", {"action": "checks", "which": "tool"}))


def test_orbit_closed_is_said_plainly(monkeypatch):
    async def run(*args, timeout=15):
        return False, orbit.NOT_RUNNING
    monkeypatch.setattr(orbit, "run", run)
    box = ToolBox({"shell_allow": [], "shell_deny": []}, _no)
    assert asyncio.run(box.call("downloads", {"action": "status"})) == "Orbit isn't running."


def test_download_link_asks_first_and_only_takes_links(monkeypatch):
    asked = []

    async def confirm(summary):
        asked.append(summary)
        return True
    added = []

    async def run(*args, timeout=15):
        added.append(args)
        return True, [{"id": "9", "name": "file.iso"}]
    monkeypatch.setattr(orbit, "run", run)
    box = ToolBox({"shell_allow": [], "shell_deny": []}, confirm)
    assert asyncio.run(box.call("download_link", {"link": "https://example.com/file.iso"})) == "Orbit is downloading file"
    assert asked == ["Download https://example.com/file.iso with Orbit"]
    assert added == [("add", "https://example.com/file.iso")]
    assert "no http(s) or magnet link" in asyncio.run(box.call("download_link", {"link": "rm -rf ~"}))
    assert len(added) == 1


def test_download_link_from_the_clipboard(monkeypatch):
    async def fake_sh(*argv, **kw):
        return 0, "https://example.com/a.zip trailing words"
    monkeypatch.setattr(tools_mod, "sh", fake_sh)
    added = []

    async def run(*args, timeout=15):
        added.append(args)
        return True, [{"id": "1", "name": "a.zip"}]
    monkeypatch.setattr(orbit, "run", run)
    box = ToolBox({"shell_allow": [], "shell_deny": []}, _no)
    assert asyncio.run(box.call_confirmed("download_link", {"link": "clipboard"})) == "Orbit is downloading a"
    assert added == [("add", "https://example.com/a.zip")]
