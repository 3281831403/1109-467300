import sys
PY3 = sys.version_info[0] == 3

if PY3:
    def int_from_byte(b):
        return b
    text_type = str
    unichr = chr
else:
    int_from_byte = ord
    text_type = unicode  # noqa: F821
    unichr = unichr  # noqa: F821
