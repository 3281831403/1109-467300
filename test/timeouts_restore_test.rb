require "minitest/autorun"
require "active_support/core_ext/numeric/time"

ENV["RACK_ENV"] ||= "test"

require_relative "../lib/strong_migrations"

# Acceptance coverage for the opt-in timeout restore mode.
#
# The scenario from the task is exercised entirely with local connection
# doubles: two borrowed connections with different original timeout values,
# a pool that recycles the first before the second is borrowed, an old
# connection that does not provide `transaction_timeout` even though the
# target version is configured as new, and error paths that must still
# restore the observable settings.
class TimeoutsRestoreTest < Minitest::Test
  class FakeConnection
    attr_reader :name, :sets, :shows, :statements, :observed_during_statement

    def initialize(name, originals:, supports_transaction_timeout: true, server_version_num: "170000")
      @name = name
      @values = originals.transform_keys(&:to_sym)
      @supports_transaction_timeout = supports_transaction_timeout
      @server_version_num = server_version_num
      @sets = []
      @shows = []
      @statements = []
      @observed_during_statement = []
    end

    def adapter_name
      "PostgreSQL"
    end

    def pool
      @pool ||= Struct.new(:db_config).new(Struct.new(:name).new("test"))
    end

    def quote(value)
      "'#{value.to_s.gsub("'", "''")}'"
    end

    def current(setting)
      @values[setting.to_sym]
    end

    def values_for_test
      @values.dup
    end

    def select_all(sql)
      if sql.include?("server_version_num")
        return [{ "server_version_num" => @server_version_num }]
      end

      if sql =~ /\ASHOW\s+(.+?)\z/
        setting = $1.strip
        @shows << setting
        if setting == "transaction_timeout" && !@supports_transaction_timeout
          raise StandardError,
                'PG::UndefinedObject: ERROR: unrecognized configuration parameter "transaction_timeout"'
        end
        unless @values.key?(setting.to_sym)
          raise StandardError, "unrecognized configuration parameter \"#{setting}\""
        end
        [{ setting => @values[setting.to_sym] }]
      elsif sql =~ /\ASET\s+(\w+)\s+TO\s+(.+)\z/
        setting = $1.to_sym
        literal = $2.strip
        value = literal.start_with?("'") && literal.end_with?("'") ? literal[1..-2] : literal
        @sets << [setting, value]
        @values[setting] = value
        [{ "SET" => "OK" }]
      else
        []
      end
    end

    # A real database operation on the connection records the timeout values
    # currently visible on this connection while the operation runs.
    def execute(sql)
      @statements << sql
      @observed_during_statement << @values.dup
      sql
    end
  end

  class FakePool
    def initialize(connections)
      @connections = connections.dup
      @checked_out = []
      @checked_in = []
    end

    def checkout
      connection = @connections.shift
      raise "no connection available" unless connection

      @checked_out << connection
      connection
    end

    def checkin(connection)
      @checked_in << connection
      @connections << connection
    end

    attr_reader :checked_out, :checked_in
  end

  def setup
    @previous = {
      restore_timeouts: StrongMigrations.restore_timeouts,
      lock_timeout: StrongMigrations.lock_timeout,
      statement_timeout: StrongMigrations.statement_timeout,
      transaction_timeout: StrongMigrations.transaction_timeout,
      target_postgresql_version: StrongMigrations.target_postgresql_version,
      target_version: StrongMigrations.target_version,
      lock_timeout_limit: StrongMigrations.lock_timeout_limit
    }
    StrongMigrations.restore_timeouts = false
    StrongMigrations.lock_timeout = nil
    StrongMigrations.statement_timeout = nil
    StrongMigrations.transaction_timeout = nil
    StrongMigrations.target_postgresql_version = nil
    StrongMigrations.target_version = nil
    StrongMigrations.lock_timeout_limit = nil
    StrongMigrations::Checker.safe = false
  end

  def teardown
    StrongMigrations.restore_timeouts = @previous[:restore_timeouts]
    StrongMigrations.lock_timeout = @previous[:lock_timeout]
    StrongMigrations.statement_timeout = @previous[:statement_timeout]
    StrongMigrations.transaction_timeout = @previous[:transaction_timeout]
    StrongMigrations.target_postgresql_version = @previous[:target_postgresql_version]
    StrongMigrations.target_version = @previous[:target_version]
    StrongMigrations.lock_timeout_limit = @previous[:lock_timeout_limit]
    StrongMigrations::Checker.safe = false
  end

  def test_scenario_recycles_connections_and_restores_each_to_its_own_originals
    first = FakeConnection.new(
      "first",
      originals: { lock_timeout: "120ms", statement_timeout: "5s" },
      supports_transaction_timeout: false,
      server_version_num: "160000"
    )
    second = FakeConnection.new(
      "second",
      originals: { lock_timeout: "400ms", statement_timeout: "3s", transaction_timeout: "15s" },
      supports_transaction_timeout: true
    )
    pool = FakePool.new([first, second])

    events = []
    session = StrongMigrations::TimeoutSession.new(
      lock_timeout: "200ms",
      statement_timeout: "20s",
      transaction_timeout: "10s",
      observer: ->(event) { events << event }
    )

    # Borrow the first connection (app had tuned it to 120ms / 5s).
    borrowed_first = pool.checkout
    session.with_timeouts(borrowed_first) do
      borrowed_first.execute("ALTER TABLE collection_items ADD COLUMN source_id bigint")

      # The first real statement runs with this migration run's values.
      assert_equal "200ms", borrowed_first.current(:lock_timeout)
      assert_equal "20s", borrowed_first.current(:statement_timeout)
      assert_equal(
        [{ lock_timeout: "200ms", statement_timeout: "20s" }],
        borrowed_first.observed_during_statement.map { |values| values.slice(:lock_timeout, :statement_timeout) }
      )
    end

    # The scope exit restores the first connection before it is returned.
    assert_equal "120ms", first.current(:lock_timeout)
    assert_equal "5s", first.current(:statement_timeout)
    pool.checkin(borrowed_first)
    assert_equal [first], pool.checked_in
    assert_equal "120ms", first.current(:lock_timeout)
    assert_equal "5s", first.current(:statement_timeout)

    # Borrow a different connection with its own original values.
    borrowed_second = pool.checkout
    session.with_timeouts(borrowed_second) do
      borrowed_second.execute("ALTER TABLE collection_items ADD COLUMN status text")

      # The second real statement gets all three of this run's settings.
      assert_equal "200ms", borrowed_second.current(:lock_timeout)
      assert_equal "20s", borrowed_second.current(:statement_timeout)
      assert_equal "10s", borrowed_second.current(:transaction_timeout)
      assert_equal(
        [{ lock_timeout: "200ms", statement_timeout: "20s", transaction_timeout: "10s" }],
        borrowed_second.observed_during_statement.map { |values| values.slice(:lock_timeout, :statement_timeout, :transaction_timeout) }
      )
    end

    # After exiting the borrow scope, all three return to the second
    # connection's own original values.
    assert_equal "400ms", second.current(:lock_timeout)
    assert_equal "3s", second.current(:statement_timeout)
    assert_equal "15s", second.current(:transaction_timeout)

    # Every real operation produced an observable three-timeout event and the
    # observer saw both.
    assert_equal 2, session.events.size
    assert_equal 2, events.size
    first_event = session.events[0][:timeouts]
    second_event = session.events[1][:timeouts]

    assert_equal :applied, first_event[:lock_timeout][:status]
    assert_equal "120ms", first_event[:lock_timeout][:original]
    assert_equal "200ms", first_event[:lock_timeout][:applied]
    assert_equal :applied, first_event[:statement_timeout][:status]
    assert_equal "5s", first_event[:statement_timeout][:original]
    assert_equal "20s", first_event[:statement_timeout][:applied]

    # The old first connection does not provide transaction_timeout: it is
    # skipped and the event explains that this actual connection lacks it.
    assert_equal :unsupported, first_event[:transaction_timeout][:status]
    assert_nil first_event[:transaction_timeout][:original]
    assert_match(/transaction_timeout/, first_event[:transaction_timeout][:reason])
    assert_match(/FakeConnection/, first_event[:transaction_timeout][:reason])
    refute first.sets.any? { |setting, _| setting == :transaction_timeout }

    assert_equal %i[applied applied applied],
                 second_event.values.map { |entry| entry[:status] }
    assert_equal "400ms", second_event[:lock_timeout][:original]
    assert_equal "3s", second_event[:statement_timeout][:original]
    assert_equal "15s", second_event[:transaction_timeout][:original]
    assert_equal "10s", second_event[:transaction_timeout][:applied]
    assert session.events.all? { |event| event[:restored] == true }
  end

  def test_duration_values_use_same_millisecond_formatting_as_existing_entry
    connection = FakeConnection.new(
      "durations",
      originals: { lock_timeout: "120ms", statement_timeout: "5s", transaction_timeout: "0" }
    )
    session = StrongMigrations::TimeoutSession.new(
      lock_timeout: 0.2.seconds,
      statement_timeout: 20.seconds,
      transaction_timeout: 1.second
    )

    session.with_timeouts(connection) { connection.execute("SELECT 1") }

    assert_includes connection.sets, [:lock_timeout, "200"]
    assert_includes connection.sets, [:statement_timeout, "20000"]
    assert_includes connection.sets, [:transaction_timeout, "1000"]
    # restored with the displayed original values
    assert_includes connection.sets, [:lock_timeout, "120ms"]
    assert_includes connection.sets, [:statement_timeout, "5s"]
    assert_includes connection.sets, [:transaction_timeout, "0"]
  end

  def test_restores_observable_settings_when_operation_raises
    connection = FakeConnection.new(
      "error",
      originals: { lock_timeout: "120ms", statement_timeout: "5s", transaction_timeout: "0" }
    )
    session = StrongMigrations::TimeoutSession.new(
      lock_timeout: "200ms",
      statement_timeout: "20s",
      transaction_timeout: "1s"
    )

    error = assert_raises(RuntimeError, "migration statement failed") do
      session.with_timeouts(connection) do
        connection.execute("BAD STATEMENT")
        raise "migration statement failed"
      end
    end
    assert_equal "migration statement failed", error.message

    assert_equal "120ms", connection.current(:lock_timeout)
    assert_equal "5s", connection.current(:statement_timeout)
    assert_equal "0", connection.current(:transaction_timeout)
    assert_equal 1, session.events.size
    assert_equal true, session.events.last[:restored]
    assert_nil session.events.last[:restore_errors]
  end

  def test_unsupported_timeout_on_old_connection_is_skipped_even_with_new_target_version
    StrongMigrations.target_postgresql_version = "17"
    StrongMigrations.target_version = 17

    old_connection = FakeConnection.new(
      "old-server",
      originals: { lock_timeout: "120ms", statement_timeout: "5s" },
      supports_transaction_timeout: false,
      server_version_num: "160000"
    )
    session = StrongMigrations::TimeoutSession.new(
      lock_timeout: "200ms",
      statement_timeout: "20s",
      transaction_timeout: "1s"
    )

    # The migration must still open/run instead of failing on the missing
    # variable, despite the target environment being configured as PG 17+.
    result = session.with_timeouts(old_connection) do
      old_connection.execute("ALTER TABLE collection_items ADD COLUMN new_column boolean")
      "migrated"
    end
    assert_equal "migrated", result

    assert_equal "120ms", old_connection.current(:lock_timeout)
    assert_equal "5s", old_connection.current(:statement_timeout)
    refute old_connection.sets.any? { |setting, _| setting == :transaction_timeout }

    entry = session.events.last[:timeouts][:transaction_timeout]
    assert_equal :unsupported, entry[:status]
    assert_includes entry[:reason], "transaction_timeout"
    assert_includes entry[:reason], "FakeConnection"
    assert_same old_connection, session.events.last[:connection]
  end

  def test_target_version_configuration_still_drives_adapter_version_checks
    StrongMigrations.target_postgresql_version = "17"

    migration = Struct.new(:connection, :version) do
      def reverting?
        false
      end

      def say(*)
      end
    end.new(FakeConnection.new("target", originals: {}, server_version_num: "160000"), 1)

    checker = StrongMigrations::Checker.new(migration)
    adapter = checker.send(:adapter)

    # In test/developer environment the configured target version is used
    # instead of querying the actual (old) connection.
    assert_equal Gem::Version.new("17"), adapter.server_version
  end

  def test_with_timeout_restore_block_uses_configured_values_and_observes_session
    StrongMigrations.lock_timeout = "200ms"
    StrongMigrations.statement_timeout = "20s"
    StrongMigrations.transaction_timeout = "10s"

    connection = FakeConnection.new(
      "config",
      originals: { lock_timeout: "120ms", statement_timeout: "5s", transaction_timeout: "0" }
    )

    returned_session = StrongMigrations.with_timeout_restore do |session|
      session.with_timeouts(connection) { connection.execute("SELECT 1") }
    end

    assert_kind_of StrongMigrations::TimeoutSession, returned_session
    assert_equal 1, returned_session.events.size
    assert_equal %i[applied applied applied],
                 returned_session.events.last[:timeouts].values.map { |entry| entry[:status] }
    assert_equal "120ms", connection.current(:lock_timeout)
    assert_equal "5s", connection.current(:statement_timeout)
    assert_equal "0", connection.current(:transaction_timeout)
  end

  def test_with_pool_connection_checks_out_and_restores_around_block
    first = FakeConnection.new(
      "pooled",
      originals: { lock_timeout: "120ms", statement_timeout: "5s" },
      supports_transaction_timeout: false
    )
    pool = FakePool.new([first])
    session = StrongMigrations::TimeoutSession.new(lock_timeout: "200ms", statement_timeout: "20s")

    session.with_pool_connection(pool) do |connection|
      assert_same first, connection
      assert_equal "200ms", connection.current(:lock_timeout)
    end

    assert_equal "120ms", first.current(:lock_timeout)
    assert_equal "5s", first.current(:statement_timeout)
    assert_equal [first], pool.checked_in
  end

  def test_checker_default_mode_still_uses_existing_timeout_entry_without_restore
    StrongMigrations::Checker.safe = true
    StrongMigrations.lock_timeout = "200ms"
    StrongMigrations.statement_timeout = "20s"
    StrongMigrations.restore_timeouts = false

    connection = FakeConnection.new(
      "legacy",
      originals: { lock_timeout: "120ms", statement_timeout: "5s" }
    )
    migration = Struct.new(:connection, :version) do
      def reverting?
        false
      end

      def say(*)
      end
    end.new(connection, 1)

    checker = StrongMigrations::Checker.new(migration)
    result = checker.perform(:execute, "SELECT 1") { connection.execute("SELECT 1") }
    assert_equal "SELECT 1", result

    # Existing entry point behavior: values are set on the connection and
    # left there (no snapshot/restore session).
    assert_equal "200ms", connection.current(:lock_timeout)
    assert_equal "20s", connection.current(:statement_timeout)
    assert_includes connection.sets, [:lock_timeout, "200ms"]
    assert_includes connection.sets, [:statement_timeout, "20s"]
    assert_nil checker.instance_variable_get(:@timeout_session)
  end

  def test_checker_restore_mode_restores_after_successful_operation
    StrongMigrations::Checker.safe = true
    StrongMigrations.restore_timeouts = true
    StrongMigrations.lock_timeout = "200ms"
    StrongMigrations.statement_timeout = "20s"
    StrongMigrations.transaction_timeout = "10s"

    connection = FakeConnection.new(
      "checker",
      originals: { lock_timeout: "120ms", statement_timeout: "5s", transaction_timeout: "0" }
    )
    migration = Struct.new(:connection, :version) do
      def reverting?
        false
      end

      def say(*)
      end
    end.new(connection, 1)

    checker = StrongMigrations::Checker.new(migration)
    seen_during_block = nil
    checker.perform(:execute, "SELECT 1") do
      connection.execute("SELECT 1")
      seen_during_block = connection.values_for_test
    end

    assert_equal(
      { lock_timeout: "200ms", statement_timeout: "20s", transaction_timeout: "10s" },
      seen_during_block
    )
    assert_equal "120ms", connection.current(:lock_timeout)
    assert_equal "5s", connection.current(:statement_timeout)
    assert_equal "0", connection.current(:transaction_timeout)

    session = checker.instance_variable_get(:@timeout_session)
    assert_equal 1, session.events.size
    assert session.events.last[:restored]
  end

  def test_checker_restore_mode_restores_after_raising_operation
    StrongMigrations::Checker.safe = true
    StrongMigrations.restore_timeouts = true
    StrongMigrations.lock_timeout = "200ms"
    StrongMigrations.statement_timeout = "20s"

    connection = FakeConnection.new(
      "checker-error",
      originals: { lock_timeout: "120ms", statement_timeout: "5s" }
    )
    migration = Struct.new(:connection, :version) do
      def reverting?
        false
      end

      def say(*)
      end
    end.new(connection, 1)

    checker = StrongMigrations::Checker.new(migration)
    assert_raises(RuntimeError, "boom") do
      checker.perform(:execute, "SELECT bad") { raise "boom" }
    end

    assert_equal "120ms", connection.current(:lock_timeout)
    assert_equal "5s", connection.current(:statement_timeout)
  end

  def test_checker_restore_mode_reports_each_operation_to_configured_observer
    StrongMigrations::Checker.safe = true
    StrongMigrations.restore_timeouts = true
    StrongMigrations.lock_timeout = "200ms"
    StrongMigrations.statement_timeout = "20s"
    StrongMigrations.transaction_timeout = "10s"
    observed = []
    StrongMigrations.timeout_observer = ->(event) { observed << event }

    connection = FakeConnection.new(
      "observer",
      originals: { lock_timeout: "120ms", statement_timeout: "5s", transaction_timeout: "0" }
    )
    migration = Struct.new(:connection, :version) do
      def reverting?
        false
      end

      def say(*)
      end
    end.new(connection, 1)

    checker = StrongMigrations::Checker.new(migration)
    checker.perform(:execute, "SELECT 1") { connection.execute("SELECT 1") }
    checker.perform(:execute, "SELECT 2") { connection.execute("SELECT 2") }

    assert_equal 2, observed.size
    assert_equal 2, checker.instance_variable_get(:@timeout_session).events.size
    assert observed.all? { |event| event[:type] == :timeout_operation }
    assert_equal %i[lock_timeout statement_timeout transaction_timeout],
                 observed.last[:timeouts].keys
  ensure
    StrongMigrations.timeout_observer = nil
  end
end
