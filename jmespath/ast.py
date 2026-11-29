# AST nodes have this structure:
# {"type": <node type>", children: [], "value": ""}

class Node(dict):
    source_start = None
    source_end = None


def _node(value):
    return Node(value)


def set_source_range(node, start, end):
    node.source_start = start
    node.source_end = end
    return node


def comparator(name, first, second):
    return _node({'type': 'comparator', 'children': [first, second],
                  'value': name})


def current_node():
    return _node({'type': 'current', 'children': []})


def expref(expression):
    return _node({'type': 'expref', 'children': [expression]})


def function_expression(name, args):
    return _node({'type': 'function_expression', 'children': args,
                  'value': name})


def field(name):
    return _node({"type": "field", "children": [], "value": name})


def filter_projection(left, right, comparator):
    return _node({'type': 'filter_projection',
                  'children': [left, right, comparator]})


def flatten(node):
    return _node({'type': 'flatten', 'children': [node]})


def identity():
    return _node({"type": "identity", 'children': []})


def index(index):
    return _node({"type": "index", "value": index, "children": []})


def index_expression(children):
    return _node({"type": "index_expression", 'children': children})


def key_val_pair(key_name, node):
    return _node({"type": "key_val_pair", 'children': [node],
                  "value": key_name})


def literal(literal_value):
    return _node({'type': 'literal', 'value': literal_value, 'children': []})


def multi_select_dict(nodes):
    return _node({"type": "multi_select_dict", "children": nodes})


def multi_select_list(nodes):
    return _node({"type": "multi_select_list", "children": nodes})


def or_expression(left, right):
    return _node({"type": "or_expression", "children": [left, right]})


def and_expression(left, right):
    return _node({"type": "and_expression", "children": [left, right]})


def not_expression(expr):
    return _node({"type": "not_expression", "children": [expr]})


def pipe(left, right):
    return _node({'type': 'pipe', 'children': [left, right]})


def projection(left, right):
    return _node({'type': 'projection', 'children': [left, right]})


def subexpression(children):
    return _node({"type": "subexpression", 'children': children})


def slice(start, end, step):
    return _node({"type": "slice", "children": [start, end, step]})


def value_projection(left, right):
    return _node({'type': 'value_projection', 'children': [left, right]})
