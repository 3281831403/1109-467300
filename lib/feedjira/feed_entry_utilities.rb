# frozen_string_literal: true

module Feedjira
  module FeedEntryUtilities
    include Enumerable

    def self.included(base)
      base.extend(ClassMethods) if base.respond_to?(:sax_config)
    end

    module ClassMethods
      def parse(xml, *args, **options, &block)
        field_args, legacy_args = args.partition { |arg| declaration_arg?(arg) }

        if field_args.empty? && !options.key?(:fields) && options.empty?
          return super(xml, *legacy_args, &block)
        end

        declarations = ExtensionFields.extract(field_args, options)
        scoped = ExtensionFields.scoped_entry_class(self, declarations)
        scoped.new.parse(xml, *legacy_args, &block)
      end

      def declaration_arg?(arg)
        arg.is_a?(Hash) || arg.is_a?(Array) || arg.is_a?(String) || arg.is_a?(Symbol)
      end
    end

    def published
      @published ||= @updated
    end

    def parse_datetime(string)
      DateTime.parse(string).to_time.utc
    rescue StandardError => e
      Feedjira.logger.debug("Failed to parse date #{string.inspect}")
      Feedjira.logger.debug(e)
      nil
    end

    ##
    # Returns the id of the entry or its url if not id is present, as some
    # formats don't support it
    # rubocop:disable-next Naming/MemoizedInstanceVariableName
    def id
      @entry_id ||= @url
    end

    ##
    # Writer for published. By default, we keep the "oldest" publish time found.
    def published=(val)
      parsed = parse_datetime(val)
      @published = parsed if parsed && (!@published || parsed < @published)
    end

    ##
    # Writer for updated. By default, we keep the most recent update time found.
    def updated=(val)
      parsed = parse_datetime(val)
      @updated = parsed if parsed && (!@updated || parsed > @updated)
    end

    def sanitize!
      %w[title author summary content image].each do |name|
        next unless respond_to?(name)

        current_value = send(name)
        if current_value.is_a?(String)
          send(:"#{name}=", Loofah.scrub_fragment(current_value, :prune).to_s)
        end
      end
    end

    alias last_modified published

    def each
      @rss_fields ||= instance_variables.map do |ivar|
        ivar.to_s.sub("@", "")
      end.select do |field| # rubocop:disable Style/MultilineBlockChain
        # select callable (public) methods only
        respond_to?(field)
      end

      @rss_fields.each do |field|
        yield(field, instance_variable_get(:"@#{field}"))
      end
    end

    def [](field)
      instance_variable_get(:"@#{field}")
    end

    def []=(field, value)
      instance_variable_set(:"@#{field}", value)
    end
  end
end
