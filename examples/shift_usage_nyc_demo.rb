#!/usr/bin/env ruby
# frozen_string_literal: true

# Executable walkthrough of the GSB1109 shift-window usage-rate scenario.
# Run with: bundle exec ruby examples/shift_usage_nyc_demo.rb

require "groupdate"

SU = Groupdate::ShiftUsage

def line(title = nil)
  puts
  puts "=" * 78
  puts title if title
  puts "=" * 78
end

def minutes(seconds)
  (seconds / 60.0).round(2)
end

def rate_text(units, covered_seconds)
  return "无分母（不产生用量率）" if covered_seconds.zero?
  format("%d 单位 / %.0f 分钟 = %.4f 单位/分钟（%.2f 单位/小时）",
         units, minutes(covered_seconds), units.to_f / (covered_seconds / 60.0),
         units.to_f / (covered_seconds / 3600.0))
end

day = Date.new(2026, 11, 1)
week = Date.new(2026, 11, 1)
sid = "NYC-01"

ledger = SU::Ledger.new
ledger.add_station(SU::Station.new(id: sid, time_zone: "America/New_York", day_start: 0))

ledger.add_window(id: "win-first", station_id: sid, day: day, label: "01", occurrence: :first,
                  kind: :fall_back_duplicate,
                  start_at: Time.utc(2026, 11, 1, 5, 0), end_at: Time.utc(2026, 11, 1, 6, 0))
ledger.add_window(id: "win-second", station_id: sid, day: day, label: "01", occurrence: :second,
                  kind: :fall_back_duplicate,
                  start_at: Time.utc(2026, 11, 1, 6, 0), end_at: Time.utc(2026, 11, 1, 7, 0))

ledger.add_segment(id: "clip-confirm-1", station_id: sid, kind: :confirmation,
                   label: "先一小时确认片 A",
                   start_at: Time.utc(2026, 11, 1, 5, 0), end_at: Time.utc(2026, 11, 1, 5, 45))
ledger.add_segment(id: "clip-confirm-2", station_id: sid, kind: :confirmation,
                   label: "先一小时确认片 B（与 A 重叠）",
                   start_at: Time.utc(2026, 11, 1, 5, 30), end_at: Time.utc(2026, 11, 1, 6, 0))
ledger.add_segment(id: "clip-raw-second", station_id: sid, kind: :raw_capture,
                   label: "后一小时真原片（只采到 06:30）",
                   start_at: Time.utc(2026, 11, 1, 6, 0), end_at: Time.utc(2026, 11, 1, 6, 30))

[[6, 5], [6, 15], [6, 25]].each_with_index do |(hour, minute), index|
  ledger.add_event(id: "event-#{index + 1}", station_id: sid, units: 1,
                   occurred_at: Time.utc(2026, 11, 1, hour, minute))
end

stamp = ledger.add_stamp(
  id: "stamp-20261101-01", station_id: sid, day: day, shift_label: "01",
  allowed_count: 1, specified_occurrence: nil, document_ref: "盖章纸 GZ-NYC-20261101-01"
)
stamp.add_application(choice: :first, id: "review-first")
stamp.add_application(choice: :second, id: "review-second")
stamp.add_application(choice: :both, id: "review-both")

line("1. 换钟当天的真班窗与已采 UTC 覆盖（纽约 2026-11-01 秋令回拨）")
puts "盖章纸：#{stamp.document_ref}；只写 #{stamp.shift_label} 班，允许 #{stamp.allowed_count} 次，未指明哪一次"
puts "两个 01 真班窗（UTC）：前一次 05:00-06:00（本地 01:00 EDT），后一次 06:00-07:00（本地 01:00 EST）"
puts "采样段："
ledger.segments_for(sid).each do |segment|
  puts format("  - %-22s %s..%s UTC  %5.0f 分钟  kind=%s",
              segment.id, segment.start_at.strftime("%H:%M"), segment.end_at.strftime("%H:%M"),
              segment.interval.minutes, segment.kind)
end
merged = SU::Interval.union(ledger.segments_for(sid).map(&:interval))
puts "同站重叠段合并去重后覆盖：" + merged.map { |i| "#{i.start_at.strftime('%H:%M')}..#{i.end_at.strftime('%H:%M')}（#{i.minutes.to_i} 分钟）" }.join(" + ")
puts "实事件：后一小时 06:05 / 06:15 / 06:25 各 1 单位，共 3 单位；前一小时用量确为 0"

