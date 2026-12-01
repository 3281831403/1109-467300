module Treetop
  module Runtime
    # A Diagnostic is a single reason a parse failed: a terminal that was
    # expected at a particular index, together with the stack of rules that
    # were being attempted when the failure occurred (outermost rule first).
    # A failed parse can produce several diagnostics, one for each branch of
    # an ordered choice that was genuinely tried.
    class Diagnostic
      attr_reader :index, :expected_string, :rule_stack

      def initialize(index, expected_string, rule_stack = [], unexpected = false)
        @index = index
        @expected_string = expected_string
        @rule_stack = rule_stack
        @unexpected = unexpected
      end

      def unexpected?
        @unexpected
      end

      def to_s
        "Expected #{unexpected? ? 'something other than ' : ''}#{expected_string} at index #{index}" +
          (rule_stack.empty? ? '' : " (#{rule_stack.join(' -> ')})")
      end
    end

    # The classes below are the internal failure tree built during a parse.
    # Each node answers #diagnostics(rule_stack) with the flat list of
    # Diagnostic objects it represents.

    # A terminal (or terminal-like) expression failed at this index.
    class TerminalDiagnostic
      attr_reader :index, :expected_string, :unexpected

      def initialize(index, expected_string, unexpected = false)
        @index = index
        @expected_string = expected_string
        @unexpected = unexpected
      end

      def diagnostics(rule_stack = [])
        [Diagnostic.new(index, expected_string, rule_stack, unexpected)]
      end
    end

    # Records that a rule was being attempted when its body failed,
    # so the rule name appears in the call stack of the failure.
    class RuleDiagnostic
      attr_reader :rule_name, :inner

      def initialize(rule_name, inner)
        @rule_name = rule_name
        @inner = inner
      end

      def diagnostics(rule_stack = [])
        stack = rule_stack + [rule_name]
        inner ? inner.diagnostics(stack) : []
      end
    end

    # An ordered choice in which no alternative succeeded. Each branch
    # keeps the true failure it recorded while it was being tried.
    class ChoiceDiagnostic
      attr_reader :branches

      def initialize(branches)
        @branches = branches
      end

      def diagnostics(rule_stack = [])
        branches.compact.inject([]) do |all, branch|
          all + branch.diagnostics(rule_stack)
        end
      end
    end
  end
end
