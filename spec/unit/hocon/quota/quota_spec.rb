# encoding: utf-8

require 'spec_helper'
require 'hocon'
require 'hocon/config_factory'
require 'hocon/quota'

describe Hocon::Quota do
  def parse(text)
    Hocon::ConfigFactory.parse_string(text)
  end

  def sheet_for(text, options = {})
    Hocon::Quota.calculate(parse(text), options)
  end

  context 'size units' do
    it 'converts decimal multiples exactly from the original text' do
      expect(Hocon::Quota::Size.parse('1.5 kB')).to eq(1500)
      expect(Hocon::Quota::Size.parse('5kB')).to eq(5000)
      expect(Hocon::Quota::Size.parse('1.5 MB')).to eq(1_500_000)
    end

    it 'converts binary multiples exactly' do
      expect(Hocon::Quota::Size.parse('1.5 KiB')).to eq(1536)
      expect(Hocon::Quota::Size.parse('2 GiB')).to eq(2_147_483_648)
      expect(Hocon::Quota::Size.parse('1 MiB')).to eq(1_048_576)
    end

    it 'rounds a fractional byte up to a whole byte' do
      expect(Hocon::Quota::Size.parse('0.1 KiB')).to eq(103)
    end

    it 'accepts bare bytes and numeric values' do
      expect(Hocon::Quota::Size.parse('12 B')).to eq(12)
      expect(Hocon::Quota::Size.parse(4096)).to eq(4096)
    end
  end

  context 'worked example' do
    let(:text) {
      <<-HOCON
volumes {
  primary { remaining = 12 B }
  backup  { remaining = 4 B }
}
reservations { R { total = 12 B } }
purposes {
  A { request = 5 B, reservation = R, allow_backup = false,
      primary { volume = primary, granularity = 4 B } }
  B { request = 4 B, reservation = R, allow_backup = true,
      primary { volume = primary, granularity = 8 B },
      backup  { volume = backup,  granularity = 2 B } }
}
      HOCON
    }

    it 'rounds each purpose to its own granularity in work-order order' do
      sheet = sheet_for(text)
      expect(sheet['A'].status).to eq(:accepted)
      expect(sheet['A'].volume).to eq('primary')
      expect(sheet['A'].bytes).to eq(8)

      expect(sheet['B'].status).to eq(:accepted)
      expect(sheet['B'].volume).to eq('backup')
      expect(sheet['B'].bytes).to eq(4)
      expect(sheet['B'].rejection).to be_nil
    end

    it 'charges one shared reservation once' do
      sheet = sheet_for(text)
      expect(sheet.reservation('R').total_bytes).to eq(12)
      expect(sheet.reservation('R').charged_bytes).to eq(12)
      expect(sheet.reservation('R').remaining_bytes).to eq(0)
    end

    it 'leaves the primary and backup balances consistent' do
      sheet = sheet_for(text)
      expect(sheet.volume('primary').remaining_bytes).to eq(4)
      expect(sheet.volume('primary').allocated_bytes).to eq(8)
      expect(sheet.volume('backup').remaining_bytes).to eq(0)
      expect(sheet.volume('backup').allocated_bytes).to eq(4)
    end
  end

  context 'rejecting a purpose' do
    it 'rejects when the primary is too small, the backup is not approved, and the reservation covers it' do
      sheet = sheet_for(<<-HOCON)
volumes { primary { remaining = 12 B }, backup { remaining = 4 B } }
reservations { R { total = 12 B } }
purposes {
  A { request = 5 B, reservation = R, allow_backup = false,
      primary { volume = primary, granularity = 4 B } }
  B { request = 4 B, reservation = R, allow_backup = false,
      primary { volume = primary, granularity = 8 B } }
}
      HOCON

      b = sheet['B']
      expect(b.status).to eq(:rejected)
      expect(b.bytes).to eq(0)
      expect(b.rejection.code).to eq(:insufficient_volume_capacity)
      expect(b.rejection.path).to eq('volumes.primary.remaining')
      expect(b.rejection.origin_description).to match(/String: 1/)
      expect(b.rejections.map(&:code)).to include(:backup_not_allowed)
    end

    it 'does not charge or debit a rejected purpose' do
      sheet = sheet_for(<<-HOCON)
