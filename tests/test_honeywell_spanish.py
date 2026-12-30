"""Exercise Honeywell keypad updates with synthetic TPI frames."""

import unittest
from types import SimpleNamespace

from pyenvisalink.const import STATE_CHANGE_ZONE_BYPASS
from pyenvisalink.honeywell_client import HoneywellClient
from pyenvisalink.honeywell_envisalinkdefs import IconLED_Flags


class SpanishKeypadTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.zones = {
            zone: {"status": {"open": False, "fault": False}, "bypassed": False}
            for zone in (7, 8)
        }
        panel = SimpleNamespace(
            alarm_state={
                "partition": {p: {"status": {"ready": True}} for p in (1, 2)},
                "zone": self.zones,
            }
        )
        self.status = panel.alarm_state["partition"][1]["status"]
        self.client = HoneywellClient(panel)

    def keypad(self, text, flags="1010", field="007", partition=1):
        # 0x1000 = ready, 0x0010 = bypass
        data = f"{partition:02d},{flags},{field},00,{text}"
        changes = self.client.handle_keypad_update("%00", data)
        return changes.get(STATE_CHANGE_ZONE_BYPASS, [])

    def test_numbered_report_and_partition_specific_restore(self):
        self.assertEqual(self.keypad("ANULA"), [])
        self.assertEqual(self.keypad("ANULA 07"), [7])
        self.assertTrue(self.zones[7]["bypassed"])
        self.assertFalse(self.zones[8]["bypassed"])
        self.assertEqual(self.keypad("ANULA 08", field="008", partition=2), [8])
        self.assertEqual(self.keypad("READY", "1000"), [7])
        self.assertFalse(self.zones[7]["bypassed"])
        self.assertTrue(self.zones[8]["bypassed"])
        self.assertEqual(self.keypad("READY", "1000", partition=2), [8])
        self.assertFalse(self.zones[8]["bypassed"])

    def test_not_ready_report_is_not_a_fault(self):
        self.assertEqual(self.keypad("  Anula   07  ZONE", "0010"), [7])
        self.assertFalse(self.zones[7]["status"]["open"])

    def test_requires_flag_and_matching_known_zone(self):
        for text, flags, field in (
            ("ANULA 07", "1000", "007"),
            ("ANULA 08", "1010", "007"),
            ("ANULA 07", "1010", "---"),
            ("ANULA 00", "1010", "000"),
            ("ANULA 99", "1010", "099"),
            ("ANULA 07:30", "1010", "007"),
            ("ANULAR 07", "1010", "007"),
        ):
            with self.subTest(text=text, flags=flags, field=field):
                self.assertEqual(self.keypad(text, flags, field), [])
                self.assertFalse(any(z["bypassed"] for z in self.zones.values()))

    def test_other_reports_take_priority(self):
        # Alarm, alarm memory, trouble, battery, programming, partition status.
        for flags in ("1011", "1012", "1210", "5010", "1050", "1C10"):
            with self.subTest(flags=flags):
                self.assertEqual(self.keypad("ANULA 07", flags), [])
                self.assertFalse(self.zones[7]["bypassed"])

    def test_english_still_works(self):
        self.assertEqual(self.keypad("BYPASS 07"), [7])

    def test_classifier_without_zone_keeps_english_behavior(self):
        flags = IconLED_Flags()
        flags.asShort = 0x1010
        classify = HoneywellClient.get_zone_report_type
        self.assertEqual(classify(flags, "BYPAS 07"), "bypass")
        self.assertEqual(classify(flags, "ANULA 07"), "unknown")
        self.assertEqual(classify(flags, "ANULA 07", 7), "bypass")

    def test_spanish_exit_delay_then_armed(self):
        # Partition reports with away, or stay plus zero entry delay.
        for flags, text, armed in (
            ("0C04", "ARMADO**TOTAL** PuedeSalir", "armed_away"),
            ("8C80", "ARMADO *INSTANT*PuedeSalir", "armed_stay"),
        ):
            with self.subTest(text=text):
                self.keypad(text.ljust(32), flags, "000")
                self.assertTrue(self.status["exit_delay"])
                self.assertFalse(self.status["armed_away"])
                self.assertFalse(self.status["armed_stay"])
                self.keypad(text.removesuffix("PuedeSalir"), flags, "000")
                self.assertFalse(self.status["exit_delay"])
                self.assertTrue(self.status[armed])

    def test_cancel_during_exit_delay(self):
        self.keypad("ARMADO**TOTAL** PuedeSalir", "0C04", "000")
        self.assertTrue(self.status["exit_delay"])
        self.keypad("READY", "1C00", "000")
        self.assertFalse(self.status["exit_delay"])
        self.assertFalse(self.status["armed_away"])
        self.assertTrue(self.status["ready"])

    def test_exit_text_does_not_override_alarms_or_unrelated_displays(self):
        text = "ARMADO**TOTAL** PuedeSalir"
        for flags, display in (
            ("0C05", text),  # alarm
            ("0C06", text),  # alarm memory
            ("1C00", text),  # no armed indicator
            ("0C04", "ARMADO**TOTAL**  ZONA ANULADA"),
            ("0C04", "FAULT 07 PuedeSalir"),
        ):
            with self.subTest(flags=flags, display=display):
                self.keypad(display, flags, "000")
                self.assertFalse(self.status["exit_delay"])

    def test_english_countdown_still_works(self):
        for text in ("You may exit now", "May Exit Now"):
            with self.subTest(text=text):
                self.keypad(text, "0C04", "000")
                self.assertTrue(self.status["exit_delay"])
