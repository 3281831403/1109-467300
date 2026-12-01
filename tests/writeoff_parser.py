# -----------------------------------------------------------------------------
# writeoff_parser.py
#
# Parser factory for the supplier write-off detail feed.  The same grammar is
# bound to two semantic styles:
#
#   build_immediate_parser(ledger) -- legacy actions.  Reaching a detail
#     immediately assigns an archive number and registers a fee through the
#     current ledger interface.
#
#   build_pending_parser(ledger, group_correction=False) -- the optional
#     reading.  Detail actions only register a pending fee bound to the request
#     number used by that detail; fees are committed only when the whole record
#     closes legally.  With group_correction=True an internal rule is added
#     that may drop one broken group item, so a record that closes legally
#     still delivers the details that were never rolled back.
#
# Recovery relies on PLY's 'error' token.  Inside a group, error recovery
# skips through the bad token up to (and including) the following semicolon;
# the record's own END marker is still reachable.  Every token is stamped with
# the record id/request number in scope when the lexer produced it, so a
# reduction that runs after the next record's lookahead was already read still
# attributes itself to the right record.  A record touched by a recovery skip
# is poisoned (by id) and voided when it closes.  At end of file no marker is
# fabricated for a truncated record.
# -----------------------------------------------------------------------------
import types

import ply.lex as lex
import ply.yacc as yacc

import writeoff_lex
from writeoff_lex import tokens


def _make_module(name):
    module = types.ModuleType(name)
    module.tokens = tokens
    module.__file__ = __file__
    return module


def _bind(module, func):
    setattr(module, func.__name__, func)
    return func


def _record_of(p, index):
    return p.slice[index].record_id


def _request_of(p, index):
    return p.slice[index].request_no


def _make_error_handler(lexer):
    def p_error(p):
        if p is None:
            print("RECOVERY truncated record at EOF, no END marker fabricated")
        else:
            record_id = getattr(p, 'record_id', lexer.record_id)
            if record_id is not None:
                lexer.poisoned.add(record_id)
            print("RECOVERY syntax error at '%s' line %d" % (p.value, p.lineno))
    return p_error


def parse_feed(parser, lexer, ledger, data):
    parser.parse(data, lexer=lexer)
    for record_id in sorted(lexer.open_records):
        print("RECOVERY truncated record %s at EOF, no END marker fabricated"
              % record_id)
        ledger.truncate_record(record_id)
        lexer.poisoned.discard(record_id)
    lexer.open_records.clear()
    lexer.record_id = None


def build_immediate_parser(ledger, trace=False):
    module = _make_module('writeoff_immediate')
    lexer = lex.lex(module=writeoff_lex)

    def p_imm_feed_one(p):
        'feed : record'

    def p_imm_feed_more(p):
        'feed : feed record'

    def p_imm_record(p):
        'record : RECORD REQUEST details END'
        record_id = _record_of(p, 1)
        request = _request_of(p, 2)
        details = p[3]
        if record_id in p.lexer.poisoned:
            ledger.reject_record(record_id, 'bad group token')
        else:
            ledger.accept_record(record_id, request, details)
        p.lexer.poisoned.discard(record_id)

    def p_imm_details_one(p):
        'details : detail'
        p[0] = [p[1]]

    def p_imm_details_more(p):
        'details : details detail'
        p[0] = p[1] + [p[2]]

    def p_imm_detail_plain(p):
        'detail : DETAIL'
        ledger.enter_detail(_record_of(p, 1), _request_of(p, 1), p[1])
        p[0] = p[1]

    def p_imm_detail_group(p):
        'detail : DETAIL group'
        ledger.enter_detail(_record_of(p, 1), _request_of(p, 1), p[1])
        p[0] = p[1]

    def p_imm_group(p):
        'group : GROUP itemlist'

    def p_imm_itemlist_first(p):
        'itemlist : item SEMI'

    def p_imm_itemlist_more(p):
        'itemlist : itemlist item SEMI'

    def p_imm_item(p):
        'item : ITEM'

    def p_imm_itemlist_bad(p):
        'itemlist : itemlist error SEMI'
        bad = p[2]
        record_id = getattr(bad, 'record_id', None)
        if record_id is not None:
            p.lexer.poisoned.add(record_id)
        print("RECOVERY skip bad group token '%s' at line %d"
              % (bad.value, bad.lineno))

    p_imm_error = _make_error_handler(lexer)

    for func in (p_imm_feed_one, p_imm_feed_more, p_imm_record,
                 p_imm_details_one, p_imm_details_more, p_imm_detail_plain,
                 p_imm_detail_group, p_imm_group, p_imm_itemlist_first,
                 p_imm_itemlist_more, p_imm_item, p_imm_itemlist_bad,
                 p_imm_error):
        _bind(module, func)

    parser = yacc.yacc(module=module, debug=False, errorlog=yacc.NullLogger())
    _attach_context(parser, lexer, ledger, trace=trace)
    return parser, lexer


