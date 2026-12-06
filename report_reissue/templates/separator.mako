<%page args="prev_code, next_code, params"/>\
% if params.separator_print == "mark":
----- ${prev_code} -> ${next_code}
% elif params.separator_print == "blank":

% endif
