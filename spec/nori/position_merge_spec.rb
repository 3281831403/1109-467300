require "spec_helper"
require "nori/position_merge"

RSpec.describe Nori::PositionMerge do
  XSI_URI = "http://www.w3.org/2001/XMLSchema-instance"
  POS_URI = "urn:gsb:position-supplier"
  CONTROL_URI = "urn:gsb:same-local-zone-different-uri"
  NONSTANDARD_NIL_URI = "urn:gsb:non-standard-empty-vocabulary"

  def position_ticket(number, body, uri: POS_URI, prefix: "pos", xsi_uri: XSI_URI)
    <<~XML
      <#{prefix}:ticket xmlns:#{prefix}="#{uri}" xmlns:xsi="#{xsi_uri}">
        <#{prefix}:supplementNo>#{number}</#{prefix}:supplementNo>
        #{body}
      </#{prefix}:ticket>
    XML
  end

  def baseline_xml
    position_ticket(1, '<pos:zone><pos:shelf>S1</pos:shelf><pos:bin>B6</pos:bin></pos:zone>')
  end

  def bin_update_xml(number, value)
    position_ticket(number, "<pos:zone><pos:bin>#{value}</pos:bin></pos:zone>")
  end

  def shelf_update_xml(number, value)
    position_ticket(number, "<pos:zone><pos:shelf>#{value}</pos:shelf></pos:zone>")
  end

  def group_clear_xml(number, xsi_uri: XSI_URI)
    position_ticket(number, '<pos:zone xsi:nil="true"/>', xsi_uri: xsi_uri)
  end

  def control_zone_xml
    <<~XML
      <oth:ticket xmlns:oth="#{CONTROL_URI}" xmlns:xsi="#{XSI_URI}">
        <oth:supplementNo>7</oth:supplementNo>
        <oth:zone><oth:shelf>C-S1</oth:shelf><oth:bin>C-B6</oth:bin></oth:zone>
      </oth:ticket>
    XML
  end

  def voucher_xml(target, voucher_no, action: "revokeClear")
    <<~XML
      <pos:reviewVoucher xmlns:pos="#{POS_URI}">
        <pos:voucherNo>#{voucher_no}</pos:voucherNo>
        <pos:targetSupplementNo>#{target}</pos:targetSupplementNo>
        <pos:action>#{action}</pos:action>
      </pos:reviewVoucher>
    XML
  end

  def seal_xml(account, through)
    <<~XML
      <pos:sealAccountTicket xmlns:pos="#{POS_URI}">
        <pos:sealAccount>#{account}</pos:sealAccount>
        <pos:throughNo>#{through}</pos:throughNo>
      </pos:sealAccountTicket>
    XML
  end

  def build_ledger(parser)
    Nori::PositionMerge.new(:parser => parser)
  end

  Nori::PARSERS.each do |parser_name, _parser_class|
    context "when every ticket is checked through the :#{parser_name} Nori entry" do
      let(:ledger) { build_ledger(parser_name) }

      describe "the sample timeline (S1/B6, day 10/20/30 with late day 10)" do
        before do
          ledger.receive(baseline_xml)
          ledger.receive(group_clear_xml(20))
          ledger.receive(shelf_update_xml(30, "S2"))
          ledger.receive(bin_update_xml(10, "B7"))
        end

        it "orders by the supplier supplement number even though #10 arrives after #20" do
          expect(ledger.value("zone", "shelf", :uri => POS_URI)).to eq("S2")
          expect(ledger.value("zone", "bin", :uri => POS_URI)).to be_nil
        end

        it "keeps the late #10 bin change as retained evidence behind the #20 clear" do
          bin_event = ledger.events.find do |event|
            event["kind"] == "field_set" && event["order_raw"] == "10" && event["field_local"] == "bin"
          end
          expect(bin_event).not_to be_nil
          expect(bin_event["value"]).to eq("B7")
          expect(ledger.clears.map(&:number)).to eq(["20"])
          expect(ledger.clears.first).to have_attributes(:revoked => false, :active? => true)
        end

        it "restores B7 when the #20 group clear is cancelled by a review voucher" do
          result = ledger.revoke_clear("20", :voucher_no => "RV-20")

          expect(result.status).to eq(:revoked)
          expect(result.ok).to be(true)
          restored = result.changes.find { |change| change["field_local"] == "bin" }
          expect(restored).to include("from" => nil, "to" => "B7")

          expect(ledger.value("zone", "bin", :uri => POS_URI)).to eq("B7")
          expect(ledger.value("zone", "shelf", :uri => POS_URI)).to eq("S2")
          expect(ledger.clears.first).to have_attributes(:number => "20", :revoked => true)
          expect(ledger.cancellable_clears.map(&:number)).to eq([])
        end

        it "accepts the review voucher as an original XML ticket and applies the same revocation" do
          voucher_ledger = build_ledger(parser_name)
          voucher_ledger.receive(baseline_xml)
          voucher_ledger.receive(group_clear_xml(20))
          voucher_ledger.receive(bin_update_xml(10, "B7"))

          receipt = voucher_ledger.receive(voucher_xml("20", "RV-XML-20"))
          expect(receipt.status).to eq(:accepted)
          expect(voucher_ledger.value("zone", "bin", :uri => POS_URI)).to eq("B7")
          expect(voucher_ledger.value("zone", "shelf", :uri => POS_URI)).to eq("S1")

          repeat = voucher_ledger.receive(voucher_xml("20", "RV-XML-20"))
          expect(repeat.status).to eq(:duplicate)
          expect(voucher_ledger.tickets.count { |ticket| ticket.kind == :voucher }).to eq(1)
        end

        it "walks the exact prompt narrative as one sequential receiving session" do
          expect(ledger.value("zone", "bin", :uri => POS_URI)).to be_nil
          expect(ledger.value("zone", "shelf", :uri => POS_URI)).to eq("S2")

          revoke20 = ledger.receive(voucher_xml("20", "RV-NARR-20"))
          expect(revoke20.status).to eq(:accepted)
          expect(ledger.value("zone", "bin", :uri => POS_URI)).to eq("B7")
          expect(ledger.value("zone", "shelf", :uri => POS_URI)).to eq("S2")

          expect(ledger.receive(group_clear_xml(25)).status).to eq(:accepted)
          expect(ledger.value("zone", "bin", :uri => POS_URI)).to be_nil
          expect(ledger.value("zone", "shelf", :uri => POS_URI)).to eq("S2")

          seal = ledger.seal("SEAL-NARR-59471", :through => "30")
          expect(seal.cancellable_numbers).to eq(["25"])

          revoke25 = ledger.receive(voucher_xml("25", "RV-NARR-25"))
          expect(revoke25.status).to eq(:accepted)
          expect(ledger.value("zone", "bin", :uri => POS_URI)).to eq("B7")
          expect(ledger.value("zone", "shelf", :uri => POS_URI)).to eq("S2")
          expect(ledger.cancellable_clears).to be_empty
        end
      end

      describe "two overlapping group clears (#20 and #25)" do
        def overlapping_ledger(parser)
          ledger = build_ledger(parser)
          ledger.receive(baseline_xml)
          ledger.receive(group_clear_xml(20))
          ledger.receive(group_clear_xml(25))
          ledger.receive(shelf_update_xml(30, "S2"))
          ledger.receive(bin_update_xml(10, "B7"))
          ledger
        end

        it "does not restore B7 when only #20 is revoked while #25 still clears the group" do
          ledger = overlapping_ledger(parser_name)

          result = ledger.revoke_clear("20", :voucher_no => "RV-ONLY-20")
          expect(result.status).to eq(:revoked)

          expect(ledger.value("zone", "bin", :uri => POS_URI)).to be_nil
          expect(ledger.value("zone", "shelf", :uri => POS_URI)).to eq("S2")
          expect(ledger.cancellable_clears.map(&:number)).to eq(["25"])
        end

        it "restores B7 after sealing when #25 is revoked and no other cover remains" do
          ledger = overlapping_ledger(parser_name)
          ledger.revoke_clear("20", :voucher_no => "RV-ONLY-20")

          seal = ledger.seal("SEAL-59471", :through => "30")
          expect(ledger.sealed?).to be(true)
          expect(ledger.seal_number).to eq("SEAL-59471")
          expect(seal.cancellable_numbers).to eq(["25"])

          result = ledger.revoke_clear("25", :voucher_no => "RV-25")
          expect(result.status).to eq(:revoked)
          expect(result.changes.map { |change| change["field_local"] }).to include("bin")

          expect(ledger.value("zone", "bin", :uri => POS_URI)).to eq("B7")
          expect(ledger.value("zone", "shelf", :uri => POS_URI)).to eq("S2")
          expect(ledger.cancellable_clears).to be_empty
        end

        it "lists the still-cancellable old clears from the seal XML itself" do
          ledger = overlapping_ledger(parser_name)
          ledger.revoke_clear("20", :voucher_no => "RV-20")

          receipt = ledger.receive(seal_xml("SEAL-XML-01", "30"))
          expect(receipt.status).to eq(:accepted)
          expect(ledger.current_seal.account).to eq("SEAL-XML-01")
          expect(ledger.current_seal.cancellable_numbers).to eq(["25"])
        end

        it "rejects late supplement tickets at or before the sealed cutoff without touching the table" do
          ledger = overlapping_ledger(parser_name)
          ledger.seal("SEAL-CUTOFF", :through => "20")

          late = ledger.receive(bin_update_xml(15, "TOO-LATE"))
          expect(late.status).to eq(:rejected)
          expect(late.reason).to eq(:closed_period)
          expect(ledger.rejected_tickets.map(&:reason)).to include(:closed_period)

          expect(ledger.value("zone", "bin", :uri => POS_URI)).to be_nil
          late_ticket = ledger.rejected_tickets.last
          expect(late_ticket.raw_xml).to include("TOO-LATE")
        end
      end

      describe "namespace identity controls" do
        it "keeps a same-local-name zone in a different URI as an independent group" do
          ledger.receive(baseline_xml)
          ledger.receive(control_zone_xml)
          ledger.receive(group_clear_xml(20))
          ledger.revoke_clear("20", :voucher_no => "RV-20")

          zones = ledger.groups_by_local_name("zone")
          expect(zones.map { |group| group["group_uri"] }).to contain_exactly(POS_URI, CONTROL_URI)

          expect(ledger.value("zone", "shelf", :uri => POS_URI)).to eq("S1")
          expect(ledger.value("zone", "bin", :uri => POS_URI)).to eq("B6")
          expect(ledger.value("zone", "shelf", :uri => CONTROL_URI)).to eq("C-S1")
          expect(ledger.value("zone", "bin", :uri => CONTROL_URI)).to eq("C-B6")

          dashboard = ledger.dashboard
          expect(dashboard["zone"][POS_URI]).to eq("shelf" => "S1", "bin" => "B6")
          expect(dashboard["zone"][CONTROL_URI]).to eq("shelf" => "C-S1", "bin" => "C-B6")
        end

        it "does not treat a nil spelling bound to a non-standard URI as a cancellable clear" do
          ledger.receive(baseline_xml)
          fake = group_clear_xml(99, :xsi_uri => NONSTANDARD_NIL_URI)
          receipt = ledger.receive(fake)

          expect(receipt.status).to eq(:accepted)
          fake_ticket = ledger.tickets.find { |ticket| ticket.order_raw == "99" }
          expect(fake_ticket.warnings).to include("non_standard_nil_ignored:xsi:nil")

          expect(ledger.clears.map(&:number)).not_to include("99")
          expect(ledger.cancellable_clears.map(&:number)).not_to include("99")
          expect(ledger.value("zone", "bin", :uri => POS_URI)).to eq("B6")

          nori = Nori.new(:standards => true, :parser => parser_name)
          fake_root = nori.parse_tree(fake)
          fake_zone = fake_root.children.find { |node| node.is_a?(Nori::XMLUtilityNode) && node.local_name == "zone" }
          expect(fake_zone.nil_element?).to be(false)
          expect(fake_zone.attributes["xsi:nil"]).to eq("true")

          real = group_clear_xml(20)
          real_root = Nori.new(:standards => true, :parser => parser_name).parse_tree(real)
          real_zone = real_root.children.find { |node| node.is_a?(Nori::XMLUtilityNode) && node.local_name == "zone" }
          expect(real_zone.nil_element?).to be(true)
          expect(Nori.new(:standards => true, :parser => parser_name).parse(real)).to eq(
            "pos:ticket" => { "pos:supplementNo" => "20", "pos:zone" => nil,
                              "@xmlns:pos" => POS_URI, "@xmlns:xsi" => XSI_URI }
          )
        end

        it "lets the prefix-stripped legacy dashboard resolve the real affected group" do
          stripped = Nori.new(:standards => true, :strip_namespaces => true, :parser => parser_name)
                         .parse(bin_update_xml(10, "B7"))
          expect(stripped["ticket"]["zone"]).to include("bin" => "B7")

          ledger.receive(bin_update_xml(10, "B7"))
          groups = ledger.groups_by_local_name("zone")
          expect(groups.size).to eq(1)
          expect(groups.first["group_uri"]).to eq(POS_URI)

          resolved = ledger.find_group("zone", :uri => POS_URI)
          expect(ledger.value(resolved, "bin")).to eq("B7")
        end
      end

      describe "receipts and source verification" do
        it "makes repeated receipt of the same original ticket idempotent" do
          xml = bin_update_xml(10, "B7")
          first = ledger.receive(xml)
          events_after_first = ledger.events.size
          tickets_after_first = ledger.tickets.size

          repeat = ledger.receive(xml)
          expect(repeat.status).to eq(:duplicate)
          expect(repeat.duplicate).to be(true)
          expect(ledger.events.size).to eq(events_after_first)
          expect(ledger.tickets.size).to eq(tickets_after_first)
          expect(ledger.value("zone", "bin", :uri => POS_URI)).to eq("B7")

          ack1 = ledger.acknowledge(first.receipt_no)
          ack2 = ledger.acknowledge(first.receipt_no)
          expect(ack1["repeated"]).to be(false)
          expect(ack2["repeated"]).to be(true)
          expect(ack2["deliveries"]).to eq(2)
        end

        it "keeps changed and rejected originals checkable through both Nori parser entries" do
          ledger.receive(baseline_xml)
          ledger.receive(group_clear_xml(20))
          ledger.receive(shelf_update_xml(30, "S2"))
          ledger.receive(bin_update_xml(10, "B7"))
          ledger.receive(control_zone_xml)
          ledger.receive(group_clear_xml(99, :xsi_uri => NONSTANDARD_NIL_URI))
          ledger.seal("SEAL-VERIFY", :through => "10")
          rejected_late = ledger.receive(bin_update_xml(5, "LATE"))
          unrecognized = ledger.receive(
            "<pos:mysteryEnvelope xmlns:pos=\"#{POS_URI}\"><pos:anything>x</pos:anything></pos:mysteryEnvelope>"
          )

          expect(rejected_late.status).to eq(:rejected)
          expect(unrecognized.status).to eq(:rejected)
          expect(unrecognized.reason).to eq(:missing_order)

          ledger.tickets.each do |ticket|
            next unless ticket.body_retained?

            check = ticket.parser_checks
            expect(check["consistent"]).to be(true)
            expect(check[:nokogiri]["ok"]).to be(true)
            expect(check[:rexml]["ok"]).to be(true)
          end

          report = ledger.verify_originals
          by_id = report.group_by { |entry| entry["ticket_id"] }.transform_values(&:first)
          expect(by_id[rejected_late.ticket_id]["body_retained"]).to be(true)
          expect(by_id[rejected_late.ticket_id]["consistent"]).to be(true)
          expect(by_id[unrecognized.ticket_id]["consistent"]).to be(true)
          report.each do |entry|
            next unless entry["body_retained"]

            expect(entry["parsers"]["nokogiri"]["fingerprint"]).to eq(entry["parsers"]["rexml"]["fingerprint"])
          end
        end

        it "re-parses a retained changed ticket and a rejected ticket through each Nori entry" do
          changed = ledger.receive(bin_update_xml(10, "B7"))
          ledger.seal("SEAL-REPARSE", :through => "10")
          rejected = ledger.receive(bin_update_xml(5, "LATE"))

          [:nokogiri, :rexml].each do |entry|
            changed_hash = ledger.original_hash(changed.ticket_id, :parser => entry)
            expect(changed_hash["pos:ticket"]["pos:zone"]["pos:bin"]).to eq("B7")

            rejected_hash = ledger.original_hash(rejected.ticket_id, :parser => entry)
            expect(rejected_hash["pos:ticket"]["pos:supplementNo"]).to eq("5")
          end
        end

        it "accepts keyword metadata and positional voucher/uri arguments" do
          xml = <<~XML
            <pos:zone xmlns:pos="#{POS_URI}"><pos:bin>Q1</pos:bin></pos:zone>
          XML
          receipt = ledger.receive(xml, :order => "42")
          expect(receipt.status).to eq(:accepted)
          expect(ledger.value("zone", "bin", POS_URI)).to eq("Q1")

          clear = group_clear_xml(43)
          ledger.receive(clear)
          result = ledger.revoke_clear("43", "RV-POSITIONAL")
          expect(result.status).to eq(:revoked)
          expect(ledger.value("zone", "bin", POS_URI)).to eq("Q1")
        end

        it "never depends on re-reading XML after bodies are pruned" do
          ledger.receive(baseline_xml)
          ledger.receive(bin_update_xml(10, "B7"))
          ledger.receive(group_clear_xml(20))

          pruned = ledger.prune_bodies!
          expect(pruned.size).to eq(3)
          expect(ledger.tickets.all? { |ticket| !ticket.body_retained? }).to be(true)

          result = ledger.revoke_clear("20", :voucher_no => "RV-AFTER-PRUNE")
          expect(result.status).to eq(:revoked)
          expect(ledger.value("zone", "bin", :uri => POS_URI)).to eq("B7")

          report = ledger.verify_originals
          expect(report.all? { |entry| entry["body_retained"] == false }).to be(true)
        end

        it "round-trips the event table through plain data without XML" do
          ledger.receive(bin_update_xml(10, "B7"))
          ledger.receive(group_clear_xml(20))
          ledger.revoke_clear("20", :voucher_no => "RV-ROUNDTRIP")

          restored = Nori::PositionMerge.from_h(ledger.to_h)
          expect(restored.value("zone", "bin", :uri => POS_URI)).to eq("B7")
          expect(restored.clears.map { |clear| [clear.number, clear.revoked] }).to eq([["20", true]])
        end
      end

      describe "receipt-order independence" do
        it "reaches the same merged result for every arrival permutation" do
          dated = [
            ["10", -> { bin_update_xml(10, "B7") }],
            ["20", -> { group_clear_xml(20) }],
            ["25", -> { group_clear_xml(25) }],
            ["30", -> { shelf_update_xml(30, "S2") }]
          ]

          permutations = [
            %w[20 30 10 25],
            %w[30 10 25 20],
            %w[25 20 30 10],
            %w[10 20 25 30]
          ]

          permutations.each do |order|
            permuted = build_ledger(parser_name)
            permuted.receive(baseline_xml)
            order.each do |number|
              entry = dated.find { |candidate_number, _| candidate_number == number }
              permuted.receive(entry[1].call)
            end

            expect(permuted.value("zone", "shelf", :uri => POS_URI)).to eq("S2")
            expect(permuted.value("zone", "bin", :uri => POS_URI)).to be_nil

            permuted.revoke_clear("20", :voucher_no => "RV-P-20")
            expect(permuted.value("zone", "bin", :uri => POS_URI)).to be_nil
            permuted.revoke_clear("25", :voucher_no => "RV-P-25")
            expect(permuted.value("zone", "bin", :uri => POS_URI)).to eq("B7")
            expect(permuted.value("zone", "shelf", :uri => POS_URI)).to eq("S2")
          end
        end
      end
    end
  end

  describe "Nori parsing entry points" do
    it "exposes both parser backends and a class-level parse entry" do
      expect(Nori::PARSERS.keys).to contain_exactly(:rexml, :nokogiri)
      expect(Nori.parse("<root><item>ok</item></root>")).to eq("root" => { "item" => "ok" })

      Nori::PARSERS.each_key do |parser_name|
        zone = Nori.new(:standards => true, :parser => parser_name).parse_tree(
          '<pos:zone xmlns:pos="urn:example" xsi:nil="true" xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance"/>'
        )
        expect(zone).to be_a(Nori::XMLUtilityNode)
        expect(zone.local_name).to eq("zone")
        expect(zone.namespace_uri).to eq("urn:example")
        expect(zone.qname).to eq(["urn:example", "zone"])
        expect(zone.nil_element?).to be(true)
      end
    end

    it "provides the PositionLedger and PositionMerger compatibility constants" do
      expect(Nori::PositionLedger).to eq(Nori::PositionMerge)
      expect(Nori::PositionMerger).to eq(Nori::PositionMerge)
      expect(Nori::PositionConsolidator).to eq(Nori::PositionMerge)
    end
  end
end
