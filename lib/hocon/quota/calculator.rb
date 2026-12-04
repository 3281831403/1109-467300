# encoding: utf-8

require_relative '../config_error'
require_relative '../config_value'
require_relative '../config_value_type'
require_relative 'size'
require_relative 'sheet'

module Hocon::Quota
  Field = Struct.new(:key, :value, :path, :origin)

  # Computes an allocation sheet from a fallback-merged HOCON Config.
  #
  # Substitutions are resolved before anything else.  This matters because
  # `S = ${reservations.R}` must resolve to the *same* reservation object as
  # `R`; two paths to one work item are not two work items.
  class Calculator
    PURPOSE_SECTIONS = %w[
      purposes purpose uses consumers clients allocations jobs requests tasks
      applications applicants tenants workorders work_orders orders
      用途 用途清单 用途集 申请清单 申请集 工单用途 工单 工单清单
    ].freeze

    VOLUME_SECTIONS = %w[
      volumes volume disks drives media targets stores luns lands locations
      placements placement landings cabinets
      卷 存储卷 磁盘 盘 落卷 卷组 卷清单 落点 落点清单 位置 落卷位置
    ].freeze

    RESERVATION_SECTIONS = %w[
      reservations reservation reserve reserved holds slots items workitems
      work_items workorders work_orders orders quotas pools provisions
      actual_reservations actual_work_items shared_reservations
      预留项 预留项清单 预留 保留项 配额项 工单项 实际工单项 实际预留项
      共享预留项 工单 工单清单
    ].freeze

    REQUEST_KEYS = %w[
      request bytes amount size need demand quota requested requestedbytes
      request_size weight cost
      申请 申请量 申请字节 申请大小 需求 请求 大小 数量 配额 字节 用量
    ].freeze

    RESERVATION_KEYS = %w[
      reservation reservationref reservationreference reserve reserved slot
      item workitem workorder work_order hold reservationpath quotaref
      reservationname reservation_key
      预留项 预留项引用 预留 引用预留 引用预留项 工单项 实际预留项 实际工单项 工单 配额项
    ].freeze

    PRIMARY_KEYS = %w[
      primary primaryvolume volume target destination main primarytarget
      primarypath land landingvolume landingvolumeid primary_target
      主卷 主盘 主 主存储卷 落卷 目标卷 落卷位置 主落卷
    ].freeze

    BACKUP_KEYS = %w[
      backup secondary backupvolume alternate fallbackvolume spare standby
      backup_target backup_path secondaryvolume failovervolume overflowvolume
      备卷 备用卷 副卷 备份卷 备盘 备 备用存储卷 借卷 回退卷 故障转移卷
    ].freeze

    ALLOW_BACKUP_KEYS = %w[
      allowbackup backupallowed allowssecondary canusebackup borrowbackup
      allowborrowbackup usebackup backupenabled fallbackallowed
      allowfallback backup_permitted permitbackup canborrow
      allowsecondary usealternate use_spare allowspare
      allowfailover failoverallowed canfailover failover backupok
      允许备卷 允许借用备卷 允许借备卷 可借备卷 借用备卷 允许备份 允许使用备卷
      允许回退 允许使用备用卷 可用备卷 允许故障转移 允许溢出 允许换卷
    ].freeze

    GRANULARITY_KEYS = %w[
      granularity granularitybytes allocationgranularity allocationunit
      allocationstep allocgranularity align alignment round roundto step
      unit blocksize grain quantum
      粒度 分配粒度 圆整粒度 对齐 对齐粒度 步长 单位 块大小 分配单位
    ].freeze

    PRIMARY_GRANULARITY_KEYS = %w[
      primarygranularity maingranularity primarygranularitybytes
      volumegranularity primaryalign primaryround
      主卷粒度 主盘粒度 主粒度 主卷分配粒度
    ].freeze

    BACKUP_GRANULARITY_KEYS = %w[
      backupgranularity secondarygranularity backupgranularitybytes
      backupalign backupround secondaryalign
      备卷粒度 备用卷粒度 副卷粒度 备粒度 备卷分配粒度
    ].freeze

    ORDER_KEYS = %w[order sequence seq workorder ticket index position priority rank
                    顺序 序号 次序 工单顺序 优先级].freeze

    NAME_KEYS = %w[name id purpose label key 名称 名 用途名 标识].freeze

    REMAINING_KEYS = %w[
      remaining remainingbytes free available freebytes left remainingcapacity
      remaining_space space free_space
      剩余 剩余额度 剩余字节 剩余容量 剩余空间 可用 可用额度 可用字节
    ].freeze

    CAPACITY_KEYS = %w[capacity total size 容量 总额 总量 总容量].freeze
    USED_KEYS = %w[used consumed allocated 已用 已分配 已使用].freeze

    RESERVATION_TOTAL_KEYS = %w[
      total totalbytes size amount quota capacity limit reserved bytes
      total_size quota_bytes
      总额 总量 总额字节 总字节 配额 容量 上限 预留总额 大小 数量
    ].freeze

    MAX_SECTION_DEPTH = 4

    class PurposeSpec
      attr_reader :name, :path, :value, :index
      attr_accessor :settlement_index

      def initialize(name, path, value, index)
        @name = name
        @path = path
        @value = value
        @index = index
        @settlement_index = nil
      end

      def null?
        Calculator.null_value?(@value)
      end

      def object?
        Calculator.object_value?(@value)
      end
    end

    def initialize(config, options = {})
      @original_config = config
      @options = options || {}
      @purpose_section_path = nil
    end

    def calculate
      @config = prepare_config(@original_config)
      @root = @config.root

      @purposes = gather_purposes
      @volumes = {}
      @volume_alias = {}
      @reservations = {}
      @reservation_alias = {}
      @reservation_identity = {}

      build_volume_registry
      build_reservation_registry

      ordered = order_purposes(@purposes)
      ordered.each_with_index { |purpose, position| purpose.settlement_index = position }
      entries = ordered.map { |purpose| settle(purpose) }

      Sheet.new(entries, @volumes, @reservations, @config, @options,
                {
                    "purposes" => @purpose_section_path,
                    "volumes" => @volume_section_path,
                    "reservations" => @reservation_section_path,
                })
    end

    class << self
      def object_value?(value)
        !value.nil? && value.respond_to?(:value_type) &&
            value.value_type == Hocon::ConfigValueType::OBJECT
      end

      def list_value?(value)
        !value.nil? && value.respond_to?(:value_type) &&
            value.value_type == Hocon::ConfigValueType::LIST
      end

      def null_value?(value)
        !value.nil? && value.respond_to?(:value_type) &&
            value.value_type == Hocon::ConfigValueType::NULL
      end
    end

    private

    def prepare_config(config)
      if config.nil?
        raise Hocon::ConfigError::ConfigBugOrBrokenError.new("no config supplied to quota calculation")
      end

      if @options[:fallback] && config.respond_to?(:with_fallback)
        config = config.with_fallback(@options[:fallback])
      end

      if config.respond_to?(:resolve) && config.respond_to?(:root)
        config.resolve
      else
        require_relative '../config_value_factory'
        object = Hocon::ConfigValueFactory.from_any_ref(config, "quota input")
        unless object.respond_to?(:to_config)
          raise Hocon::ConfigError::ConfigBugOrBrokenError.new(
              "quota calculation expects a Hocon::Config, got #{config.class}")
        end
        object.to_config.resolve
      end
    end

    # ------------------------------------------------------------------
    # HOCON access helpers
    # ------------------------------------------------------------------

    def norm(key)
      key.to_s.downcase.gsub(/[^a-z0-9一-鿿]/, '')
    end

    def object?(value)
      self.class.object_value?(value)
    end

    def list?(value)
      self.class.list_value?(value)
    end

    def null?(value)
      self.class.null_value?(value)
    end

    def raw(value, key)
      return nil unless object?(value)
      value[key]
    rescue StandardError
      nil
    end

    def unwrap(value)
      return nil if value.nil?
      value.respond_to?(:unwrapped) ? value.unwrapped : value
    end

    def value_origin(value, fallback = nil)
      value.respond_to?(:origin) ? value.origin : fallback
    end

    def field_for(container, aliases, prefix = nil)
      return nil unless object?(container)
      wanted = aliases.map { |a| norm(a) }
      container.keys.each do |key|
        next unless wanted.include?(norm(key))
        value = raw(container, key)
        path = prefix.nil? ? key.to_s : "#{prefix}.#{key}"
        return Field.new(key.to_s, value, path, value_origin(value, container.origin))
      end
      nil
    end

    def matching_key(container, name)
      return nil unless object?(container)
      wanted = norm(name)
      container.keys.each do |key|
        return key if norm(key) == wanted
      end
      nil
    end

    def parse_size(value, path)
      Size.parse(value, path)
    end

    def parse_boolean(value)
      return nil if value.nil?
      raw_value = unwrap(value)
      return nil if raw_value.nil?

      case raw_value
        when true, false
          raw_value
        when Numeric
          raw_value != 0
        else
          case raw_value.to_s.strip.downcase
            when "true", "yes", "on", "1", "enabled", "allow", "allowed", "permit", "permitted"
              true
            when "false", "no", "off", "0", "disabled", "deny", "denied", "forbid", "forbidden"
              false
            else
              nil
          end
      end
    end

    def rejection(code, path: nil, origin: nil, value: nil, message: nil, details: {})
      Rejection.new(code, path: path, origin: origin, value: value, message: message, details: details)
    end

    # ------------------------------------------------------------------
    # Sections
    # ------------------------------------------------------------------

    # Finds a section by name at the shallowest object depth.  A candidate is
    # valid only when its children look right, so `work_orders` is treated as a
    # reservations section when its children carry totals, not as a purposes
    # section merely because the name contains "orders".
    def find_section(names, explicit_path = nil, &child_test)
      if explicit_path
        value = peek_path(explicit_path)
        if value && section_matches?(value, child_test)
          return {name: explicit_path, value: value, path: explicit_path}
        end
      end

      wanted = names.map { |n| norm(n) }
      candidates = []

      walk_sections(@root, "", 0, wanted) do |name, value, path, depth|
        next unless section_matches?(value, child_test)
        candidates << {name: name, value: value, path: path, depth: depth}
      end

      candidates.sort_by! { |c| [c[:depth], c[:path]] }
      candidates.first
    end

    def walk_sections(container, prefix, depth, wanted, &block)
      return if depth > MAX_SECTION_DEPTH
      return unless object?(container)

      container.keys.each do |key|
        value = raw(container, key)
        next if value.nil?
        path = prefix.empty? ? key.to_s : "#{prefix}.#{key}"

        if wanted.include?(norm(key))
          yield(key.to_s, value, path, depth) if object?(value) || list?(value)
          # Do not descend into a recognized section; its children are not
          # themselves section containers.
          next
        end

        if object?(value)
          walk_sections(value, path, depth + 1, wanted, &block)
        end
      end
    end

    def section_matches?(value, child_test)
      return false if value.nil? || null?(value)
      if list?(value)
        return value.size == 0 || value.any? { |item| child_test.call(item) }
      end
      return false unless object?(value)
      return false if value.empty?
      value.keys.any? do |key|
        child_test.call(raw(value, key))
      end
    end

    def peek_path(path)
      return nil unless @root.respond_to?(:peek_path)
      require_relative '../path'
      @root.peek_path(Hocon::Impl::Path.new_path(path))
    rescue StandardError
      nil
    end

    # ------------------------------------------------------------------
    # Purposes
    # ------------------------------------------------------------------

    def gather_purposes
      section = find_section(PURPOSE_SECTIONS, @options[:purposes_path]) do |child|
        purpose_child?(child)
      end

      if section
        @purpose_section_path = section[:path]
        return purposes_from_section(section)
      end

      # No explicit purposes section: accept top-level purpose-shaped objects.
      results = []
      collect_loose_purposes(@root, "", 0, results)
      results
    end

    def purpose_child?(child)
      return true if null?(child)
      return false unless object?(child)
      has_request = !field_for(child, REQUEST_KEYS).nil?
      has_reservation = !field_for(child, RESERVATION_KEYS).nil?
      has_target = !field_for(child, PRIMARY_KEYS).nil? ||
          !field_for(child, BACKUP_KEYS).nil? ||
          !field_for(child, GRANULARITY_KEYS).nil? ||
          !field_for(child, ALLOW_BACKUP_KEYS).nil?
      (has_request || has_reservation) && (has_target || has_request)
    end

    def purposes_from_section(section)
      value = section[:value]
      results = []

      if list?(value)
        value.each_with_index do |item, index|
          next if null?(item)
          next unless object?(item)
          name_field = field_for(item, NAME_KEYS, section[:path])
          name = name_field && unwrap(name_field.value)
          name = name.to_s.strip unless name.nil?
          name = "purpose_#{index}" if name.nil? || name.empty?
          results << make_purpose(name, item, "#{section[:path]}.#{name}", index)
        end
      elsif object?(value)
        value.keys.each_with_index do |key, index|
          child = raw(value, key)
          results << make_purpose(key.to_s, child, "#{section[:path]}.#{key}", index)
        end
      end

      results
    end

    def collect_loose_purposes(container, prefix, depth, results)
      return if depth > 2
      return unless object?(container)

      container.keys.each do |key|
        value = raw(container, key)
        next if value.nil? || null?(value)
        path = prefix.empty? ? key.to_s : "#{prefix}.#{key}"
        if purpose_child?(value) && !known_section_name?(key)
          results << make_purpose(key.to_s, value, path, results.size)
        elsif object?(value) && !known_section_name?(key)
          collect_loose_purposes(value, path, depth + 1, results)
        end
      end
    end

    def make_purpose(name, value, path, index)
      PurposeSpec.new(name, path, value, index)
    end

    def known_section_name?(key)
      (PURPOSE_SECTIONS + VOLUME_SECTIONS + RESERVATION_SECTIONS).any? do |name|
        norm(name) == norm(key)
      end
    end

    def order_purposes(purposes)
      hint = @options[:order_hint]
      hint_index = {}
      if hint.respond_to?(:each_with_index)
        hint.each_with_index { |name, i| hint_index[name.to_s] = i }
      end

      # When rechecking a revision the previous work-order sequence wins for
      # purposes that already existed; purposes introduced by the revision
      # are appended after them.  Brand-new work orders otherwise sort by
      # their position in the merged HOCON text.
      max_hint = hint_index.empty? ? -1 : hint_index.values.max

      purposes.sort_by do |purpose|
        explicit = explicit_order(purpose)
        if explicit
          [0, explicit, purpose.index]
        elsif hint_index.key?(purpose.name)
          [0, hint_index[purpose.name], purpose.index]
        elsif !hint_index.empty?
          [1, max_hint + 1 + purpose.index, purpose.index]
        else
          [1, purpose.index, 0]
        end
      end
    end

    def explicit_order(purpose)
      return nil unless purpose.object?
      field = field_for(purpose.value, ORDER_KEYS, purpose.path)
      return nil if field.nil?
      text = unwrap(field.value).to_s.strip
      Float(text)
    rescue StandardError
      nil
    end

    # ------------------------------------------------------------------
    # Volumes
    # ------------------------------------------------------------------

    def build_volume_registry
      section = find_section(VOLUME_SECTIONS, @options[:volumes_path]) do |child|
        volume_like?(child)
      end

      if section
        @volume_section_path = section[:path]
        register_volume_container(section[:value], section[:path])
      end

      # Also accept volumes declared at the top level or inside a cabinet
      # object, but never inside the purposes section.
      collect_loose_volumes(@root, "", 0)
    end

    def register_volume_container(container, prefix)
      return unless object?(container)
      container.keys.each do |key|
        value = raw(container, key)
        next if value.nil? || null?(value)
        next unless volume_like?(value)
        register_volume(key.to_s, value, "#{prefix}.#{key}")
      end
    end

    def collect_loose_volumes(container, prefix, depth)
      return if depth > 2
      return unless object?(container)

      container.keys.each do |key|
        value = raw(container, key)
        next if value.nil? || null?(value)
        path = prefix.empty? ? key.to_s : "#{prefix}.#{key}"
        next if inside_purpose_section?(path)
        next if known_section_name?(key)
        if volume_like?(value)
          register_volume(key.to_s, value, path)
        elsif object?(value) && !known_section_name?(key)
          collect_loose_volumes(value, path, depth + 1)
        end
      end
    end

    def inside_purpose_section?(path)
      !@purpose_section_path.nil? &&
          (path == @purpose_section_path || path.start_with?("#{@purpose_section_path}."))
    end

    def volume_like?(value)
      return false unless object?(value)
      !field_for(value, REMAINING_KEYS).nil? ||
          !field_for(value, CAPACITY_KEYS).nil? ||
          !field_for(value, GRANULARITY_KEYS).nil?
    end

    def register_volume(name, value, path)
      existing_name = @volume_alias[name] || @volume_alias[norm(name)] || @volume_alias[path]
      return @volumes[existing_name] if existing_name

      remaining = nil
      granularity = 1
      error = nil
      remaining_field = field_for(value, REMAINING_KEYS, path)
      granularity_field = field_for(value, GRANULARITY_KEYS, path)

      begin
        if remaining_field
          remaining = parse_size(remaining_field.value, remaining_field.path)
        else
          capacity_field = field_for(value, CAPACITY_KEYS, path)
          used_field = field_for(value, USED_KEYS, path)
          if capacity_field
            capacity = parse_size(capacity_field.value, capacity_field.path)
            used = used_field ? parse_size(used_field.value, used_field.path) : 0
            remaining = capacity - used
          end
        end

        if granularity_field && !object?(granularity_field.value)
          parsed = parse_size(granularity_field.value, granularity_field.path)
          granularity = parsed if parsed > 0
        end
      rescue Hocon::ConfigError => e
        error = e
      end

      ledger = VolumeLedger.new(name, remaining, granularity, value_origin(value), error)
      ledger.raw_value = value
      ledger.source_path = path
      ledger.remaining_field = remaining_field
      ledger.granularity_field = granularity_field

      @volumes[name] = ledger
      register_alias(@volume_alias, name, name)
      register_alias(@volume_alias, path, name)
      register_alias(@volume_alias, norm(name), name)
      register_alias(@volume_alias, norm(path), name)
      ledger
    end

    def register_alias(map, key, value)
      return if key.nil?
      map[key] = value unless map.key?(key)
    end

    def lookup_volume(reference)
      return nil if reference.nil?
      return nil if null?(reference)

      if object?(reference)
        # An inline volume descriptor.
        field = field_for(reference, %w[volume name id 卷 名称], nil)
        if field
          return lookup_volume(field.value)
        end
        if volume_like?(reference)
          name = "volume_#{@volumes.size + 1}"
          return register_volume(name, reference, name)
        end
        return nil
      end

      name = unwrap(reference).to_s
      return nil if name.empty?

      direct = @volume_alias[name] || @volume_alias[norm(name)]
      return @volumes[direct] if direct

      short = name.split(".").last
      direct = @volume_alias[short] || @volume_alias[norm(short)]
      return @volumes[direct] if direct

      value = peek_path(name)
      value ||= peek_path("volumes.#{short}")
      return register_volume(short, value, name) if volume_like?(value)

      nil
    end

    def volume_granularity_override(volume, purpose_name)
      value = volume.raw_value
      return nil unless object?(value)
      desired = norm(purpose_name)

      containers = %w[granularities grains granularitybypurpose bypurpose purposes
                      粒度清单 按用途粒度 分配粒度清单]

      # A volume may also spell the per-purpose map directly as
      #   granularity { A = 4 B, B = 8 B }
      GRANULARITY_KEYS.each do |key|
        field = field_for(value, [key])
        if field && object?(field.value)
          containers << key
        end
      end

      containers.uniq.each do |container_name|
        container_field = field_for(value, [container_name])
        next unless container_field && object?(container_field.value)
        key = matching_key(container_field.value, desired)
        next if key.nil?
        child = raw(container_field.value, key)
        if object?(child)
          gran_field = field_for(child, GRANULARITY_KEYS, "#{container_field.path}.#{key}")
          return parse_size(gran_field.value, gran_field.path) if gran_field
        else
          return parse_size(child, "#{container_field.path}.#{key}")
        end
      end

      nil
    rescue Hocon::ConfigError
      nil
    end

    # ------------------------------------------------------------------
    # Reservations
    # ------------------------------------------------------------------

    def build_reservation_registry
      section = find_section(RESERVATION_SECTIONS, @options[:reservations_path]) do |child|
        reservation_like?(child)
      end

      if section
        @reservation_section_path = section[:path]
        flatten_reservation_entries(section[:value], section[:path]).each do |name, path, value|
          register_reservation(name, value, path)
        end
      end

      collect_loose_reservations(@root, "", 0)
    end

    def flatten_reservation_entries(container, prefix = nil)
      results = []
      return results unless object?(container)

      container.keys.each do |key|
        value = raw(container, key)
        path = prefix.nil? ? key.to_s : "#{prefix}.#{key}"
        if null?(value)
          results << [key.to_s, path, value]
        elsif object?(value) && reservation_like?(value)
          results << [key.to_s, path, value]
        elsif object?(value)
          results.concat(flatten_reservation_entries(value, path))
        else
          results << [key.to_s, path, value]
        end
      end

      results
    end

    def collect_loose_reservations(container, prefix, depth)
      return if depth > 2
      return unless object?(container)

      container.keys.each do |key|
        value = raw(container, key)
        next if value.nil? || null?(value)
        path = prefix.empty? ? key.to_s : "#{prefix}.#{key}"
        next if inside_purpose_section?(path)
        next if known_section_name?(key)
        # Loose scanning must only accept genuine reservation objects.  A
        # purpose's scalar `request` must never become a reservation.
        if object?(value) && reservation_like?(value)
          register_reservation(key.to_s, value, path)
        elsif object?(value) && !purpose_child?(value)
          collect_loose_reservations(value, path, depth + 1)
        end
      end
    end

    def reservation_like?(value)
      return false if value.nil? || null?(value)
      return true unless object?(value)
      !field_for(value, RESERVATION_TOTAL_KEYS + REMAINING_KEYS).nil?
    end

    def register_reservation(name, value, path)
      if object?(value)
        identity = @reservation_identity[value.object_id]
        if identity
          add_alias(@reservations[identity], path)
          register_alias(@reservation_alias, name, identity)
          register_alias(@reservation_alias, path, identity)
          register_alias(@reservation_alias, norm(name), identity)
          register_alias(@reservation_alias, norm(path), identity)
          return @reservations[identity]
        end
      end

      existing = @reservation_alias[name] || @reservation_alias[norm(name)]
      return @reservations[existing] if existing

      total = nil
      error = nil
      total_field = nil

      begin
        if object?(value)
          total_field = field_for(value, RESERVATION_TOTAL_KEYS, path)
          total_field ||= field_for(value, REMAINING_KEYS, path)
          if total_field
            total = parse_size(total_field.value, total_field.path)
          else
            error = Hocon::ConfigError::ConfigBugOrBrokenError.new(
                "#{path} does not declare a reservation total")
          end
        elsif null?(value)
          error = Hocon::ConfigError::ConfigBugOrBrokenError.new("#{path} is null")
        else
          total = parse_size(value, path)
        end
      rescue Hocon::ConfigError => e
        error = e
      end

      ledger = ReservationLedger.new(name, total, value_origin(value, @root.origin),
                                     aliases: [path], paths: [path], error: error)
      ledger.raw_value = value
      ledger.source_path = path
      ledger.total_field = total_field

      @reservations[name] = ledger
      @reservation_identity[value.object_id] = name if object?(value)
      register_alias(@reservation_alias, name, name)
      register_alias(@reservation_alias, path, name)
      register_alias(@reservation_alias, norm(name), name)
      register_alias(@reservation_alias, norm(path), name)
      ledger
    end

    def add_alias(ledger, path)
      ledger.aliases << path unless ledger.aliases.include?(path)
      ledger.paths << path unless ledger.paths.include?(path)
    end

    def lookup_reservation(reference)
      return nil if reference.nil? || null?(reference)

      if object?(reference)
        identity = @reservation_identity[reference.object_id]
        return @reservations[identity] if identity
        if reservation_like?(reference)
          name = "reservation_#{@reservations.size + 1}"
          return register_reservation(name, reference, name)
        end
        return nil
      end

      name = unwrap(reference).to_s
      return nil if name.empty?

      direct = @reservation_alias[name] || @reservation_alias[norm(name)]
      return @reservations[direct] if direct

      short = name.split(".").last
      direct = @reservation_alias[short] || @reservation_alias[norm(short)]
      return @reservations[direct] if direct

      candidates = [name, "reservations.#{name}"]
      if @reservation_section_path
        candidates << "#{@reservation_section_path}.#{name}"
        candidates << "#{@reservation_section_path}.#{short}"
      end
      candidates.each do |candidate|
        value = peek_path(candidate)
        return register_reservation(short, value, candidate) if reservation_like?(value)
      end

      nil
    end

    # ------------------------------------------------------------------
    # Settlement
    # ------------------------------------------------------------------

    def settle(purpose)
      return disabled_entry(purpose) if purpose.null?

      data = read_purpose(purpose)
      unless data[:errors].empty?
        return rejected_entry(purpose, data, data[:errors])
      end

      if data[:request_bytes].nil?
        return rejected_entry(purpose, data,
                              [rejection(:missing_request, path: purpose.path,
                                         origin: value_origin(purpose.value),
                                         message: "purpose has no request size")])
      end

      if data[:reservation_reference] && data[:reservation].nil?
        ref = data[:reservation_reference]
        return rejected_entry(purpose, data,
                              [rejection(:missing_reservation,
                                         path: ref.path, origin: ref.origin,
                                         value: unwrap(ref.value),
                                         message: "reservation #{unwrap(ref.value).inspect} is not declared")])
      end

      primary = data[:primary_name] && @volumes[data[:primary_name]]
      backup = data[:backup_name] && @volumes[data[:backup_name]]

      primary_result = try_allocation(primary, data[:primary_granularity],
                                      data[:request_bytes], data[:reservation],
                                      data[:primary_name])
      if primary_result[:ok]
        return accepted_entry(purpose, data, primary, primary_result, false)
      end

      rejections = primary_result[:rejections].dup

      if data[:backup_allowed]
        if data[:backup_name].nil?
          rejections << rejection(:backup_missing, path: purpose.path,
                                  origin: value_origin(purpose.value),
                                  message: "backup borrowing is approved but no backup volume is configured")
        else
          backup_result = try_allocation(backup, data[:backup_granularity],
                                         data[:request_bytes], data[:reservation],
                                         data[:backup_name])
          if backup_result[:ok]
            return accepted_entry(purpose, data, backup, backup_result, true)
          end
          rejections.concat(backup_result[:rejections])
        end
      else
        rejections << backup_denied_rejection(data)
      end

      rejected_entry(purpose, data, rejections)
    end

    def read_purpose(purpose)
      data = {
          purpose: purpose,
          request: nil,
          request_bytes: nil,
          reservation: nil,
          reservation_reference: nil,
          primary_name: nil,
          backup_name: nil,
          backup_allowed: false,
          allow_field: nil,
          primary_field: nil,
          backup_field: nil,
          primary_granularity: 1,
          backup_granularity: 1,
          errors: [],
      }

      unless purpose.object?
        data[:request] = purpose.value
        begin
          data[:request_bytes] = parse_size(purpose.value, purpose.path)
        rescue Hocon::ConfigError => e
          data[:errors] << rejection(:invalid_request, path: purpose.path,
                                     origin: value_origin(purpose.value),
                                     message: e.message)
        end
        data[:primary_name] = default_primary_name
        return data
      end

      value = purpose.value

      request_field = field_for(value, REQUEST_KEYS, purpose.path)
      if request_field && object?(request_field.value)
        nested = field_for(request_field.value, REQUEST_KEYS + %w[bytes size amount], request_field.path)
        request_field = nested || request_field
      end

      unless request_field
        # `request { size = 5 }` is supported above; also allow a nested
        # `request` object under an alias such as `need`.
        %w[request need demand 需求 请求].each do |alias_name|
          outer = field_for(value, [alias_name], purpose.path)
          next unless outer && object?(outer.value)
          inner = field_for(outer.value, REQUEST_KEYS, outer.path)
          if inner
            request_field = inner
            break
          end
        end
      end

      if request_field
        data[:request] = request_field.value
        begin
          data[:request_bytes] = parse_size(request_field.value, request_field.path)
        rescue Hocon::ConfigError => e
          data[:errors] << rejection(:invalid_request, path: request_field.path,
                                     origin: request_field.origin, message: e.message)
        end
      end

      reservation_field = field_for(value, RESERVATION_KEYS, purpose.path)
      if reservation_field && object?(reservation_field.value)
        nested = field_for(reservation_field.value, RESERVATION_KEYS + %w[name id key], reservation_field.path)
        reservation_field = nested if nested
      end
      if reservation_field
        data[:reservation_reference] = reservation_field
        data[:reservation] = lookup_reservation(reservation_field.value)
      end

      data[:primary_field] = field_for(value, PRIMARY_KEYS, purpose.path)
      data[:backup_field] = field_for(value, BACKUP_KEYS, purpose.path)
      data[:allow_field] = field_for(value, ALLOW_BACKUP_KEYS, purpose.path)

      data[:backup_allowed] = backup_allowed?(value, data[:backup_field], data[:allow_field])
      data[:primary_name] = primary_name_for(data[:primary_field], purpose)
      data[:backup_name] = backup_name_for(data[:backup_field])

      begin
        data[:primary_granularity] = granularity_for(
            purpose, data[:primary_field], data[:primary_name],
            PRIMARY_GRANULARITY_KEYS)
        data[:backup_granularity] = granularity_for(
            purpose, data[:backup_field], data[:backup_name],
            BACKUP_GRANULARITY_KEYS)
      rescue Hocon::ConfigError => e
        data[:errors] << rejection(:invalid_granularity,
                                   path: purpose.path,
                                   origin: value_origin(value),
                                   message: e.message)
      end

      data
    end

    def backup_allowed?(value, backup_field, allow_field)
      parsed = parse_boolean(allow_field && allow_field.value)
      return parsed unless parsed.nil?

      if backup_field && object?(backup_field.value)
        nested = field_for(backup_field.value,
                           ALLOW_BACKUP_KEYS + %w[allowed enabled permitted 允许],
                           backup_field.path)
        parsed = parse_boolean(nested && nested.value)
        return parsed unless parsed.nil?
      end

      if backup_field && !object?(backup_field.value) && !null?(backup_field.value)
        raw_value = unwrap(backup_field.value)
        return true if raw_value == true
        return false if raw_value == false
      end

      # A purpose-level boolean such as `borrow = true`.
      %w[borrow backup_allowed allow_backup 借用 允许借用].each do |name|
        field = field_for(value, [name], nil)
        next unless field
        parsed = parse_boolean(field.value)
        return parsed unless parsed.nil?
      end

      false
    end

    def primary_name_for(field, purpose)
      if field
        if object?(field.value)
          nested = field_for(field.value, %w[volume name id target destination 卷 名称], field.path)
          return unwrap(nested.value).to_s if nested
          if volume_like?(field.value)
            name = "#{purpose.name}_primary"
            register_volume(name, field.value, field.path)
            return name
          end
        elsif !null?(field.value)
          raw_value = unwrap(field.value)
          return default_primary_name if raw_value == true
          return raw_value.to_s unless raw_value == false
        end
      end

      default_primary_name
    end

    def backup_name_for(field)
      if field
        if object?(field.value)
          nested = field_for(field.value, %w[volume name id target destination 卷 名称], field.path)
          return unwrap(nested.value).to_s if nested
          if volume_like?(field.value)
            name = "backup_#{@volumes.size + 1}"
            register_volume(name, field.value, field.path)
            return name
          end
        elsif !null?(field.value)
          raw_value = unwrap(field.value)
          return nil if raw_value == true || raw_value == false
          return raw_value.to_s
        end
      end

      return @options[:backup].to_s if @options[:backup]
      return "backup" if @volumes.key?("backup")
      return @volumes.keys[1] if @volumes.size > 1
      nil
    end

    def default_primary_name
      return @options[:primary].to_s if @options[:primary]
      return "primary" if @volumes.key?("primary")
      @volumes.keys.first
    end

    def granularity_for(purpose, volume_field, volume_name, specific_keys)
      if volume_field && object?(volume_field.value)
        nested = field_for(volume_field.value, GRANULARITY_KEYS, volume_field.path)
        if nested && !object?(nested.value)
          parsed = parse_size(nested.value, nested.path)
          return parsed if parsed > 0
        end
      end

      specific = field_for(purpose.value, specific_keys, purpose.path)
      if specific && !object?(specific.value)
        parsed = parse_size(specific.value, specific.path)
        return parsed if parsed > 0
      end

      generic = field_for(purpose.value, GRANULARITY_KEYS, purpose.path)
      if generic
        if object?(generic.value)
          # `granularity { bytes = 4 B }` names the size explicitly.
          inner = field_for(generic.value, %w[bytes size amount value 字节 大小 数量],
                             generic.path)
          if inner
            parsed = parse_size(inner.value, inner.path)
            return parsed if parsed > 0
          end
        else
          parsed = parse_size(generic.value, generic.path)
          return parsed if parsed > 0
        end
      end

      volume = volume_name && @volumes[volume_name]
      if volume
        override = volume_granularity_override(volume, purpose.name)
        return override if override && override > 0
        return volume.granularity_bytes if volume.granularity_bytes && volume.granularity_bytes > 0
      end

      1
    end

    def try_allocation(volume, granularity, request_bytes, reservation, volume_name)
      rejections = []

      if volume.nil?
        return {ok: false, rejections: [rejection(
            :missing_volume,
            path: nil,
            message: "no #{volume_name || 'target'} volume is configured")]}
      end

      if volume.error
        return {ok: false, rejections: [rejection(
            :volume_unavailable, path: volume.source_path, origin: volume.origin,
            message: volume.error.message)]}
      end

      if volume.remaining_bytes.nil?
        return {ok: false, rejections: [rejection(
            :volume_unavailable, path: volume.source_path, origin: volume.origin,
            message: "volume #{volume.name} has no remaining capacity")]}
      end

      rounded = Size.ceil_to(request_bytes, granularity)

      if rounded > volume.remaining_bytes
        rejections << rejection(
            :insufficient_volume_capacity,
            path: volume.remaining_field ? volume.remaining_field.path : volume.source_path,
            origin: volume.remaining_field ? volume.remaining_field.origin : volume.origin,
            value: volume.remaining_bytes,
            message: "#{volume.name} needs #{rounded} bytes but only #{volume.remaining_bytes} remain",
            details: {
                "volume" => volume.name,
                "required_bytes" => rounded,
                "remaining_bytes" => volume.remaining_bytes,
                "granularity_bytes" => granularity,
            })
        return {ok: false, rejections: rejections, required_bytes: rounded}
      end

      if reservation
        if reservation.error
          rejections << rejection(
              :reservation_unavailable, path: reservation.source_path,
              origin: reservation.origin, message: reservation.error.message)
          return {ok: false, rejections: rejections, required_bytes: rounded}
        end

        if reservation.remaining_bytes.nil?
          rejections << rejection(
              :reservation_unavailable, path: reservation.source_path,
              origin: reservation.origin,
              message: "reservation #{reservation.name} has no remaining total")
          return {ok: false, rejections: rejections, required_bytes: rounded}
        end

        if rounded > reservation.remaining_bytes
          rejections << rejection(
              :insufficient_reservation_capacity,
              path: reservation.total_field ? reservation.total_field.path : reservation.source_path,
              origin: reservation.total_field ? reservation.total_field.origin : reservation.origin,
              value: reservation.remaining_bytes,
              message: "reservation #{reservation.name} needs #{rounded} bytes but only " \
                       "#{reservation.remaining_bytes} remain",
              details: {
                  "reservation" => reservation.name,
                  "required_bytes" => rounded,
                  "remaining_bytes" => reservation.remaining_bytes,
                  "granularity_bytes" => granularity,
              })
          return {ok: false, rejections: rejections, required_bytes: rounded}
        end
      end

      {ok: true,
       bytes: rounded,
       granularity: granularity,
       volume_remaining_before: volume.remaining_bytes,
       reservation_remaining_before: reservation && reservation.remaining_bytes}
    end

    def accepted_entry(purpose, data, volume, result, used_backup)
      entry = Entry.new(
          purpose: purpose.name,
          status: :accepted,
          path: purpose.path,
          origin: value_origin(purpose.value),
          order: purpose.settlement_index || purpose.index,
          volume: volume.name,
          bytes: result[:bytes],
          requested_bytes: data[:request_bytes],
          granularity_bytes: result[:granularity],
          reservation: data[:reservation] && data[:reservation].name,
          reservation_reference: reference_text(data[:reservation_reference]),
          primary_name: data[:primary_name],
          backup_name: data[:backup_name],
          backup_allowed: data[:backup_allowed],
          details: {
              "used_backup" => used_backup,
              "volume_remaining_before" => result[:volume_remaining_before],
              "volume_remaining_after" => volume.remaining_bytes - result[:bytes],
              "reservation_remaining_before" => result[:reservation_remaining_before],
              "reservation_remaining_after" =>
                  data[:reservation] && data[:reservation].remaining_bytes - result[:bytes],
          })
      volume.allocate(entry)
      data[:reservation].allocate(entry) if data[:reservation]
      entry
    end

    def priority_rank(rejection)
      order = %i[
        invalid_request missing_request
        insufficient_reservation_capacity insufficient_volume_capacity
        missing_reservation missing_volume volume_unavailable
        reservation_unavailable backup_missing backup_not_allowed
        invalid_granularity
      ]
      found = order.index(rejection.code)
      found.nil? ? order.size : found
    end

    def rejected_entry(purpose, data, rejections)
      rejections = Array(rejections).compact
      rejections = rejections.sort_by { |r| priority_rank(r) }
      Entry.new(
          purpose: purpose.name,
          status: :rejected,
          path: purpose.path,
          origin: value_origin(purpose.value),
          order: purpose.settlement_index || purpose.index,
          volume: nil,
          bytes: 0,
          requested_bytes: data[:request_bytes],
          granularity_bytes: nil,
          reservation: data[:reservation] && data[:reservation].name,
          reservation_reference: reference_text(data[:reservation_reference]),
          primary_name: data[:primary_name],
          backup_name: data[:backup_name],
          backup_allowed: data[:backup_allowed],
          rejection: rejections.first,
          rejections: rejections,
          details: {"used_backup" => false})
    end

    def disabled_entry(purpose)
      r = rejection(:explicit_null, path: purpose.path,
                    origin: value_origin(purpose.value),
                    message: "purpose is explicitly set to null")
      Entry.new(
          purpose: purpose.name,
          status: :disabled,
          path: purpose.path,
          origin: value_origin(purpose.value),
          order: purpose.settlement_index || purpose.index,
          volume: nil,
          bytes: 0,
          requested_bytes: nil,
          granularity_bytes: nil,
          reservation: nil,
          reservation_reference: nil,
          rejection: r,
          rejections: [r],
          details: {"disabled" => true, "used_backup" => false})
    end

    def backup_denied_rejection(data)
      field = data[:allow_field]
      path = field ? field.path : data[:purpose].path
      origin = field ? field.origin : value_origin(data[:purpose].value)
      value = field ? unwrap(field.value) : nil

      rejection(:backup_not_allowed,
                path: path, origin: origin, value: value,
                message: "backup volume #{data[:backup_name] || '(none)'} is not approved " \
                         "by the effective configuration",
                details: {"backup" => data[:backup_name]})
    end

    def reference_text(field)
      field && unwrap(field.value)
    end
  end
end
