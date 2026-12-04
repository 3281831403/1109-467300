# frozen_string_literal: true

require 'set'

module DBF
  # Incremental reconciliation of warehouse detail migrated from more than one
  # DBF volume. Amounts stay exact: FoxPro Currency (Y) cells are read as
  # signed ten-thousandths and Number (N) cells as their fixed-point decimal
  # definition, both represented as Rational so a difference such as
  # 9007199254740993/10000 - 9007199254740992/10000 keeps the 1/10000 result
  # instead of collapsing through Float.
  module Reconciliation
    # Key of a reconciled group: the currency together with the product code.
    GroupKey = Data.define(:currency, :product)

    # Deterministic location of a value inside the original DBF volume.
    Source = Data.define(:table_name, :row_index, :column, :type) do
      def segment
        Segment.new(table_name, row_index)
      end
    end

    # A whole DBF row that a posting came from; same-day catch-up only re-reads
    # the segments touched by the new manifests.
    Segment = Data.define(:table_name, :row_index)

    # One reported or missing line. A nil amount with reported false is a
    # missing report; an amount of zero with reported true is a reported zero.
    Entry = Data.define(:currency, :product, :amount, :reported, :source) do
      def self.build(currency:, product:, amount: nil, reported: nil, source: nil)
        exact = normalize_amount(amount)
        is_reported = reported.nil? ? !exact.nil? : reported
        validate!(exact, is_reported)
        new(currency, product, exact, is_reported, source)
      end

      def self.normalize_amount(amount)
        case amount
        when nil then nil
        when Rational then amount
        when Integer then Rational(amount, 1)
        else raise ArgumentError, 'amount must be an Integer, Rational, or nil'
        end
      end

      def self.validate!(amount, reported)
        if amount.nil? && reported
          raise ArgumentError, 'a missing entry cannot be reported'
        end
        return unless !amount.nil? && !reported

        raise ArgumentError, 'a reported entry needs an amount (use 0 for zero)'
      end

      def group_key
        GroupKey.new(currency, product)
      end

      def missing?
        !reported
      end
    end

    # A warehouse manifest (入仓单). Revision chains start at 1 without a
    # replacement; every later revision names the manifest id and the approved
    # revision it replaces.
    Manifest = Data.define(:id, :version, :revision, :entries, :replaces_id,
                           :replaces_revision, :arrived_on) do
      def self.build(id:, version:, revision:, entries:, replaces: nil, arrived_on: nil)
        replaces_id, replaces_revision = replaces
        new(id, version, revision, entries, replaces_id, replaces_revision, arrived_on)
      end

      def key
        [id, revision]
      end

      def replaces_key
        replaces_id && [replaces_id, replaces_revision]
      end

      def origin?
        replaces_id.nil?
      end

      # Content that identifies a revision: everything except arrival
      # metadata, so a re-delivery with the same payload is a duplicate even
      # when it arrives on another day.
      def content_signature
        [version, entries, replaces_id, replaces_revision]
      end

      def same_content?(other)
        other.is_a?(Manifest) && content_signature == other.content_signature
      end
    end

    # A posting applied to a version view. reversal names the posting it
    # cancels, so the original contribution stays traceable.
    Posting = Data.define(:manifest_id, :revision, :currency, :product, :amount,
                          :reported, :source, :reversal) do
      def group_key
        GroupKey.new(currency, product)
      end

      def missing?
        !reported
      end
    end

    # Exact totals for one group inside one version.
    GroupTotals = Data.define(:currency, :product, :amount, :reported_count, :missing_count)

    # Immutable view of a reconciliation version: cumulative group totals, the
    # postings behind them, and the DBF segments touched by this version.
    VersionView = Data.define(:version, :groups, :records, :segments, :published)

    # Receipt returned for every submit or sign-off. status is one of
    # :applied, :duplicate, :pending, or :conflict.
    Receipt = Data.define(:manifest_id, :revision, :version, :status, :reversed,
                          :sources, :blocked_by) do
      def applied?
        status == :applied
      end
    end
  end
end

require 'dbf/reconciliation/dbf_reader'
require 'dbf/reconciliation/version_state'
require 'dbf/reconciliation/revision_tracker'
require 'dbf/reconciliation/ledger'