volumes { primary { remaining = 4 B, granularity = 4 B } }
reservations { R { total = 12 B } }
purposes {
  A { request = 8 B, reservation = R }
}
      HOCON

      expect(sheet['A'].status).to eq(:rejected)
      expect(sheet.volume('primary').remaining_bytes).to eq(4)
      expect(sheet.reservation('R').charged_bytes).to eq(0)
    end
  end

  context 'a revision layer' do
    let(:base_text) {
      <<-HOCON
volumes { primary { remaining = 12 B }, backup { remaining = 4 B } }
reservations { R { total = 12 B } }
purposes {
  A { request = 5 B, reservation = R, allow_backup = false,
      primary { volume = primary, granularity = 4 B } }
  B { request = 4 B, reservation = R, allow_backup = true,
      primary { volume = primary, granularity = 8 B },
      backup  { volume = backup,  granularity = 2 B } }
}
      HOCON
    }

    it 'disables a purpose set explicitly to null instead of restoring its fallback' do
      sheet = sheet_for(base_text).recheck(parse('purposes { A = null }'))
      expect(sheet['A'].status).to eq(:disabled)
      expect(sheet['A'].rejection.code).to eq(:explicit_null)
    end

    it 'settles B again on the primary after A is removed' do
      sheet = sheet_for(base_text).recheck(parse('purposes { A = null }'))
      expect(sheet['B'].status).to eq(:accepted)
      expect(sheet['B'].volume).to eq('primary')
      expect(sheet['B'].bytes).to eq(8)
      expect(sheet.volume('primary').remaining_bytes).to eq(4)
      expect(sheet.volume('backup').remaining_bytes).to eq(4)
      expect(sheet.reservation('R').charged_bytes).to eq(8)
    end

    it 're-settles purposes that still reference the changed reservation' do
      sheet = sheet_for(<<-HOCON)
volumes { primary { remaining = 100 B, granularity = 1 B } }
reservations { R { total = 12 B } }
purposes {
  A { request = 5 B, reservation = R }
  B { request = 4 B, reservation = R }
}
      HOCON

      revised = sheet.recheck(parse('reservations { R { total = 9 B } }'))
      expect(revised['A'].status).to eq(:accepted)
      expect(revised['B'].status).to eq(:accepted)
      expect(revised.reservation('R').total_bytes).to eq(9)
      expect(revised.reservation('R').charged_bytes).to eq(9)
      expect(revised['B'].rejection).to be_nil

      smaller = sheet.recheck(parse('reservations { R { total = 7 B } }'))
      expect(smaller['B'].status).to eq(:rejected)
      expect(smaller['B'].rejection.code).to eq(:insufficient_reservation_capacity)
      expect(smaller['B'].rejection.path).to eq('reservations.R.total')
    end
  end

  context 'shared reservation references' do
    it 'does not mint new balance when two paths point at one work item' do
      sheet = sheet_for(<<-HOCON)
volumes { primary { remaining = 100 B, granularity = 1 B } }
reservations {
  R  { total = 12 B }
  R2 = ${reservations.R}
}
purposes {
  A { request = 5 B, reservation = R }
  B { request = 4 B, reservation = R2 }
}
      HOCON

      expect(sheet.reservation('R').total_bytes).to eq(12)
      expect(sheet.reservation('R').charged_bytes).to eq(9)
      expect(sheet.reservation('R').remaining_bytes).to eq(3)
      expect(sheet.reservations.size).to eq(1)
      expect(sheet['A'].reservation).to eq('R')
      expect(sheet['B'].reservation).to eq('R')
    end

    it 'does not double-charge when both paths are used by the same purpose' do
      sheet = sheet_for(<<-HOCON)
volumes { primary { remaining = 100 B, granularity = 1 B } }
reservations { R { total = 12 B } }
purposes {
  A { request = 5 B, reservation = R }
}
      HOCON

      expect(sheet['A'].status).to eq(:accepted)
      expect(sheet.reservation('R').charged_bytes).to eq(5)
    end
  end

  context 'shared work-item quota is not merged between purposes' do
    it 'does not combine two requests into one reservation charge' do
      sheet = sheet_for(<<-HOCON)
volumes { primary { remaining = 100 B, granularity = 1 B } }
reservations { R { total = 6 B } }
purposes {
  A { request = 5 B, reservation = R }
  B { request = 4 B, reservation = R }
}
      HOCON

      expect(sheet['A'].status).to eq(:accepted)
      expect(sheet['B'].status).to eq(:rejected)
      expect(sheet['B'].rejection.code).to eq(:insufficient_reservation_capacity)
      expect(sheet.reservation('R').charged_bytes).to eq(5)
    end
  end

  context 'a nested cabinet manifest' do
    it 'finds purposes, volumes and reservations inside a cabinet object' do
      sheet = sheet_for(<<-HOCON)
cabinet {
  volumes { v1 { remaining = 12 kB }, v2 { remaining = 4 kB } }
  reservations { R { total = 12 kB } }
  purposes {
    A { request = 5 kB, reservation = R, primary = v1, granularity = 4 kB }
  }
}
      HOCON

      expect(sheet['A'].status).to eq(:accepted)
      expect(sheet['A'].volume).to eq('v1')
      expect(sheet['A'].bytes).to eq(8 * 1000)
    end
  end

  context 'reads plain HOCON as before' do
    it 'leaves Hocon.parse unchanged' do
      expect(Hocon.parse('a = 1, b = ${a}')).to eq({'a' => 1, 'b' => 1})
    end

    it 'exposes the sheet without changing normal config reads' do
      config = parse('a = 1, b = ${a}, volumes { v { remaining = 8 B } }, purposes { P { request = 5 B, primary = v } }')
      expect(config.get_int('a')).to eq(1)
      expect(config.quota_sheet['P'].status).to eq(:accepted)
      expect(config.resolve.get_int('b')).to eq(1)
      expect(config.get_int('a')).to eq(1)
    end
  end
end
