# frozen_string_literal: true

# Grammar-aware delta minimizer for fixture trees.
#
# Given a bloated legal fixture and a predicate that reproduces a specific
# contract violation through the real Sanitize pipeline, greedily removes
# subtrees, collapses repeated shell layers (unwrap) and drops decorative
# attributes while the predicate still holds. Every candidate is re-validated
# against the finite parent/child grammar and re-run through Sanitize via the
# caller's predicate, so the result is the smallest fixture (under this lazy
# tag rule set) that still exhibits the target judgment.

require_relative "product_model"
require_relative "contract_checker"
require_relative "product_configs"

module PublicRedaction
  class Minimizer
    ReductionAction = Struct.new(:label, :apply, keyword_init: true)

    # Reduces `root` until no single reduction preserves `predicate`.
    # `predicate` receives the rendered candidate HTML and returns truthy when
    # the target violation still reproduces.
    def self.minimize(root, &predicate)
      current = root.clone_tree
      unless predicate.call(current.to_html)
        raise ArgumentError, "minimizer seed does not reproduce the target violation"
      end

      loop do
        reduction = first_accepted_reduction(current, &predicate)
        break unless reduction

        current = reduction
      end

      current
    end

    # True when no single legal reduction of `root` preserves the predicate.
    def self.minimal?(root, &predicate)
      actions_for(root).each do |action|
        candidate = root.clone_tree
        action.apply.call(candidate)
        next unless legal_fixture?(candidate)

        return false if predicate.call(candidate.to_html)
      end
      true
    end

    def self.first_accepted_reduction(tree, &predicate)
      actions_for(tree).each do |action|
        candidate = tree.clone_tree
        action.apply.call(candidate)
        next unless legal_fixture?(candidate)

        return candidate if predicate.call(candidate.to_html)
      end
      nil
    end

    def self.legal_fixture?(node)
      Model.validate_grammar!(node)
      true
    rescue ArgumentError
      false
    end

    # Enumerates all single-step reductions as mutating actions on a cloned tree.
    def self.actions_for(root)
      actions = []
      collect_actions(root, [], actions)
      actions
    end

    def self.collect_actions(node, path, actions)
      node.attrs.each_key do |attr_name|
        actions << ReductionAction.new(
          label: "drop-attr #{node.tag}[#{attr_name}]",
          apply: attr_drop_action(path, attr_name))
      end

      node.children.each_with_index do |child, index|
        child_path = path + [index]

        actions << ReductionAction.new(
          label: "delete-subtree #{child.tag} at #{child_path.join('/')}",
          apply: child_delete_action(path, index))

        if child.children.any?
          actions << ReductionAction.new(
            label: "unwrap-shell #{child.tag} at #{child_path.join('/')}",
            apply: unwrap_action(child_path))
        end

        collect_actions(child, child_path, actions)
      end
    end

    # The action factories capture their path/index arguments in a fresh method
    # frame per call, so late evaluation cannot mix up sibling indices.
    def self.attr_drop_action(path, attr_name)
      ->(tree) { node_at(tree, path).attrs.delete(attr_name) }
    end

    def self.child_delete_action(parent_path, index)
      ->(tree) {
        parent = parent_path.empty? ? tree : node_at(tree, parent_path)
        parent.children.delete_at(index)
      }
    end

    def self.unwrap_action(path)
      ->(tree) { unwrap_at(tree, path) }
    end

    def self.node_at(root, path)
      path.reduce(root) { |node, index| node.children[index] }
    end

    def self.unwrap_at(root, path)
      node = node_at(root, path)
      parent_path = path[0...-1]
      parent = parent_path.empty? ? root : node_at(root, parent_path)
      index = path.last
      parent.children.delete_at(index)
      parent.children.insert(index, *node.children)
      node
    end
  end

  # Builds the exact path-dependent predicate used by the negative control:
  # the candidate (naive) config must be CLEAN on the direct-public route for the
  # named item/field/literal signature but still LEAK it on the internal-then-
  # public route whose input is the internal Sanitize output bytes.
  class DivergencePredicate
    def initialize(checker: ContractChecker.new)
      @checker = checker
    end

    def call(item_id:, field:, literal:, require_attribute: true)
      ->(html) {
        pair = @checker.evaluate_routes(
          config_name: "naive-candidate",
          public_config: Configs.naive_config,
          internal_config: Configs.internal_config,
          source_html: html)

        direct_leak = signature?(pair.direct, item_id, field, literal)
        chained_leak = signature?(pair.chained, item_id, field, literal)
        attribute_evidence = if require_attribute
          pair.chained.violations.any? do |violation|
            violation.item_id == item_id && violation.field == field &&
              violation.literal == literal &&
              violation.kind == :restricted_attribute_remaining
          end
        else
          true
        end

        !direct_leak && chained_leak && attribute_evidence
      }
    end

    private

    def signature?(report, item_id, field, literal)
      report.violations.any? do |violation|
        violation.item_id == item_id && violation.field == field &&
          violation.literal == literal
      end
    end
  end
end
