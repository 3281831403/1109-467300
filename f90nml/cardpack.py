"""Fixed-card layout engine for namelist output.

This module implements an opt-in "work order" layout for namelist groups
whose output must fit pre-assigned card windows, such as legacy parameter
volumes where everything outside the writable ranges has already been
signed off and must remain in its original row and column.

The work order is a dict with the following keys:

``cards``
    Ordered list of cards.  Each card is either a fixed card,
    ``{'content': '    x ='}``, emitted verbatim (registered assignment
    beginnings and other signed-off text), or a writable window,
    ``{'width': 4}`` or ``{'width': 4, 'start': 0}``, whose writable
    range accepts assignment text.  A plain integer ``n`` is shorthand for
    ``{'width': n}``.
``variables``
    Map of variable name to the windows it may appear in, e.g.
    ``{'x': [0, 1]}`` or
    ``{'x': {'windows': [0, 1], 'header': 'registered'}}``.
    Window indices count the writable windows in order of appearance.
    A ``registered`` header means the assignment beginning is already
    provided by a fixed card; an ``inline`` header (the default) is
    written into the windows ahead of the values.
``float_formats``
    Floating point formats accepted by the legacy reader, given as
    Python format spec strings in the work order's preference order.
    Defaults to the namelist's own ``float_format``.
``allow_repeat``
    Permit repeat assignments such as ``2*-0.`` (default ``False``).

Values are packed in the original variable order with their original
subscripts; a new card may only start after a complete value or a
complete repeat item, commas included, and a complex item is never split
across cards.  Repeated values are only merged into a repeat item when
they are bit-identical; a shared literal under some short format is
never enough.  Among all layouts that fit, the one with the fewest
assignment characters wins, and ties are broken by the work order's
format and window order.  The result is checked by re-reading it with
the namelist parser and comparing value bit patterns, real and imaginary
parts, and subscripts cell by cell.  If no layout fits, a
:class:`CardLayoutError` reports the card and the values left over.

:copyright: Copyright 2014 Marshall Ward, see AUTHORS for details.
:license: Apache License, Version 2.0, see LICENSE for details.
"""
import itertools
import struct

from f90nml.fpy import pyfloat


class CardLayoutError(Exception):
    """A namelist group cannot be laid out within its card windows.

    ``card`` is the 1-based number of the card where the layout stalled,
    ``variable`` is the variable being placed, and ``values`` are the
    values which could not be placed.
    """

    def __init__(self, message, card=None, variable=None, values=None):
        super(CardLayoutError, self).__init__(message)
        self.card = card
        self.variable = variable
        self.values = values


class _FixedCard(object):
    """A signed-off card whose content is emitted verbatim."""

    def __init__(self, content):
        self.content = content


class _Window(object):
    """A writable card range of ``width`` bytes at column ``start``."""

    def __init__(self, width, start):
        self.width = width
        self.start = start


def _value_key(value):
    """Bit-identity key used for repeat grouping and value comparison."""
    if isinstance(value, bool):
        return ('bool', value)
    if isinstance(value, float):
        return ('float', struct.pack('>d', value))
    if isinstance(value, complex):
        return ('complex', struct.pack('>d', value.real),
                struct.pack('>d', value.imag))
    if isinstance(value, int):
        return ('int', value)
    if isinstance(value, str):
        return ('str', value)
    if value is None:
        return ('none', None)
    return ('other', repr(value))


def _float_roundtrips(token, value):
    """Check that a float token re-reads to the identical bit pattern.

    The check follows the namelist reader, which accepts a token such as
    ``1`` as an integer rather than a float.
    """
    try:
        int(token)
    except ValueError:
        pass
    else:
        return False
    try:
        parsed = pyfloat(token)
    except ValueError:
        return False
    return struct.pack('>d', parsed) == struct.pack('>d', value)


