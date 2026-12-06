<%page args="raw, mode"/>\
% if mode == "trim_rows":
${raw | trim_rows}\
% elif mode == "drop_blank":
${raw | drop_blank}\
% elif mode == "both":
${raw | trim_rows,drop_blank}\
% else:
${raw}\
% endif
