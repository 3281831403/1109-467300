# GcodeParser

A simple gcode parser that can be used to parse a gcode file into python `GcodeLine` objects.

The structure of the python object is:

`G1 X10 Y-2.5 ; this is a comment`

```python
GcodeLine(
  command = ('G', 1),
  params = {'X': 10, 'Y': -2.5},
  comment = 'this is a comment',
  line_index = 0,
  type = Commands.MOVE # Commands.MOVE, Commands.COMMENT, Commands.OTHER, Commands.TOOLCHANGE
)
```

## Install

```
pip install gcodeparser
```

Alternatively:

```
pip install -e "git+https://github.com/AndyEveritt/GcodeParser.git@master#egg=gcodeparser"
```

## Usage

```python
from gcodeparser import parse_gcode_lines

# Recommended: iterate over lines in a file
with open('my_gcode.gcode', 'r') as f: # note that file should be open during iteration
    for line in parse_gcode_lines(f, include_comments=False):
        print(line)

# Alternative: open gcode file and parse lines into a list without iteration
with open('my_gcode.gcode', 'r') as f:
    lines = list(parse_gcode_lines(f, include_comments=False))

# Also, we can convert string to parsed lines
with open('my_gcode.gcode', 'r') as f:
    gcode = f.read()
lines = list(parse_gcode_lines(gcode, include_comments=False))
```

_output:_

```py
[GcodeLine(command=('G', 10), params={'P': 0, 'R': 0, 'S': 0}, comment='sets the standby temperature'),
 GcodeLine(command=('G', 29), params={'S': 1}, comment=''),
 GcodeLine(command=('T', 0), params={}, comment=''),
 GcodeLine(command=('G', 21), params={}, comment='set units to millimeters'),
 GcodeLine(command=('G', 90), params={}, comment='use absolute coordinates'),
 GcodeLine(command=('M', 83), params={}, comment='use relative distances for extrusion'),
 GcodeLine(command=('G', 1), params={'E': -0.6, 'F': 3600.0}, comment=''),
 GcodeLine(command=('G', 1), params={'Z': 0.45, 'F': 7800.0}, comment=''),
 GcodeLine(command=('G', 1), params={'Z': 2.35}, comment=''),
 GcodeLine(command=('G', 1), params={'X': 119.575, 'Y': 89.986}, comment=''),
 GcodeLine(command=('G', 1), params={'Z': 0.45}, comment=''),
 GcodeLine(command=('G', 1), params={'E': 0.6, 'F': 3600.0}, comment=''),
 GcodeLine(command=('G', 1), params={'F': 1800.0}, comment=''),
 GcodeLine(command=('G', 1), params={'X': 120.774, 'Y': 88.783, 'E': 0.17459}, comment=''),
 GcodeLine(command=('G', 1), params={'X': 121.692, 'Y': 88.145, 'E': 0.11492}, comment=''),
 GcodeLine(command=('G', 1), params={'X': 122.7, 'Y': 87.638, 'E': 0.11596}, comment=''),
 GcodeLine(command=('G', 1), params={'X': 123.742, 'Y': 87.285, 'E': 0.11317}, comment=''),
 ...
]
```

### Include Comments

`parse_gcode_lines()` takes a second argument called `include_comments` which defaults to `False`. If this is set to `True` then any line from the gcode file which only contains a comment will also be included in the output.

```python
from gcodeparser import parse_gcode_lines

gcode = """G1 X1 ; this comment is always included
; this comment will only be included if `include_comments=True`"""

lines = list(parse_gcode_lines(gcode, include_comments=True))
```

If `include_comments` is `True` then the comment line will be in the form of:

```python
GcodeLine(
  command = (';', None),
  params = {},
  comment = 'this comment will only be included if `include_comments=True`',
)
```

### Convert Command Tuple to String

The `GcodeLine` class has a property `command_str` which will return the command tuple as a string. ie `('G', 91)` -> `"G91"`.

### Changing back to Gcode String

The `GcodeLine` class has a property `gcode_str` which will return the equivalent gcode string.

> This was called `to_gcode()` in version 0.0.6 and before.

### Retrieving Params

To retrieve a param, use the method `get_param(param: str, return_type=None, default=None)` which
returns the value of the param if it exists, otherwise it will the `default` value.
If `return_type` is set, the return value will be type cast.

