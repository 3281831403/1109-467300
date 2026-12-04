module StrongMigrations
  # Opt-in management of migration timeouts for borrowed database connections.
  #
  # The default timeout entry points (`StrongMigrations.lock_timeout=`,
  # `StrongMigrations.statement_timeout=` and
  # `StrongMigrations.transaction_timeout=`) set the values once on the
  # migration connection and leave them there. A `TimeoutSession` instead:
  #
  # 1. reads the timeout values actually present on the connection when it is
  #    first used (the values the application had set before lending the
  #    connection to the migration),
  # 2. applies the configured migration values for the duration of a real
  #    database operation,
  # 3. reports the three timeout values (and any skipped ones) through
  #    `events` or an observer block,
  # 4. restores the captured values on the same connection when the operation
  #    finishes, including when it raises.
  #
  # Support for a timeout is decided by probing the *actual* connection, not
  # by the configured target database version. A timeout the connection does
  # not provide (for example `transaction_timeout` on a PostgreSQL connection
  # older than 17) is skipped for that connection and recorded with a reason
  # that names the connection. The target version configuration remains in
  # use by the adapters for version checks and other decisions.
  #
  # The session works with any connection-like object that responds to
  # `select_all` (the same interface the adapters use), which makes it
  # straightforward to exercise with local connection doubles.
  class TimeoutSession
    CANONICAL_TIMEOUTS = %i[lock_timeout statement_timeout transaction_timeout].freeze

    UNSUPPORTED_ERROR_PATTERN =
      /unrecognized configuration parameter|unrecognized configuration|unknown configuration parameter|unknown system variable|unknown variable|undefined object|PG::UndefinedObject|does not exist/i

    attr_reader :events, :observer

    # `settings` is a hash (or keyword arguments) mapping timeout names to
    # the desired migration values. Values may be strings (used verbatim,
    # e.g. `"200ms"`) or numeric/`ActiveSupport::Duration` values expressed in
    # seconds (formatted as whole milliseconds, with a ceil so sub-millisecond
    # values never become zero).
    def initialize(settings = nil, observer: nil, **keyword_settings)
      merged = {}
      merged.merge!(settings) if settings.is_a?(Hash)
      merged.merge!(keyword_settings)
      @settings = merged.transform_keys { |key| key.to_sym }
      @observer = observer
      @events = []
      @states = {}
      @state_mutex = Mutex.new
    end

    # Runs a real database operation (the block) with the session's timeout
    # values applied to `connection`. The connection's borrow-time values are
    # captured on first use and restored when the block exits normally or by
    # exception (and also if applying the timeouts fails partway). The block
    # receives the connection and its return value is propagated.
    def with_timeouts(connection)
      state = state_for(connection)
      entries = {}
      event = nil
      result = nil

      begin
        CANONICAL_TIMEOUTS.each do |name|
          entries[name] = prepare_entry(connection, state, name, @settings[name])
        end

        event = { type: :timeout_operation, connection: connection, timeouts: entries }
        @events << event
        @observer.call(event) if @observer

        result = yield(connection)
      ensure
        restore_entries(connection, entries, event)
      end

      result
    end

    # Convenience for a pool-like object. Uses `#with_connection` when
    # available (Active Record pools provide it), otherwise checks out with
    # `#checkout` and checks the connection back in with `#checkin` after the
    # timeout scope has been restored.
    def with_pool_connection(pool, &block)
      if pool.respond_to?(:with_connection)
        pool.with_connection do |connection|
          with_timeouts(connection, &block)
        end
      else
        connection = pool.checkout
        begin
          with_timeouts(connection, &block)
        ensure
          pool.checkin(connection) if pool.respond_to?(:checkin)
        end
      end
    end

    private

    def state_for(connection)
      @state_mutex.synchronize do
        @states[connection] ||= ConnectionState.new(connection)
      end
    end

    def prepare_entry(connection, state, name, desired)
      return { name: name, status: :not_configured } if desired.nil?

      captured = state.capture(name)
      unless captured[:supported]
        return unsupported_entry(name, desired, connection, captured[:error])
      end

      begin
        applied = set_timeout_value(connection, name, format_value(desired))
      rescue StandardError => error
        if unsupported_variable_error?(error)
          return unsupported_entry(name, desired, connection, error, original: captured[:original])
        end
        raise
      end

      {
        name: name,
        status: :applied,
        desired: desired,
        applied: applied,
        original: captured[:original]
      }
    end

    def unsupported_entry(name, desired, connection, error, original: nil)
      {
        name: name,
        status: :unsupported,
        desired: desired,
        original: original,
        reason: "#{name} is not provided by this actual connection (#{connection.class}): #{error_message(error)}"
      }
    end

    def restore_entries(connection, entries, event)
      restore_errors = []
      entries.each_value do |entry|
        next unless entry && entry[:status] == :applied

        original = entry[:original]
        next if original.nil?

        begin
          set_timeout_value(connection, entry[:name], original)
        rescue StandardError => error
          restore_errors << { name: entry[:name], error: error_message(error) }
        end
      end

      if event
        event[:restored] = true
        event[:restore_errors] = restore_errors unless restore_errors.empty?
      end
    end

    def set_timeout_value(connection, name, literal)
      quoted =
        if connection.respond_to?(:quote)
          connection.quote(literal)
        else
          "'#{literal.to_s.gsub("'", "''")}'"
        end
      connection.select_all("SET #{name} TO #{quoted}")
      literal
    end

    # Mirrors PostgreSQLAdapter#set_timeout formatting: numeric values are
    # seconds and are converted to milliseconds with ceil.
    def format_value(value)
      return value.to_s if value.is_a?(String)

      (value.to_f * 1000).ceil.to_s
    end

    def unsupported_variable_error?(error)
      messages = [error.message]
      messages << error.cause.message if error.respond_to?(:cause) && error.cause
      messages.any? { |message| UNSUPPORTED_ERROR_PATTERN.match?(message.to_s) }
    end

    def error_message(error)
      return "connection did not report the setting" if error.nil?

      message = error.message.to_s
      cause_message = error.cause&.message
      cause_message && cause_message != message ? "#{message} (#{cause_message})" : message
    end

    # Caches the values observed on one actual connection for each timeout.
    # The capture happens once per connection, so a connection that is returned
    # to the pool and borrowed again as the same object keeps its borrow-time
    # baseline; a different connection object gets its own baseline.
    class ConnectionState
      def initialize(connection)
        @connection = connection
        @captures = {}
        @mutex = Mutex.new
      end

      def capture(name)
        @mutex.synchronize do
          @captures[name] ||= read(name)
        end
      end

      private

      def read(name)
        result = @connection.select_all("SHOW #{name}")
        row = result&.first
        value =
          if row.nil?
            nil
          elsif row.is_a?(Hash)
            row[name.to_s] || row[name]
          elsif row.respond_to?(:[])
            row[name.to_s] || row[name] || row.first
          end

        if value.nil?
          raise StandardError, "SHOW #{name} returned no value"
        end

        { supported: true, original: value.to_s }
      rescue StandardError => error
        { supported: false, original: nil, error: error }
      end
    end
  end
end
