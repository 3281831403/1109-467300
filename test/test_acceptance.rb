require_relative "helper"
require "stringio"

class AcceptanceLayerOne
  attr_reader :orders, :lines

  def initialize
    @orders = 0
    @lines = 0
  end

  def process(order)
    @orders += 1
    order.fetch(:lines).each do |line|
      @lines += 1
      yield(line.merge(order: order.fetch(:number)))
    end
    nil
  end

  def snapshot
    [@orders, @lines]
  end

  def rollback(state)
    @orders, @lines = state
  end
end

class AcceptanceLayerTwo
  attr_reader :usage, :seen_usage

  def initialize
    @usage = 0
    @seen_usage = []
  end

  def process(line)
    @usage += line.fetch(:quantity)
    @seen_usage << [line.fetch(:order), @usage]
    if line.fetch(:line) == "B2"
      raise Kiba::Acceptance::BusinessRejection.new(line)
    end
    line
  end

  def checkpoint
    [@usage, @seen_usage.map(&:dup)]
  end

  def restore(state)
    @usage, @seen_usage = state
  end
end

class AcceptanceBalance
  def initialize(store)
    @store = store
  end

  def process(line)
    @store[:balance] += line.fetch(:quantity)
    line
  end

  def close
    yield({balance: @store[:balance]})
  end
end

class AcceptanceGroupDestination
  attr_reader :groups

  def initialize
    @groups = []
  end

  def write_group(rows)
    @groups << rows
  end
end

class AcceptanceRejectionDestination
  attr_reader :records

  def initialize
    @records = []
  end

  def write_rejection(record)
    @records << record
  end
end

