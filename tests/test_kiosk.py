"""ask_next() with and without --kiosk."""

import sys
import time
import types
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from gvdemo import ui  # noqa: E402

KIOSK = types.SimpleNamespace(kiosk=True)
PRESENTER = types.SimpleNamespace(kiosk=False)


class KioskTest(unittest.TestCase):
    def test_kiosk_moves_on(self):
        with mock.patch.object(ui, "KIOSK_DELAY_S", 0), \
                mock.patch.object(ui, "read_answer") as read:
            self.assertEqual(ui.ask_next(KIOSK, upcoming="x"), "next")
            read.assert_not_called()

    def test_presenter_answers(self):
        with mock.patch.object(ui, "read_answer", return_value="q") as read:
            self.assertEqual(ui.ask_next(PRESENTER), "quit")
            read.assert_called_once()


class AnimatedKioskTest(unittest.TestCase):
    """A scene with an animation waits in _wait_animated()."""

    def ask(self, args, answer=""):
        ui.ANIMATE["render"] = lambda: None
        with mock.patch.object(ui, "_wait_animated",
                               return_value=answer) as wait, \
                mock.patch.object(ui, "read_answer") as read:
            choice = ui.ask_next(args, upcoming="x")
        read.assert_not_called()
        self.assertNotIn("render", ui.ANIMATE)
        return choice, wait

    def test_kiosk_waits_delay(self):
        start = time.monotonic()
        choice, wait = self.ask(KIOSK)
        self.assertEqual(choice, "next")
        until = wait.call_args.kwargs["until"]
        self.assertGreaterEqual(until, start + ui.KIOSK_DELAY_S)
        self.assertLess(until, time.monotonic() + ui.KIOSK_DELAY_S)

    def test_presenter_answers(self):
        choice, wait = self.ask(PRESENTER, answer="r")
        self.assertEqual(choice, "again")
        self.assertNotIn("until", wait.call_args.kwargs)


if __name__ == "__main__":
    unittest.main()
