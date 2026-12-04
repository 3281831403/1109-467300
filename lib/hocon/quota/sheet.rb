# encoding: utf-8

require_relative '../config_error'

module Hocon::Quota
  module Provenance
    module_function

    def description(value_or_origin)
      origin = value_or_origin
      if origin.respond_to?(:origin)
        origin = origin.origin
      end
      return nil if origin.nil?
      origin.respond_to?(:description) ? origin.description : origin.to_s
    end

    def line(value_or_origin)
      origin = value_or_origin
      if origin.respond_to?(:origin)
        origin = origin.origin
      end
      return nil if origin.nil? || !origin.respond_to?(:line_number)
      line = origin.line_number
      line && line >= 0 ? line : nil
    end

    def filename(value_or_origin)
      origin = value_or_origin
      if origin.respond_to?(:origin)
        origin = origin.origin
      end
      return nil if origin.nil? || !origin.respond_to?(:filename)
      origin.filename
    end

    def hash_for(value_or_origin, path = nil)
      origin = value_or_origin
      if origin.respond_to?(:origin)
        origin = origin.origin
      end
      {
          "path" => path,
          "origin" => description(origin),
          "line" => line(origin),
          "filename" => filename(origin),
      }
    end
  end

  # One reason a purpose could not be allocated.
  class Rejection
    attr_reader :code, :path, :origin, :value, :message, :details

    def initialize(code, path: nil, origin: nil, value: nil, message: nil, details: {})
      @code = code
      @path = path
      @origin = origin
      @value = value
      @message = message || default_message
      @details = details
    end

    def origin_description
      Provenance.description(@origin)
    end

    def line
      Provenance.line(@origin)
    end

    def filename
      Provenance.filename(@origin)
    end

    def code_name
      @code.to_s
    end

    def to_h
      {
          "code" => code_name,
          "path" => @path,
          "origin" => origin_description,
          "line" => line,
          "filename" => filename,
          "value" => @value,
          "message" => @message,
      }.merge(@details)
    end

    def to_s
      location = [@path, origin_description].compact.join(" @ ")
      location.empty? ? @message : "#{@message} (#{location})"
    end

    private

    def default_message
      "purpose was rejected (#{@code})"
    end
  end

  # A volume as it stands when the sheet is issued.
  class VolumeLedger
    attr_reader :name, :initial_bytes, :granularity_bytes, :origin, :allocations, :error
    attr_accessor :remaining_bytes, :raw_value, :source_path, :remaining_field,
                  :granularity_field

    def initialize(name, initial_bytes, granularity_bytes, origin, error = nil)
      @name = name
      @initial_bytes = initial_bytes
      @remaining_bytes = initial_bytes
      @granularity_bytes = granularity_bytes
      @origin = origin
      @allocations = []
      @error = error
    end

    def allocate(entry)
      @remaining_bytes -= entry.bytes
      @allocations << entry
    end

    def available?
      @error.nil? && !@remaining_bytes.nil?
    end

    def allocated_bytes
      @allocations.inject(0) { |sum, e| sum + e.bytes }
    end
    alias charged_bytes allocated_bytes

    def to_h
      {
          "name" => @name,
          "initial_bytes" => @initial_bytes,
          "remaining_bytes" => @remaining_bytes,
          "granularity_bytes" => @granularity_bytes,
          "origin" => Provenance.description(@origin),
          "line" => Provenance.line(@origin),
          "filename" => Provenance.filename(@origin),
          "allocated_bytes" => @allocations.inject(0) { |sum, e| sum + e.bytes },
          "allocations" => @allocations.map(&:purpose),
      }
    end
  end

  # A reservation pool as it stands when the sheet is issued.
  class ReservationLedger
    attr_reader :name, :total_bytes, :origin, :charges, :error, :aliases, :paths
    attr_accessor :remaining_bytes, :raw_value, :source_path, :total_field

    def initialize(name, total_bytes, origin, aliases: [], paths: [], error: nil)
      @name = name
      @total_bytes = total_bytes
      @remaining_bytes = total_bytes
      @origin = origin
      @aliases = aliases
      @paths = paths
      @charges = []
      @error = error
    end

    def allocate(entry)
      @remaining_bytes -= entry.bytes
      @charges << entry
    end

    def available?
      @error.nil? && !@remaining_bytes.nil?
    end

    def charged_bytes
      @charges.inject(0) { |sum, e| sum + e.bytes }
    end
    alias allocated_bytes charged_bytes

    def to_h
      {
          "name" => @name,
          "aliases" => @aliases,
          "paths" => @paths,
          "total_bytes" => @total_bytes,
          "remaining_bytes" => @remaining_bytes,
          "origin" => Provenance.description(@origin),
          "line" => Provenance.line(@origin),
          "filename" => Provenance.filename(@origin),
          "charged_bytes" => @charges.inject(0) { |sum, e| sum + e.bytes },
          "charges" => @charges.map(&:purpose),
      }
    end
  end

  # One work order's result.
  class Entry
    attr_reader :purpose, :status, :volume, :bytes, :requested_bytes,
                :granularity_bytes, :reservation, :reservation_reference,
                :order, :path, :origin, :rejection, :rejections,
                :primary_name, :backup_name, :backup_allowed, :details

    def initialize(purpose:, status:, path:, origin:, order: nil,
                   volume: nil, bytes: nil, requested_bytes: nil,
                   granularity_bytes: nil, reservation: nil,
                   reservation_reference: nil, rejection: nil,
                   rejections: [], primary_name: nil, backup_name: nil,
                   backup_allowed: nil, details: {})
      @purpose = purpose
      @status = status
      @path = path
      @origin = origin
      @order = order
      @volume = volume
      @bytes = bytes
      @requested_bytes = requested_bytes
      @granularity_bytes = granularity_bytes
      @reservation = reservation
      @reservation_reference = reservation_reference
      @rejection = rejection
      @rejections = rejections
      @primary_name = primary_name
      @backup_name = backup_name
      @backup_allowed = backup_allowed
      @details = details
    end

    def accepted?
      @status == :accepted
    end

    def rejected?
      @status == :rejected
    end

    def status_name
      @status.to_s
    end

    def actual_bytes
      @bytes
    end

    def selected_volume
      @volume
    end

    def chosen_volume
      @volume
    end

    def allocated_bytes
      @bytes
    end

    def volume_name
      @volume
    end

    def effective_origin
      (@rejection && @rejection.origin) || @origin
    end

    def origin_description
      Provenance.description(effective_origin)
    end

    def line
      Provenance.line(effective_origin)
    end

    def filename
      Provenance.filename(effective_origin)
    end

    def rejection_reason
      @rejection && @rejection.to_s
    end

    def rejected_by
      @rejection
    end

    def to_h
      base = {
          "purpose" => @purpose,
          "status" => status_name,
          "path" => @path,
          "order" => @order,
          "origin" => Provenance.description(@origin),
          "line" => Provenance.line(@origin),
          "filename" => Provenance.filename(@origin),
          "selected_volume" => @volume,
          "volume" => @volume,
          "actual_bytes" => @bytes,
          "bytes" => @bytes,
          "allocated_bytes" => @bytes,
          "requested_bytes" => @requested_bytes,
          "granularity_bytes" => @granularity_bytes,
          "reservation" => @reservation,
          "reservation_reference" => @reservation_reference,
          "primary" => @primary_name,
          "backup" => @backup_name,
          "backup_allowed" => @backup_allowed,
          "rejection" => @rejection && @rejection.to_h,
          "rejections" => @rejections.map(&:to_h),
      }
      base.merge(@details)
    end

    def to_s
      if accepted?
        "#{@purpose}: accepted on #{@volume} (#{@bytes} bytes)"
      elsif @status == :disabled
        "#{@purpose}: disabled (#{rejection_reason})"
      else
        "#{@purpose}: rejected (#{rejection_reason})"
      end
    end
  end

  # The immutable result handed to the host allocator.
  class Sheet
    include Enumerable

    attr_reader :entries, :volumes, :reservations, :config, :options, :schema

    def initialize(entries, volumes, reservations, config, options = {}, schema = {})
      @entries = entries
      @volumes = volumes
      @reservations = reservations
      @config = config
      @options = options
      @schema = schema
    end

    def each(&block)
      @entries.each(&block)
    end

    def size
      @entries.size
    end
    alias length size

    def empty?
      @entries.empty?
    end

    def [](purpose_or_index)
      if purpose_or_index.is_a?(Integer)
        @entries[purpose_or_index]
      else
        @entries.find { |e| e.purpose == purpose_or_index.to_s }
      end
    end

    def accepted
      @entries.select(&:accepted?)
    end

    def rejected
      @entries.select(&:rejected?)
    end

    def disabled
      @entries.select { |e| e.status == :disabled }
    end

    def accepted?
      @entries.all? { |e| e.accepted? || e.status == :disabled }
    end

    def complete?
      accepted?
    end

    def purposes
      @entries
    end
    alias items purposes
    alias lines purposes

    def volume(name)
      @volumes[name.to_s]
    end

    def reservation(name)
      @reservations[name.to_s]
    end

    def to_h
      {
          "purposes" => @entries.map(&:to_h),
          "entries" => @entries.map(&:to_h),
          "volumes" => @volumes.inject({}) { |h, (k, v)| h[k] = v.to_h; h },
          "reservations" => @reservations.inject({}) { |h, (k, v)| h[k] = v.to_h; h },
      }
    end
    alias as_json to_h

    def to_json(*args)
      require 'json'
      JSON.generate(to_h, *args)
    end

    def render(format = :json, *args)
      case format
        when :json, "json"
          require 'json'
          JSON.pretty_generate(to_h, *args)
        when :hocon, "hocon"
          require_relative '../config_render_options'
          options = Hocon::ConfigRenderOptions.defaults
          options.origin_comments = false
          options.json = false
          options.key_value_separator = :colon
          to_config.render(options)
        else
          raise ArgumentError, "unknown quota sheet format #{format.inspect}"
      end
    end

    def to_config
      require_relative '../config_value_factory'
      Hocon::ConfigValueFactory.from_any_ref(to_h, "quota sheet")
    end

    # Re-issues this sheet after stacking a newer configuration layer on top
    # of the current configuration.  All purposes are recomputed; in
    # particular, every purpose that still references a reservation touched
    # by the new layer is recomputed against the new reservation balance.
    def recheck(revision_or_options = nil, options = {})
      if revision_or_options.is_a?(Hash)
        options = revision_or_options
        revision_or_options = nil
      end
      revision = options[:revision] || options[:layer] || revision_or_options
      base = @config
      if options[:fallback]
        base = base.with_fallback(options[:fallback])
      end
      merged = revision ? revision.with_fallback(base) : base

      carry = {}
      carry[:order_hint] = @entries.map(&:purpose) unless options.key?(:order_hint)
      carry[:primary] = @options[:primary] if @options.key?(:primary) && !options.key?(:primary)
      carry[:backup] = @options[:backup] if @options.key?(:backup) && !options.key?(:backup)
      %i[purposes_path volumes_path reservations_path].each do |key|
        carry[key] = @options[key] if @options.key?(key) && !options.key?(key)
      end

      extra = options.reject { |k, _| %i[revision layer fallback].include?(k) }
      Hocon::Quota.calculate(merged, carry.merge(extra))
    end
    alias recheck_with_fallback recheck
    alias recalculate recheck
    alias with_revision recheck

    def affected_purposes(*reservation_names)
      names = reservation_names.map(&:to_s)
      @entries.select do |entry|
        entry_reservation = entry.reservation.to_s
        entry_reference = entry.reservation_reference.to_s
        names.any? do |name|
          entry_reservation == name ||
              entry_reference == name ||
              entry_reference.split(".").last == name.split(".").last
        end
      end
    end

    def dependent_purposes(reservation_name)
      affected_purposes(reservation_name)
    end
  end

  AllocationSheet = Sheet
  QuotaSheet = Sheet
end
