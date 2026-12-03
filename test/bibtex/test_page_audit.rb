# frozen_string_literal: true

require 'helper'

module BibTeX
  class PageAuditTest < Minitest::Spec
    describe PageAudit::PageExpansion do
      it 'expands ordinary numeric ranges' do
        _(PageAudit::PageExpansion.expand('109--111')).must_equal %w[109 110 111]
      end

      it 'expands abbreviated suffixes using the leading digits of the first page' do
        _(PageAudit::PageExpansion.expand('109--11')).must_equal %w[109 110 111]
        _(PageAudit::PageExpansion.expand('209--11')).must_equal %w[209 210 211]
      end

      it 'expands lettered systems and keeps their prefix' do
        _(PageAudit::PageExpansion.expand('S2--S3')).must_equal %w[S2 S3]
        _(PageAudit::PageExpansion.expand('A3--5')).must_equal %w[A3 A4 A5]
      end

      it 'treats a single page as a one-element range' do
        _(PageAudit::PageExpansion.expand('111')).must_equal ['111']
      end

      it 'does not invent pages when the suffix runs backwards' do
        _(PageAudit::PageExpansion.expand('109--8')).must_equal %w[109 108]
      end
    end

    describe BibTeX::PageAudit do
      def build_first_volume
        audit = PageAudit.new(image_slots: [20, 21, 22, 25, 26])
        audit.add_system('', [20], base_page: 109, stamped: { 109 => 20 })
        audit.add_system('S', [24, 25])
        audit.add_entry('smith', '109--11,S2--S3')
        audit.add_entry('jones', 'S2--S3')
        audit
      end

      it 'locates the three main pages from one consistent offset' do
        report = build_first_volume.entry_report('smith')

        pages = report.pages.select { |page| page.system == '' }
        _(pages.map(&:printed_page)).must_equal %w[109 110 111]
        _(pages.map(&:slot)).must_equal [20, 21, 22]
        _(pages.map(&:status)).must_equal %i[found found found]
        _(pages.map(&:source)).must_equal %i[stamp mapping mapping]
      end

      it 'keeps supplement pages open instead of declaring S3 missing or complete' do
        audit = build_first_volume
        report = audit.entry_report('smith')
        supplement = report.pages.select { |page| page.system == 'S' }

        _(supplement.map(&:printed_page)).must_equal %w[S2 S3]
        _(supplement.map(&:status)).must_equal %i[uncertain uncertain]
        _(supplement.map(&:unresolved_slots)).must_equal [[25, 26], [26, 27]]
        _(report.missing_pages).must_equal []
        _(report.found_pages).must_equal %w[109 110 111]
        _(audit.result.complete?('smith')).must_equal false
        _(audit.result.missing?('smith')).must_equal false
        _(audit.result.open_anchor_slots('S')).must_equal [24, 25]
      end

      it 'preserves the open supplement range in an old review snapshot' do
        audit = build_first_volume
        old = audit.snapshot('initial-review')

        audit.stamp('S', 'S1', 25)

        _(old.result.open_anchor_slots('S')).must_equal [24, 25]
        _(old.result['smith'].pages.last.status).must_equal :uncertain
      end

      it 'settles S2 at slot 26 and confirms S3 missing at slot 27 after the S1 stamp' do
        audit = build_first_volume
        audit.stamp('S', 'S1', 25)
        report = audit.entry_report('smith')

        supplement = report.pages.select { |page| page.system == 'S' }
        _(supplement.map(&:printed_page)).must_equal %w[S2 S3]
        _(supplement.map(&:slot)).must_equal [26, 27]
        _(supplement.map(&:status)).must_equal %i[found missing]
        _(supplement.map(&:source)).must_equal %i[mapping mapping]
        _(report.missing_pages).must_equal ['S3']
        _(audit.result.complete?('smith')).must_equal true
        _(audit.result.missing?('smith')).must_equal true
        _(audit.result.settled?('S')).must_equal true
      end

      it 'makes both entries share the same supplement image rather than pick separate slots' do
        audit = build_first_volume
        audit.stamp('S', 'S1', 25)

        smith_s2 = audit.entry_report('smith').pages.find { |page| page.printed_page == 'S2' }
        jones_s2 = audit.entry_report('jones').pages.find { |page| page.printed_page == 'S2' }

        _(smith_s2.slot).must_equal 26
        _(jones_s2.slot).must_equal 26
        _(smith_s2.shared_with).must_equal %w[jones smith]
        _(jones_s2.shared_with).must_equal %w[jones smith]
      end

      it 'never treats matching suffixes of different printed pages as shared' do
        audit = PageAudit.new(image_slots: [20, 21, 22])
        audit.add_system('', [20], base_page: 109, stamped: { 109 => 20 })
        audit.add_entry('alpha', '109--111')
        audit.add_entry('beta', '209--11')

        alpha_111 = audit.entry_report('alpha').pages.find { |page| page.printed_page == '111' }
        beta_211 = audit.entry_report('beta').pages.find { |page| page.printed_page == '211' }

        _(alpha_111.slot).must_equal 22
        _(beta_211.slot).must_equal 122
        _(alpha_111.shared_with).must_equal ['alpha']
        _(beta_211.shared_with).must_equal ['beta']
      end

      it 'forces the supplement anchor away from a slot stamped for another system' do
        audit = PageAudit.new(image_slots: [20, 21, 22, 24, 25, 26])
        audit.add_system('', [1], stamped: { 1 => 1 })
        audit.add_entry('main', '20--22')
        audit.add_system('S', [24, 25])
        old = audit.snapshot('before-plate-stamp')

        audit.add_system('P', [24], stamped: { 1 => 24 })
        audit.add_entry('supplement', 'S2--S3')

        _(old.result.open_anchor_slots('S')).must_equal [24, 25]
        _(audit.result.open_anchor_slots('S')).must_equal [25]

        supplement = audit.entry_report('supplement').pages
        _(supplement.map(&:printed_page)).must_equal %w[S2 S3]
        _(supplement.map(&:slot)).must_equal [26, 27]
        _(supplement.map(&:status)).must_equal %i[found missing]

        plate = audit.result.mappings['P']
        _(plate[:stamps]).must_equal(1 => 24)
      end

      it 'updates every affected system when a new stamped position arrives' do
        audit = PageAudit.new(image_slots: [20, 21, 22, 24, 25, 26])
        audit.add_system('', [20], base_page: 109, stamped: { 109 => 20 })
        audit.add_system('S', [24, 25])
        audit.add_entry('main', '109--111')
        audit.add_entry('supplement', 'S2--S3')

        _(audit.result.open_anchor_slots('S')).must_equal [24, 25]

        audit.add_system('P', [24], stamped: { 1 => 24 })

        _(audit.result.open_anchor_slots('S')).must_equal [25]
        _(audit.entry_report('main').missing_pages).must_equal []
        _(audit.entry_report('supplement').missing_pages).must_equal ['S3']
        _(audit.entry_report('supplement').found_pages).must_equal ['S2']
      end

      it 'rejects stamps that would put two different printed pages on one physical slot' do
        audit = PageAudit.new(image_slots: [24])
        audit.add_system('P', [24], stamped: { 1 => 24 })
        audit.add_system('S', [24, 25])

        _(proc { audit.stamp('S', 'S1', 24) }).must_raise ArgumentError
      end

      it 'rejects contradictory stamps within one page system' do
        audit = PageAudit.new(image_slots: [24, 25])
        audit.add_system('S', [24, 25], stamped: { 1 => 24 })

        _(proc { audit.stamp('S', 'S1', 25) }).must_raise ArgumentError
      end

      it 'complains about unknown page systems and entries without pages' do
        audit = PageAudit.new(image_slots: [1])

        _(proc { audit.stamp('X', 'X1', 1) }).must_raise ArgumentError
        _(proc { audit.add_entry('nobody', nil) }).must_raise ArgumentError
      end

      it 'keeps every entry on identical supplement candidates while the anchor is open' do
        audit = build_first_volume

        smith_s3 = audit.entry_report('smith').pages.find { |page| page.printed_page == 'S3' }
        jones_s3 = audit.entry_report('jones').pages.find { |page| page.printed_page == 'S3' }

        _(smith_s3.status).must_equal :uncertain
        _(jones_s3.status).must_equal :uncertain
        _(smith_s3.unresolved_slots).must_equal [26, 27]
        _(jones_s3.unresolved_slots).must_equal [26, 27]
        _(smith_s3.slot).must_be_nil
        _(jones_s3.slot).must_be_nil
      end

      it 'marks pages of unregistered systems as unknown rather than guessing slots' do
        audit = PageAudit.new(image_slots: [1])
        audit.add_system('', [1], stamped: { 1 => 1 })
        audit.add_entry('mixed', '1,T7')

        plate = audit.entry_report('mixed').pages.find { |page| page.printed_page == 'T7' }
        _(plate.status).must_equal :unknown_system
        _(plate.slot).must_be_nil
      end

      it 'accepts a real BibTeX entry while pages_from and pages_to keep working' do
        entry = Entry.new(
          bibtex_type: :article,
          bibtex_key: 'doe',
          pages: '109--11,S2--S3'
        )

        audit = PageAudit.new(image_slots: [20, 21, 22, 25, 26])
        audit.add_system('', [20], base_page: 109, stamped: { 109 => 20 })
        audit.add_system('S', [24, 25])
        audit.add_entry(entry)

        _(entry.pages_from).must_equal '109'
        _(entry.pages_to).must_equal '3'
        _(audit.entry_report('doe').pages.map(&:printed_page))
          .must_equal %w[109 110 111 S2 S3]
      end
    end
  end
end