def _normalize_cards(cards_spec):
    """Convert the work order's card list into card objects."""
    cards = []
    for entry in cards_spec:
        if isinstance(entry, int) and not isinstance(entry, bool):
            entry = {'width': entry}
        if not isinstance(entry, dict):
            raise TypeError('Card entries must be dicts or integers.')
        if 'content' in entry:
            cards.append(_FixedCard(str(entry['content'])))
        elif 'width' in entry:
            width = entry['width']
            start = entry.get('start', 0)
            if not (isinstance(width, int) and width >= 0):
                raise ValueError('Card width must be a nonnegative integer.')
            if not (isinstance(start, int) and start >= 0):
                raise ValueError('Card start must be a nonnegative integer.')
            cards.append(_Window(width, start))
        else:
            raise ValueError("Card entries need a 'content' or 'width' key.")
    return cards


def _normalize_variable(spec, n_windows):
    """Convert a variable's work order entry to windows and header mode."""
    if isinstance(spec, dict):
        windows = spec.get('windows', [])
        header = spec.get('header', 'inline')
    else:
        windows = list(spec)
        header = 'inline'
    if header not in ('inline', 'registered'):
        raise ValueError("Variable header must be 'inline' or 'registered'.")
    windows = set(windows)
    for win in windows:
        if not isinstance(win, int) or not 0 <= win < n_windows:
            raise ValueError('Window index {0!r} is out of range.'
                             ''.format(win))
    return {'windows': windows, 'header': header}


def _index_repr(nml, n_values, is_list, v_start):
    """Reproduce the subscript text of the standard writer for 1-D data."""
    use_default = is_list and nml.default_start_index is not None
    if not (v_start or use_default):
        return '', None
    if v_start:
        i_s = v_start[0]
    else:
        i_s = nml.default_start_index
    if i_s is None:
        return '(:)', None
    i_e = i_s + n_values - 1
    if i_s == i_e:
        return '({0})'.format(i_s), i_s
    return '({0}:{1})'.format(i_s, i_e), i_s


def _run_options(nml, value, count, formats, allow_repeat, v_name):
    """Candidate token lists for one run of bit-identical values."""
    base = []
    if isinstance(value, float):
        for f_idx, fmt in enumerate(formats):
            token = '{0:{1}}'.format(value, fmt)
            if _float_roundtrips(token, value):
                base.append((token, f_idx))
    elif isinstance(value, complex):
        for f_idx, fmt in enumerate(formats):
            re_tok = '{0:{1}}'.format(value.real, fmt)
            im_tok = '{0:{1}}'.format(value.imag, fmt)
            if (_float_roundtrips(re_tok, value.real)
                    and _float_roundtrips(im_tok, value.imag)):
                base.append(('({0}, {1})'.format(re_tok, im_tok), f_idx))
    elif isinstance(value, (bool, int, str)) or value is None:
        base.append((nml._f90repr(value), -1))
    else:
        raise CardLayoutError(
            "card layout does not support value {0!r} of variable '{1}'"
            ''.format(value, v_name), variable=v_name, values=[value])

    if not base:
        raise CardLayoutError(
            "no accepted format reproduces value {0!r} of variable '{1}'"
            ''.format(value, v_name), variable=v_name, values=[value])

    options = []
    for token, f_idx in base:
        options.append(([token] * count, f_idx, count))
        if allow_repeat and count > 1:
            options.append((['{0}*{1}'.format(count, token)], f_idx, count))
    return options


def _itemizations(nml, values, formats, allow_repeat, v_name):
    """All candidate token streams for one assignment's values.

    Each candidate is ``(tokens, format_key, chars, positions)`` where
    ``positions`` maps each token to the index of its first value.
    """
    runs = []
    for value in values:
        if runs and _value_key(runs[-1][0]) == _value_key(value):
            runs[-1][1] += 1
        else:
            runs.append([value, 1])

    run_options = [
        _run_options(nml, value, count, formats, allow_repeat, v_name)
        for value, count in runs
    ]

    combos = []
    for choice in itertools.product(*run_options):
        tokens, fmt_key, positions = [], [], []
        pos = 0
        for run_toks, f_idx, count in choice:
            if len(run_toks) == count:
                positions.extend(range(pos, pos + count))
            else:
                positions.append(pos)
            tokens.extend(run_toks)
            fmt_key.append(f_idx)
            pos += count
        # Every value item carries its comma, which also costs one byte
        tokens = [token + ',' for token in tokens]
        chars = sum(len(token) for token in tokens)
        combos.append((tokens, tuple(fmt_key), chars, positions))

    combos.sort(key=lambda combo: (combo[2], combo[1]))
    return combos


