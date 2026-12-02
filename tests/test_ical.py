#  holidays
#  --------
#  A fast, efficient Python library for generating country, province and state
#  specific sets of holidays on the fly. It aims to make determining whether a
#  specific date is a holiday as fast and flexible as possible.
#
#  Authors: Vacanza Team and individual contributors (see CONTRIBUTORS file)
#           dr-prodigy <dr.prodigy.github@gmail.com> (c) 2017-2023
#           ryanss <ryanssdev@icloud.com> (c) 2014-2017
#  Website: https://github.com/vacanza/holidays
#  License: MIT (see LICENSE file)

import tempfile
from datetime import date, datetime
from pathlib import Path
from unittest import TestCase
from unittest.mock import patch, MagicMock

from holidays import country_holidays, financial_holidays
from holidays.constants import HALF_DAY, PUBLIC, SCHOOL, UNOFFICIAL
from holidays.groups import ChristianHolidays, InternationalHolidays
from holidays.holiday_base import HolidayBase
from holidays.ical import (
    CONTENT_LINE_DELIMITER,
    CONTENT_LINE_MAX_LENGTH,
    UID_DOMAIN,
    Announcement,
    ICalExporter,
    parse_published_events,
)


class MockHolidays(HolidayBase):
    def __init__(self, language: str = "en"):
        super().__init__()
        self.language = language
        self.supported_languages = (language,)

    def _add_custom_holiday(self, name: str, dt: date = date(2024, 1, 1), year: int = 2024):
        super()._populate(year)
        self._add_holiday(name, dt)
        return self


class MockGroupedHolidays(HolidayBase, ChristianHolidays, InternationalHolidays):
    """Custom holidays object that mixes in group classes with matching docstrings."""

    def __init__(self, language: str = "en"):
        super().__init__()
        self.language = language
        self.supported_languages = (language,)


class MockDatetime(datetime):
    @classmethod
    def now(cls, tz=None):
        return cls(2023, 1, 1, 11, 25, 47, tzinfo=tz if tz else None)


