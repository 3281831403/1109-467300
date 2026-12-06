<%page args="customer, detail"/>\
${customer.code}|${customer.name}|${customer.region}|${customer.amount}|\
<%include file="detail.mako" args="detail=detail"/>\
