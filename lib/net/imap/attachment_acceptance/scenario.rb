# frozen_string_literal: true

module Net
  class IMAP
    module AttachmentAcceptance
      # The worked sample from the task brief, expressed as stored IMAP
      # FETCH wire packets and re-parsed with Net::IMAP's own
      # {Net::IMAP::ResponseParser} — no network.
      #
      # Ground truth for the single attachment (scope
      # mailbox=INBOX / UIDVALIDITY=17 / UID=42 / part=2):
      #
      #   decoded body (BINARY domain):  ABCDEF            (6 octets)
      #   folded Base64 raw BODY:        QUJD CRLF REVG    (10 octets)
      #     raw offsets:                 0123 45 6789
      #     group QUJD at raw 0 -> decoded offset 0 (ABC)
      #     fold CRLF at raw 4..5
      #     group REVG at raw 6 -> decoded offset 3 (DEF)
      #
      # Packet order tells the acceptance story:
      #  1. +body-quj+        BODY[2]<0>   = "QUJ"        (first group cut at 3 chars)
      #  2. +body-d-fold+     BODY[2]<3>   = "D\r\n"       (completes QUJD, covers the fold)
      #  3. +binary-cde+      BINARY.SIZE[2]=6 and BINARY[2]<2> = "CDE"
      #  4. +binary-xde-...+ BINARY[2]<2>  = "XDE"         (overlapping conflict at decoded 2)
      #  5. +foreign-revg+    same UID/part but UIDVALIDITY=73, BODY[2]<6> = "REVG"
      #
      # After packets 1-3: C is doubly evidenced (BODY QUJD + BINARY CDE),
      # D/E have BINARY evidence, F is still missing (REVG never fully
      # collected in scope 17; SIZE=6 is metadata only).  Packet 4 makes
      # decoded offset 2 an explicit C-vs-X conflict with both response
      # positions locatable.  Packet 5 lands in a separate UIDVALIDITY scope
      # and must not fill scope 17's missing F.
      module Scenario
        MAILBOX = "INBOX"
        UIDVALIDITY = 17
        UID = 42
        PART = "2"
        FOREIGN_UIDVALIDITY = 73

        # Confirmed Base64 four-character starts on the folded original BODY.
        ANCHORS = [
          { "raw_offset" => 0, "decoded_offset" => 0 },
          { "raw_offset" => 6, "decoded_offset" => 3 },
        ].freeze

        # The foreign UIDVALIDITY scope only has the second group start
        # confirmed (its REVG packet supplies the four characters).
        FOREIGN_ANCHORS = [
          { "raw_offset" => 6, "decoded_offset" => 3 },
        ].freeze

        module_function

        # Builds one untagged FETCH response wire string.  String attribute
        # values are framed as IMAP literals with exact byte counts, so the
        # generated packets exercise the real parser (including literals that
        # themselves end with CRLF).
        def wire_fetch(seqno, attributes)
          rendered = attributes.map do |key, value|
            if value.is_a?(String)
              "#{key} {#{value.bytesize}}\r\n#{value}"
            else
              "#{key} #{value}"
            end
          end.join(" ")
          "* #{seqno} FETCH (#{rendered})\r\n"
        end

        # Packet definitions in ingestion order.
        def packet_definitions
          [
            {
              "id" => "body-quj",
              "seqno" => 1,
              "attributes" => [
                ["UID", UID],
                ["BODY[#{PART}]<0>", "QUJ"],
              ],
            },
            {
              "id" => "body-d-fold",
              "seqno" => 2,
              "attributes" => [
                ["UID", UID],
                # raw offsets 3..5: the final 'D' of QUJD plus the CRLF fold.
                ["BODY[#{PART}]<3>", "D\r\n"],
              ],
            },
            {
              "id" => "binary-cde",
              "seqno" => 3,
              "attributes" => [
                ["UID", UID],
                ["BINARY.SIZE[#{PART}]", 6],
                # decoded offsets 2..4 => C, D, E.
                ["BINARY[#{PART}]<2>", "CDE"],
              ],
            },
            {
              "id" => "binary-xde-conflict",
              "seqno" => 4,
              "attributes" => [
                ["UID", UID],
                # Overlapping re-read of decoded offsets 2..4: offset 2 says X.
                ["BINARY[#{PART}]<2>", "XDE"],
              ],
            },
            {
              "id" => "foreign-revg",
              "seqno" => 1,
              "uidvalidity" => FOREIGN_UIDVALIDITY,
              "anchors" => FOREIGN_ANCHORS,
              "attributes" => [
                ["UID", UID],
                # Same UID and part number, different UIDVALIDITY.
                ["BODY[#{PART}]<6>", "REVG"],
              ],
            },
          ]
        end

        # Returns the complete batch hash in the {Ledger#ingest_batch} JSON
        # schema.
        def batch
          packets = packet_definitions.map do |definition|
            packet = {
              "id" => definition["id"],
              "raw_response" => wire_fetch(definition["seqno"], definition["attributes"]),
            }
            packet["uidvalidity"] = definition["uidvalidity"] if definition.key?("uidvalidity")
            packet["anchors"] = definition["anchors"] if definition.key?("anchors")
            packet
          end
          {
            "format" => BATCH_FORMAT,
            "mailbox" => MAILBOX,
            "uidvalidity" => UIDVALIDITY,
            "uid" => UID,
            "part" => PART,
            "anchors" => ANCHORS,
            "packets" => packets,
          }
        end

        # Ingests the scenario packet by packet and captures the primary
        # scope report after every packet, so callers can assert the staged
        # narrative (double evidence, waiting for F, conflict, isolation).
        # Returns +{ledger:, stages:, batch:}+ where each stage is
        # +{packet_id:, report:}+.
        def run(ledger = Ledger.new)
          scenario_batch = batch
          defaults = scenario_batch.slice("mailbox", "uidvalidity", "uid", "part")
          stages = []
          scenario_batch["packets"].each do |packet|
            ledger.ingest_packet(packet, defaults, scenario_batch["anchors"])
            report = ledger.report_for(
              mailbox: MAILBOX, uidvalidity: UIDVALIDITY, uid: UID, part: PART
            )
            stages << { packet_id: packet["id"], report: report }
          end
          { ledger: ledger, stages: stages, batch: scenario_batch }
        end
      end
    end
  end
end