line("2. 三种裁决下的用量率（分母=已采覆盖 ∩ 批准班窗，分子只吃该段实事件）")
%i[first second both].each do |selection|
  rate = ledger.daily_totals(sid, day, selection: selection)
  label = {first: "只认前一次", second: "只认后一次", both: "明确批准两次"}[selection]
  intervals = rate.counted_intervals.map { |i| "#{i.start_at.strftime('%H:%M')}-#{i.end_at.strftime('%H:%M')}" }.join(",")
  puts "#{format('%-12s', label)} 分子=#{rate.units}  分母=#{rate.covered_minutes.to_i} 分钟  [#{intervals}]  #{rate_text(rate.units, rate.covered_seconds)}"
end
puts
puts "章面未补齐前，能成立的配对只有：0 单位/60 分钟（前一次）与 3 单位/30 分钟（后一次）。"
puts "3 单位配 60 分钟不可能：后一小时只采了 30 分钟，分子与分母必须来自同一段相交区间。"
puts "只有明确批准两次，才是 3 单位 / 90 分钟（前一小时合并覆盖 60 + 后一小时实采 30）。"

line("3. 现场复核：点名日报 + 周报，问哪套用量率能成立")
daily_v1 = ledger.issue_daily!(sid, day, selection: :first, created_at: Time.utc(2026, 11, 1, 22, 0))
weekly_v1 = ledger.issue_weekly!(sid, week, selection: :first, created_at: Time.utc(2026, 11, 1, 22, 30))
review = ledger.review(daily_v1, weekly_v1)

puts "被点名报告：#{daily_v1.id}（日报 #{day}，v#{daily_v1.version}，#{daily_v1.status}）、" \
     "#{weekly_v1.id}（周报 #{week} 起，v#{weekly_v1.version}，#{weekly_v1.status}）"
puts "待核原因：#{daily_v1.reason}"
puts
review.sets.each do |set|
  flag = set.feasible ? "【能成立】" : "【当前不成立/待批准】"
  puts "#{flag} 同一裁决 selection=:#{set.selection}（许可 authorized=#{set.authorized}）"
  set.reports.each do |reviewed|
    projection = reviewed.projection
    kind = projection.kind == :daily ? "日报" : "周报"
    puts format("    %s %s 期 %s：%s", kind, projection.period_key, projection.selection,
               rate_text(projection.units, projection.covered_seconds))
  end
  evidence = set.evidence.first
  if evidence
    puts "    当天许可：#{evidence.permit[:document_ref]}；申请状态 " \
         + evidence.permit[:applications].map { |a| "#{a[:choice]}=#{a[:status]}" }.join(", ")
    puts "    真原片/确认片参与：#{evidence.clips.map(&:id).join(', ')}；" \
         + "计入事件 #{evidence.participating_events.map(&:id).join(', ') || '无'}"
    excluded = evidence.excluded_events.map { |e| "#{e.id}(#{evidence.exclusion_reasons[e.id]})" }
    puts "    未计入事件：#{excluded.join(', ') || '无'}"
  end
end

line("4. 反例拦截：把 3 单位错配成 60 分钟的老日报")
bad = SU::Report.new(
  id: "legacy-daily-bad-3x60", kind: :daily, station_id: sid, period_key: day,
  selection: :second, version: 1, status: :confirmed, units: 3, covered_seconds: 3600.0,
  scope_keys: [stamp.key]
)
bad_review = ledger.review(bad)
bad_review.invalid_reports.each { |invalid| puts "拦截：#{invalid.message}" }
mixed_weekly = ledger.project_report(kind: :weekly, station_id: sid, period_key: week, selection: :second)
mixed = ledger.review(daily_v1, mixed_weekly)
puts "日报按 :first、周报按 :second 分别挑：consistent?=#{mixed.consistent?}，" \
     "冲突 #{mixed.mixed_picks.size} 组（日报与周报必须用同一次实际发生解释）"

line("5. day_start=02 的站照自己的营业日交真区间")
biz = SU::Ledger.new
biz_sid = "NYC-BIZ-02"
biz_station = SU::Station.new(id: biz_sid, time_zone: "America/New_York", day_start: 2)
biz.add_station(biz_station)
biz_day = Date.new(2026, 10, 31)
biz.add_window(id: "biz-win-first", station_id: biz_sid, day: day, label: "01", occurrence: :first,
               start_at: Time.utc(2026, 11, 1, 5, 0), end_at: Time.utc(2026, 11, 1, 6, 0))
biz.add_window(id: "biz-win-second", station_id: biz_sid, day: day, label: "01", occurrence: :second,
               start_at: Time.utc(2026, 11, 1, 6, 0), end_at: Time.utc(2026, 11, 1, 7, 0))