class TestAcceptance < Kiba::Test
  def order(number, lines)
    {number: number, lines: lines}
  end

  def lines
    [
      order("A", [{line: "A1", quantity: 2}]),
      order("B", [{line: "B1", quantity: 3}, {line: "B2", quantity: 4}]),
      order("C", [{line: "C1", quantity: 5}])
    ]
  end

  def run_job(rows, layer_one, layer_two, store, destination, rejections)
    job = Kiba.parse do
      source AcceptanceSource, rows
      transform layer_one
      transform layer_two
      transform AcceptanceBalance, store
      destination destination
      rejection_destination rejections

      acceptance
    end

    Kiba.run(job)
  end

  def test_rejected_order_leaves_accepted_rows_and_final_balance_untouched
    without_b = []

    store_without_b = {balance: 0}
    layer_one_without_b = AcceptanceLayerOne.new
    layer_two_without_b = AcceptanceLayerTwo.new
    destination_without_b = AcceptanceGroupDestination.new
    rejections_without_b = AcceptanceRejectionDestination.new

    run_job(
      [lines[0], lines[2]],
      layer_one_without_b,
      layer_two_without_b,
      store_without_b,
      destination_without_b,
      rejections_without_b
    )
    without_b << destination_without_b.groups

    store = {balance: 0}
    layer_one = AcceptanceLayerOne.new
    layer_two = AcceptanceLayerTwo.new
    destination = AcceptanceGroupDestination.new
    rejections = AcceptanceRejectionDestination.new

    result = run_job(
      lines,
      layer_one,
      layer_two,
      store,
      destination,
      rejections
    )

    assert_equal without_b.first, destination.groups
    assert_equal 2, layer_one.orders
    assert_equal 2, layer_one.lines
    assert_equal 7, layer_two.usage
    assert_equal [["A", 2], ["C", 7]], layer_two.seen_usage
    assert_equal [{balance: 7}], destination.groups.last

    assert_equal 1, result.rejections.size
    rejection = result.rejections.first
    assert_equal "B", rejection.order_number
    assert_equal "B2", rejection.row.fetch(:line)
    assert_equal 1, rejections.records.size
    assert_equal rejection, rejections.records.first
  end

  def test_rejection_only_exposes_the_order_number_and_triggering_line
    destination = AcceptanceGroupDestination.new
    rejections = AcceptanceRejectionDestination.new

    result = run_job(
      lines,
      AcceptanceLayerOne.new,
      AcceptanceLayerTwo.new,
      {balance: 0},
      destination,
      rejections
    )

    rejection = result.rejections.first
    assert_equal ["B", {line: "B2", quantity: 4, order: "B"}], rejection
    assert_equal "B2", rejection.fetch(:line)
  end

  def test_io_errors_are_still_run_failures
    job = Kiba.parse do
      source AcceptanceFailingSource
      destination AcceptanceGroupDestination.new

      acceptance
    end

    error = assert_raises(IOError) { Kiba.run(job) }
    assert_equal "disk unavailable", error.message
  end

  def test_legacy_jobs_are_not_buffered
    events = []

    job = Kiba.parse do
      source AcceptanceSource, [{number: "A"}, {number: "B"}]
      destination AcceptanceLegacyDestination, events
    end

    Kiba.run(job)

    assert_equal ["write:A", "write:B"], events
  end


  def test_acceptance_can_be_opted_in_with_config
    destination = AcceptanceGroupDestination.new

    job = Kiba.parse do
      config :kiba, acceptance: true
      source AcceptanceSource, [{number: "A"}]
      destination destination
    end

    result = Kiba.run(job)

    assert_instance_of Kiba::Acceptance::Result, result
    assert_equal [[{number: "A"}]], destination.groups
  end

  def test_acceptance_disabled_uses_streaming_runner
    events = []

    job = Kiba.parse do
      acceptance enabled: false
      source AcceptanceSource, [{number: "A"}]
      destination AcceptanceLegacyDestination, events
    end

    assert_equal [], Kiba.run(job)
    assert_equal ["write:A"], events
  end

  def test_return_value_rejection
    destination = AcceptanceGroupDestination.new

    job = Kiba.parse do
      source AcceptanceSource, [{number: "A"}, {number: "B"}, {number: "C"}]
      transform AcceptanceRejectingTransform
      destination destination
      acceptance
    end

    result = Kiba.run(job)

    assert_equal [[{number: "A"}], [{number: "C"}]], destination.groups
    assert_equal 1, result.rejections.size
  end

  def test_throws_are_recovered_as_business_rejections
    destination = AcceptanceGroupDestination.new

    job = Kiba.parse do
      source AcceptanceSource, [{number: "A"}, {number: "B"}, {number: "C"}]
      transform AcceptanceThrowingTransform
      destination destination
      acceptance
    end

    result = Kiba.run(job)

    assert_equal [[{number: "A"}], [{number: "C"}]], destination.groups
    assert_equal 1, result.rejections.size
  end

  def test_rejection_handler_is_called
    handled = []
    destination = AcceptanceGroupDestination.new

    job = Kiba.parse do
      source AcceptanceSource, [{number: "A"}, {number: "B"}]
      transform AcceptanceRejectingTransform
      destination destination
      acceptance do
        on_rejection { |rejection| handled << rejection }
      end
    end

    result = Kiba.run(job)

    assert_equal result.rejections, handled
  end

  def test_error_with_business_rejection_predicate_is_recovered
    destination = AcceptanceGroupDestination.new

    job = Kiba.parse do
      source AcceptanceSource, [{number: "A"}, {number: "B"}]
      transform AcceptancePredicateRejectingTransform
      destination destination
      acceptance
    end

    result = Kiba.run(job)

    assert_equal 1, result.rejections.size
    assert_equal [[{number: "A"}]], destination.groups
  end
end

class AcceptanceSource
  def initialize(rows)
    @rows = rows
  end

  def each(&block)
    @rows.each(&block)
  end
end

class AcceptanceFailingSource
  def each
    yield({number: "A"})
    raise IOError, "disk unavailable"
  end
end

class AcceptanceTimingDestination
  attr_reader :events

  def initialize
    @events = []
  end

  def write(row)
    @events << "write:#{row.fetch(:number)}"
  end
end

class AcceptanceLegacyDestination
  def initialize(events)
    @events = events
  end

  def write(row)
    @events << "write:#{row.fetch(:number)}"
  end
end

class AcceptanceRejectingTransform
  def process(row)
    return Kiba::Acceptance::REJECT if row.fetch(:number) == "B"
    row
  end
end

class AcceptanceThrowingTransform
  def process(row)
    if row.fetch(:number) == "B"
      throw Kiba::Acceptance::Runner::REJECTION_THROW,
        Kiba::Acceptance::BusinessRejection.new(row)
    end
    row
  end
end

class AcceptancePredicateRejectingTransform
  class Rejected < RuntimeError
    def business_rejection?
      true
    end
  end

  def process(row)
    raise Rejected, "expired authorization" if row.fetch(:number) == "B"
    row
  end
end
