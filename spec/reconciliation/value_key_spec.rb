# frozen_string_literal: true

require_relative "../spec_helper"
require "rdf/reconciliation"

module RDF
  module Reconciliation
    describe ValueKey do
      def literal(lexical, datatype)
        RDF::Literal.new(lexical, datatype: RDF::URI(datatype))
      end

      let(:xsd_integer) { "http://www.w3.org/2001/XMLSchema#integer" }
      let(:xsd_decimal) { "http://www.w3.org/2001/XMLSchema#decimal" }
      let(:xsd_double) { "http://www.w3.org/2001/XMLSchema#double" }

      describe "the precision boundary from the task" do
        let(:integer_boundary) { literal("9007199254740992", xsd_integer) }
        let(:decimal_boundary) { literal("9007199254740993", xsd_decimal) }
        let(:double_boundary) { literal("9007199254740993", xsd_double) }

        it "maps the integer and the exact-2^53 double to one key" do
          expect(described_class.for_term(integer_boundary)).to eq(described_class.for_term(double_boundary))
          expect(described_class.for_term(double_boundary).label).to eq("9007199254740992")
        end

        it "keeps the decimal fixed-point 2^53+1 in a separate key" do
          decimal_key = described_class.for_term(decimal_boundary)
          expect(decimal_key.label).to eq("9007199254740993")
          expect(decimal_key).not_to eq(described_class.for_term(integer_boundary))
          expect(decimal_key).not_to eq(described_class.for_term(double_boundary))
        end

        it "places the three terms in exactly two groups" do
          keys = [integer_boundary, decimal_boundary, double_boundary].map { |t| described_class.for_term(t) }
          expect(keys.uniq.size).to eq(2)
        end

        it "uses the ordinary RDF comparison only as the rejected baseline" do
          expect(decimal_boundary <=> double_boundary).to eq(0)
          expect(decimal_boundary == double_boundary).to eq(true)
          expect(described_class.for_term(decimal_boundary)).not_to eq(described_class.for_term(double_boundary))
        end
      end

      describe "signed zero" do
        it "groups +0 integer, -0.0 double and -0.00 decimal together" do
          plus_zero = described_class.for_term(literal("0", xsd_integer))
          minus_zero_double = described_class.for_term(literal("-0.0", xsd_double))
          minus_zero_decimal = described_class.for_term(literal("-0.00", xsd_decimal))
          expect(plus_zero).to eq(minus_zero_double)
          expect(plus_zero).to eq(minus_zero_decimal)
          expect(plus_zero.value).to eq(Rational(0, 1))
        end
      end

      describe "family basis" do
        it "uses exact mathematical value for decimals" do
          expect(described_class.for_term(literal("1.50", xsd_decimal)).value).to eq(Rational(3, 2))
          expect(described_class.for_term(literal("0.1", xsd_decimal)).value).to eq(Rational(1, 10))
        end

        it "uses the exact binary value for doubles, not the decimal lexical" do
          key = described_class.for_term(literal("0.1", xsd_double))
          expect(key.value).to eq(Rational(3602879701896397, 36028797018963968))
          expect(key).not_to eq(described_class.for_term(literal("0.1", xsd_decimal)))
        end

        it "normalizes non-finite doubles to deterministic special keys" do
          expect(described_class.for_term(literal("NaN", xsd_double)).value).to eq(ValueKey::NAN)
          expect(described_class.for_term(literal("INF", xsd_double)).value).to eq(ValueKey::POSITIVE_INFINITY)
          expect(described_class.for_term(literal("-INF", xsd_double)).value).to eq(ValueKey::NEGATIVE_INFINITY)
        end

        it "rejects non-quantity datatypes" do
          string_term = literal("1200", "http://www.w3.org/2001/XMLSchema#string")
          expect { described_class.for_term(string_term) }.to raise_error(UnsupportedQuantityType)
        end
      end
    end
  end
end