biz.add_segment(id: "biz-clip-a", station_id: biz_sid,
                start_at: Time.utc(2026, 11, 1, 5, 0), end_at: Time.utc(2026, 11, 1, 5, 45))
biz.add_segment(id: "biz-clip-b", station_id: biz_sid,
                start_at: Time.utc(2026, 11, 1, 5, 30), end_at: Time.utc(2026, 11, 1, 6, 0))
biz.add_segment(id: "biz-clip-c", station_id: biz_sid,
                start_at: Time.utc(2026, 11, 1, 6, 0), end_at: Time.utc(2026, 11, 1, 6, 30))
[[6, 5], [6, 15], [6, 25]].each_with_index do |(hour, minute), index|
  biz.add_event(id: "biz-event-#{index + 1}", station_id: biz_sid, units: 1,
                occurred_at: Time.utc(2026, 11, 1, hour, minute))
end
biz.add_stamp(id: "biz-stamp", station_id: biz_sid, day: day, shift_label: "01", allowed_count: 1)
puts "day_start=2 时，UTC 05:00 与 06:30 都落入营业日 #{biz_station.business_day_key(Time.utc(2026, 11, 1, 6, 30))}"
biz_rate = biz.daily_totals(biz_sid, biz_day, selection: :both)
puts "该营业日报（:both 真区间）：#{rate_text(biz_rate.units, biz_rate.covered_seconds)}"

line("6. 春天跳班只剩显示补位：不产生分母")
spring = SU::Ledger.new
spring_sid = "NYC-SPRING"
spring.add_station(SU::Station.new(id: spring_sid, time_zone: "America/New_York"))
spring_day = Date.new(2026, 3, 8)
spring.add_window(id: "spring-skipped-02", station_id: spring_sid, day: spring_day, label: "02",
                  occurrence: :only, skipped: true, kind: :spring_skipped,
                  start_at: Time.utc(2026, 3, 8, 7, 0), end_at: Time.utc(2026, 3, 8, 8, 0))
spring.add_segment(id: "spring-display-placeholder", station_id: spring_sid, placeholder: true,
                   kind: :display_placeholder,
                   start_at: Time.utc(2026, 3, 8, 7, 0), end_at: Time.utc(2026, 3, 8, 8, 0))
spring_rate = spring.daily_totals(spring_sid, spring_day, selection: :only)
puts "跳班窗口 skipped=#{spring_rate.approved_windows.empty? ? '未计入' : '计入'}；" \
     "补位段被忽略=#{spring_rate.ignored_segments.map(&:id).join(',')}"
puts "结果：#{rate_text(spring_rate.units, spring_rate.covered_seconds)}；notes=#{spring_rate.notes.join(', ')}"

line("7. 补批第二次后按成立数重报，老日报保留待核原因")
ledger.approve_first_occurrence!(sid, day, countersign_by: "现场复核员 A", at: Time.utc(2026, 11, 2, 9, 0))
confirmed_first = ledger.issue_daily!(sid, day, selection: :first, created_at: Time.utc(2026, 11, 2, 9, 30))
puts "照签确认前一次 → 重报日报 v#{confirmed_first.version}：#{rate_text(confirmed_first.units, confirmed_first.covered_seconds)}（status=#{confirmed_first.status}）"

ledger.approve_second_occurrence!(sid, day, countersign_by: "现场复核员 B（补批第二次）", at: Time.utc(2026, 11, 3, 10, 0))
puts "补批第二次完成；盖章纸当前裁决=:#{stamp.current_selection}（两次均已批准）"
reissued_daily = ledger.issue_daily!(sid, day, selection: :both, created_at: Time.utc(2026, 11, 3, 10, 30))
reissued_weekly = ledger.issue_weekly!(sid, week, selection: :both, created_at: Time.utc(2026, 11, 3, 10, 45))
puts "按成立的数重报日报 v#{reissued_daily.version}：#{rate_text(reissued_daily.units, reissued_daily.covered_seconds)}（status=#{reissued_daily.status}）"
puts "同步重报周报 v#{reissued_weekly.version}：#{rate_text(reissued_weekly.units, reissued_weekly.covered_seconds)}（与日报同一 :both 裁决）"
puts
puts "日报版本链（老日报不被覆盖）："
ledger.history(sid, :daily, day).each do |report|
  state = report.pending_review? ? "待核：#{report.reason_code}" : "已确认"
  superseded = report.superseded_by_id ? " → 被 #{report.superseded_by_id} 接替" : ""
  puts format("  v%d %-28s selection=:%-6s %s %s%s",
              report.version, report.id, report.selection, state,
              rate_text(report.units, report.covered_seconds), superseded)
end

line("DONE")
