"""
GNSS position-quality example.

Shows how to derive local-axis quality from an oriented GST sentence and how
to reconcile legacy (no-orient) rounded records that share a mounting base.

Usage: python -m examples.qualitytable
"""

from pynmeagps import (
    GSTQuality,
    LocalAxes,
    Precision,
    QualityRecord,
    QualityTable,
)

# A port chart frame rotated 30 degrees clockwise from east/north.
AXES = LocalAxes.rotated_from_east_north(30, x_name="chart_x", y_name="chart_y")

# Modern receiver: full GST ellipse is available.
GST = "$GNGST,103607.00,38,60,38,89,15,24,31*63"


def oriented_example():
    """Project a full GST ellipse onto the rotated chart axes."""

    quality = GSTQuality.from_sentence(GST, axes=AXES, source="primary")
    print("oriented GST")
    print(f"  sentence: {quality.sentence}")
    print(f"  reported: {quality.reported}")
    print(f"  chart std: x={quality.std_x:.4f}, y={quality.std_y:.4f}")
    print(f"  bounds:    x={quality.bounds_x}, y={quality.bounds_y}")


def legacy_example():
    """Solve two legacy records with a shared, unknown base orientation."""

    legacy = QualityRecord(
        "legacy-1",
        1.0,
        0.4,
        0.89,
        0.61,
        sentence="$GNGST,103607.00,38,1.0,0.4,,0.89,0.61,31*6E",
        precision=Precision(0.01),
        base="mast-1",
    )
    # A later record with a definite orientation removes the mirror branch.
    reference = QualityRecord(
        "reference",
        0.4,
        0.2,
        0.4,
        0.2,
        sentence="$GNGST,... (definite orientation)",
        orient=30.0,
        precision=Precision(0.01),
        base="mast-1",
    )
    table = QualityTable([legacy, reference], axes=AXES, limit=0.95)
    print("\nlegacy table")
    print(f"  common base intervals: {table.common_azimuths}")
    print(f"  conflicts: {table.conflicting_sentences}")
    for row in table.rows:
        print(
            f"  {row.source}: {row.status.value} "
            f"x={row.x_bounds} y={row.y_bounds}"
        )


if __name__ == "__main__":
    oriented_example()
    legacy_example()