class TestIcalExporter(TestCase):
    def setUp(self):
        self.exporter = ICalExporter(None)
        self.exporter.generate = MagicMock(return_value=b"BEGIN:VCALENDAR...END:VCALENDAR")
        self.id_holidays = country_holidays("ID", years=2000, language="en_US")
        self.jp_holidays = country_holidays("JP", years=2000, language="ja")
        self.th_holidays = country_holidays("TH", years=2024, language="th")
        self.us_holidays = country_holidays("US", years=2024, language="en_US")
        self.id_exporter = ICalExporter(self.id_holidays)
        self.jp_exporter = ICalExporter(self.jp_holidays)
        self.th_exporter = ICalExporter(self.th_holidays)
        self.us_exporter = ICalExporter(self.us_holidays)

    def _assert_line_lengths(self, holiday_name):
        test_holidays = MockHolidays()._add_custom_holiday(holiday_name)
        lines = ICalExporter(test_holidays).generate().split(CONTENT_LINE_DELIMITER)
        previous_line = None

        for line in lines:
            self.assertLessEqual(
                len(line.encode()),
                CONTENT_LINE_MAX_LENGTH,
                f"Content line exceeds RFC 5545 content line length: {repr(line)}",
            )

            # If continuation line (starts with a space).
            if line.startswith(" "):
                self.assertIsNot(
                    previous_line,
                    None,
                    f"Continuation line found without a preceding line: {repr(line)}",
                )
            previous_line = line

    def _assert_byte_output(self, exporter, expected_bytes):
        output = exporter.generate(return_bytes=True)
        self.assertIsInstance(output, bytes)
        self.assertIn(expected_bytes, output.split(CONTENT_LINE_DELIMITER.encode()))

    def _assert_special_char_handling(self, escaped_name, sanitized_name):
        test_holidays = MockHolidays()._add_custom_holiday(escaped_name)
        output = ICalExporter(test_holidays).generate()
        self.assertIn(
            f"SUMMARY:{sanitized_name}\r\n", output, f"Failed for holiday name: {escaped_name}"
        )

    def _assert_valid_language_code(self, language_name):
        language_name = language_name.replace("_", "-")
        test_holidays = MockHolidays(language=language_name)._add_custom_holiday("Test")
        output = ICalExporter(test_holidays, show_language=True).generate()
        self.assertIn(
            f"SUMMARY;LANGUAGE={language_name}:Test\r\n",
            output,
            f"Failed to find holiday with language name: {language_name}",
        )

    def _assert_invalid_language_code(self, language_name):
        language_name = language_name.replace("_", "-")
        test_holidays = MockHolidays(language=language_name)._add_custom_holiday("Test")
        with self.assertRaises(ValueError) as context:
            ICalExporter(test_holidays, show_language=True).generate()
        self.assertEqual(
            str(context.exception),
            (
                f"Invalid language tag: '{language_name}'. Expected format follows "
                "ISO 639-1 or ISO 639-2, e.g., 'en', 'en-US'. For more details, "
                "refer to: https://www.loc.gov/standards/iso639-2/php/code_list.php."
            ),
        )

    def _assert_holidaysum_language(self, holidays, language_name):
        exporter = ICalExporter(holidays, show_language=True)
        lines = exporter.generate().split(CONTENT_LINE_DELIMITER)
        for line in lines:
            if line.startswith("SUMMARY"):
                self.assertIn(
                    f"SUMMARY;LANGUAGE={language_name}:",
                    line,
                    f"Failed to find holiday with language name: {language_name}",
                )

    def _assert_language_not_provided(self, holidays):
        with self.assertRaises(ValueError) as context:
            ICalExporter(holidays, show_language=True)
        self.assertEqual(
            str(context.exception),
            "LANGUAGE cannot be included because the language code is missing.",
        )

    def test_basic_calendar_structure(self):
        output = self.us_exporter.generate()

        # iCalendar File Header.
        self.assertIn("BEGIN:VCALENDAR", output)
        self.assertIn("PRODID:", output)
        self.assertIn("VERSION:2.0", output)
        self.assertIn("CALSCALE:GREGORIAN", output)
        self.assertIn("X-WR-CALNAME:United States of America Public Holidays [en-US]", output)
        self.assertNotIn("REFRESH-INTERVAL", output)
        self.assertNotIn("X-PUBLISHED-TTL", output)
        self.assertIn("END:VCALENDAR", output)

        # iCalendar's individual `VEVENT`.
        self.assertIn("BEGIN:VEVENT", output)
        self.assertIn("DTSTAMP:", output)
        self.assertIn("UID:", output)
        self.assertIn("SUMMARY:New Year's Day", output)
        self.assertIn("DTSTART;VALUE=DATE:20240101", output)
        self.assertIn("DURATION:P1D", output)
        self.assertIn("END:VEVENT", output)

    @patch("holidays.ical.datetime", MockDatetime)
    def test_ical_timestamp(self):
        # The whole .ics output should use the same DTSTAMP.
        expected_timestamp = "20230101T112547Z"

        exporter = ICalExporter(self.us_holidays)
        output = exporter.generate()
        lines = output.splitlines()
        for line in lines:
            if line.startswith("DTSTAMP:"):
                self.assertIn(
                    expected_timestamp,
                    line,
                    f"Expected DTSTAMP to contain {expected_timestamp}, but got {line}",
                )

    def test_valid_language_code(self):
        # Primary Code.
        self._assert_valid_language_code("th")
        self._assert_valid_language_code("pap")

        # Primary Code with Region.
        self._assert_valid_language_code("en_US")
        self._assert_valid_language_code("pap_AW")

    def test_invalid_language_code(self):
        # Invalid structures.
        self._assert_invalid_language_code("123-en")
        self._assert_invalid_language_code("en--US")

        # Capitalization.
        self._assert_invalid_language_code("EN-US")
        self._assert_invalid_language_code("en-us")
        self._assert_invalid_language_code("EN-us")

        # Over lang char limit.
        self._assert_invalid_language_code("polynesian")

        # Non-ASCII alphanum.
        self._assert_invalid_language_code("ไทย")

        # Gibberish.
        self._assert_invalid_language_code("abc-!@#")

        # Valid RFC 5646 codes but not ISO 639.
        self._assert_invalid_language_code("i-klingon")
        self._assert_invalid_language_code("es-419")
        self._assert_invalid_language_code("zh_Hant")
        self._assert_invalid_language_code("sl-rozaj")
        self._assert_invalid_language_code("de-CH-1996")
        self._assert_invalid_language_code("az-Latn-AZ")
        self._assert_invalid_language_code("en-US-u-co-emoji")
        self._assert_invalid_language_code("ja-JP-u-ca-japanese")
        self._assert_invalid_language_code("x-mobile")

    def test_show_language_combined_holidays_list(self):
        # HolidaySum init (language provided for both).
        my_holidays = country_holidays("MY", years=2024, language="en_US")
        combined_holidays = my_holidays + self.id_holidays
        self._assert_holidaysum_language(combined_holidays, "en-US")

        # HolidaySum add  (language provided for both).
        sg_holidays = country_holidays("SG", years=2024, language="en_US")
        combined_holidays += sg_holidays
        self._assert_holidaysum_language(combined_holidays, "en-US")

        # HolidaySum (one was not provide language, but default_language exists).
        jp_holidays = country_holidays("JP", years=2000, language="th")
        combined_holidays = self.th_holidays + jp_holidays
        self._assert_holidaysum_language(combined_holidays, "th")

    def test_show_language_true_language_code_none(self):
        # Neither language nor default_language param exists.
        nz_holidays = country_holidays("NZ", years=2024)
        self._assert_language_not_provided(nz_holidays)

        # Combined Holidays List, one of them is None -> language got set to None.
        self._assert_language_not_provided(nz_holidays + self.jp_holidays)

        # Combined Holidays List, different language -> language got set to None.
        self._assert_language_not_provided(self.th_holidays + self.jp_holidays)

    def test_multiple_holidays_same_date(self):
        # "วันพ่อแห่งชาติ" and "วันชาติ" are both on DEC 5th.
        output = self.th_exporter.generate()

        self.assertIn("SUMMARY:วันพ่อแห่งชาติ", output)
        self.assertIn("SUMMARY:วันชาติ", output)

    def test_single_holiday_multiple_date_continuous(self):
        # 3x "วันสงกรานต์", 1x "ชดเชยวันสงกรานต์".
        output = self.th_exporter.generate()

        songkran_count = output.count("SUMMARY:วันสงกรานต์\r\n")
        self.assertEqual(songkran_count, 1)
        self.assertIn("DTSTART;VALUE=DATE:20240413\r\n", output)
        self.assertIn("DURATION:P3D\r\n", output)

    def test_single_holiday_multiple_date_continuous_overlap(self):
        # "День міжнародної солідарності трудящих" x2
        # but 2005-05-01 got "Великдень (Пасха)" as well.
        ua_holidays = country_holidays("UA", years=2005, language="uk")
        output = ICalExporter(ua_holidays).generate()

        labor_day_count = output.count("SUMMARY:День міжнародної солідарності трудя\r\n щих\r\n")
        self.assertEqual(labor_day_count, 1)
        self.assertIn("DTSTART;VALUE=DATE:20050501\r\n", output)
        self.assertIn("DURATION:P2D\r\n", output)

    def test_single_holiday_multiple_date_cross_year_boundary(self):
        # Multiple-date holiday that crosses the beginning of the year
        # should be divided into two entries.
        il_holidays = country_holidays(
            "IL", years=(2024, 2025), categories=SCHOOL, language="en_US"
        )
        output = ICalExporter(il_holidays).generate()

        hanukkah_count = output.count("SUMMARY:Hanukkah\r\n")
        self.assertEqual(hanukkah_count, 3)
        self.assertIn("DTSTART;VALUE=DATE:20241226\r\nDURATION:P6D\r\n", output)
        self.assertIn("DTSTART;VALUE=DATE:20250101\r\nDURATION:P2D\r\n", output)

    def test_single_holiday_multiple_date_noncontinuous(self):
        # 2x "Eid al-Fitr", 2x "Eid al-Fitr Second Day".
        output = self.id_exporter.generate()

        eid_al_fitr_count = output.count("SUMMARY:Eid al-Fitr\r\n")
        self.assertEqual(eid_al_fitr_count, 2)
        eid_duration_count = output.count("DURATION:P1D\r\n")
        self.assertGreaterEqual(eid_duration_count, 2, "Expected at least 2 single-day events")

    def test_multiname_shared_start_different_run_lengths(self):
        # A 2-day run (AAA, Jan 1-2) shares its start date with a single-day
        # holiday (CCC, Jan 1). Every name must appear exactly once.
        hol = MockHolidays()
        hol[date(2024, 1, 1)] = "AAA"
        hol[date(2024, 1, 2)] = "AAA"
        hol[date(2024, 1, 1)] = "CCC"
        output = ICalExporter(hol).generate()

        self.assertEqual(output.count("SUMMARY:AAA\r\n"), 1)
        self.assertEqual(output.count("SUMMARY:CCC\r\n"), 1)
        self.assertIn("SUMMARY:AAA\r\nDTSTART;VALUE=DATE:20240101\r\nDURATION:P2D\r\n", output)
        self.assertIn("SUMMARY:CCC\r\nDTSTART;VALUE=DATE:20240101\r\nDURATION:P1D\r\n", output)

    def test_multiname_shared_date_drops_continuing_holiday(self):
        # AAA (1-day, Jan 1), BBB (2-day, Jan 1-2), CCC (1-day, Jan 2 only).
        # The merge loop advanced the date index by only the last name's run
        # length, over-advancing past Jan 2 and dropping CCC entirely.
        hol = MockHolidays()
        hol[date(2024, 1, 1)] = "AAA"
        hol[date(2024, 1, 1)] = "BBB"
        hol[date(2024, 1, 2)] = "BBB"
        hol[date(2024, 1, 2)] = "CCC"
        output = ICalExporter(hol).generate()

        self.assertEqual(output.count("SUMMARY:AAA\r\n"), 1)
        self.assertEqual(output.count("SUMMARY:BBB\r\n"), 1)
        self.assertEqual(output.count("SUMMARY:CCC\r\n"), 1)
        self.assertIn("SUMMARY:AAA\r\nDTSTART;VALUE=DATE:20240101\r\nDURATION:P1D\r\n", output)
        self.assertIn("SUMMARY:BBB\r\nDTSTART;VALUE=DATE:20240101\r\nDURATION:P2D\r\n", output)
        self.assertIn("SUMMARY:CCC\r\nDTSTART;VALUE=DATE:20240102\r\nDURATION:P1D\r\n", output)

    def test_generate_from_combined_holidays_list(self):
        # All 3 "New Year's Day" should be merged into 1 single instance.
        cn_holidays = country_holidays("CN", years=2024, language="en_US")
        jp_holidays = country_holidays("JP", years=2024, language="en_US")
        kr_holidays = country_holidays("KR", years=2024, language="en_US")
        east_asia_holidays = cn_holidays + jp_holidays + kr_holidays
        output = ICalExporter(east_asia_holidays).generate()

        new_years_day_count = output.count("SUMMARY:New Year's Day\r\n")
        self.assertEqual(new_years_day_count, 1)
        self.assertIn("DTSTART;VALUE=DATE:20240101\r\n", output)

    def test_escape_character_holiday_names(self):
        # Default case, no action taken.
        self._assert_special_char_handling("Fête Nationale", "Fête Nationale")

        # SINGLE QUOTES, no action taken.
        self._assert_special_char_handling("Single 'Quotes' Holiday", "Single 'Quotes' Holiday")

        # DOUBLE QUOTES, no action taken.
        self._assert_special_char_handling('Double "Quotes" Holiday', 'Double "Quotes" Holiday')

        # COMMA.
        self._assert_special_char_handling(
            "Dia de Portugal, de Camões e das Comunidades Portuguesas",
            "Dia de Portugal\\, de Camões e das Comunidades Portuguesas",
        )

        # COLON.
        self._assert_special_char_handling("Special: Holiday Event", "Special\\: Holiday Event")

        # BACKSLASH.
        self._assert_special_char_handling("Backslash\\Holiday", "Backslash\\\\Holiday")

        # SEMICOLON is used as a delimiter in HolidayBase (HOLIDAY_NAME_DELIMITER = "; "),
        # so a name with a semicolon gets split into two separate `VEVENT`s.
        self._assert_special_char_handling("Christmas; Celebration", "Celebration")

    def test_localized_holiday_names(self):
        output = self.jp_exporter.generate()

        self.assertIn("SUMMARY:元日\r\n", output)

    def test_empty_holidays(self):
        exporter = ICalExporter(country_holidays("TH", years=1800))
        output = exporter.generate()

        # iCalendar File Header.
        self.assertIn("BEGIN:VCALENDAR", output)
        self.assertIn("PRODID:", output)
        self.assertIn("VERSION:2.0", output)
        self.assertIn("CALSCALE:GREGORIAN", output)
        self.assertIn("X-WR-CALNAME:Thailand Public Holidays [th]", output)
        self.assertIn("END:VCALENDAR", output)

        # Verify no `VEVENT`s are generated for empty holiday set.
        self.assertNotIn("BEGIN:VEVENT", output)
        self.assertNotIn("DTSTAMP:", output)
        self.assertNotIn("UID:", output)
        self.assertNotIn("SUMMARY:", output)
        self.assertNotIn("DTSTART;", output)
        self.assertNotIn("DURATION:", output)
        self.assertNotIn("END:VEVENT", output)

    def test_line_folding_edge_cases(self):
        # 74 octets.
        line_74_bytes = "x" * 66
        self._assert_line_lengths(line_74_bytes)

        # 75 octets.
        exact_75_bytes = "x" * 72 + "あ"
        self._assert_line_lengths(exact_75_bytes)

        # 76 octets.
        needs_adjustment = "x" * 73 + "あ"
        self._assert_line_lengths(needs_adjustment)

    def test_long_holiday(self):
        # ASCII-only
        ascii_fold_test = (
            "Krungthepmahanakhon Amonrattanakosin Mahintharayutthaya Mahadilokphop "
            "Noppharatratchathaniburirom Udomratchaniwetmahasathan Amonphimanawatansathit "
            "Sakkathattiyawitsanukamprasit"
        )
        self._assert_line_lengths(ascii_fold_test)

        # UTF-8
        utf8_fold_test = (
            "กรุงเทพมหานคร อมรรัตนโกสินทร์ มหินทรายุธยา มหาดิลกภพ นพรัตนราชธานีบูรีรมย์ "
            "อุดมราชนิเวศน์มหาสถาน อมรพิมานอวตารสถิต สักกะทัตติยวิษณุกรรมประสิทธิ์"
        )
        self._assert_line_lengths(utf8_fold_test)

        # Emojis test (Unicode codepoints for emojis)
        emoji_fold_test = "🎉🎊🎈🎁🎀✨🌟🌈🍀🐶🐱🦄🐯🐯🦄💥🌍🌎🌏🎶🎵🎧🎤🎬🎼🎷🎸"
        self._assert_line_lengths(emoji_fold_test)

        # Multi-codepoint graphemes (combinations of accents and other modifiers)
        grapheme_fold_test = "áèîöũčñ𝒜𝒩𝒲👩‍🚀👨‍🍳👩‍🔬👨‍🎤👩‍🎨👨‍🚒"
        self._assert_line_lengths(grapheme_fold_test)

    def test_return_bytes(self):
        self._assert_byte_output(self.us_exporter, b"SUMMARY:New Year's Day")
        self._assert_byte_output(self.jp_exporter, b"SUMMARY:\xe5\x85\x83\xe6\x97\xa5")

    def test_crlf_line_endings(self):
        output = self.th_exporter.generate()

        lines = output.splitlines(keepends=True)
        for line in lines:
            self.assertTrue(
                line.endswith(CONTENT_LINE_DELIMITER), f"Line did not end with CRLF: {repr(line)}"
            )

    def _get_uids(self, output):
        return [line for line in output.split(CONTENT_LINE_DELIMITER) if line.startswith("UID:")]

    def test_unique_uid_generation(self):
        uids = self._get_uids(self.us_exporter.generate())

        self.assertEqual(len(uids), len(set(uids)), "Duplicate UIDs found in iCal output.")
        for uid in uids:
            self.assertRegex(uid, rf"^UID:[0-9a-f-]{{36}}@{UID_DOMAIN}$")

    def test_stable_uid_generation(self):
        uids = self._get_uids(self.us_exporter.generate())

        # Same exporter, 2nd generation.
        self.assertEqual(uids, self._get_uids(self.us_exporter.generate()))

        # New exporter and new holidays object.
        us_holidays = country_holidays("US", years=2024, language="en_US")
        self.assertEqual(uids, self._get_uids(ICalExporter(us_holidays).generate()))

        # Adding another year keeps the UIDs of existing events.
        self.assertEqual(
            uids,
            self._get_uids(
                ICalExporter(
                    country_holidays("US", years=(2024, 2025), language="en_US")
                ).generate()
            )[: len(uids)],
        )

        # Pinned value: this must never change between library versions.
        self.assertEqual(uids[0], f"UID:ea18f7f2-b503-595d-bebf-b1b244d31eb0@{UID_DOMAIN}")

    def test_uid_depends_on_identity(self):
        def first_uid(**kwargs):
            return self._get_uids(
                ICalExporter(country_holidays("US", years=2024, **kwargs)).generate()
            )[0]

        new_years_day_uid = first_uid()
        self.assertNotEqual(new_years_day_uid, first_uid(subdiv="CA"))
        self.assertNotEqual(new_years_day_uid, first_uid(categories=(PUBLIC, UNOFFICIAL)))
        self.assertNotEqual(new_years_day_uid, first_uid(language="th"))
        self.assertEqual(
            first_uid(categories=(PUBLIC, UNOFFICIAL)),
            first_uid(categories=(UNOFFICIAL, PUBLIC)),
        )

        # A renamed or moved holiday is a different event.
        hol = MockHolidays()
        hol[date(2024, 1, 1)] = "AAA"
        aaa_uid = self._get_uids(ICalExporter(hol).generate())[0]
        hol = MockHolidays()
        hol[date(2024, 1, 1)] = "BBB"
        self.assertNotEqual(aaa_uid, self._get_uids(ICalExporter(hol).generate())[0])
        hol = MockHolidays()
        hol[date(2024, 1, 2)] = "AAA"
        self.assertNotEqual(aaa_uid, self._get_uids(ICalExporter(hol).generate())[0])

        # A holiday that gains or loses a day is a different event.
        hol = MockHolidays()
        hol[date(2024, 1, 1)] = "AAA"
        hol[date(2024, 1, 2)] = "AAA"
        self.assertNotEqual(aaa_uid, self._get_uids(ICalExporter(hol).generate())[0])

    def test_calendar_name(self):
        def calendar_name(holidays):
            return ICalExporter(holidays).calendar_name

        self.assertEqual(ICalExporter(self.us_holidays).entity_name, "United States of America")
        self.assertEqual(
            calendar_name(self.us_holidays),
            "United States of America Public Holidays [en-US]",
        )
        self.assertEqual(
            calendar_name(country_holidays("US", years=2024, subdiv="CA")),
            "United States of America (CA) Public Holidays [en-US]",
        )
        self.assertEqual(
            calendar_name(country_holidays("MP", years=2024)),
            "Northern Mariana Islands Public Holidays [en-US]",
        )
        self.assertEqual(
            calendar_name(country_holidays("IL", years=2024, categories=SCHOOL)),
            "Israel School Holidays [he]",
        )
        self.assertEqual(
            calendar_name(country_holidays("US", years=2024, categories=(HALF_DAY, UNOFFICIAL))),
            "United States of America Half Day, Unofficial Holidays [en-US]",
        )
        # The default category comes first.
        self.assertEqual(
            calendar_name(country_holidays("US", years=2024, categories=(UNOFFICIAL, PUBLIC))),
            "United States of America Public, Unofficial Holidays [en-US]",
        )
        self.assertEqual(
            calendar_name(country_holidays("BE", years=2024, language="en_US")),
            "Belgium Public Holidays [en-US]",
        )
        self.assertEqual(
            calendar_name(financial_holidays("NYSE", years=2024)),
            "New York Stock Exchange Public Holidays [en-US]",
        )
        # Entities without a docstring name fall back to their codes.
        self.assertEqual(
            calendar_name(country_holidays("CN", years=2024) + country_holidays("JP", years=2024)),
            "CN, JP Public Holidays",
        )
        self.assertEqual(calendar_name(MockHolidays()), "Public Holidays [en]")

        self.assertEqual(calendar_name(MockGroupedHolidays()), "Public Holidays [en]")
        self.assertEqual(ICalExporter(MockGroupedHolidays()).entity_name, "")

    def test_calendar_name_property(self):
        output = self.th_exporter.generate()
        self.assertIn("X-WR-CALNAME:Thailand Public Holidays [th]\r\n", output)

        # Escaped and folded like any other TEXT value.
        east_asia_holidays = (
            country_holidays("CN", years=2024)
            + country_holidays("JP", years=2024)
            + country_holidays("KR", years=2024)
        )
        output = ICalExporter(east_asia_holidays).generate()
        self.assertIn("X-WR-CALNAME:CN\\, JP\\, KR Public Holidays\r\n", output)

        us_holidays = country_holidays(
            "US", years=2024, subdiv="CA", categories=(HALF_DAY, UNOFFICIAL), language="th"
        )
        output = ICalExporter(us_holidays).generate()
        self.assertIn(
            "X-WR-CALNAME:United States of America (CA) Half Day\\, Unofficial Holidays \r\n"
            " [th]\r\n",
            output,
        )

    def test_refresh_interval(self):
        output = ICalExporter(self.us_holidays, refresh_interval_weeks=1).generate()
        self.assertIn(
            "CALSCALE:GREGORIAN\r\n"
            "X-WR-CALNAME:United States of America Public Holidays [en-US]\r\n"
            "REFRESH-INTERVAL;VALUE=DURATION:P1W\r\n"
            "X-PUBLISHED-TTL:P1W\r\n"
            "BEGIN:VEVENT\r\n",
            output,
        )

    def test_invalid_refresh_interval(self):
        for refresh_interval_weeks in (0, -1, 1.5, True, "P1W"):
            with self.assertRaises(ValueError) as context:
                ICalExporter(self.us_holidays, refresh_interval_weeks=refresh_interval_weeks)
            self.assertEqual(
                str(context.exception),
                (
                    f"Invalid refresh interval: {refresh_interval_weeks}. "
                    "Expected a positive integer."
                ),
            )

    def test_save_ics_valid_path(self):
        with tempfile.TemporaryDirectory() as valid_path:
            file_path = Path(valid_path) / "test_calendar.ics"

            self.us_exporter.save_ics(file_path=file_path)
            self.assertTrue(file_path.exists(), f"File should be created at {file_path}")

    def test_save_ics_pathlib_path(self):
        with tempfile.TemporaryDirectory() as valid_path:
            file_path_1 = Path(valid_path) / "test_calendar_1.ics"
            self.us_exporter.save_ics(file_path=file_path_1)
            content_1 = [
                line
                for line in file_path_1.read_text().splitlines()
                if not line.startswith("DTSTAMP:")
            ]

            file_path_2 = Path(valid_path) / "test_calendar_2.ics"
            self.us_exporter.save_ics(file_path=str(file_path_2))
            content_2 = [
                line
                for line in file_path_2.read_text().splitlines()
                if not line.startswith("DTSTAMP:")
            ]

            self.assertEqual(content_1, content_2)

    def test_save_ics_empty_content(self):
        self.exporter.generate = MagicMock(return_value=b"")

        with tempfile.NamedTemporaryFile(suffix=".ics") as temp_file:
            with self.assertRaises(ValueError) as context:
                self.exporter.save_ics(file_path=temp_file.name)
            self.assertEqual(str(context.exception), "Generated content is empty or invalid.")

    def test_save_ics_file_overwrite(self):
        with tempfile.NamedTemporaryFile(suffix=".ics", delete=False) as temp_file:
            temp_file.write(b"Old content")
            temp_file.close()

            self.us_exporter.save_ics(file_path=temp_file.name)
            new_content = Path(temp_file.name).read_text()

            self.assertNotEqual(new_content, "Old content", "The file was not overwritten.")
            self.assertIn("BEGIN:VCALENDAR", new_content, "New content is not valid iCalendar")
            Path(temp_file.name).unlink()

    def test_save_ics_with_utf8_name(self):
        with tempfile.NamedTemporaryFile(
            prefix="test_ปฏิทิน", suffix=".ics", delete=False
        ) as temp_file:
            temp_file.close()

            self.th_exporter.save_ics(file_path=temp_file.name)
            self.assertTrue(
                Path(temp_file.name).exists(),
                "File should be created with special characters in the name.",
            )
            Path(temp_file.name).unlink()

    def test_holidays_category(self):
        single_category_holidays = country_holidays(
            "US", years=2024, categories=UNOFFICIAL, language="en_US"
        )
        output = ICalExporter(single_category_holidays).generate()
        self.assertIn("CATEGORIES:UNOFFICIAL", output)

        multi_category_holidays = country_holidays(
            "US", years=2024, categories=(HALF_DAY, UNOFFICIAL), language="en_US"
        )
        output = ICalExporter(multi_category_holidays).generate()
        self.assertNotIn("CATEGORIES:HALF_DAY", output)
        self.assertNotIn("CATEGORIES:UNOFFICIAL", output)


