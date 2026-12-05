"""
Example: Which wind direction sectors can two daily reports show?

One instrument reads 350 and 10 degrees on two days with positive
speeds. Its correction angle is uncertain between -15 and +15
degrees, but the same angle applies to both days. Sectors are
half-open: northwest [330, 360) and northeast [0, 30).

The code is licensed under the MIT license.
"""

from meteostat.windreport import (
    Sector,
    Instrument,
    enumerate_reports
)

# Half-open sectors around north
sectors = [Sector('NW', 330, 360), Sector('NE', 0, 30)]

# One instrument, weight 1, correction -15 to +15 degrees,
# day 1 reads 350 degrees, day 2 reads 10 degrees
instruments = [
    Instrument('A', 1, (-15, 15), (350, 5), (10, 5))
]

# Enumerate the sector pairings the two daily reports can show
combos = enumerate_reports(instruments, sectors)

for pairing, combo in combos.items():
    print(
        pairing,
        'corrections', combo['bounds'],
        'used pairs', combo['used'])
    for row in combo['table']:
        print('  ', row)
