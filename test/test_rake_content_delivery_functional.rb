# frozen_string_literal: true

require File.expand_path("../helper", __FILE__)

class TestRakeContentDeliveryFunctional < Rake::TestCase # :nodoc:
  include RubyRunner

  RAKEFILE = <<~'RAKE'
    # frozen_string_literal: true
    STORE = Rake::ContentStore.new("state/store.json")
    Rake::ContentStore.default = STORE

    def projection(columns)
      Rake::ContentFingerprint.for_columns("field.csv", columns)
    end

    summary = content_file "out/summary.csv" => ["field.csv"] do |task|
      puts "BUILD_SUMMARY"
      result = projection(%w[票号 箱数])
      FileUtils.mkdir_p("out")
      File.write(task.name, result.rows.map { |row| row.join(",") }.join("\n") + "\n")
    end
    summary.watch_columns("field.csv", %w[票号 箱数])
    summary.content_store = STORE

    checkpage = content_file "out/check.md" => ["field.csv"] do |task|
      puts "BUILD_CHECK"
      if ENV["GSB_FUNC_FAIL"] == "1"
        raise "check page failed (injected)"
      end
      result = projection(%w[票号 箱数])
      FileUtils.mkdir_p("out")
      File.write(task.name, "check\n" + result.rows.map { |row| row.join("|") }.join("\n") + "\n")
    end
    checkpage.watch_columns("field.csv", %w[票号 箱数])
    checkpage.content_store = STORE

    group = delivery_set "grp" => ["out/summary.csv", "out/check.md"] do
      puts "GROUP_ACTION"
    end
    group.watches("field.csv", %w[票号 箱数])
    group.member("summary", "out/summary.csv")
    group.member("checkpage", "out/check.md")
    group.content_store = STORE
  RAKE

  MEMBERS = [{ role: "summary", path: "out/summary.csv" },
             { role: "checkpage", path: "out/check.md" }].freeze

  def store
    Rake::ContentStore.new("state/store.json")
  end

  def inventory_fp
    Rake::ContentFingerprint.for_columns("field.csv", %w[票号 箱数]).digest
  end

  def test_content_and_whole_set_lifecycle_through_rake_cli
    File.write("field.csv", <<~CSV)
      票号,箱数,备注
      Q-1,10,旧备注
      Q-1,4,重复票
      Q-2,8,正常
    CSV
    rakefile(RAKEFILE)

    rake "grp"
    assert_equal 0, @exit, @err
    assert_match(/BUILD_SUMMARY/, @out)
    assert_match(/BUILD_CHECK/, @out)
    assert File.file?("state/store.json")
    assert store.set_valid?("grp", inventory_fp, MEMBERS)
    assert_equal 1, store.receipts_for("grp").size

    # A remark-only edit plus a fresh mtime leaves the ticket/box projection
    # and the whole-set credential untouched.
    File.write("field.csv", File.read("field.csv").sub("旧备注", "已更正备注"))
    FileUtils.touch("field.csv")
    rake "grp"
    assert_equal 0, @exit, @err
    refute_match(/BUILD_SUMMARY/, @out)
    refute_match(/BUILD_CHECK/, @out)
    assert_equal 1, store.receipts_for("grp").size

    # Swapping the box order of the duplicate Q-1 rows changes the
    # projection; with the check page failing, no new group credential is
    # registered even though the summary was rebuilt.
    csv = File.read("field.csv")
    File.write("field.csv",
               csv.sub("Q-1,10,已更正备注", "Q-1,4,已更正备注")
                  .sub("Q-1,4,重复票", "Q-1,10,重复票"))
    new_fp = inventory_fp
    ENV["GSB_FUNC_FAIL"] = "1"
    rake "grp"
    assert_not_equal 0, @exit
    assert_match(/check page failed \(injected\)/, @err)
    assert_match(/BUILD_SUMMARY/, @out)
    assert_includes File.read("out/summary.csv"), "Q-1,4\nQ-1,10"
    assert_equal 1, store.receipts_for("grp").size
    refute store.set_valid?("grp", new_fp, MEMBERS)

    # Clearing the fault and re-entering the group finishes both artifacts
    # against the same input; the already-current summary is skipped.
    ENV.delete("GSB_FUNC_FAIL")
    rake "grp"
    assert_equal 0, @exit, @err
    assert_match(/BUILD_CHECK/, @out)
    refute_match(/BUILD_SUMMARY/, @out)
    assert_includes File.read("out/check.md"), "Q-1|4"
    assert_equal 2, store.receipts_for("grp").size
    assert store.set_valid?("grp", new_fp, MEMBERS)

    # A bare mtime touch after success rebuilds nothing and adds no receipt.
    FileUtils.touch("field.csv")
    rake "grp"
    assert_equal 0, @exit, @err
    refute_match(/BUILD_SUMMARY/, @out)
    refute_match(/BUILD_CHECK/, @out)
    assert_equal 2, store.receipts_for("grp").size
  ensure
    ENV.delete("GSB_FUNC_FAIL")
  end
end
