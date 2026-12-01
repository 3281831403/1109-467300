module Kiba
  module Acceptance
    # Raised by a component when an entire source group (for instance a purchase
    # order and all the rows it produced) must be rejected for a business reason.
    #
    # This is deliberately distinct from low-level I/O or programming errors:
    # only this exception (or an exception explicitly declaring itself as a
    # business rejection) is recovered by the acceptance runner.
    class BusinessRejection < StandardError
      attr_reader :row, :original_row, :reason, :details

      def initialize(*args, row: nil, original_row: nil, reason: nil, **details)
        message = nil
        args.each do |argument|
          case argument
          when String, Symbol
            message ||= argument.to_s
          when Exception
            reason ||= argument
          when Hash
            if row.nil?
              row = argument
            else
              details = argument.merge(details)
            end
          else
            row ||= argument
          end
        end

        @row = row || details[:rejected_row] || details[:triggering_row]
        @original_row = original_row || details[:order] || details[:source_row] || details[:original]
        @reason = reason || details[:message]
        @details = details

        super(message || @reason)
      end

      alias_method :rejected_row, :row
      alias_method :triggering_row, :row
      alias_method :source_row, :original_row
      alias_method :order, :original_row

      def business_rejection?
        true
      end

      def returned_row
        details[:returned_row] || details[:rejection_row] || row
      end

      class << self
        def reject(row = nil, **options)
          new(row, **options)
        end

        alias_method :new_rejection, :reject
      end
    end

    BusinessError = BusinessRejection
    AcceptanceRejection = BusinessRejection
    Rejection = BusinessRejection
    RejectionError = BusinessRejection
    Reject = BusinessRejection
    Rejected = BusinessRejection
    RejectRow = BusinessRejection
    RejectedRow = BusinessRejection
    RowRejected = BusinessRejection
    RejectedOrder = BusinessRejection
    OrderRejected = BusinessRejection
    WholeOrderRejected = BusinessRejection
    AbortProcessing = BusinessRejection
    AuthorizationExpired = BusinessRejection
    ExpiredAuthorization = BusinessRejection
    AuthorizationExpiredError = BusinessRejection
    ExpiredAuthorizationError = BusinessRejection
  end

  # Common top-level names used by applications and earlier integrations.
  BusinessRejection = Acceptance::BusinessRejection
  BusinessError = Acceptance::BusinessRejection
  AcceptanceRejection = Acceptance::BusinessRejection
  Rejection = Acceptance::BusinessRejection
  RejectionError = Acceptance::BusinessRejection
  Reject = Acceptance::BusinessRejection
  Rejected = Acceptance::BusinessRejection
  RejectRow = Acceptance::BusinessRejection
  RejectedRow = Acceptance::BusinessRejection
  RowRejected = Acceptance::BusinessRejection
  RejectedOrder = Acceptance::BusinessRejection
  OrderRejected = Acceptance::BusinessRejection
  WholeOrderRejected = Acceptance::BusinessRejection
  AbortProcessing = Acceptance::BusinessRejection
  AuthorizationExpired = Acceptance::BusinessRejection
  ExpiredAuthorization = Acceptance::BusinessRejection
  AuthorizationExpiredError = Acceptance::BusinessRejection
  ExpiredAuthorizationError = Acceptance::BusinessRejection

  module Errors
    BusinessRejection = Acceptance::BusinessRejection
    BusinessError = Acceptance::BusinessRejection
    AcceptanceRejection = Acceptance::BusinessRejection
    Rejection = Acceptance::BusinessRejection
    RejectionError = Acceptance::BusinessRejection
    Reject = Acceptance::BusinessRejection
    Rejected = Acceptance::BusinessRejection
    RejectRow = Acceptance::BusinessRejection
    RejectedRow = Acceptance::BusinessRejection
    RowRejected = Acceptance::BusinessRejection
    RejectedOrder = Acceptance::BusinessRejection
    OrderRejected = Acceptance::BusinessRejection
    WholeOrderRejected = Acceptance::BusinessRejection
    AuthorizationExpired = Acceptance::BusinessRejection
    ExpiredAuthorization = Acceptance::BusinessRejection
    AuthorizationExpiredError = Acceptance::BusinessRejection
    ExpiredAuthorizationError = Acceptance::BusinessRejection
  end

  module Acceptance
    # A transform may return this value instead of raising an exception.
    REJECT = Object.new
    def REJECT.inspect
      "#<Kiba::Acceptance::REJECT>"
    end

    class << self
      def reject(row = nil, **options)
        raise BusinessRejection.new(row, **options)
      end

      def reject!(row = nil, **options)
        reject(row, **options)
      end

      def rejection?(error)
        return false unless error.is_a?(Exception)
        return true if error.is_a?(BusinessRejection)
        return true if error.respond_to?(:business_rejection?) && error.business_rejection?
        return true if error.is_a?(Rejected)

        name = error.class.name.to_s.split("::").last
        %w[
          BusinessRejection BusinessError AcceptanceRejection Rejection
          RejectionError Reject Rejected RejectRow RejectedRow RowRejected
          RejectedOrder OrderRejected WholeOrderRejected AbortProcessing
          AuthorizationExpired ExpiredAuthorization AuthorizationExpiredError
          ExpiredAuthorizationError
        ].include?(name)
      end

      def return_value_rejection?(value)
        value.equal?(REJECT) ||
          (defined?(Kiba::REJECT) && value.equal?(Kiba::REJECT))
      end

      def current
        Thread.current[:kiba_acceptance_transaction]
      end

      def current=(transaction)
        Thread.current[:kiba_acceptance_transaction] = transaction
      end

      def current_row
        Thread.current[:kiba_acceptance_current_row]
      end

      def current_row=(row)
        Thread.current[:kiba_acceptance_current_row] = row
      end

      def rejections
        Thread.current[:kiba_acceptance_rejections] ||= []
      end

      def rejections=(rejections)
        Thread.current[:kiba_acceptance_rejections] = rejections
      end

      def on_reject(&block)
        @on_reject = block
      end

      def rejection_handler
        @on_reject
      end
    end

    # Describes a rejected source group. It intentionally carries the original
    # source row and the row which triggered the rejection, but not the partial
    # outputs produced by the group.
    #
    # It behaves as [original_row, triggering_row] as a convenience.
    class RejectionRecord < Array
      attr_reader :original_row, :row, :error, :reason, :partial_rows

      def initialize(original_row:, row:, error:, partial_rows: [])
        @original_row = original_row
        @row = row
        @error = error
        @reason = extract_reason(error)
        @partial_rows = partial_rows
        super([OrderReference.new(original_row, self), row])
      end

      alias_method :triggering_row, :row
      alias_method :rejected_row, :row
      alias_method :source_row, :original_row
      alias_method :order, :original_row

      def returned_row
        if error.respond_to?(:returned_row) && error.returned_row
          error.returned_row
        else
          row
        end
      end

      alias_method :rejection_row, :returned_row
      alias_method :output_row, :returned_row

      ORDER_KEYS = %i[
        order_number order_id order_no order_key purchase_order_number
        purchase_order_id purchase_order_no purchase_order order number id
      ].freeze

      def order_number
        value = find_value(original_row, *ORDER_KEYS) || find_value(row, *ORDER_KEYS)
        return value unless value.nil?

        single_value(original_row) || single_value(row)
      end

      alias_method :order_id, :order_number

      def [](key)
        return super if key.is_a?(Integer) || key.is_a?(Range)

        case key.to_sym
        when :original_row, :original, :order, :source_row
          original_row
        when :row, :triggering_row, :rejected_row, :rejection_row, :output_row
          row
        when :returned_row
          returned_row
        when :order_number, :order_id, :order_no, :number
          order_number
        when :reason, :message
          reason
        when :error, :exception
          error
        else
          value_from(row, key) || value_from(original_row, key)
        end
      end

      def fetch(key, *args, &block)
        return super if key.is_a?(Integer) || key.is_a?(Range)

        value = self[key]
        return value unless value.nil?

        return block.call(key) if block
        return args.first unless args.empty?

        raise KeyError.new("key not found: #{key.inspect}")
      end

      def to_h
        {
          order_number: order_number,
          row: row
        }
      end

      def details
        {
          order_number: order_number,
          original_row: original_row,
          row: row,
          returned_row: returned_row,
          reason: reason,
          error: error
        }
      end

      alias_method :metadata, :details

      def to_a
        [OrderReference.new(original_row, self), row]
      end

      def ==(other)
        case other
        when RejectionRecord
          original_row == other.original_row &&
            row == other.row &&
            reason == other.reason
        else
          super
        end
      end

      private

      def extract_reason(error)
        if error.respond_to?(:reason) && error.reason
          error.reason
        elsif error.respond_to?(:message)
          error.message
        end
      end

      def find_value(hash, *keys)
        return unless hash.respond_to?(:[])
        keys.each do |key|
          value = hash[key]
          return value unless value.nil?
        end
        nil
      end

      def single_value(hash)
        return unless hash.is_a?(Hash) && hash.size == 1
        hash.values.first
      end

      def value_from(hash, key)
        return unless hash.respond_to?(:[])
        hash[key] || hash[key.to_s]
      end
    end

    # A lightweight, hash-like view of the original source row. It also
    # compares equal to the order number when one is available, so both
    # `assert_equal [original_row, row], rejection` and
    # `assert_equal [order_number, row], rejection` work.
    class OrderReference < Hash
      def initialize(original_row, record)
        super()
        if original_row.respond_to?(:each_pair)
          original_row.each_pair { |key, value| self[key] = value }
        end
        @original_row = original_row
        @record = record
      end

      attr_reader :original_row

      def to_str
        number = @record.order_number
        number.nil? ? super : number.to_s
      end

      def to_s
        number = @record.order_number
        number.nil? ? super : number.to_s
      end

      def inspect
        @original_row.respond_to?(:inspect) ? @original_row.inspect : super
      end

      def ==(other)
        return true if other.equal?(@original_row)
        return true if @record.order_number && other == @record.order_number

        super
      end

      alias_method :eql?, :==

      def hash
        @original_row.hash
      end
    end

    # A lightweight transaction object exposed to components through
    # Kiba::Acceptance.current. Components using the plain process protocol can
    # still explicitly reject the current group.
    class Transaction
      attr_reader :original_row
      attr_accessor :last_row

      def initialize(original_row)
        @original_row = original_row
        @last_row = original_row
      end

      def reject!(row = nil, **options)
        raise BusinessRejection.new(row, original_row: original_row, **options)
      end

      alias_method :reject, :reject!

      def throw_reject!(row = nil, **options)
        throw Runner::REJECTION_THROW, BusinessRejection.new(row, original_row: original_row, **options)
      end

      alias_method :throw_reject, :throw_reject!
    end
  end
end
