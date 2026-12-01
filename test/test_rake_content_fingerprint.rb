# frozen_string_literal: true

require File.expand_path("../helper", __FILE__)

class TestRakeContentFingerprint < Rake::TestCase # :nodoc:
  def test_projects_named_columns_in_row_order_with_duplicates
    File.write("field.csv", <<~CSV)
      票号,箱数,备注
      Q-1,10,首笔
      Q-1,4,重复票
      Q-2,8,正常
    CSV

    result = Rake::ContentFingerprint.for_columns("field.csv", %w[票号 箱数])

    assert_equal %w[票号 箱数], result.columns
    assert_equal 3, result.row_count
    assert_equal [["Q-1", "10"], ["Q-1", "4"], ["Q-2", "8"]], result.rows
    assert_match(/\Ashaa?256:/, result.digest)
  end

  def test_swapping_box_order_of_duplicate_tickets_changes_digest
    File.write("field.csv", <<~CSV)
      票号,箱数,备注
      Q-1,10,a
      Q-1,4,b
    CSV
    before = Rake::ContentFingerprint.for_columns("field.csv", %w[票号 箱数]).digest

    contents = File.read("field.csv")
    File.write("field.csv", contents.sub("Q-1,10,a", "Q-1,4,a").sub("Q-1,4,b", "Q-1,10,b"))

    after = Rake::ContentFingerprint.for_columns("field.csv", %w[票号 箱数]).digest

    refute_equal before, after
  end

  def test_remark_only_change_does_not_affect_ticket_box_projection
    File.write("field.csv", <<~CSV)
      票号,箱数,备注
      Q-1,10,旧备注
      Q-1,4,另一笔
    CSV
    inventory_before = Rake::ContentFingerprint.for_columns("field.csv", %w[票号 箱数]).digest
    review_before = Rake::ContentFingerprint.for_columns("field.csv", %w[票号 备注]).digest

    File.write("field.csv", File.read("field.csv").sub("旧备注", "已更正备注"))

    inventory_after = Rake::ContentFingerprint.for_columns("field.csv", %w[票号 箱数]).digest
    review_after = Rake::ContentFingerprint.for_columns("field.csv", %w[票号 备注]).digest

    assert_equal inventory_before, inventory_after
    refute_equal review_before, review_after
  end

  def test_mtime_does_not_enter_fingerprint
    File.write("field.csv", "票号,箱数\nQ-1,10\n")
    digest = Rake::ContentFingerprint.for_columns("field.csv", %w[票号 箱数]).digest
    FileUtils.touch("field.csv")

    assert_equal digest, Rake::ContentFingerprint.for_columns("field.csv", %w[票号 箱数]).digest
  end

  def test_missing_named_column_raises
    File.write("field.csv", "票号,箱数\nQ-1,10\n")

    error = assert_raises(ArgumentError) do
      Rake::ContentFingerprint.for_columns("field.csv", %w[票号 备注])
    end
    assert_match(/缺少? declared column|missing declared column|备注/, error.message)
  end

  def test_csv_reader_handles_quotes_commas_escaped_quotes_and_crlf
    text = "票号,备注\r\nQ-1,\"带,逗号\"\r\nQ-2,\"说\"\"好\"\r\n"
    records = Rake::CsvReader.parse(text)

    assert_equal [["票号", "备注"], ["Q-1", "带,逗号"], ["Q-2", '说"好']], records
  end

  def test_digest_file_changes_with_bytes
    File.write("out.txt", "one")
    first = Rake::ContentFingerprint.digest_file("out.txt")
    File.write("out.txt", "two")
    second = Rake::ContentFingerprint.digest_file("out.txt")

    assert_match(/\Asha256:/, first)
    refute_equal first, second
  end
end
