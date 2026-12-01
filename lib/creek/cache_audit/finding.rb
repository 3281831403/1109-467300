# frozen_string_literal: true

module Creek
  class CacheAudit
    # One audit verdict for a single formula cell.
    #
    # status:
    #   :valid - the approved cached value still matches every input and
    #            can keep being used as the warehouse value
    #   :stale - an input (or the formula itself) changed, the spreadsheet
    #            provider must refresh the cached value
    #   :error - the cache cannot be judged; reason_codes explains why
    Finding = Struct.new(:sheet, :ref, :status, :reason_codes, :reasons,
                         :evidence, :approved_cache, :revised_cache,
                         keyword_init: true) do
      def key
        "#{sheet}!#{ref}"
      end

      def valid?
        status == :valid
      end

      def stale?
        status == :stale
      end

      def error?
        status == :error
      end
    end
  end
end
