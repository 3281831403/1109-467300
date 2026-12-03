import os
from . import recordtypes as rt
from .recordreader import RecordReader


class StringTable(object):
    def __init__(self, fp, rich_text=False):
        self._fp = fp
        self._rich_text = rich_text
        self._parse()

    def __enter__(self):
        return self

    def __exit__(self, type, value, traceback):
        self.close()

    def __getitem__(self, key):
        return self._strings[key]

    def _parse(self):
        strings = list()
        rich_strings = list()
        self._fp.seek(0, os.SEEK_SET)
        for rectype, rec in RecordReader(self._fp):
            if rectype == rt.SST_ITEM:
                strings.append(rec.t)
                rich_strings.append(rec.rich if self._rich_text else None)
            elif rectype == rt.END_SST:
                break
        self._strings = strings
        self._rich_strings = rich_strings

    def get_string(self, idx):
        return self._strings[idx]

    def get_rich_string(self, idx):
        """Get the rich shared string at the index, or None for plain text."""
        return self._rich_strings[idx]

    def close(self):
        self._fp.close()
