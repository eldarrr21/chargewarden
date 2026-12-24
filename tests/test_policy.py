import unittest

from chargewarden.policy import Action, ChargeMode, Limits, decide, full_charge_done, resolve

ALLOWED, STOPPED = ChargeMode.ALLOWED, ChargeMode.STOPPED


class LimitsTest(unittest.TestCase):
    def test_defaults(self):
        self.assertEqual((Limits().min, Limits().max), (75, 80))

    def test_smallest_gap_is_accepted(self):
        Limits(min=75, max=80)
        Limits(min=0, max=5)
        Limits(min=95, max=100)

    def test_invalid_limits_are_rejected(self):
        for low, high in [
            (76, 80), (80, 80), (90, 80), (-1, 80), (75, 101),
            (75.0, 80), ("75", 80), (None, 80), (True, 80),
        ]:
            with self.subTest(min=low, max=high), self.assertRaises(ValueError):
                Limits(min=low, max=high)


class DecideTest(unittest.TestCase):
    limits = Limits(min=60, max=80)

    def test_on_ac(self):
        for level, expected in [
            (0, Action.ALLOW),
            (59, Action.ALLOW),
            (60, Action.ALLOW),  # exactly min
            (61, Action.KEEP),
            (70, Action.KEEP),
            (79, Action.KEEP),
            (80, Action.STOP),  # exactly max
            (81, Action.STOP),
            (100, Action.STOP),
        ]:
            with self.subTest(level=level):
                self.assertIs(decide(level, True, self.limits), expected)

    def test_on_battery_nothing_changes(self):
        for level in (0, 60, 70, 80, 100):
            with self.subTest(level=level):
                self.assertIs(decide(level, False, self.limits), Action.KEEP)

    def test_unreadable_level_allows_charging(self):
        for level in (None, -1, 101, 255):
            for on_ac in (True, False):
                with self.subTest(level=level, on_ac=on_ac):
                    self.assertIs(decide(level, on_ac, self.limits), Action.ALLOW)


class FullChargeTest(unittest.TestCase):
    def test_done(self):
        for level, status, expected in [
            (100, "Charging", True),
            (100, None, True),
            (97, "Full", True),
            (99, "Charging", False),
            (80, "Full", False),
            (None, "Full", False),
        ]:
            with self.subTest(level=level, status=status):
                self.assertIs(full_charge_done(level, status), expected)


class ResolveTest(unittest.TestCase):
    def test_allow_and_stop_ignore_history(self):
        self.assertIs(resolve(Action.ALLOW, STOPPED, STOPPED), ALLOWED)
        self.assertIs(resolve(Action.STOP, ALLOWED, ALLOWED), STOPPED)

    def test_keep_prefers_remembered_over_reported(self):
        self.assertIs(resolve(Action.KEEP, STOPPED, ALLOWED), STOPPED)
        self.assertIs(resolve(Action.KEEP, ALLOWED, STOPPED), ALLOWED)

    def test_keep_after_start_uses_reported(self):
        self.assertIs(resolve(Action.KEEP, None, STOPPED), STOPPED)
        self.assertIs(resolve(Action.KEEP, None, ALLOWED), ALLOWED)

    def test_keep_with_nothing_known_allows_charging(self):
        self.assertIs(resolve(Action.KEEP, None, None), ALLOWED)


class CycleTest(unittest.TestCase):
    def test_charge_to_max_drain_to_min_and_charge_again(self):
        limits = Limits(min=75, max=80)
        mode = None
        seen = []
        for level in (74, 78, 80, 78, 76, 75, 77, 80):
            mode = resolve(decide(level, True, limits), mode, None)
            seen.append(mode)
        self.assertEqual(
            seen,
            [ALLOWED, ALLOWED, STOPPED, STOPPED, STOPPED, ALLOWED, ALLOWED, STOPPED],
        )


if __name__ == "__main__":
    unittest.main()
