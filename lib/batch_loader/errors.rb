# frozen_string_literal: true

class BatchLoader
  NoBatchError = Class.new(StandardError) unless const_defined?(:NoBatchError, false)
  ExportClosedError = Class.new(StandardError) unless const_defined?(:ExportClosedError, false)
  ExportEndedError = ExportClosedError unless const_defined?(:ExportEndedError, false)
  ExportClosed = ExportClosedError unless const_defined?(:ExportClosed, false)
  ClosedError = ExportClosedError unless const_defined?(:ClosedError, false)
  NoExportError = Class.new(ExportClosedError) unless const_defined?(:NoExportError, false)
end
