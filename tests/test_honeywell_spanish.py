"""Spanish Honeywell keypad reports and their English equivalents."""

import unittest

from pyenvisalink.honeywell_client import HoneywellClient
from pyenvisalink.honeywell_envisalinkdefs import IconLED_Flags


class HoneywellKeypadTest(unittest.TestCase):
    def setUp(self):
        self.flags = IconLED_Flags()

    def test_bypass_requires_indicator(self):
        classify = HoneywellClient.get_zone_report_type
        for text in ("BYPAS 07", "BYPASS 07", "ANULA 07", "ANULA  07 ZONE"):
            with self.subTest(text=text):
                self.flags.asShort = 0x1000  # ready
                self.assertEqual(classify(self.flags, text), "unknown")
                self.flags.asShort = 0x0010  # bypass, not ready
                self.assertEqual(classify(self.flags, text), "bypass")

    def test_prompt_and_partition_summary_are_not_zone_reports(self):
        classify = HoneywellClient.get_zone_report_type
        self.flags.asShort = 0x1010  # ready, bypass
        for text in ("ANULA", "ANULA".ljust(32), "ARMADO**TOTAL**  ZONA ANULADA"):
            with self.subTest(text=text):
                self.assertEqual(classify(self.flags, text), "unknown")

    def test_exit_delay_then_armed(self):
        classify = HoneywellClient.get_partition_state
        for flags, prefix, message, armed in (
            (0x0004, "ARMADO**TOTAL** ", "PuedeSalir", "armedaway"),
            (0x8080, "ARMADO *INSTANT*", "PuedeSalir", "armedinstant"),
            (0x0004, "ARMED AWAY ", "You may exit now", "armedaway"),
            (0x0004, "ARMED AWAY ", "May Exit Now", "armedaway"),
        ):
            with self.subTest(prefix=prefix, message=message):
                self.flags.asShort = flags
                self.assertEqual(classify(self.flags, prefix + message), "arming")
                self.assertEqual(classify(self.flags, prefix), armed)

    def test_alarm_takes_priority(self):
        self.flags.asShort = 0x0015  # bypass, armed away, alarm
        zone = HoneywellClient.get_zone_report_type(self.flags, "ANULA 07")
        self.assertEqual(zone, "alarm")
        state = HoneywellClient.get_partition_state(self.flags, "PuedeSalir")
        self.assertEqual(state, "alarm")