def _place_tokens(tokens, allowed, remaining, ptr):
    """Greedily place tokens into the earliest allowed windows.

    Windows are consumed in order and never revisited, so the earliest
    feasible placement leaves the most room for later variables.
    """
    remaining = list(remaining)
    places = []
    for token in tokens:
        win = ptr
        while win < len(remaining) and (
                win not in allowed or remaining[win] < len(token)):
            win += 1
        if win >= len(remaining):
            return None
        remaining[win] -= len(token)
        places.append(win)
        ptr = win
    return tuple(remaining), places, ptr


def _search(assignments, widths):
    """Find the feasible layout with the fewest assignment characters.

    Ties are broken by the work order's format order, then window order.
    """
    best = []

    def dfs(idx, remaining, ptr, chars, fmt_keys, win_seq, placements):
        if best and chars > best[0][0][0]:
            return
        if idx == len(assignments):
            key = (chars, fmt_keys, win_seq)
            if not best or key < best[0][0]:
                best[:] = [(key, placements)]
            return
        asg = assignments[idx]
        for tokens, fmt_key, achars, _ in asg['options']:
            placed = _place_tokens(tokens, asg['allowed'], remaining, ptr)
            if placed is None:
                continue
            rem2, places, ptr2 = placed
            dfs(idx + 1, rem2, ptr2, chars + achars, fmt_keys + fmt_key,
                win_seq + tuple(places), placements + [(tokens, places)])

    dfs(0, tuple(widths), 0, 0, (), (), [])
    return best[0][1] if best else None


def _diagnose(assignments, widths, card_numbers):
    """Report the card and values which do not fit, best effort."""
    remaining = list(widths)
    ptr = 0
    for asg in assignments:
        tokens, _, _, positions = asg['options'][0]
        for token, pos in zip(tokens, positions):
            win = ptr
            while win < len(remaining) and (
                    win not in asg['allowed'] or remaining[win] < len(token)):
                win += 1
            if win >= len(remaining):
                leftover = asg['values'][pos:]
                card = card_numbers[-1] if card_numbers else 0
                raise CardLayoutError(
                    "values {0!r} of variable '{1}' do not fit in card {2}"
                    ''.format(leftover, asg['name'], card),
                    card=card, variable=asg['name'], values=leftover)
            remaining[win] -= len(token)
            ptr = win
    raise CardLayoutError('card layout failed')


def _build_lines(cards, placements):
    """Assemble the per-card output text of a successful layout."""
    texts = [''] * sum(isinstance(card, _Window) for card in cards)
    for tokens, places in placements:
        for token, win in zip(tokens, places):
            texts[win] += token

    lines = []
    win = 0
    for card in cards:
        if isinstance(card, _FixedCard):
            lines.append(card.content)
        else:
            text = texts[win]
            lines.append((' ' * card.start + text).rstrip() if text else '')
            win += 1
    return lines


def _same_values(val_a, val_b):
    """Compare two parsed values by bit pattern, including list structure."""
    if isinstance(val_a, list) or isinstance(val_b, list):
        return (isinstance(val_a, list) and isinstance(val_b, list)
                and len(val_a) == len(val_b)
                and all(_same_values(a, b) for a, b in zip(val_a, val_b)))
    return _value_key(val_a) == _value_key(val_b)


