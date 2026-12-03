import os.path
from unittest import TestCase
from pyxlsb2.stringtable import StringTable
from pyxlsb2.richtext import RichTextRun

PARTS = os.path.join('test_files', 'parts')


class RichStringTableTestCase(TestCase):
    def setUp(self):
        self.rich = StringTable(
            open(os.path.join(PARTS, 'richSharedStrings.bin'), 'rb'),
            rich_text=True)
        self.plain = StringTable(
            open(os.path.join(PARTS, 'richSharedStrings.bin'), 'rb'),
            rich_text=False)

    def tearDown(self):
        self.rich.close()
        self.plain.close()

    def test_display_text_is_always_kept(self):
        self.assertEqual(self.rich.get_string(0), 'A\U0002000BB')
        self.assertEqual(self.rich.get_string(1), 'A\U0002000BB')
        self.assertEqual(self.rich.get_string(2), 'PLAIN')

    def test_actual_runs_are_extracted(self):
        first = self.rich.get_rich_string(0)
        self.assertEqual(first.runs, [RichTextRun(3, 7)])
        second = self.rich.get_rich_string(1)
        self.assertEqual(second.runs, [RichTextRun(3, 0)])

    def test_plain_string_has_no_runs(self):
        self.assertIsNone(self.rich.get_rich_string(2).runs)

    def test_rich_extraction_is_opt_in(self):
        self.assertIsNone(self.plain.get_rich_string(0))
        self.assertEqual(self.plain.get_string(0), 'A\U0002000BB')

    def test_surrogate_split_string_only_flags_that_string(self):
        with open(os.path.join(PARTS, 'surrogateSharedStrings.bin'), 'rb') as fp:
            table = StringTable(fp, rich_text=True)
        self.assertEqual(table.get_string(0), 'X\U0002000BBY')
        self.assertEqual(table.get_rich_string(0).runs,
                         [RichTextRun(2, 7)])
        # The neighbouring shared string keeps its original index and text.
        self.assertEqual(table.get_string(1), 'OK')
        table.close()
