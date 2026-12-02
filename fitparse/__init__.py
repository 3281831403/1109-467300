#!/usr/bin/env python

# Make classes available
from fitparse.base import FitFile, FitFileDecoder, UncachedFitFile, \
                          FitParseError, CacheMixin, DataProcessorMixin
from fitparse.records import DataMessage
from fitparse.processors import FitFileDataProcessor, StandardUnitsDataProcessor
from fitparse.receipts import (
    FieldProcessingReceipt, FieldReceipt, MessageProcessingReceipt,
    MessageReceipt, ProcessingReport, ProcessingReportConfig,
    ProcessingStage, ProcessingStageResult, ProcessingStatus,
    Receipt, ReceiptCollection, ReceiptConfig, ReportConfig, ReportReceipt,
    StageResult, StageReceipt, depends_on,
)


__version__ = '1.2.0'
