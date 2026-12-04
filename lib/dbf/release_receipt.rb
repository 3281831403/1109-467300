# frozen_string_literal: true

module DBF
  # Describes one published pair of files: the main DBF table and its FoxPro
  # memo. It carries the release version, the actual path of each file, and
  # the SHA-256 of each file's contents. A receipt that does not name both
  # halves is pending and cannot be claimed.
  #
  # Receipts are usually built from a Hash, a JSON document, or a JSON file,
  # because the publisher writes them:
  #
  #   receipt = DBF::ReleaseReceipt.new(
  #     version: '2026-12-04',
  #     data_path: '/var/releases/widgets.dbf',
  #     memo_path: '/var/releases/widgets.fpt',
  #     data_sha256: Digest::SHA256.hexdigest(File.binread('/var/releases/widgets.dbf')),
  #     memo_sha256: Digest::SHA256.hexdigest(File.binread('/var/releases/widgets.fpt'))
  #   )
  #
  #   receipt = DBF::ReleaseReceipt.from_path('/var/releases/widgets.receipt.json')
  #
  # Every commonly written shape is accepted. A flat receipt:
  #
  #   {"version": "2026-12-04",
  #    "data_path": "widgets.dbf", "data_sha256": "...",
  #    "memo_path": "widgets.fpt", "memo_sha256": "..."}
  #
  # files nested under a role:
  #
  #   {"version": "2026-12-04",
  #    "files": {"data": {"path": "widgets.dbf", "sha256": "..."},
  #              "memo": {"path": "widgets.fpt", "sha256": "..."}}}
  #
  # or each half under its own key:
  #
  #   {"version": "2026-12-04",
  #    "dbf": {"path": "widgets.dbf", "sha256": "..."},
  #    "fpt": {"path": "widgets.fpt", "sha256": "..."}}
  class ReleaseReceipt
    DATA_PATH_KEYS = %w[data_path dbf_path data_file_path table_path main_path master_path].freeze
    MEMO_PATH_KEYS = %w[memo_path fpt_path memo_file_path].freeze
    DATA_SHA_KEYS = %w[data_sha256 data_digest data_checksum dbf_sha256 dbf_digest main_sha256 sha256_data].freeze
    MEMO_SHA_KEYS = %w[memo_sha256 memo_digest memo_checksum fpt_sha256 fpt_digest sha256_memo].freeze
    VERSION_KEYS = %w[version release_version tag].freeze
    DATA_ROLES = %w[data dbf table main master].freeze
    MEMO_ROLES = %w[memo fpt].freeze
    DIGEST_KEYS = %w[sha256 digests checksums].freeze
    PATH_KEYS = %w[path file filename name].freeze
    YAML_EXTENSIONS = %w[.yml .yaml].freeze

    # @param source [Hash, ReleaseReceipt, String, nil]
    # @param kwargs [Hash] overrides for any receipt attribute
    # @return [ReleaseReceipt]
    def self.from(source = nil, **kwargs)
      case source
      when self then source.apply(kwargs)
      when Hash, nil then new(source, **kwargs)
      when String
        return from_path(source) if receipt_file?(source)

        new(parse(source, source), **kwargs)
      else
        raise ArgumentError, "cannot build a release receipt from #{source.class}"
      end
    end

    # Reads a receipt from a JSON or YAML file. Relative file paths in the
    # receipt are resolved against the receipt file's own directory, not the
    # process's current directory.
    def self.from_path(path)
      new(parse(File.read(path), path), base_dir: File.dirname(File.expand_path(path)))
    rescue SystemCallError => e
      reason = SystemCallError.new(nil, e.errno).message
      raise DBF::FileAccessError.new("cannot read release receipt: #{FileHandler.display_name(path)} (#{reason})", path:)
    end

    # Alias of .from_path.
    def self.load(path)
      from_path(path)
    end

    def self.receipt_file?(source)
      return false if source.include?("\n") || source.lstrip.start_with?('{')

      File.file?(source)
    rescue SystemCallError, ArgumentError
      false
    end

    def self.parse(content, source)
      if source.is_a?(String) && YAML_EXTENSIONS.include?(File.extname(source).downcase)
        parse_yaml(content, source)
      else
        parse_json(content, source)
      end
    end

    def self.parse_json(content, source)
      object_from(JSON.parse(content), source, 'cannot parse')
    rescue JSON::ParserError => e
      raise ArgumentError, "cannot parse release receipt #{FileHandler.display_name(source)}: #{e.message}"
    end

    def self.parse_yaml(content, source)
      object_from(YAML.safe_load(content, permitted_classes: [Symbol], aliases: true), source, 'cannot parse')
    rescue Psych::Exception => e
      raise ArgumentError, "cannot parse release receipt #{FileHandler.display_name(source)}: #{e.message}"
    end

    def self.object_from(parsed, source, verb)
      name = FileHandler.display_name(source)
      unless parsed.is_a?(Hash)
        raise ArgumentError, "release receipt in #{name} is not an object (#{verb})"
      end

      parsed
    end

    # @param attributes [Hash, nil]
    # @param kwargs [Hash] attribute overrides
    # @param base_dir [String, nil] directory for relative file paths
    def initialize(attributes = nil, **kwargs)
      base_dir = kwargs.delete(:base_dir)
      attributes = flattened(attributes, kwargs)
      @version = version_value(attributes)
      @data_path = resolve_path(attributes, DATA_PATH_KEYS, DATA_ROLES, base_dir)
      @memo_path = resolve_path(attributes, MEMO_PATH_KEYS, MEMO_ROLES, base_dir)
      @data_sha256 = digest(attributes, DATA_SHA_KEYS, DATA_ROLES)
      @memo_sha256 = digest(attributes, MEMO_SHA_KEYS, MEMO_ROLES)
    end

    attr_reader :version, :data_path, :memo_path, :data_sha256, :memo_sha256

    alias release_version version
    alias dbf_path data_path
    alias fpt_path memo_path
    alias data_digest data_sha256
    alias memo_digest memo_sha256
    alias dbf_sha256 data_sha256
    alias fpt_sha256 memo_sha256

    # A receipt names both halves only when each has a path and a digest.
    def complete?
      !data_path.nil? && !memo_path.nil? && !data_sha256.nil? && !memo_sha256.nil?
    end

    def ready? = complete?

    def pending? = !complete?

    def [](key)
      case key.to_s
      when *VERSION_KEYS then version
      when *DATA_PATH_KEYS then data_path
      when *MEMO_PATH_KEYS then memo_path
      when *DATA_SHA_KEYS then data_sha256
      when *MEMO_SHA_KEYS then memo_sha256
      end
    end

    # A stable view of the receipt, for logging or writing back out.
    def to_h
      {version:, data_path:, memo_path:, data_sha256:, memo_sha256:}
    end
    alias attributes to_h

    def ==(other)
      other.is_a?(self.class) && to_h == other.to_h
    end
    alias eql? ==

    def hash = [self.class, to_h].hash

    def apply(overrides) # :nodoc:
      overrides.empty? ? self : self.class.new(to_h.merge(overrides))
    end

    private

    def flattened(attributes, overrides)
      base = attributes.is_a?(Hash) ? attributes.to_h : {}
      flatten_nested(stringify(base).merge(stringify(overrides)))
    end

    # Turns every accepted nested shape into flat "<role>_path" and
    # "<role>_sha256" keys. Direct flat keys and explicit overrides win.
    def flatten_nested(attributes)
      flattened = attributes.dup
      take_files_hash(attributes, flattened)
      take_files_list(attributes, flattened)
      DATA_ROLES.each { |role| take_role_entry(attributes, role, 'data', flattened) }
      MEMO_ROLES.each { |role| take_role_entry(attributes, role, 'memo', flattened) }
      flatten_digests(attributes, flattened)
      flattened
    end

    def take_files_hash(attributes, flattened)
      files = attributes[:files] || attributes['files']
      return unless files.is_a?(Hash)

      DATA_ROLES.each { |role| take_file_entry(files, role, 'data', flattened) }
      MEMO_ROLES.each { |role| take_file_entry(files, role, 'memo', flattened) }
    end

    def take_files_list(attributes, flattened)
      files = attributes[:files] || attributes['files']
      return unless files.is_a?(Array)

      files.each do |entry|
        next unless entry.is_a?(Hash)

        role = (entry['role'] || entry[:role]).to_s.downcase
        target = 'data' if DATA_ROLES.include?(role)
        target = 'memo' if MEMO_ROLES.include?(role)
        take_file_entry(entry, nil, target, flattened) if target
      end
    end

    def take_file_entry(entry, role, target, flattened)
      value = role ? (entry[role] || entry[role.to_sym]) : entry
      return unless value

      if value.is_a?(Hash)
        flattened["#{target}_path"] ||= entry_path(value)
        flattened["#{target}_sha256"] ||= entry_digest(value)
      elsif role
        flattened["#{target}_path"] ||= value
      end
    end

    def take_role_entry(attributes, role, target, flattened)
      value = attributes[role] || attributes[role.to_sym]
      return unless value.is_a?(Hash)

      flattened["#{target}_path"] ||= entry_path(value)
      flattened["#{target}_sha256"] ||= entry_digest(value)
    end

    def flatten_digests(attributes, flattened)
      DIGEST_KEYS.each do |key|
        digests = attributes[key]
        next unless digests.is_a?(Hash)

        flattened['data_sha256'] ||= digests['data'] || digests[:data] || digests['dbf'] || digests[:dbf]
        flattened['memo_sha256'] ||= digests['memo'] || digests[:memo] || digests['fpt'] || digests[:fpt]
      end
    end

    def entry_path(entry)
      key = PATH_KEYS.find { |candidate| entry.key?(candidate) || entry.key?(candidate.to_sym) }
      key ? (entry[key] || entry[key.to_sym]) : nil
    end

    def entry_digest(entry)
      keys = %w[sha256 digest checksum sha256_hex]
      key = keys.find { |candidate| entry.key?(candidate) || entry.key?(candidate.to_sym) }
      key ? (entry[key] || entry[key.to_sym]) : nil
    end

    def stringify(hash)
      hash.each_with_object({}) { |(key, value), result| result[key.to_s] = value }
    end

    def version_value(attributes)
      found = value(attributes, VERSION_KEYS)
      return nil if found.nil?
      return found unless found.is_a?(String)

      text = found.strip
      text.empty? ? nil : text
    end

    def value(attributes, keys)
      keys.filter_map { |key| attributes[key] if attributes.key?(key) }.first
    end

    def path(attributes, keys, roles)
      found = value(attributes, keys)
      found = entry_path(found) if found.is_a?(Hash)
      return text_value(found) if found
      text_value(role_value(attributes, roles))
    end

    def resolve_path(attributes, keys, roles, base_dir)
      found = path(attributes, keys, roles)
      return nil if found.nil?
      return found if base_dir.nil? || Pathname.new(found).absolute?

      File.join(base_dir, found)
    end

    def role_value(attributes, roles)
      roles.each do |role|
        value = attributes[role] || attributes[role.to_sym]
        return value unless value.is_a?(Hash)
      end
      nil
    end

    def digest(attributes, keys, roles)
      found = value(attributes, keys)
      found = entry_digest(found) if found.is_a?(Hash)
      found = role_digest(attributes, roles) if found.nil?
      normalize_digest(found)
    end

    def role_digest(attributes, roles)
      roles.each do |key|
        entry = attributes[key] || attributes[key.to_sym]
        return entry_digest(entry) if entry.is_a?(Hash)
      end
      nil
    end

    def text_value(value)
      return nil if value.nil?

      text = value.to_s.strip
      text.empty? ? nil : text
    end

    def normalize_digest(value)
      return nil if value.nil?

      text = value.to_s.strip.downcase.delete_prefix('sha256:')
      text.empty? ? nil : text
    end
  end
end
