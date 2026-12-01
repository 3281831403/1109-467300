# frozen_string_literal: true

require File.expand_path("../helper", __FILE__)

class TestRakeContentFileTask < Rake::TestCase # :nodoc:
  def setup
    super
    Rake::Task.clear
    @runs = []
    @store = Rake::ContentStore.new("state/store.json")
    File.write("field.csv", <<~CSV)
      票号,箱数,备注
      Q-1,10,旧备注
      Q-1,4,重复票
      Q-2,8,正常
    CSV
  end

  def build_inventory_task(output = "out/清点汇总.csv")
    task = content_file output => ["field.csv"] do |t|
      @runs << t.name
      projection = Rake::ContentFingerprint.for_columns("field.csv", %w[票号 箱数])
      FileUtils.mkdir_p(File.dirname(t.name))
      File.write(t.name, projection.rows.map { |row| row.join(",") }.join("\n") + "\n")
    end
    task.watch_columns("field.csv", %w[票号 箱数])
    task.content_store = @store
    task
  end

  def test_builds_once_and_records_content_stamp
    task = build_inventory_task

    task.invoke

    assert_equal ["out/清点汇总.csv"], @runs
    assert File.file?("out/清点汇总.csv")
    stamp = @store.stamp_for("out/清点汇总.csv")
    assert_not_nil stamp
    assert_equal task.content_fingerprint, stamp["input_fingerprint"]
    assert_equal Rake::ContentFingerprint.digest_file("out/清点汇总.csv"), stamp["output_digest"]
    assert_equal [%w[票号 箱数]], stamp["inputs"].map { |input| input["columns"] }
    assert_equal 1, @store.runs.size
    assert_equal "content_file", @store.runs.first["kind"]
  end

  def test_remark_only_change_and_mtime_touch_do_not_rebuild
    task = build_inventory_task
    task.invoke
    first_digest = @store.stamp_for(task.name)["input_fingerprint"]

    File.write("field.csv", File.read("field.csv").sub("旧备注", "已更正备注"))
    FileUtils.touch("field.csv")

    task.reenable
    task.invoke

    assert_equal 1, @runs.size, "content task must stay up to date for unrelated column change"
    assert_equal first_digest, @store.stamp_for(task.name)["input_fingerprint"]
  end

  def test_swapping_duplicate_ticket_box_order_triggers_rebuild
    task = build_inventory_task
    task.invoke
    assert_includes File.read("out/清点汇总.csv"), "Q-1,10\nQ-1,4"

    contents = File.read("field.csv")
    File.write("field.csv", contents.sub("Q-1,10,旧备注", "Q-1,4,旧备注")
                               .sub("Q-1,4,重复票", "Q-1,10,重复票"))

    task.reenable
    task.invoke

    assert_equal 2, @runs.size
    sheet = File.read("out/清点汇总.csv")
    assert_includes sheet, "Q-1,4\nQ-1,10"
    refute_includes sheet, "Q-1,10\nQ-1,4"
  end

  def test_missing_output_triggers_rebuild_even_with_stamp
    task = build_inventory_task
    task.invoke
    File.delete("out/清点汇总.csv")

    task.reenable
    task.invoke

    assert_equal 2, @runs.size
    assert File.file?("out/清点汇总.csv")
  end

  def test_tampered_output_triggers_rebuild
    task = build_inventory_task
    task.invoke
    File.write("out/清点汇总.csv", "tampered")

    task.reenable
    task.invoke

    assert_equal 2, @runs.size
  end

  def test_failed_action_records_no_stamp
    task = content_file "out/broken.csv" => ["field.csv"] do |_t|
      raise "build boom"
    end
    task.watch_columns("field.csv", %w[票号 箱数])
    task.content_store = @store

    error = assert_raises(RuntimeError) { task.invoke }
    assert_match(/build boom/, error.message)
    assert_nil @store.stamp_for("out/broken.csv")
    assert_equal [], @store.runs
  end

  def test_without_column_contract_falls_back_to_mtime_file_task
    task = content_file "plain.csv" do |t|
      File.write(t.name, "plain")
    end

    assert task.content_enabled? == false
    task.invoke
    assert File.file?("plain.csv")

    task.reenable
    task.invoke
    # No prerequisites and a fresh output: ordinary FileTask is up to date.
    assert_equal false, task.needed?
  end

  def test_dsl_registers_content_file_class
    task = content_file "out/dsl.csv"
    assert_instance_of Rake::ContentFileTask, task
  end
end