def _verify(nml, grp_name, grp_vars, lines, expected_start):
    """Re-read the laid-out group and check it against the original.

    Value bit patterns, real and imaginary parts, and subscripts are
    compared cell by cell along the namelist's own read path.
    """
    from f90nml.parser import Parser

    name = str(grp_name)
    if nml.uppercase:
        name = name.upper()
    text = '&{0}\n{1}\n/\n'.format(name, '\n'.join(lines))

    try:
        parsed = Parser().reads(text)
    except Exception as err:
        raise CardLayoutError(
            'card layout could not be re-read: {0}'.format(err))

    lname = str(grp_name).lower()
    if lname not in parsed:
        raise CardLayoutError(
            "card layout lost group '{0}'".format(lname))
    pgrp = parsed[lname]

    if [str(key) for key in pgrp] != [str(key) for key in grp_vars]:
        raise CardLayoutError(
            "card layout changed the variables of group '{0}'".format(lname))

    for key in grp_vars:
        if not _same_values(pgrp[key], grp_vars[key]):
            raise CardLayoutError(
                "card layout changed the values of variable '{0}'"
                ''.format(key), variable=str(key))

    if dict(pgrp.start_index) != expected_start:
        raise CardLayoutError(
            "card layout changed the subscripts of group '{0}'"
            ''.format(lname))


def layout_group(nml, grp_name, grp_vars, spec):
    """Lay out one namelist group on the work order's cards.

    Returns the list of card lines for the group.  Raises
    :class:`CardLayoutError` if the values cannot be placed or the
    result cannot be verified.
    """
    cards = _normalize_cards(spec.get('cards', []))
    windows = [card for card in cards if isinstance(card, _Window)]
    widths = [card.width for card in windows]
    card_numbers = [idx + 1 for idx, card in enumerate(cards)
                    if isinstance(card, _Window)]

    formats = spec.get('float_formats')
    if formats is None:
        formats = [nml.float_format]
    formats = list(formats)
    for fmt in formats:
        if not isinstance(fmt, str):
            raise TypeError('Float format codes must be strings.')
        '{0:{1}}'.format(1.23, fmt)

    allow_repeat = bool(spec.get('allow_repeat', False))
    var_specs = spec.get('variables', {})

    assignments = []
    expected_start = {}
    for v_key in grp_vars:
        v_name = str(v_key)
        v_val = grp_vars[v_key]

        if v_name not in var_specs:
            raise CardLayoutError(
                "no card window assigned to variable '{0}'".format(v_name),
                variable=v_name)
        vspec = _normalize_variable(var_specs[v_name], len(windows))

        is_list = isinstance(v_val, list)
        values = list(v_val) if is_list else [v_val]
        for value in values:
            if isinstance(value, (list, dict)):
                raise CardLayoutError(
                    "card layout does not support the structure of "
                    "variable '{0}'".format(v_name), variable=v_name)

        v_start = grp_vars.start_index.get(v_name, None)
        if v_start and len(v_start) > 1:
            raise CardLayoutError(
                "card layout does not support the indices of variable "
                "'{0}'".format(v_name), variable=v_name)

        idx_repr, i_s = _index_repr(nml, len(values), is_list, v_start)
        if idx_repr:
            expected_start[v_name] = [i_s]

        if vspec['header'] == 'registered':
            header = ''
        else:
            name = v_name.upper() if nml.uppercase else v_name
            assign = ' = ' if nml.assign_spacing else '='
            header = name + idx_repr + assign

        options = _itemizations(nml, values, formats, allow_repeat, v_name)
        if header:
            options = [([header] + toks, fmt_key, chars + len(header),
                        [0] + positions)
                       for toks, fmt_key, chars, positions in options]

        assignments.append({
            'name': v_name,
            'values': values,
            'allowed': vspec['windows'],
            'options': options,
        })

    placements = _search(assignments, widths)
    if placements is None:
        _diagnose(assignments, widths, card_numbers)

    lines = _build_lines(cards, placements)
    _verify(nml, grp_name, grp_vars, lines, expected_start)
    return lines
