require 'date'

module EDTF
  module Almanac

    # A single EDTF record as copied from one book.
    #
    # +order+ identifies the original work order.  Bracketed records with the
    # same order number are transcriptions of one order and therefore share
    # one chosen day.  Records without an order number are treated as
    # different originals.
    Record = Struct.new(
      :index, :order, :kind, :edtf, :days, :source, keyword_init: true
    ) do
      def choice?
        kind == :choice
      end

      def fixed?
        kind == :fixed
      end

      def to_h
        {
          'record' => index,
          'order' => order,
          'kind' => kind.to_s,
          'edtf' => edtf,
          'source' => source
        }.compact
      end
    end

    # One original work order with one or more bracketed records.
    # The candidate days are the intersection of all its records.
    Choice = Struct.new(
      :key, :orders, :records, :days, :options, :zero_days,
      keyword_init: true
    ) do
      def name
        key.to_s
      end
    end

    # Why a count vector cannot be produced, with enough detail to locate
    # the candidates, windows and counts that pin each other down.
    Explanation = Struct.new(
      :kind, :summary, :details, :windows, :orders, :conflict,
      keyword_init: true
    ) do
      def to_h
        {
          'status' => 'inconsistent',
          'kind' => kind.to_s,
          'summary' => summary,
          'details' => details,
          'windows' => windows,
          'orders' => orders,
          'conflict' => conflict
        }.compact
      end
    end

    # A finite, closed window used for counting only.
    # It never restricts where a choice may fall.
    Window = Struct.new(
      :key, :name, :from, :to, :expected, :edtf, keyword_init: true
    ) do
      def from_date
        Almanac.format_day(from)
      end

      def to_date
        Almanac.format_day(to)
      end

      def to_h
        {
          'name' => name,
          'edtf' => edtf,
          'from' => from_date,
          'to' => to_date,
          'expected' => expected
        }.compact
      end
    end

    module_function

    # Julian day number -> ISO 8601 Gregorian date string.
    def format_day(day)
      ::Date.jd(day, ::Date::GREGORIAN).iso8601
    end

  end
end
