<%page args="customer, params"/>\
% for detail in customer.details:
<%include file="row.mako" args="customer=customer, detail=detail"/>\
% endfor