def build_pending_parser(ledger, group_correction=False, trace=False):
    module = _make_module('writeoff_pending_%s'
                          % ('correction' if group_correction else 'plain'))
    lexer = lex.lex(module=writeoff_lex)

    def p_pend_feed_one(p):
        'feed : record'

    def p_pend_feed_more(p):
        'feed : feed record'

    def p_pend_record(p):
        'record : RECORD REQUEST details END'
        record_id = _record_of(p, 1)
        request = _request_of(p, 2)
        details = p[3]
        if record_id in p.lexer.poisoned:
            ledger.reject_record(record_id, 'bad group token')
        else:
            ledger.accept_record(record_id, request, details)
        p.lexer.poisoned.discard(record_id)

    def p_pend_details_one(p):
        'details : detail'
        p[0] = [p[1]]

    def p_pend_details_more(p):
        'details : details detail'
        p[0] = p[1] + [p[2]]

    def p_pend_detail_plain(p):
        'detail : DETAIL'
        ledger.enter_detail(_record_of(p, 1), _request_of(p, 1), p[1])
        p[0] = p[1]

    def p_pend_detail_group(p):
        'detail : DETAIL group'
        ledger.enter_detail(_record_of(p, 1), _request_of(p, 1), p[1])
        p[0] = p[1]

    def p_pend_group(p):
        'group : GROUP itemlist'

    def p_pend_itemlist_first(p):
        'itemlist : item SEMI'

    def p_pend_itemlist_more(p):
        'itemlist : itemlist item SEMI'

    def p_pend_item(p):
        'item : ITEM'

    def p_pend_itemlist_bad_skip(p):
        'itemlist : itemlist error SEMI'
        bad = p[2]
        record_id = getattr(bad, 'record_id', None)
        if record_id is not None:
            p.lexer.poisoned.add(record_id)
        print("RECOVERY skip bad group token '%s' at line %d"
              % (bad.value, bad.lineno))

    def p_pend_itemlist_correction(p):
        'itemlist : itemlist error SEMI'
        bad = p[2]
        record_id = getattr(bad, 'record_id', None)
        detail_id = getattr(bad, 'group_detail', None)
        ledger.drop_group_item(record_id, detail_id, bad.value)
        if record_id is not None:
            p.lexer.poisoned.discard(record_id)
        print("RECOVERY correction drop one group item '%s' at line %d"
              % (bad.value, bad.lineno))

    p_pend_error = _make_error_handler(lexer)

    funcs = [p_pend_feed_one, p_pend_feed_more, p_pend_record,
             p_pend_details_one, p_pend_details_more, p_pend_detail_plain,
             p_pend_detail_group, p_pend_group, p_pend_itemlist_first,
             p_pend_itemlist_more, p_pend_item, p_pend_error]
    funcs.append(p_pend_itemlist_correction if group_correction
                 else p_pend_itemlist_bad_skip)
    for func in funcs:
        _bind(module, func)

    parser = yacc.yacc(module=module, debug=False, errorlog=yacc.NullLogger())
    _attach_context(parser, lexer, ledger, trace=trace, track_group=True)
    return parser, lexer


def _attach_context(parser, lexer, ledger, trace=False, track_group=False):
    lexer.record_id = None
    lexer.request_no = None
    lexer.group_detail = None
    lexer.poisoned = set()
    lexer.open_records = set()
    base_token = lexer.token
    record_count = 0

    def token():
        nonlocal record_count
        tok = base_token()
        if tok is not None:
            if tok.type == 'RECORD':
                record_count += 1
                lexer.record_id = 'R%d' % record_count
                lexer.request_no = None
                lexer.group_detail = None
                lexer.open_records.add(lexer.record_id)
            elif tok.type == 'REQUEST':
                lexer.request_no = tok.value
            elif tok.type == 'END':
                lexer.open_records.discard(lexer.record_id)
            elif tok.type == 'DETAIL' and track_group:
                lexer.group_detail = tok.value
            tok.record_id = lexer.record_id
            tok.request_no = lexer.request_no
            tok.group_detail = lexer.group_detail
            if trace:
                print("TRACE read token '%s' value='%s' record=%s"
                      % (tok.type, tok.value, tok.record_id))
        return tok

    lexer.token = token
    parser.ledger = ledger
