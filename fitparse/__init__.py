#!/usr/bin/env python

# Make classes available
from fitparse.base import FitFile, FitFileDecoder, UncachedFitFile, \
                          FitParseError, CacheMixin, DataProcessorMixin
from fitparse.records import DataMessage
from fitparse.processors import FitFileDataProcessor, StandardUnitsDataProcessor
from fitparse.units import (
    MPS_TO_KMH_FACTOR,
    METERS_PER_SECOND,
    KILOMETERS_PER_HOUR,
    SPEED_CONVERTED,
    SPEED_ALREADY_KMH,
    SPEED_UNIT_UNVERIFIED,
    SPEED_OTHER_UNIT,
    EVIDENCE_DECLARATION,
    EVIDENCE_FIELD_UNITS,
    EVIDENCE_PROFILE,
    SpeedUnitRegistry,
    SpeedUnitAudit,
    SpeedElementAudit,
    UnitConversionAudit,
    ConversionAudit,
    normalize_speed_unit,
    apply_speed_factor,
    speed_to_kmh,
    kmh_entry,
    audit_speed_field,
)


__version__ = '1.2.0'
