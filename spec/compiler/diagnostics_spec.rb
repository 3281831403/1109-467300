require 'spec_helper'

module DiagnosticsSpec
  describe "A grammar with a compatibility lookahead and two candidate rules" do
    testing_grammar %{
      grammar Sample
        rule root
          !('M' 'A' 'B' 'C' 'Z') (meter / counter)
        end

        rule meter
          'M' code
        end

        rule counter
          'M' code ';'
        end

        rule code
          'A' 'B' 'D'
        end
      end
    }

    it "reports the true failure position and calling rule of each genuinely tried branch" do
      parse("MABC?").should be_nil

      diagnostics = parser.diagnostics
      diagnostics.should_not be_nil
      diagnostics.size.should == 2

      diagnostics.each do |diagnostic|
        diagnostic.index.should == 3
        diagnostic.expected_string.should == "'D'"
      end
      diagnostics.map(&:rule_stack).should == [[:root, :meter, :code], [:root, :counter, :code]]
    end

    it "does not report the failure that made the negative lookahead succeed" do
      parse("MABC?").should be_nil

      parser.diagnostics.map(&:expected_string).should_not include("'Z'")
    end

    it "still provides the traditional failure reason from the same single parse" do
      parse("MABX").should be_nil

      parser.failure_reason.should == "Expected 'D' at line 1, column 4 (byte 4) after MAB"
      parser.diagnostics.size.should == 2
    end

    it "produces no diagnostics when the parse succeeds" do
      parse("MABD").should_not be_nil

      parser.diagnostics.should be_nil
    end
  end

  describe "A choice whose branches fail at different positions" do
    testing_expression "('a' 'b' 'c' / 'a' 'z')"

    it "keeps each checked branch's own failure position and terminal" do
      parse("ax").should be_nil

      diagnostics = parser.diagnostics
      diagnostics.size.should == 2
      diagnostics[0].index.should == 1
      diagnostics[0].expected_string.should == "'b'"
      diagnostics[1].index.should == 1
      diagnostics[1].expected_string.should == "'z'"
    end
  end

  describe "A sequence that fails partway through" do
    testing_expression "('a' 'b' 'c')"

    it "blames the element that did not match" do
      parse("abx").should be_nil

      diagnostics = parser.diagnostics
      diagnostics.size.should == 1
      diagnostics[0].index.should == 2
      diagnostics[0].expected_string.should == "'c'"
    end
  end
end
