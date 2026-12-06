#
# Specifying fugit
#

group Fugit::Downtime do

  test 'resolves a plain printed window' do

    d = Fugit::Downtime.new(
      '12:30', '13:30', zone: 'Europe/Berlin', date: '2025-03-30')

    assert d.candidates.size, 1

    s, e = d.candidates.first

    assert s.strftime('%F %T %z'), '2025-03-30 12:30:00 +0200'
    assert e.strftime('%F %T %z'), '2025-03-30 13:30:00 +0200'
  end

  test 'keeps both fall-back occurrences' do

    d = Fugit::Downtime.new(
      '02:15', '02:45', zone: 'Europe/Berlin', date: '2025-10-26')

    assert d.candidates.size, 2

    assert d.candidates.map { |s, e|
      [ s.utc.strftime('%F %T'), e.utc.strftime('%F %T') ] }, [
      [ '2025-10-26 00:15:00', '2025-10-26 00:45:00' ],
      [ '2025-10-26 01:15:00', '2025-10-26 01:45:00' ] ]
  end

  test 'does not resolve while ambiguous' do

    d = Fugit::Downtime.new(
      '02:15', '02:45', zone: 'Europe/Berlin', date: '2025-10-26')

    assert_nil d.resolve
    assert d.resolve(:first)
    assert d.resolve(:second)
  end

  test 'drops a printed window in a skipped hour' do

    d = Fugit::Downtime.new(
      '02:15', '02:45', zone: 'Europe/Berlin', date: '2025-03-30')

    assert_empty d.candidates
    assert_nil d.resolve
    assert d.missing?
  end

  test 'keeps only candidates whose real length matches the signed seconds' do

    d = Fugit::Downtime.new(
      '02:15', '02:45', zone: 'Europe/Berlin', date: '2025-10-26',
      seconds: 1200)

    assert_empty d.candidates
  end

  test 'selects an occurrence by name' do

    d = Fugit::Downtime.new(
      '02:15', '02:45', zone: 'Europe/Berlin', date: '2025-10-26',
      occurrence: :second)

    s, e = d.resolve

    assert s.utc.strftime('%F %T'), '2025-10-26 01:15:00'
    assert e.utc.strftime('%F %T'), '2025-10-26 01:45:00'
  end
end
