require "active_support/concern"

module Groupdate
  module Relation
    extend ActiveSupport::Concern

    included do
      attr_accessor :groupdate_values, :groupdate_declarations
    end

    def group(*args)
      result = super
      return result if Thread.current[:groupdate_internal_group]

      result.groupdate_declarations = tracked_declarations.dup
      args.each do |arg|
        physical_index = result.group_values.index(arg) || (result.group_values.size - 1)
        result.groupdate_declarations << {kind: :group, field: arg, physical_index: physical_index}
      end
      result
    end

    Groupdate::PERIODS.each do |period|
      define_method :"group_by_#{period}" do |field, **options|
        Groupdate::Magic::Relation.generate_relation(self, period: period, field: field, **options)
      end
    end

    def group_by_period(period, field, permit: nil, **options)
      Groupdate::Magic.validate_period(period, permit)
      send("group_by_#{period}", field, **options)
    end

    def count(column_name = nil, **options, &block)
      if !block && (options.key?(:summary) ? options[:summary] : summary_requested?)
        summary(:count, column_name)
      else
        super
      end
    end

    def sum(initial_value_or_column = 0, **options, &block)
      if (options.key?(:summary) ? options[:summary] : summary_requested?) && !block
        summary(:sum, initial_value_or_column)
      else
        super
      end
    end

    def summary(operation = nil, column_name = nil)
      summary_relation = Groupdate::Summary::Relation.new(self)
      operation.nil? ? summary_relation : summary_relation.calculate(operation, column_name)
    end
    alias_method :groupdate_summary, :summary
    alias_method :summary_result, :summary

    def summary_count(column_name = nil)
      summary(:count, column_name)
    end

    def summary_sum(column_name = nil)
      summary(:sum, column_name)
    end

    def calculate(*args, &block)
      # prevent calculate from being called twice
      return super if has_include?(args[1])

      default_value = [:count, :sum].include?(args[0]) ? 0 : nil
      Groupdate.process_result(self, super, default_value: default_value)
    end

    private

    def tracked_declarations
      groupdate_declarations || []
    end

    def summary_requested?
      tracked_declarations.any? { |declaration| declaration[:kind] == :groupdate && declaration[:options][:summary] }
    end
  end
end
