"""Static, execution-free analysis of which files a pipeline may open.

The preview walks the pipeline the same way pypyr's StepsRunner does:

- step-groups run their steps in order;
- ``pypyr.steps.call`` runs another group and resumes on return;
- ``pypyr.steps.jump`` abandons the remainder of the current group and does
  not come back (steps physically after a jump are therefore NOT merged in);
- ``pypyr.steps.switch`` raises a Call for the first matching case, with no
  fall-through;
- ``pypyr.steps.fileRead`` is the only step that opens a file.

Unlike a real run it never opens an inbound file and never invokes a custom
step. Unknown context fields are drawn from the finite options the dispatcher
supplied; a field keeps one value along a whole path until an analyzed,
declarative assignment step (set/contextSetf/contextCopy/contextMerge/default
or an ``in`` block) overwrites it.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from string import Formatter

from pypyr.dsl import PyString
from pypyr.preview.conditions import (Clause,
                                     condition_text,
                                     make_predicate,
                                     solve)
from pypyr.preview.model import PreviewResult, ReadRecord, UnknownRegion
from pypyr.preview.safepy import (FALSE,
                                  SafePredicate,
                                  TRUE,
                                  UNKNOWN,
                                  UnanalyzableExpression)

FILE_READ_STEP = 'pypyr.steps.fileread'
SWITCH_STEP = 'pypyr.steps.switch'
CALL_STEP = 'pypyr.steps.call'
JUMP_STEP = 'pypyr.steps.jump'

# control-of-flow steps genuinely fork execution when conditionally run
CONTROL_STEPS = {SWITCH_STEP, CALL_STEP, JUMP_STEP}

# declarative context assignment steps the preview can model without executing
ASSIGNMENT_STEPS = {
    'pypyr.steps.set': 'set',
    'pypyr.steps.contextsetf': 'contextSetf',
    'pypyr.steps.contextcopy': 'contextCopy',
    'pypyr.steps.contextmerge': 'contextMerge',
    'pypyr.steps.default': 'defaults',
}

# steps with no context effects that are safe to treat as no-ops
NEUTRAL_STEPS = {
    'pypyr.steps.echo',
    'pypyr.steps.append',
    'pypyr.steps.add',
    'pypyr.steps.assert',
    'pypyr.steps.debug',
}

# steps that end execution; reached reads before them stay on record.
STOP_STEPS = {
    'pypyr.steps.stopstepgroup',
    'pypyr.steps.stoppipeline',
    'pypyr.steps.stop',
}

_MAX_DEPTH = 32


@dataclass
class PathState:
    """One symbolic execution path.

    Branches fork by cloning this state.

    Attributes:
        assignment: concrete values known for context names on this path.
        clauses: conjunction of condition clauses accumulated so far.
        blocked: True when an opaque step stopped analysis on this path.
        halted: True after a pipeline/global stop. No further group runs.
        reads: ReadRecords already reached before any blocking step.
    """

    assignment: dict
    clauses: tuple = ()
    blocked: bool = False
    halted: bool = False
    reads: list = field(default_factory=list)
    # names whose current value is determined solely by the known inputs
    # (a domain choice, or an unresolved token, is not pinned)
    pinned_names: set = field(default_factory=set)
    # guard clauses in force only while one leaf step runs; never propagated
    # to following steps, so per-flag reads do not fork the global path.
    pending_guard: tuple = ()
    # frame-local control signal: None, ('stopgroup',) or
    # ('jump', [groups], success)
    frame_exit: object = None

    def clone(self):
        """Return an independent fork of this path state.

        Transient control/guard signals are never copied across frames.
        """
        return PathState(assignment=dict(self.assignment),
                         clauses=self.clauses,
                         blocked=self.blocked,
                         halted=self.halted,
                         reads=list(self.reads),
                         pinned_names=set(self.pinned_names))


class PreviewAnalyzer:
    """Build the set of reachable fileRead locations for one pipeline."""

    def __init__(self, pipeline_body, pipeline_dir, domains=None,
                 constraints=None, entry_groups=None):
        """Initialize the analyzer.

        Args:
            pipeline_body: parsed pipeline yaml mapping.
            pipeline_dir: directory the pipeline yaml lives in; relative file
                          paths resolve from here, just like a real run.
            domains: mapping of context name to the finite options the
                     dispatcher allows for an otherwise unknown field.
            constraints: optional declarative flag relationships::

                {'together': [('a', 'b')],   # named flags must share a value
                 'mutex': [('north', 'south')]}  # never both truthy
            entry_groups: step-groups the run starts from. Defaults to
                          ``['steps']`` like the pypyr cli.
        """
        self.body = pipeline_body
        self.pipeline_dir = Path(pipeline_dir)
        self.domains = domains or {}
        self.constraints = constraints or {}
        self.entry_groups = entry_groups or ['steps']
        self._records = []
        self._seen_records = set()
        self._unknown_regions = []
        self._seen_regions = set()

    def analyze(self, initial_assignment=None):
        """Run the symbolic walk.

        Args:
            initial_assignment: known inputs, e.g. the submitted batch number
                                and any inbound kind the warehouse declared.

        Returns:
            PreviewResult with unconditional and conditional reads.
        """
        root = PathState(assignment=dict(initial_assignment or {}))
        # the only external inputs: what intake already knows plus the finite
        # options the dispatcher supplied. Witnesses are filtered down to
        # these, excluding step-local config keys such as `call`/`fileRead`.
        self._input_names = set(root.assignment) | set(self.domains)
        # the known inputs are pinned; a dispatcher domain not supplied here
        # stays a free input until an analyzed assignment fixes it on a path.
        root.pinned_names = set(root.assignment)
        states = [root]
        for group_name in self.entry_groups:
            next_states = []
            for state in states:
                if state.blocked or state.halted:
                    next_states.append(state)
                    continue
                next_states.extend(
                    self._explore_group(group_name, state, 0, 0))
            states = next_states
        return self._build_result()

    # region group walking
    def _explore_group(self, group_name, state, call_depth, jump_depth):
        """Walk one group from one entry state; return its end states.

        Mirrors StepsRunner.run_step_group: a jump abandons the remaining
        steps of this frame and runs its targets without coming back; a
        stopstepgroup ends only this frame. A call returns to the caller, so
        callers naturally keep going on the states this returns.
        """
        if call_depth + jump_depth > _MAX_DEPTH:
            self._record_unknown(state, group_name, 0, None,
                                 step_name='(recursion)',
                                 reason='group invocation depth limit reached',
                                 affected_keys=())
            state.blocked = True
            return [state]

        steps = self.body.get(group_name)
        if not steps:
            # an empty/missing group does nothing, mirroring StepsRunner.
            return [state]

        active = [state]
        finished = []
        for index, raw_step in enumerate(steps):
            still_active = []
            for current in active:
                if current.blocked or current.halted:
                    finished.append(current)
                    continue
                for produced in self._run_step(group_name, index, raw_step,
                                               current, call_depth,
                                               jump_depth):
                    signal = produced.frame_exit
                    if signal is None:
                        still_active.append(produced)
                    elif signal[0] == 'stopgroup':
                        produced.frame_exit = None
                        finished.append(produced)
                    else:  # ('jump', [groups], success)
                        produced.frame_exit = None
                        _, groups, success = signal
                        chain = list(groups)
                        if success:
                            chain.append(success)
                        jumped = [produced]
                        for target in chain:
                            next_states = []
                            for jump_state in jumped:
                                next_states.extend(
                                    self._explore_group(
                                        target, jump_state, 0,
                                        jump_depth + 1))
                            jumped = next_states
                        finished.extend(jumped)
            active = still_active
        return finished + active

    def _run_step(self, group_name, index, raw_step, state,
                  call_depth, jump_depth):
        """Process one step, returning 0..n forked path states."""
        if isinstance(raw_step, dict):
            step_name = raw_step.get('name')
            line = self._line_of(raw_step)
            in_params = raw_step.get('in')
        else:
            step_name = raw_step
            line = None
            in_params = None
            raw_step = {}

        # built-in step modules are all lowercase (pypyr.steps.fileread);
        # normalize so the preview matches regardless of yaml casing.
        if isinstance(step_name, str):
            step_name = step_name.lower()

        snapshot = dict(state.assignment)
        pinned_snapshot = set(state.pinned_names)
        if isinstance(in_params, dict):
            state.assignment.update(in_params)
            for key, value in in_params.items():
                if self._value_is_pinned(value, state):
                    state.pinned_names.add(key)
                else:
                    state.pinned_names.discard(key)

        outcomes = self._dispatch(group_name, index, line, step_name,
                                  raw_step, state, call_depth, jump_depth)
        self._restore_in_params(outcomes, snapshot, pinned_snapshot,
                                in_params)
        return outcomes

    def _dispatch(self, group_name, index, line, step_name, raw_step, state,
                  call_depth, jump_depth):
        decision = self._guard_decision(group_name, index, line, raw_step,
                                        state)
        if decision is None:
            # an unanalyzable guard already marked the region unknown
            return [state]

        guard_clauses, constant_off = decision
        if constant_off:
            # the step provably never runs on this path
            return [state]

        if step_name in (CONTROL_STEPS | STOP_STEPS) and guard_clauses:
            # a guarded control instruction or stop is a real branch: when it
            # runs it changes control flow, otherwise the group just continues.
            running = state.clone()
            running.clauses += guard_clauses
            if not self._is_feasible(running):
                return [state]
            skipping = state.clone()
            skipping.clauses += tuple(
                Clause(clause.predicate, not clause.expected)
                for clause in guard_clauses)
            outcomes = self._invoke(group_name, index, line, step_name,
                                    raw_step, running, call_depth,
                                    jump_depth)
            if self._is_feasible(skipping):
                outcomes.append(skipping)
            return outcomes

        if step_name in ASSIGNMENT_STEPS and guard_clauses:
            # a guarded assignment changes state on only one branch, so it
            # genuinely forks. Such fixed assignments are few, unlike the
            # many per-flag fileRead guards, so this stays linear in flags.
            running = state.clone()
            running.clauses += guard_clauses
            if not self._is_feasible(running):
                return [state]
            skipping = state.clone()
            skipping.clauses += tuple(
                Clause(clause.predicate, not clause.expected)
                for clause in guard_clauses)
            outcomes = self._invoke(group_name, index, line, step_name,
                                    raw_step, running, call_depth,
                                    jump_depth)
            if self._is_feasible(skipping):
                outcomes.append(skipping)
            return outcomes

        # leaf step: the guard scopes only this step's effects (notably the
        # condition on a fileRead), so no global path fork is created.
        state.pending_guard = guard_clauses
        outcomes = self._invoke(group_name, index, line, step_name,
                                raw_step, state, call_depth, jump_depth)
        for produced in outcomes:
            produced.pending_guard = ()
        return outcomes
    # endregion

    # region guards
    def _guard_decision(self, group_name, index, line, raw_step, state):
        """Resolve a step's run/skip decorators without forking leaf paths.

        Returns (guard_clauses, constant_off):
          - guard_clauses: run-true clauses to attach while the step executes
          - constant_off: True when the step provably never runs
        Returns None when an expression cannot be analyzed; the region is
        then recorded as unknown and the path blocked.
        """
        run_raw = raw_step.get('run', True)
        skip_raw = raw_step.get('skip', False)
        try:
            run_predicate = make_predicate(run_raw)
            skip_predicate = make_predicate(skip_raw)
        except UnanalyzableExpression as err:
            state.blocked = True
            self._record_unknown(
                state, group_name, index, line,
                step_name=raw_step.get('name', '?'),
                reason=f'undecidable run condition: {err}',
                affected_keys=())
            return None

        run_names = run_predicate.names()
        skip_names = skip_predicate.names()
        if not run_names and not skip_names:
            run_result = run_predicate.evaluate(state.assignment)
            skip_result = skip_predicate.evaluate(state.assignment)
            return (), not bool(run_result and not skip_result)

        guard_clauses = []
        if run_names:
            guard_clauses.append(Clause(run_predicate, True))
        elif run_predicate.evaluate(state.assignment) is FALSE:
            return (), True

        if skip_names:
            guard_clauses.append(Clause(skip_predicate, False))
        elif skip_predicate.evaluate(state.assignment) is TRUE:
            return (), True

        probe = state.clone()
        probe.clauses += tuple(guard_clauses)
        if not self._is_feasible(probe):
            # the run-true branch is impossible, so the step never runs
            return (), True
        return tuple(guard_clauses), False
    # endregion

    def _invoke(self, group_name, index, line, step_name, raw_step, state,
                call_depth, jump_depth):
        if step_name == SWITCH_STEP:
            return self._do_switch(group_name, index, line, state,
                                   call_depth, jump_depth)
        if step_name == CALL_STEP:
            return self._do_call(state, call_depth, jump_depth, line,
                                 group_name, index)
        if step_name == JUMP_STEP:
            return self._do_jump(state, jump_depth, line, group_name, index)
        if step_name == FILE_READ_STEP:
            self._record_read(group_name, index, line, state)
            return [state]
        if step_name in ASSIGNMENT_STEPS:
            self._do_assignment(step_name, state)
            return [state]
        if step_name in NEUTRAL_STEPS:
            return [state]
        if step_name in STOP_STEPS:
            if step_name == 'pypyr.steps.stopstepgroup':
                # ends only this frame; a calling group still resumes
                state.frame_exit = ('stopgroup',)
            else:
                # stop / stoppipeline end the whole run
                state.halted = True
            return [state]

        # any other step is custom/unknown: the preview must not execute it.
        affected = tuple(raw_step.get('in', {}).keys()) \
            if isinstance(raw_step.get('in'), dict) else ()
        self._record_unknown(state, group_name, index, line,
                             step_name=step_name,
                             reason='custom or unsupported step; not executed '
                                    'during preview',
                             affected_keys=affected)
        state.blocked = True
        return [state]

    # region control of flow
    def _do_switch(self, group_name, index, line, state,
                   call_depth, jump_depth):
        switch_config = state.assignment.get('switch')
        if not isinstance(switch_config, list) or not switch_config:
            return [state]

        last_index = len(switch_config) - 1
        outcomes = []
        # a case is reachable only when every earlier case is False
        prior_false_clauses = ()
        for case_index, case in enumerate(switch_config):
            if not isinstance(case, dict):
                continue
            is_default = (case_index == last_index
                          and case.get('default') is not None)
            if is_default:
                fork = state.clone()
                fork.clauses = fork.clauses + prior_false_clauses
                if self._is_feasible(fork):
                    self._call_targets(case.get('default'), fork,
                                       call_depth, jump_depth, outcomes)
                continue

            raw_expression = case.get('case')
            raw_call = case.get('call')
            if raw_expression is None or not raw_call:
                continue
            try:
                predicate = make_predicate(raw_expression)
            except UnanalyzableExpression:
                # cannot prove this case; leave it out rather than guess
                continue

            true_fork = state.clone()
            true_fork.clauses = (true_fork.clauses + prior_false_clauses
                                 + (Clause(predicate, True),))
            if self._is_feasible(true_fork):
                self._call_targets(raw_call, true_fork,
                                   call_depth, jump_depth, outcomes)

            prior_false_clauses = prior_false_clauses + (
                Clause(predicate, False),)

        # no case matched and no default: switch simply continues
        no_match = state.clone()
        no_match.clauses = no_match.clauses + prior_false_clauses
        if self._is_feasible(no_match):
            outcomes.append(no_match)
        return outcomes

    def _do_call(self, state, call_depth, jump_depth, line,
                 group_name, index):
        resolved = self._expand_target(state.assignment.get('call'), state)
        if resolved is None:
            self._record_unknown(state, group_name, index, line,
                                 step_name=CALL_STEP,
                                 reason='call target could not be resolved',
                                 affected_keys=())
            state.blocked = True
            return [state]

        outcomes = []
        for fork, instruction in resolved:
            groups, success = instruction
            outcomes.extend(
                self._run_instruction(groups, success, fork,
                                      call_depth + 1, jump_depth))
        return outcomes

    def _do_jump(self, state, jump_depth, line, group_name, index):
        resolved = self._expand_target(state.assignment.get('jump'), state)
        if resolved is None:
            self._record_unknown(state, group_name, index, line,
                                 step_name=JUMP_STEP,
                                 reason='jump target could not be resolved',
                                 affected_keys=())
            state.blocked = True
            return [state]

        # never returns to the current frame; the frame loop executes the
        # jump chain after abandoning the remaining steps of this group.
        for fork, instruction in resolved:
            groups, success = instruction
            fork.frame_exit = ('jump', groups, success)
        return [fork for fork, _ in resolved]

    def _expand_target(self, raw_config, state):
        """Resolve a call/jump config, forking over domain-backed tokens.

        Returns a list of (forked_state, (groups, success)) tuples, one per
        viable domain combination, or None when a token has no domain. A
        config with no unknown tokens resolves on the current state.
        """
        formatted, unresolved = self._format_value(raw_config, state)
        if not unresolved:
            instruction = self._resolve_instruction(formatted)
            return [(state, instruction)] if instruction else None

        forks = [state]
        for token in dict.fromkeys(unresolved):
            options = self.domains.get(token)
            if not options:
                return None
            expanded = []
            for current in forks:
                for option in options:
                    fork = current.clone()
                    fork.assignment[token] = option
                    # a dispatcher choice is an input condition, not a value
                    # pinned by known inputs, so it stays out of pinned_names.
                    fork.clauses += (
                        Clause(make_predicate(PyString(
                            f'{token} == {option!r}')), True),)
                    expanded.append(fork)
            forks = expanded

        results = []
        for fork in forks:
            formatted, still_unresolved = self._format_value(raw_config, fork)
            if still_unresolved:
                continue
            instruction = self._resolve_instruction(formatted)
            if instruction is not None:
                results.append((fork, instruction))
        return results or None

    def _call_targets(self, raw_call, state, call_depth, jump_depth, sink):
        formatted = self._format_value(raw_call, state)[0]
        instruction = self._resolve_instruction(formatted)
        if instruction is None:
            state.blocked = True
            sink.append(state)
            return
        groups, success = instruction
        sink.extend(self._run_instruction(groups, success, state,
                                          call_depth + 1, jump_depth))

    def _run_instruction(self, groups, success, state,
                         call_depth, jump_depth):
        """Run groups then the optional success group, returning to caller."""
        outcomes = [state]
        chain = list(groups)
        if success:
            chain.append(success)
        for target in chain:
            next_outcomes = []
            for current in outcomes:
                if current.blocked or current.halted:
                    next_outcomes.append(current)
                    continue
                # child frames consume their own jump/stop signals, so any
                # state returned here resumes in the calling frame.
                for returned in self._explore_group(
                        target, current, call_depth, jump_depth):
                    returned.frame_exit = None
                    next_outcomes.append(returned)
            outcomes = next_outcomes
        return outcomes

    def _resolve_instruction(self, config):
        """Normalize a call/jump/switch config to (groups, success_group).

        Returns None when the target cannot be determined statically.
        Failure groups are ignored: a static run does not raise the errors
        that would trigger them.
        """
        if config is None:
            return None
        if isinstance(config, str):
            return [config], None
        if isinstance(config, list):
            return [str(item) for item in config], None
        if isinstance(config, dict):
            groups = config.get('groups')
            if isinstance(groups, str):
                groups = [groups]
            if not isinstance(groups, list) or not groups:
                return None
            success = config.get('success')
            return [str(item) for item in groups], success
        return None
    # endregion

    # region assignments and reads
    def _do_assignment(self, step_name, state):
        config_key = ASSIGNMENT_STEPS[step_name]
        config = state.assignment.get(config_key)
        if not isinstance(config, dict):
            return

        for raw_key, raw_value in config.items():
            if step_name == 'pypyr.steps.contextcopy':
                # contextCopy uses the raw value as the source context key
                if raw_value in state.assignment:
                    state.assignment[raw_key] = state.assignment[raw_value]
                    if raw_value in state.pinned_names:
                        state.pinned_names.add(raw_key)
                    else:
                        state.pinned_names.discard(raw_key)
                else:
                    state.assignment.pop(raw_key, None)
                    state.pinned_names.discard(raw_key)
                continue

            if step_name == 'pypyr.steps.default' and raw_key in \
                    state.assignment:
                continue

            if getattr(raw_value, 'yaml_tag', None) == '!py':
                self._assign_py_value(raw_key, raw_value, state)
                continue

            value, _unresolved = self._format_value(raw_value, state)
            state.assignment[raw_key] = value
            if self._value_is_pinned(raw_value, state):
                # a fixed assignment derived only from known inputs pins it
                state.pinned_names.add(raw_key)
            else:
                state.pinned_names.discard(raw_key)

    def _assign_py_value(self, raw_key, raw_value, state):
        """Resolve an assignment whose right-hand side is a whitelisted !py."""
        try:
            predicate = SafePredicate(str(raw_value))
        except UnanalyzableExpression:
            state.assignment.pop(raw_key, None)
            state.pinned_names.discard(raw_key)
            return

        value = predicate.evaluate(state.assignment)
        if value is UNKNOWN:
            # depends on a free input: the key has no determinate value yet
            state.assignment.pop(raw_key, None)
            state.pinned_names.discard(raw_key)
            return

        state.assignment[raw_key] = value
        if all(name in state.pinned_names for name in predicate.names()):
            state.pinned_names.add(raw_key)
        else:
            state.pinned_names.discard(raw_key)

    def _value_is_pinned(self, value, state):
        """True when value resolves solely from pinned (known) context.

        Constants are pinned; a string is pinned only when every substitution
        field names a pinned context key; collections are pinned when all
        their parts are.
        """
        tag = getattr(value, 'yaml_tag', None)
        if tag == '!sic':
            # literal text, no substitution
            return True
        if tag == '!py':
            try:
                referenced = SafePredicate(str(value)).names()
            except UnanalyzableExpression:
                # an unanalyzable assignment cannot be trusted as pinned
                return False
            return all(name in state.pinned_names for name in referenced)
        if isinstance(value, str):
            fields = [field for _, field, _, _ in Formatter().parse(value)
                      if field is not None]
            return all(field in state.pinned_names for field in fields)
        if isinstance(value, dict):
            return all(self._value_is_pinned(item, state)
                       and self._value_is_pinned(key, state)
                       for key, item in value.items())
        if isinstance(value, (list, tuple, set)):
            return all(self._value_is_pinned(item, state) for item in value)
        # non-formattable scalars are constants
        return True

    def _record_read(self, group_name, index, line, state):
        config = state.assignment.get('fileRead')
        if not isinstance(config, dict):
            return
        raw_path = config.get('path')
        if raw_path is None:
            return

        formatted, unresolved = self._format_value(raw_path, state)
        resolved = self._resolve_path(str(formatted))
        # path-level clauses plus this step's own run/skip guard
        effective_clauses = state.clauses + state.pending_guard
        condition = condition_text(effective_clauses)

        clause_names = set()
        for clause in effective_clauses:
            clause_names.update(clause.names())

        solved = solve(effective_clauses, self.domains, state.assignment,
                       self.constraints) if effective_clauses else dict(
                           state.assignment)
        # keep only genuine external inputs, never step-local config keys.
        # condition names are external inputs even when their domain list is
        # still outstanding, so they are admitted too.
        witness = {name: value for name, value in (solved or {}).items()
                   if name in self._input_names or name in clause_names}
        self._complete_with_constraints(witness)

        # a condition is free exactly when it references something not pinned
        # to a known input (a dispatcher choice or an unassigned variable).
        free_variables = tuple(sorted(
            clause_names - state.pinned_names))

        record = ReadRecord(
            path=resolved,
            group=group_name,
            step_index=index,
            line=line,
            condition=condition,
            witness=witness,
            unresolved_tokens=tuple(unresolved),
            free_variables=free_variables)

        key = (record.path, record.condition, record.group,
               record.step_index)
        if key not in self._seen_records:
            self._seen_records.add(key)
            self._records.append(record)
            state.reads.append(record)

    def _resolve_path(self, formatted_path):
        candidate = Path(formatted_path)
        if candidate.is_absolute():
            return str(candidate.resolve(strict=False))
        return str(self.pipeline_dir.joinpath(candidate)
                   .resolve(strict=False))
    # endregion

    # region formatting helpers
    def _format_value(self, value, state):
        """Substitute context tokens, leaving unknown tokens untouched.

        Returns (formatted_value, unresolved_token_names).
        """
        unresolved = []

        def render(node):
            if getattr(node, 'yaml_tag', None) == '!sic':
                return str(node)
            if isinstance(node, str):
                return self._format_string(node, state.assignment,
                                           unresolved)
            if isinstance(node, dict):
                return {render(key): render(item)
                        for key, item in node.items()}
            if isinstance(node, list):
                return [render(item) for item in node]
            if isinstance(node, tuple):
                return tuple(render(item) for item in node)
            return node

        return render(value), unresolved

    @staticmethod
    def _format_string(template, assignment, unresolved):
        parts = list(Formatter().parse(template))
        if len(parts) == 1 and parts[0][1] is not None and \
                parts[0][0] == '' and parts[0][2] == '':
            token = parts[0][1]
            if token in assignment:
                return assignment[token]
            unresolved.append(token)
            return template

        output = []
        for literal, field_name, _, _ in parts:
            output.append(literal)
            if field_name is None:
                continue
            if field_name in assignment:
                output.append(str(assignment[field_name]))
            else:
                unresolved.append(field_name)
                output.append('{' + field_name + '}')
        return ''.join(output)
    # endregion

    # region bookkeeping
    def _is_feasible(self, state):
        if not state.clauses:
            return True
        return solve(state.clauses, self.domains, state.assignment,
                     self.constraints) is not None

    def _complete_with_constraints(self, witness):
        """Fill related flags so the witness satisfies together/mutex.

        Only names with dispatcher domains are assigned, and existing values
        are never changed. This yields a complete, runnable configuration for
        the flags the relationships mention.
        """
        for left, right in self.constraints.get('together', ()):
            self._align_together(witness, left, right)
        for left, right in self.constraints.get('mutex', ()):
            self._align_mutex(witness, left, right)

    def _align_together(self, witness, left, right):
        if left in witness and right not in witness:
            witness[right] = witness[left]
        elif right in witness and left not in witness:
            witness[left] = witness[right]
        elif left not in witness and right not in witness:
            candidate = self._first_option(left)
            if candidate is not None:
                witness[left] = candidate
                witness[right] = candidate

    def _align_mutex(self, witness, left, right):
        if left in witness and right not in witness:
            witness[right] = self._option_opposing(left, witness[left])
        elif right in witness and left not in witness:
            witness[left] = self._option_opposing(right, witness[right])
        elif left not in witness and right not in witness:
            candidate = self._first_option(left)
            if candidate is not None:
                witness[left] = candidate
                witness[right] = self._option_opposing(left, candidate)

    def _first_option(self, name):
        options = self.domains.get(name)
        return options[0] if options else None

    def _option_opposing(self, name, truthy_value):
        options = self.domains.get(name)
        if not options:
            return not bool(truthy_value)
        target_truth = not bool(truthy_value)
        for option in options:
            if bool(option) == target_truth:
                return option
        return options[0]

    def _record_unknown(self, state, group_name, index, line,
                        step_name, reason, affected_keys):
        key = (group_name, index, step_name)
        if key in self._seen_regions:
            return
        self._seen_regions.add(key)
        self._unknown_regions.append(UnknownRegion(
            group=group_name,
            step_index=index,
            line=line,
            step_name=step_name,
            reason=reason,
            affected_keys=tuple(affected_keys),
            reads_before=tuple(record.path for record in state.reads)))

    def _build_result(self):
        unconditional_paths = set()
        unconditional = []
        conditional = []
        for record in self._records:
            if record.free_variables:
                conditional.append(record)
            else:
                # forced by the known inputs; keep one entry per resolved path
                if record.path not in unconditional_paths:
                    unconditional_paths.add(record.path)
                    unconditional.append(record)
        return PreviewResult(unconditional=unconditional,
                             conditional=conditional,
                             unknown_regions=self._unknown_regions)

    @staticmethod
    def _line_of(step):
        line_col = getattr(step, 'lc', None)
        return line_col.line + 1 if line_col is not None else None

    @staticmethod
    def _restore_in_params(outcomes, snapshot, pinned_snapshot, in_params):
        """Remove the step's ``in`` keys, mirroring the real Step decorator.

        Keys the ``in`` block introduced are popped and pre-existing keys are
        put back to their snapshot values; writes an assignment step made to
        other keys stay in place on each fork.
        """
        if not isinstance(in_params, dict):
            return
        affected = set(in_params)
        for outcome in outcomes:
            for key in affected:
                if key in snapshot:
                    outcome.assignment[key] = snapshot[key]
                    if key in pinned_snapshot:
                        outcome.pinned_names.add(key)
                    else:
                        outcome.pinned_names.discard(key)
                else:
                    outcome.assignment.pop(key, None)
                    # a key created solely by this in block leaves with it
                    outcome.pinned_names.discard(key)
    # endregion
