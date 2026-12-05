"""
Wind Report Calibration

Combine two days of wind direction and speed pairs into weighted
vectors, assign the resultant to half-open direction sectors and
enumerate which sector pairings the two daily reports can show
simultaneously when each instrument shares a single correction
angle across both days.

Meteorological data provided by Meteostat (https://dev.meteostat.net)
under the terms of the Creative Commons Attribution-NonCommercial
4.0 International Public License.

The code is licensed under the MIT license.
"""

from math import sin, cos, atan2, hypot, radians, degrees
from itertools import product

# Sector label used when the weighted resultant is the zero vector
# and no direction can be determined
UNDETERMINED = 'undetermined'

# Relative magnitude below which a resultant counts as zero vector
_ZERO_TOLERANCE = 1e-9


class Sector:

    """
    Half-open wind direction sector [start, end) in degrees.
    Sectors may wrap across north, e.g. Sector('N', 350, 20).
    """

    def __init__(self, name, start, end):

        if not 0 <= start < 360:
            raise ValueError('Sector start must be in [0, 360)')
        if not 0 < end <= 360:
            raise ValueError('Sector end must be in (0, 360]')
        if start == end:
            raise ValueError('Sector start and end must differ')

        self.name = name
        self.start = float(start)
        self.end = float(end)

    def contains(self, angle):

        """
        Check if a direction in degrees falls into the sector
        """

        angle = angle % 360

        if self.start < self.end:
            return self.start <= angle < self.end

        return angle >= self.start or angle < self.end


class Instrument:

    """
    An instrument with a station weight, a correction angle range
    shared by both days and one (direction, speed) pair per day.
    Direction may be None if the instrument lost it.
    """

    def __init__(self, name, weight, correction, day1, day2):

        lo, hi = correction

        if lo > hi:
            raise ValueError('Correction range lower bound exceeds upper bound')

        self.name = name
        self.weight = weight
        self.correction = (float(lo), float(hi))
        self.days = (self._reading(day1), self._reading(day2))

    @staticmethod
    def _reading(pair):

        direction, speed = pair

        if speed < 0:
            raise ValueError('Wind speed cannot be negative')

        if direction is not None:
            direction = float(direction) % 360

        return (direction, float(speed))


def _resultant(instruments, deltas, day):

    """
    Weighted vector sum of all usable (direction, speed) pairs of
    one day. Returns north and east components, the number of pairs
    actually used and the total magnitude of the used pairs.
    """

    north = 0.0
    east = 0.0
    used = 0
    total = 0.0

    for instrument, delta in zip(instruments, deltas):

        direction, speed = instrument.days[day]

        # Positive speed without direction is not calm and is dropped
        if speed > 0 and direction is None:
            continue

        # Zero speed is a valid calm record
        used += 1
        magnitude = instrument.weight * speed
        total += abs(magnitude)

        if magnitude:
            angle = radians((direction + delta) % 360)
            north += magnitude * cos(angle)
            east += magnitude * sin(angle)

    return north, east, used, total


def _direction(north, east, total):

    """
    Direction of a resultant vector in degrees, measured clockwise
    from north. Returns None for a zero vector.
    """

    if hypot(east, north) <= _ZERO_TOLERANCE * total:
        return None

    return degrees(atan2(east, north)) % 360


def _sector_of(direction, sectors):

    for sector in sectors:
        if sector.contains(direction):
            return sector.name

    raise ValueError('Sectors do not cover the full circle')


def daily_report(instruments, deltas, sectors):

    """
    Build the two daily reports for one set of correction angles.
    Each report holds the sector, the resultant direction (None for
    a zero vector) and the number of pairs actually used.
    """

    if len(deltas) != len(instruments):
        raise ValueError('Need exactly one correction angle per instrument')

    reports = []

    for day in (0, 1):

        north, east, used, total = _resultant(instruments, deltas, day)
        direction = _direction(north, east, total)
        sector = UNDETERMINED if direction is None else _sector_of(
            direction, sectors)

        reports.append({
            'sector': sector,
            'direction': direction,
            'used': used
        })

    return reports


def _grid(lo, hi, step):

    """
    Correction angles to probe for one instrument, always including
    both bounds of the range
    """

    values = []
    current = lo

    while current < hi - 1e-12:
        values.append(round(current, 9))
        current += step

    values.append(round(hi, 9))

    return values


def enumerate_reports(instruments, sectors, step=1.0, max_grid=10000000):

    """
    Enumerate which sector pairings the two daily reports can show
    simultaneously. Each instrument uses a single correction angle
    from its range on both days. Returns a dict keyed by the sector
    pairing (day 1, day 2). Every entry holds a calibration table of
    correction values that realize the pairing on both days, the
    observed bounds per instrument and the number of pairs actually
    used on each day. The step sets the probing resolution in
    degrees; smaller steps find narrower feasible regions.
    """

    if step <= 0:
        raise ValueError('Step must be positive')

    grids = [_grid(lo, hi, step) for lo, hi in
             (instrument.correction for instrument in instruments)]

    size = 1
    for grid in grids:
        size *= len(grid)
    if size > max_grid:
        raise ValueError(
            'Grid of ' + str(size) + ' combinations exceeds max_grid, ' +
            'increase the step')

    # Used pairs do not depend on the correction angles
    used = tuple(
        _resultant(instruments, [grid[0] for grid in grids], day)[2]
        for day in (0, 1))

    combos = {}

    for deltas in product(*grids):

        reports = daily_report(instruments, deltas, sectors)
        key = (reports[0]['sector'], reports[1]['sector'])

        if key not in combos:
            combos[key] = {
                'table': [],
                'bounds': {instrument.name: [None, None]
                           for instrument in instruments},
                'used': used
            }

        combo = combos[key]
        row = {}

        for instrument, delta in zip(instruments, deltas):
            row[instrument.name] = delta
            bounds = combo['bounds'][instrument.name]
            if bounds[0] is None or delta < bounds[0]:
                bounds[0] = delta
            if bounds[1] is None or delta > bounds[1]:
                bounds[1] = delta

        combo['table'].append(row)

    for combo in combos.values():
        combo['bounds'] = {name: tuple(bounds) for name, bounds
                           in combo['bounds'].items()}

    return combos
