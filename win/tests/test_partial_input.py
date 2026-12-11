r"""Run with env\Scripts\python.exe -I win\tests\test_partial_input.py."""

import unittest
from unittest.mock import patch

from dexter_win import desktop
from vla_client.screen import MouseCommand, ScreenPoint


class PartialInputTest(unittest.TestCase):
    def setUp(self) -> None:
        fake_move = patch.object(desktop, "move_event", return_value=desktop.flag_event(desktop.MOUSEEVENTF_MOVE))
        fake_move.start()
        self.addCleanup(fake_move.stop)
        fake_keyboard = patch.object(desktop, "KeyboardController")
        fake_keyboard.start()
        self.addCleanup(fake_keyboard.stop)
        fake_input = patch.object(desktop.user32, "SendInput")
        self.send_input = fake_input.start()
        self.addCleanup(fake_input.stop)
        self.events: list[list[int]] = []
        self.results: list[int] = []
        self.send_input.side_effect = self.record

    def record(self, count, events, _size):
        self.events.append([event.mi.dwFlags for event in events])
        return self.results.pop(0) if self.results else count

    def test_model_releases_only_the_button_that_was_accepted(self) -> None:
        self.results = [2]
        mouse = desktop.WinDesktop()
        with self.assertRaisesRegex(desktop.PartialInputError, "Windows took 2 of 3"):
            mouse.apply(MouseCommand(ScreenPoint(40, 80), True, True, 0))
        self.assertTrue(mouse.left_down)
        self.assertFalse(mouse.right_down)
        mouse.release_all()
        self.assertEqual(self.events[-1], [desktop.MOUSEEVENTF_LEFTUP])
        self.assertFalse(mouse.left_down)

    def test_failed_cleanup_can_retry_remaining_button(self) -> None:
        mouse = desktop.WinDesktop()
        mouse.apply(MouseCommand(ScreenPoint(40, 80), True, True, 0))
        self.results = [1]
        with self.assertRaises(desktop.PartialInputError):
            mouse.release_all()
        self.assertFalse(mouse.left_down)
        self.assertTrue(mouse.right_down)
        mouse.release_all()
        self.assertEqual(self.events[-1], [desktop.MOUSEEVENTF_RIGHTUP])
        self.assertFalse(mouse.right_down)

    def test_partial_double_click_releases_accepted_second_press(self) -> None:
        self.results = [4]
        with self.assertRaises(desktop.PartialInputError):
            desktop.WinMouse().click(ScreenPoint(40, 80), "right", 2)
        self.assertEqual(self.events[-1], [desktop.MOUSEEVENTF_RIGHTUP])

    def test_partial_double_click_with_completed_pair_needs_no_cleanup(self) -> None:
        self.results = [3]
        with self.assertRaises(desktop.PartialInputError):
            desktop.WinMouse().click(ScreenPoint(40, 80), "left", 2)
        self.assertEqual(len(self.events), 1)

    def test_drag_releases_on_failed_move(self) -> None:
        self.results = [2, 0]
        with self.assertRaises(desktop.PartialInputError):
            desktop.WinMouse(sleep=lambda _: None).drag(ScreenPoint(40, 80), ScreenPoint(80, 40))
        self.assertEqual(self.events[-1], [desktop.MOUSEEVENTF_LEFTUP])


if __name__ == "__main__":
    unittest.main()

