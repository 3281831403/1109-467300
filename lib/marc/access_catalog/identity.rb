# frozen_string_literal: true

module MARC
  module AccessCatalog
    class Identity
      attr_reader :id, :roles

      def initialize(id:, roles:)
        @id = id
        @roles = Array(roles).map(&:to_s).map(&:to_sym).freeze
      end

      def self.librarian(id = "librarian")
        new(id: id, roles: [:librarian])
      end

      def self.public_reader(id = "anonymous")
        new(id: id, roles: [:public])
      end

      def librarian?
        roles.include?(:librarian)
      end

      def public_reader?
        roles.include?(:public)
      end

      def to_h
        {"id" => id, "roles" => roles.map(&:to_s)}
      end
    end
  end
end
