"""End-to-end driver: parse the real tape and solve the joint index problem."""
import pprint

from settlement_index import CanonicalTape, Planner
from settlement_index import scenario


def main():
    wire_lines = scenario.build_wire_lines()
    print('=== wire tape (real repeating groups, ; as SOH) ===')
    for line_no, version, wire in wire_lines:
        print('line %d v%d: %s' % (line_no, version,
                                   wire.decode('ascii')))

    tape = CanonicalTape(wire_lines, scenario.UNSEAL_TABLE)
    print('\n=== canonical relationships (content-keyed, subscripts dropped) ===')
    for deal in tape.all_deals():
        for version, payload in sorted(deal.versions.items()):
            order = [c.cabinet_id for c in payload['cabinets']]
            print('%s v%d cabinet order on wire: %s'
                  % (deal.deal_id, version, order))
            for cabinet in payload['cabinets']:
                for lot in cabinet.lots:
                    print('  %s/%s lot=%s batch=%s parent=%s seal=%s'
                          % (deal.deal_id, cabinet.cabinet_id, lot.cert,
                             lot.batch_code, lot.parent_cert, lot.seal_raw))

    planner = Planner(
        tape,
        scenario.build_approvals(),
        scenario.build_work_order(),
        scenario.build_price_list(),
        scenario.UNSEAL_TABLE,
    )
    result = planner.plan(scenario.build_requests())

    print('\n=== planning result ===')
    if not result['solved']:
        pprint.pprint(result['failures'])
        return 1

    selected = result['selected']
    for query in selected['queries']:
        print('\ndeal %s [%s] target %s'
              % (query['deal_id'], query['approval_status'], query['target']))
        print('  predicates (conjunctive equality):')
        for predicate in query['predicates']:
            extra = (' raw=%s' % predicate['raw_label']
                     if predicate['raw_label'] else '')
            print('    %s@%s = %s%s'
                  % (predicate['tag'], predicate['scope'],
                     predicate['value'], extra))
        print('  original path per version:')
        for path in query['original_paths']:
            print('    v%(version)d -> cabinet %(cabinet_id)s lot %(lot_cert)s '
                  'batch=%(batch_code)s parent=%(parent_cert)s' % path)

    bill = selected['bill']
    print('\n=== recomputed price list ===')
    print('condition fees : %d' % bill['condition_fee'])
    print('unseal fees    : %d over %s'
          % (bill['unseal_fee'], bill['opened_labels']))
    print('unsealed once  : %s' % selected['unsealed_once'])
    print('qualifier count: %d' % bill['qualifier_count'])
    print('TOTAL          : %d' % bill['total'])
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
