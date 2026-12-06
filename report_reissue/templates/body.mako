<%page args="customers, params"/>\
% for index, customer in enumerate(customers):
<%include file="group.mako" args="customer=customer, params=params"/>\
% if index < len(customers) - 1:
<%include file="separator.mako" args="prev_code=customer.code, next_code=customers[index + 1].code, params=params"/>\
% endif
% endfor
