# -----------------------------------------------------------------------------
# writeoff_lex.py
#
# Lexer for the supplier write-off detail feed.  A feed is a sequence of
# records; each record starts with RECORD, carries a request number and one
# or more detail lines, and closes with an END marker.  Details may carry an
# inline group whose items are separated by semicolons.
# -----------------------------------------------------------------------------
import ply.lex as lex

tokens = (
    'RECORD',
    'END',
    'REQUEST',
    'DETAIL',
    'GROUP',
    'ITEM',
    'SEMI',
    'BADTOKEN',
)

def t_RECORD(t):
    r'RECORD'
    return t


def t_END(t):
    r'END'
    return t


t_REQUEST = r'REQ[A-Z]+'
t_DETAIL = r'D[0-9]+'
t_GROUP = r'G'
t_ITEM = r'I[0-9]+'
t_SEMI = r';'
t_BADTOKEN = r'X'

t_ignore = ' \t'


def t_newline(t):
    r'\n+'
    t.lexer.lineno += t.value.count('\n')


def t_error(t):
    print("Illegal character '%s'" % t.value[0])
    t.lexer.skip(1)


lexer = lex.lex()