```python
line.get_param('X')
```

### Updating Params

To update a param, use the method `update_param(param: str, value: int | float)`

```python
line.update_param('X', 10)
```

If the param does not exist, it will return `None` else it will return the updated value.

### Deleting Params

To delete a param, use the method `delete_param(param: str)`

```python
line.delete_param('X')
```

### Converting to DataFrames

If for whatever reason you want to convert your list of `GcodeLine` objects into a pandas dataframe:

```python
from gcodeparser import parse_gcode_lines
import pandas as pd

with open('my_gcode.gcode', 'r') as f:
    lines = list(parse_gcode_lines(f))
df = pd.DataFrame(lines)
```

## Movement Coordinate Ledger

Bed photos are annotated in **machine coordinates**, while print logs only show
**workpiece coordinates** after a `G92` origin change. `gcodeparser.ledger`
replays the ordinary `GcodeLine` stream and emits one ledger row per actual
`G0`/`G1` action with its true machine start/end, the source line and the
command's ordinal inside that line, plus the displayed workpiece coordinates.

The state starts at all-zero machine coordinates, millimetres (`G21`) and
absolute mode (`G90`). Supported semantics:

- `G0`/`G1`: movement rows. Unwritten axes keep their current machine position.
- `G20`/`G21`: inches (`×25.4`) / millimetres for every coordinate word that follows.
- `G90`/`G91`: absolute targets are resolved as `machine = workpiece + G92 offset`;
  relative words are displacements from the current machine position.
- `G92 X.. Y.. Z..`: declares the current machine position as the given workpiece
  coordinate for the named axes only. A `G92 X0` while the machine is at `X100`
  sets the X offset to `100`; the machine does not move and Y's origin is untouched.

Mode/origin switches are emitted as `events` (with line and in-line command
ordinal) so a plotter can mark a mode change without drawing a phantom segment.
Rows are never deduplicated by position: two actions reaching the same point
still produce two independent ledger rows.

```python
from gcodeparser import build_movement_ledger

gcode = """\
G0 X100
G92 X0 G91 G20 G1 X1
G90 G21 G1 X20
"""

ledger = build_movement_ledger(gcode)
for move in ledger.movements:
    print(move.line_number, move.command_number, move.command,
          move.start, "->", move.end)
# 1 1 G0  {'X': 0.0, 'Y': 0.0, 'Z': 0.0} -> {'X': 100.0, ...}
# 2 4 G1  {'X': 100.0, ...} -> {'X': 125.4, ...}   # 1 inch relative
# 3 3 G1  {'X': 125.4, ...} -> {'X': 120.0, ...}   # X20 workpiece + offset 100

print(ledger.to_json())   # full ledger: movements + events + stop info
print(ledger.to_csv())    # flat CSV ledger
```

`build_movement_ledger()` accepts gcode text, a file-like object, a path to a
local `.gcode` file (or use `build_ledger_from_file()`), or an iterable of
`GcodeLine` objects produced by `parse_gcode_lines()`.

### Stopping at unregistered origin commands

If the record contains an unregistered device command that can change the
origin — an unknown command carrying an `X`/`Y`/`Z` field, or a known frame
command such as `G10`, `G28`, `G54`–`G59` or `M206` — the ledger stops at that
command and records a `LedgerStop` with the line, in-line command ordinal,
command and affected fields. Movements before the stop stay valid; later
absolute points are not guessed. Register a vendor zero command explicitly, or
use strict mode:

```python
ledger = build_movement_ledger(path, origin_commands=["M900"])  # caller-registered
ledger = build_movement_ledger(path, strict_unhandled=True)     # stop on any unknown command
```

### Command line

```bash
python -m gcodeparser.ledger record.gcode                 # human-readable table
python -m gcodeparser.ledger record.gcode --format json   # machine-readable JSON
python -m gcodeparser.ledger record.gcode --format csv    # CSV ledger
python ledger.py record.gcode -o ledger.csv               # root wrapper, format from suffix
python -m gcodeparser.ledger record.gcode --origin-command M900 --fail-on-stop
```

A worked example lives in `examples/hotbed_photo_scenario.gcode` (with generated
`examples/hotbed_photo_ledger.csv` and `examples/hotbed_photo_ledger.json`),
and the full semantic contract is covered by `test/test_movement_ledger.py`.