class TestIncrementalExport(TestCase):
    """Incremental publication with stable announcement ownership."""

    @staticmethod
    def _events(content):
        return parse_published_events(content)

    @staticmethod
    def _without_dtstamp(content):
        return [
            line
            for line in content.split(CONTENT_LINE_DELIMITER)
            if not line.startswith("DTSTAMP")
        ]

    def setUp(self):
        class IncrementalHolidays(HolidayBase):
            def __init__(self):
                super().__init__()
                self.language = "en"
                self.supported_languages = ("en",)

        self.holidays = IncrementalHolidays()
        self.exporter = ICalExporter(self.holidays)

    def test_announcement_uid_independent_of_text_and_dates(self):
        first = self.exporter.generate_incremental(
            [Announcement(12, "Warehouse closed", date(2024, 1, 6))]
        )
        second = self.exporter.generate_incremental(
            [Announcement(12, "Entrepôt fermé", date(2024, 1, 20))],
            first,
        )

        self.assertEqual(self._events(first)[0].uid, self._events(second)[0].uid)
        self.assertIn("SEQUENCE:1\r\n", second)

    def test_merged_owner_and_split(self):
        # The old full export published announcements 12 (Jan 6) and 19 (Jan 7)
        # as one two-day event because their names matched.
        self.holidays[date(2024, 1, 6)] = "Closed"
        self.holidays[date(2024, 1, 7)] = "Closed"
        legacy = self.exporter.generate()
        [merged] = self._events(legacy)
        merged_uid = merged.uid

        # 19 moves to the 10th; 12 is renamed. The merged UID stays with 12
        # and now covers only the 6th; 19 gets its own new UID on the 10th.
        v2 = self.exporter.generate_incremental(
            [
                Announcement(12, "Closed (updated)", date(2024, 1, 6)),
                Announcement(19, "Closed (updated)", date(2024, 1, 10)),
            ],
            legacy,
        )
        events = {event.start: event for event in self._events(v2)}

        self.assertEqual(len(events), 2)
        self.assertEqual(events[date(2024, 1, 6)].uid, merged_uid)
        self.assertEqual(events[date(2024, 1, 6)].duration_days, 1)
        self.assertEqual(events[date(2024, 1, 6)].announcement, 12)
        self.assertEqual(events[date(2024, 1, 6)].sequence, 1)
        self.assertNotEqual(events[date(2024, 1, 10)].uid, merged_uid)
        self.assertEqual(events[date(2024, 1, 10)].announcement, 19)
        self.assertEqual(events[date(2024, 1, 10)].sequence, 0)
        self.assertNotIn(date(2024, 1, 7), events)
        # The old two-day event must not survive as-is; the update narrows it.
        self.assertEqual(legacy.count("DURATION:P2D\r\n"), 1)

        # 19 moves back to the 7th and the names match again: the merged UID
        # covers both days once more and the 10th UID is cancelled.
        v3 = self.exporter.generate_incremental(
            [
                Announcement(12, "Closed", date(2024, 1, 6)),
                Announcement(19, "Closed", date(2024, 1, 7)),
            ],
            v2,
        )
        confirmed = [event for event in self._events(v3) if event.status == "CONFIRMED"]
        cancelled = [event for event in self._events(v3) if event.status == "CANCELLED"]

        self.assertEqual(len(confirmed), 1)
        self.assertEqual(confirmed[0].uid, merged_uid)
        self.assertEqual(confirmed[0].start, date(2024, 1, 6))
        self.assertEqual(confirmed[0].duration_days, 2)
        self.assertEqual(confirmed[0].sequence, 2)

        self.assertEqual(len(cancelled), 1)
        self.assertEqual(cancelled[0].uid, events[date(2024, 1, 10)].uid)
        self.assertEqual(cancelled[0].start, date(2024, 1, 10))
        self.assertEqual(cancelled[0].sequence, 1)

        # Re-sending the exact same batch is idempotent.
        v4 = self.exporter.generate_incremental(
            [
                Announcement(12, "Closed", date(2024, 1, 6)),
                Announcement(19, "Closed", date(2024, 1, 7)),
            ],
            v3,
        )
        self.assertEqual(self._without_dtstamp(v3), self._without_dtstamp(v4))

    def test_region_scopes_are_separate_events(self):
        v1 = self.exporter.generate_incremental(
            [
                Announcement(12, "Closed", date(2024, 1, 6), region="WH-A"),
                Announcement(19, "Closed", date(2024, 1, 6), region="WH-B"),
            ]
        )
        events = self._events(v1)

        self.assertEqual(len(events), 2)
        self.assertEqual({event.region for event in events}, {"WH-A", "WH-B"})
        self.assertEqual(len({event.uid for event in events}), 2)

        # A change in one scope does not disturb the other scope's event.
        v2 = self.exporter.generate_incremental(
            [
                Announcement(12, "Closed (new)", date(2024, 1, 6), region="WH-A"),
                Announcement(19, "Closed", date(2024, 1, 6), region="WH-B"),
            ],
            v1,
        )
        updated = {event.region: event for event in self._events(v2)}

        self.assertEqual(updated["WH-A"].sequence, 1)
        self.assertEqual(updated["WH-A"].summary, "Closed (new)")
        self.assertEqual(updated["WH-B"].sequence, 0)
        self.assertEqual(updated["WH-B"].summary, "Closed")

    def test_cancellation_of_removed_announcement(self):
        v1 = self.exporter.generate_incremental(
            [
                Announcement(12, "Closed", date(2024, 1, 6)),
                Announcement(19, "Closed", date(2024, 1, 10)),
            ]
        )
        v2 = self.exporter.generate_incremental(
            [Announcement(12, "Closed", date(2024, 1, 6))],
            v1,
        )
        removed = next(event for event in self._events(v1) if event.start == date(2024, 1, 10))
        cancellation = next(event for event in self._events(v2) if event.status == "CANCELLED")

        self.assertEqual(cancellation.uid, removed.uid)
        self.assertEqual(cancellation.sequence, 1)
        self.assertEqual(cancellation.start, date(2024, 1, 10))

    def test_removing_merged_owner_cancels_its_uid(self):
        # Announcement 12 owns the merged event; when it disappears, that UID
        # must be cancelled rather than handed over to announcement 19.
        v1 = self.exporter.generate_incremental(
            [Announcement(12, "Closed", [date(2024, 1, 6), date(2024, 1, 7)])]
        )
        v2 = self.exporter.generate_incremental(
            [Announcement(19, "Closed", date(2024, 1, 7))],
            v1,
        )
        [old] = self._events(v1)
        confirmed = [event for event in self._events(v2) if event.status == "CONFIRMED"]
        cancelled = [event for event in self._events(v2) if event.status == "CANCELLED"]

        self.assertEqual(len(confirmed), 1)
        self.assertNotEqual(confirmed[0].uid, old.uid)
        self.assertEqual(confirmed[0].start, date(2024, 1, 7))
        self.assertEqual(len(cancelled), 1)
        self.assertEqual(cancelled[0].uid, old.uid)

    def test_legacy_full_export_is_unchanged(self):
        self.holidays[date(2024, 1, 6)] = "Closed"
        self.holidays[date(2024, 1, 7)] = "Closed"
        legacy = self.exporter.generate()

        self.assertNotIn("SEQUENCE:", legacy)
        self.assertNotIn("X-HOLIDAYS-ANNOUNCEMENT", legacy)
        self.assertEqual(legacy.count("SUMMARY:Closed\r\n"), 1)
        self.assertIn("DURATION:P2D\r\n", legacy)

        # A legacy event can seed an incremental run and keep its UID.
        [published] = self._events(legacy)
        output = self.exporter.generate_incremental(
            [Announcement(12, "Closed", [date(2024, 1, 6), date(2024, 1, 7)])],
            legacy,
        )
        [event] = self._events(output)

        self.assertEqual(event.uid, published.uid)
        self.assertEqual(event.sequence, 0)

    def test_per_day_announcement_numbers(self):
        output = self.exporter.generate_incremental_for_days(
            [(date(2024, 1, 6), 12), (date(2024, 1, 7), 19)],
            "Closed",
        )
        [event] = self._events(output)

        self.assertEqual(event.start, date(2024, 1, 6))
        self.assertEqual(event.duration_days, 2)
        self.assertEqual(event.announcement, 12)

        # Only announcement 19 remains on the 7th: the merged owner UID is
        # cancelled and 19 keeps its own identity.
        follow_up = self.exporter.generate_incremental_for_days(
            [(date(2024, 1, 7), 19)],
            "Closed",
            published_events=output,
        )
        confirmed = [event for event in self._events(follow_up) if event.status == "CONFIRMED"]
        cancelled = [event for event in self._events(follow_up) if event.status == "CANCELLED"]

        self.assertEqual(len(confirmed), 1)
        self.assertEqual(confirmed[0].announcement, 19)
        self.assertEqual(len(cancelled), 1)
        self.assertEqual(cancelled[0].uid, event.uid)

    def test_sync_client_timeline(self):
        """Apply the prompt's timeline to a minimal RFC 5545 client store."""

        class Store:
            def __init__(self):
                self.events = {}

            def apply(self, content):
                for event in parse_published_events(content):
                    previous = self.events.get(event.uid)
                    if previous is None or (event.sequence, event.status == "CANCELLED") > (
                        previous.sequence,
                        previous.status == "CANCELLED",
                    ):
                        if event.status == "CANCELLED":
                            self.events.pop(event.uid, None)
                        else:
                            self.events[event.uid] = event

            def days(self):
                from datetime import timedelta

                return sorted(
                    {
                        event.start + timedelta(offset)
                        for event in self.events.values()
                        for offset in range(event.duration_days)
                    }
                )

        self.holidays[date(2024, 1, 6)] = "Closed"
        self.holidays[date(2024, 1, 7)] = "Closed"
        legacy = self.exporter.generate()

        store = Store()
        store.apply(legacy)
        self.assertEqual(store.days(), [date(2024, 1, 6), date(2024, 1, 7)])

        # 19 moves to the 10th and 12 is renamed: the 7th disappears.
        v2 = self.exporter.generate_incremental(
            [
                Announcement(12, "Closed (updated)", date(2024, 1, 6)),
                Announcement(19, "Closed (updated)", date(2024, 1, 10)),
            ],
            legacy,
        )
        store.apply(v2)
        self.assertEqual(store.days(), [date(2024, 1, 6), date(2024, 1, 10)])

        # 19 moves back to the 7th: the 10th disappears and the merged event
        # covers both days again.
        v3 = self.exporter.generate_incremental(
            [
                Announcement(12, "Closed", date(2024, 1, 6)),
                Announcement(19, "Closed", date(2024, 1, 7)),
            ],
            v2,
        )
        store.apply(v3)
        self.assertEqual(store.days(), [date(2024, 1, 6), date(2024, 1, 7)])

        # The same batch again is a no-op.
        v4 = self.exporter.generate_incremental(
            [
                Announcement(12, "Closed", date(2024, 1, 6)),
                Announcement(19, "Closed", date(2024, 1, 7)),
            ],
            v3,
        )
        store.apply(v4)
        self.assertEqual(store.days(), [date(2024, 1, 6), date(2024, 1, 7)])
        self.assertEqual(len(store.events), 1)

    def test_removing_an_earlier_run_keeps_later_run_uid(self):
        # Announcement 12 covers Jan 6 and Jan 8 (two runs).
        v1 = self.exporter.generate_incremental(
            [Announcement(12, "Closed", [date(2024, 1, 6), date(2024, 1, 8)])]
        )
        by_start = {event.start: event for event in self._events(v1)}
        self.assertEqual(by_start[date(2024, 1, 6)].ordinal, 0)
        self.assertEqual(by_start[date(2024, 1, 8)].ordinal, 1)

        # Removing the Jan 6 run must keep Jan 8's own UID and cancel Jan 6's,
        # not renumber Jan 8 into the removed run's identity.
        v2 = self.exporter.generate_incremental(
            [Announcement(12, "Closed", date(2024, 1, 8))],
            v1,
        )
        confirmed = [event for event in self._events(v2) if event.status == "CONFIRMED"]
        cancelled = [event for event in self._events(v2) if event.status == "CANCELLED"]

        self.assertEqual(len(confirmed), 1)
        self.assertEqual(confirmed[0].start, date(2024, 1, 8))
        self.assertEqual(confirmed[0].uid, by_start[date(2024, 1, 8)].uid)
        self.assertEqual(len(cancelled), 1)
        self.assertEqual(cancelled[0].uid, by_start[date(2024, 1, 6)].uid)

    def test_sequence_is_monotonic_across_reschedules(self):
        announcements = [Announcement(12, "Closed", date(2024, 1, 6))]
        output = self.exporter.generate_incremental(announcements)
        self.assertEqual(self._events(output)[0].sequence, 0)

        for offset, expected in ((1, 1), (2, 2), (5, 3)):
            output = self.exporter.generate_incremental(
                [Announcement(12, "Closed", date(2024, 1, 6 + offset))],
                output,
            )
            self.assertEqual(self._events(output)[0].sequence, expected)

        # Deriving from the original output again is stable, not cumulative.
        self.assertEqual(
            self.exporter.generate_incremental(
                [Announcement(12, "Closed", date(2024, 1, 7))],
                self.exporter.generate_incremental(announcements),
            ),
            self.exporter.generate_incremental(
                [Announcement(12, "Closed", date(2024, 1, 7))],
                self.exporter.generate_incremental(announcements),
            ),
        )

    def test_noncontiguous_runs_get_distinct_uids(self):
        # One announcement number on two separate date ranges.
        output = self.exporter.generate_incremental(
            [
                Announcement(12, "Closed", date(2024, 1, 6)),
                Announcement(12, "Closed", date(2024, 1, 20)),
            ]
        )
        events = self._events(output)

        self.assertEqual(len(events), 2)
        self.assertEqual(len({event.uid for event in events}), 2)
        self.assertEqual({event.announcement for event in events}, {12})
        self.assertEqual({event.ordinal for event in events}, {0, 1})

    def test_parse_published_events_round_trip(self):
        output = self.exporter.generate_incremental(
            [Announcement(12, "Closed, really: yes", date(2024, 1, 6), region="WH-A")]
        )
        [event] = self._events(output)

        self.assertEqual(event.summary, "Closed, really: yes")
        self.assertEqual(event.region, "WH-A")
        self.assertEqual(event.announcement, 12)

    def test_invalid_announcements(self):
        with self.assertRaises(ValueError):
            self.exporter.generate_incremental([Announcement("", "Closed", date(2024, 1, 6))])
        with self.assertRaises(ValueError):
            self.exporter.generate_incremental(
                [Announcement(12, "Closed", [])],
            )
        with self.assertRaises(ValueError):
            self.exporter.generate_incremental(
                [
                    Announcement(12, "Closed", date(2024, 1, 6)),
                    Announcement(12, "Other", date(2024, 1, 6)),
                ]
            )

    def test_save_incremental_ics(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "update.ics"
            self.exporter.save_incremental_ics(
                path,
                [Announcement(12, "Closed", date(2024, 1, 6))],
            )

            self.assertTrue(path.exists())
            self.assertIn(b"STATUS:CONFIRMED", path.read_bytes())
