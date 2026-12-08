import asyncio

from voice.feedback import FeedbackPlayer


async def test_feedback_waits_for_capture_and_plays_in_order(monkeypatch):
    player = FeedbackPlayer("default")
    playing = asyncio.Queue()
    finish_first = asyncio.Event()

    async def play(filename):
        playing.put_nowait(filename)
        if filename == "success.wav":
            await finish_first.wait()
        return 0

    monkeypatch.setattr(player, "_play", play)
    player.set_capturing(True)
    player.start()
    try:
        player.enqueue(confirmed=True)
        player.enqueue(confirmed=False)
        await asyncio.sleep(0)
        assert playing.empty() and not player.playing

        player.set_capturing(False)
        assert await asyncio.wait_for(playing.get(), 5) == "success.wav"
        assert player.playing and playing.empty()

        finish_first.set()
        assert await asyncio.wait_for(playing.get(), 5) == "intent_error.wav"
    finally:
        await player.close()
    assert not player.playing
