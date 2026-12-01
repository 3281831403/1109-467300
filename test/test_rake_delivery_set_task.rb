# frozen_string_literal: true

require File.expand_path("../helper", __FILE__)

class TestRakeDeliverySetTask < Rake::TestCase # :nodoc:
  def setup
    super
    Rake::Task.clear
    @store = Rake::ContentStore.new("state/store.json")
    @checkpage_runs = 0
    @group_runs = 0
    @fail_checkpage = false
    File.write("field.csv", <<~CSV)
      票号,箱数,备注
      Q-1,10,首笔
      Q-1,4,重复票
      Q-2,8,正常
    CSV
  end

  def summary_task
    task = content_file "out/汇总.csv" => ["field.csv"] do |t|
      rows = Rake::ContentFingerprint.for_columns("field.csv", %w[票号 箱数]).rows
      FileUtils.mkdir_p("out")
      File.write(t.name, rows.map { |row| row.join(",") }.join("\n") + "\n")
    end
    task.watch_columns("field.csv", %w[票号 箱数])
    task.content_store = @store
    task
  end

  def checkpage_task
    task = content_file "out/核对页.md" => ["field.csv"] do |t|
      @checkpage_runs += 1
      if @fail_checkpage
        raise "checkpage boom (injected)"
      end
      rows = Rake::ContentFingerprint.for_columns("field.csv", %w[票号 箱数]).rows
      FileUtils.mkdir_p("out")
      File.write(t.name, "# 核对页\n\n" + rows.map { |row| "| #{row[0]} | #{row[1]} |" }.join("\n") + "\n")
    end
    task.watch_columns("field.csv", %w[票号 箱数])
    task.content_store = @store
    task
  end

  def inventory_group
    group = delivery_set "inventory" => ["out/汇总.csv", "out/核对页.md"] do
      @group_runs += 1
    end
    group.watches("field.csv", %w[票号 箱数])
    group.member("summary", "out/汇总.csv")
    group.member("checkpage", "out/核对页.md")
    group.content_store = @store
    group
  end

  def inventory_members
    [{ role: "summary", path: "out/汇总.csv" },
     { role: "checkpage", path: "out/核对页.md" }]
  end

  def inventory_fp
    Rake::ContentFingerprint.for_columns("field.csv", %w[票号 箱数]).digest
  end

  def test_group_registers_credential_after_both_members_succeed
    summary = summary_task
    checkpage = checkpage_task
    group = inventory_group

    group.invoke

    assert_equal 1, @group_runs
    assert_equal 1, @checkpage_runs
    assert @store.set_valid?("inventory", inventory_fp, inventory_members)
    assert_equal 1, @store.receipts_for("inventory").size
    receipt = @store.receipts_for("inventory").first
    assert_equal %w[票号 箱数], receipt["input"]["columns"]
    assert_equal %w[summary checkpage], receipt["members"].map { |m| m["role"] }
    assert_equal 3, @store.runs.size
    assert_equal %w[content_file content_file delivery_set], @store.runs.map { |r| r["kind"] }
  end

  def test_second_entry_is_skipped_when_credential_current
    summary = summary_task
    checkpage = checkpage_task
    group = inventory_group
    group.invoke

    summary.reenable
    checkpage.reenable
    group.reenable
    group.invoke

    assert_equal 1, @group_runs
    assert_equal 1, @checkpage_runs
    assert_equal 1, @store.receipts_for("inventory").size
  end

  def test_failed_member_means_no_new_group_credential_and_next_entry_completes
    summary = summary_task
    checkpage = checkpage_task
    group = inventory_group

    group.invoke
    old_fp = @store.set_record("inventory")["input"]["fingerprint"]

    # Change the watched order of the duplicate ticket pair.
    contents = File.read("field.csv")
    File.write("field.csv", contents.sub("Q-1,10,首笔", "Q-1,4,首笔")
                               .sub("Q-1,4,重复票", "Q-1,10,重复票"))
    new_fp = inventory_fp
    refute_equal old_fp, new_fp

    # First entry under the new input: summary builds, check page fails.
    @fail_checkpage = true
    summary.reenable
    checkpage.reenable
    group.reenable
    error = assert_raises(RuntimeError) { group.invoke }
    assert_match(/checkpage boom/, error.message)

    # Summary was updated; check page still holds the previous content.
    assert_includes File.read("out/汇总.csv"), "Q-1,4\nQ-1,10"
    assert_includes File.read("out/核对页.md"), "| Q-1 | 10 |"
    assert_equal 1, @store.receipts_for("inventory").size, "no whole-set credential for the failed run"
    assert_equal old_fp, @store.set_record("inventory")["input"]["fingerprint"]
    refute @store.set_valid?("inventory", new_fp, inventory_members)

    # Next entry with the fault cleared finishes both against the same input.
    @fail_checkpage = false
    checkpage.reenable
    group.reenable
    group.invoke

    assert_equal(3, @checkpage_runs, "bootstrap + injected-failure attempt + recovery")
    assert File.exist?("out/核对页.md")
    assert_includes File.read("out/核对页.md"), "| Q-1 | 4 |"
    assert_equal 2, @store.receipts_for("inventory").size
    assert @store.set_valid?("inventory", new_fp, inventory_members)
    latest = @store.receipts_for("inventory").last
    assert_equal new_fp, latest["input"]["fingerprint"]
    assert_equal 2, latest["members"].size
  end

  def test_tampered_member_is_rebuilt_and_existing_credential_holds
    summary = summary_task
    checkpage = checkpage_task
    group = inventory_group
    group.invoke
    fp = inventory_fp
    original_receipts = @store.receipts_for("inventory").size

    File.write("out/核对页.md", "only-one-artifact-changed")
    refute group.credential_current?

    summary.reenable
    checkpage.reenable
    group.reenable
    group.invoke

    # The content task repairs the tampered member from the same input.
    assert_equal 2, @checkpage_runs
    assert File.read("out/核对页.md").start_with?("# 核对页")
    # Rebuilt bytes match the signed digests, so the original credential
    # becomes valid again and no redundant whole-set receipt is written.
    assert_equal 1, @group_runs
    assert_equal original_receipts, @store.receipts_for("inventory").size
    assert @store.set_valid?("inventory", fp, inventory_members)
  end

  def test_dsl_registers_delivery_set_class
    group = delivery_set "grp"
    assert_instance_of Rake::DeliverySetTask, group
  end
end
