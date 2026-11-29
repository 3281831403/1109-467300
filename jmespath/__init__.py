from jmespath import parser
from jmespath import rules
from jmespath.rules import RulePackage
from jmespath.visitor import Options

Rule = RulePackage

__version__ = '1.1.0'


def compile(expression):
    return parser.Parser().parse(expression)


def search(expression, data, options=None):
    return parser.Parser().parse(expression).search(data, options=options)


def bind(expression, *args, **kwargs):
    return rules.bind(expression, *args, **kwargs)


def pack(expression, *args, **kwargs):
    return rules.bind(expression, *args, **kwargs)


def dumps(rule, **kwargs):
    return rules.dumps(rule, **kwargs)


def loads(data):
    return rules.loads(data)


load = loads
