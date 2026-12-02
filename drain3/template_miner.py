# SPDX-License-Identifier: MIT

import base64
import json
import logging
import os
import re
import time
import zlib
from typing import Any, Dict, List, Optional, Mapping, MutableMapping, NamedTuple, Sequence, Tuple, Union

import jsonpickle  # type: ignore[import]
from cachetools import LRUCache, cachedmethod

from drain3.drain import Drain, DrainBase, LogCluster, Node
from drain3.masking import LogMasker
from drain3.persistence_handler import PersistenceHandler
from drain3.rejection import (
    RejectionSheet,
    TrainingReport,
    coerce_rejection_sheet,
    extract_audit_cluster_specs,
)
from drain3.simple_profiler import SimpleProfiler, NullProfiler, Profiler
from drain3.template_miner_config import TemplateMinerConfig


logger = logging.getLogger(__name__)

config_filename = 'drain3.ini'

ExtractedParameter = NamedTuple("ExtractedParameter", [("value", str), ("mask_name", str)])


class TemplateMiner:

    def __init__(self,
                 persistence_handler: Optional[PersistenceHandler] = None,
                 config: Optional[TemplateMinerConfig] = None,
                 rejection_sheet: Optional[Union[RejectionSheet, Mapping[str, Any], str]] = None,
                 audit_sheet: Optional[Union[RejectionSheet, Mapping[str, Any], str]] = None):
        """
        Wrapper for Drain with persistence and masking support
        :param persistence_handler: The type of persistence to use. When None, no persistence is applied.
        :param config: Configuration object. When none, configuration is loaded from default .ini file (if exist)
        :param rejection_sheet: optional audit sheet mapping designated cluster ids to verified
            rejection original messages (raw strings). Accepts a ``RejectionSheet``, a plain
            ``{cluster_id: [messages]}`` mapping, a rich audit-sheet mapping, a JSON string or a
            path to a JSON file. Rejection examples are constraints only.
        :param audit_sheet: optional rich audit sheet that additionally describes the ready-made
            published groups (``cluster_id``/``template``/``size``); their state is installed into
            the miner and their rejection lists are registered.
        """
        logger.info("Starting Drain3 template miner")

        if config is None:
            logger.info(f"Loading configuration from {config_filename}")
            config = TemplateMinerConfig()
            config.load(config_filename)

        self.config = config

        self.profiler: Profiler = NullProfiler()

        if self.config.profiling_enabled:
            self.profiler = SimpleProfiler()

        self.persistence_handler = persistence_handler

        param_str = f"{self.config.mask_prefix}*{self.config.mask_suffix}"

        # Follow the configuration in the configuration file to instantiate Drain
        # target_obj will be "Drain" if the engine argument is not specified.
        target_obj = self.config.engine
        if target_obj not in ["Drain", "JaccardDrain"]:
            raise ValueError(f"Invalid matched_pattern: {target_obj}, must be either 'Drain' or 'JaccardDrain'")

        self.drain: DrainBase = globals()[target_obj](
            sim_th=self.config.drain_sim_th,
            depth=self.config.drain_depth,
            max_children=self.config.drain_max_children,
            max_clusters=self.config.drain_max_clusters,
            extra_delimiters=self.config.drain_extra_delimiters,
            profiler=self.profiler,
            param_str=param_str,
            parametrize_numeric_tokens=self.config.parametrize_numeric_tokens
        )

        self.masker = LogMasker(self.config.masking_instructions, self.config.mask_prefix, self.config.mask_suffix)
        self.parameter_extraction_cache: MutableMapping[Tuple[str, bool], str] = \
            LRUCache(self.config.parameter_extraction_cache_capacity)
        self.last_save_time = time.time()

        if persistence_handler is not None:
            self.load_state()

        # Rejection checks normalize raw counter-examples with the very same
        # configured masking instructions and extra delimiters as training rows.
        self._rejection_tokenizer = self._tokenize_rejection_raw

        if audit_sheet is not None:
            self.load_audit_sheet(audit_sheet)
        elif getattr(self.config, "audit_sheet", None) is not None:
            self.load_audit_sheet(self.config.audit_sheet)
        if rejection_sheet is not None:
            self.load_rejection_sheet(rejection_sheet)
        elif getattr(self.config, "rejection_sheet", None) is not None:
            self.load_rejection_sheet(self.config.rejection_sheet)
        elif getattr(self.config, "rejection_examples", None) is not None:
            self.load_rejection_sheet(self.config.rejection_examples)

    def _tokenize_rejection_raw(self, raw_message: str) -> Sequence[str]:
        masked_content = self.masker.mask(raw_message)
        return self.drain.get_content_as_tokens(masked_content)

    @property
    def rejection_examples(self) -> MutableMapping[int, List[str]]:
        """Raw verified rejection originals keyed by designated cluster id."""
        return self.drain.rejection_examples

    @rejection_examples.setter
    def rejection_examples(self, value: Optional[Mapping[Any, Sequence[str]]]) -> None:
        self.drain.rejection_examples = {
            int(cluster_id): [str(example) for example in examples]
            for cluster_id, examples in (value or {}).items()
        }

    def add_rejection_examples(self, cluster_id: int, examples: Sequence[str]) -> None:
        """Attach verified rejection counter-examples to a designated cluster.

        The examples are raw log originals. They are only used as a hard
        constraint on template widening; they are never trained on and never
        change the cluster size or any count.
        """
        bucket = self.drain.rejection_examples.setdefault(int(cluster_id), [])
        for example in examples:
            text = str(example)
            if text not in bucket:
                bucket.append(text)

    # Descriptive aliases for the audit-sheet registration API.
    def register_rejection_examples(self, cluster_id: int, examples: Sequence[str]) -> None:
        self.add_rejection_examples(cluster_id, examples)

    def add_rejection_rules(self, cluster_id: int, examples: Sequence[str]) -> None:
        self.add_rejection_examples(cluster_id, examples)

    def add_rejected_examples(self, cluster_id: int, examples: Sequence[str]) -> None:
        self.add_rejection_examples(cluster_id, examples)

    def add_rejection_list(self, cluster_id: int, examples: Sequence[str]) -> None:
        self.add_rejection_examples(cluster_id, examples)

    def attach_rejection_examples(self, cluster_id: int, examples: Sequence[str]) -> None:
        self.add_rejection_examples(cluster_id, examples)

    def set_rejection_examples(self, cluster_id: int, examples: Sequence[str]) -> None:
        """Replace the rejection evidence for one cluster (audit sheet edit)."""
        self.drain.rejection_examples[int(cluster_id)] = [str(example) for example in examples]

    def get_rejection_examples(self, cluster_id: int) -> Tuple[str, ...]:
        """Return the registered raw rejection originals for a cluster."""
        return tuple(self.drain.rejection_examples.get(int(cluster_id), ()))

    def load_rejections(self, sheet: Union[RejectionSheet, Mapping[str, Any], str]) -> RejectionSheet:
        """Alias for :meth:`load_rejection_sheet`."""
        return self.load_rejection_sheet(sheet)

    def load_audit_state(self, sheet: Union[RejectionSheet, Mapping[str, Any], str]) -> RejectionSheet:
        """Alias for :meth:`load_audit_sheet`."""
        return self.load_audit_sheet(sheet)

    def load_rejection_sheet(self,
                             sheet: Union[RejectionSheet, Mapping[str, Any], str]) -> RejectionSheet:
        """Load a rejection audit sheet onto already-existing clusters.

        See :class:`drain3.rejection.RejectionSheet` for accepted formats.
        """
        parsed = coerce_rejection_sheet(sheet)
        for cluster_id, examples in parsed.mapping().items():
            self.add_rejection_examples(cluster_id, examples)
        logger.info(f"Loaded rejection audit sheet with {len(parsed)} counter-examples "
                    f"for cluster(s) {parsed.cluster_ids()}")
        return parsed

    def load_audit_sheet(self,
                         sheet: Union[RejectionSheet, Mapping[str, Any], str],
                         install_state: bool = True) -> RejectionSheet:
        """Load the ready-made state described by an audit sheet.

        A rich audit sheet contains a ``clusters`` list with entries such as::

            {"cluster_id": 1, "template": "thermo east stable 0", "size": 1,
             "rejection_examples": ["thermo east broken 0"]}

        When ``install_state`` is True (default), every entry carrying a
        ``template`` is installed as the published cluster state (cluster
        record, prefix-tree leaf and counter) before its rejection list is
        registered. Plain rejection mappings / :class:`RejectionSheet` inputs
        only register evidence against clusters that already exist.
        """
        payload = sheet
        if isinstance(sheet, str):
            if os.path.isfile(sheet):
                with open(sheet, "r", encoding="utf-8") as handle:
                    payload = json.load(handle)
            else:
                payload = json.loads(sheet)

        specs = extract_audit_cluster_specs(payload)
        if install_state and specs:
            for spec in specs:
                has_template = spec.get("template") is not None or spec.get("template_mined") is not None
                if has_template:
                    self._install_audit_cluster_spec(spec)
                # Specs without a template only carry rejection evidence and
                # are registered below against the clusters already in state.

        parsed = coerce_rejection_sheet(payload)
        for cluster_id, examples in parsed.mapping().items():
            self.add_rejection_examples(cluster_id, examples)

        logger.info(f"Loaded audit sheet: {len(specs)} ready cluster spec(s), "
                    f"{len(parsed)} rejection counter-example(s)")
        return parsed

    def _install_audit_cluster_spec(self, spec: Mapping[str, Any]) -> LogCluster:
        cluster_id = int(spec.get("cluster_id", spec.get("id")))
        template_text = spec.get("template", spec.get("template_mined"))
        if template_text is None:
            existing = self.drain.id_to_cluster.get(cluster_id)
            if existing is not None:
                return existing
            raise ValueError(f"Audit cluster spec {cluster_id} has no template and no existing cluster")

        template_tokens = list(self.drain.get_content_as_tokens(str(template_text)))
        cluster = LogCluster(template_tokens, cluster_id)

        size_value = spec.get("size", spec.get("count", spec.get("heat", spec.get("messages"))))
        if size_value is not None:
            cluster.size = int(size_value)

        self.drain.id_to_cluster[cluster_id] = cluster
        self.drain.clusters_counter = max(self.drain.clusters_counter, cluster_id)
        self._remove_cluster_from_tree(self.drain.root_node, cluster_id)
        self.drain.add_seq_to_prefix_tree(self.drain.root_node, cluster)
        return cluster

    @staticmethod
    def _remove_cluster_from_tree(root_node: Node, cluster_id: int) -> None:
        def walk(node: Node) -> None:
            if cluster_id in node.cluster_ids:
                node.cluster_ids = [cid for cid in node.cluster_ids if cid != cluster_id]
            for child in node.key_to_child_node.values():
                walk(child)

        walk(root_node)

    def audit_rejection_sheet(self) -> List[Dict[str, Any]]:
        """Audit the registered evidence against the current published templates.

        For every cluster carrying rejection examples, report whether the
        current template already covers any verified rejection original.
        ``compliant`` is True when no registered counter-example is covered.
        """
        rows: List[Dict[str, Any]] = []
        for cluster_id, examples in self.drain.rejection_examples.items():
            cluster = self.drain.id_to_cluster.get(cluster_id)
            covered: List[str] = []
            if cluster is not None:
                for raw_example in examples:
                    rejection_tokens = self._tokenize_rejection_raw(raw_example)
                    if self.drain.template_covers(cluster.log_template_tokens, rejection_tokens):
                        covered.append(raw_example)
            rows.append({
                "cluster_id": cluster_id,
                "template": cluster.get_template() if cluster is not None else None,
                "cluster_size": cluster.size if cluster is not None else None,
                "rejection_examples": list(examples),
                "covered_by_current_template": covered,
                "compliant": cluster is not None and not covered,
            })
        return rows

    def check_rejection(self, cluster_id: int, log_message: str) -> Dict[str, Any]:
        """Check one raw message against a cluster's registered rejection evidence."""
        registered = log_message in self.get_rejection_examples(cluster_id)
        cluster = self.drain.id_to_cluster.get(int(cluster_id))
        covered = False
        if cluster is not None:
            message_tokens = self._tokenize_rejection_raw(log_message)
            covered = self.drain.template_covers(cluster.log_template_tokens, message_tokens)
        return {
            "cluster_id": int(cluster_id),
            "message": log_message,
            "registered_rejection_example": registered,
            "covered_by_template": covered,
        }

    def load_state(self) -> None:
        logger.info("Checking for saved state")

        assert self.persistence_handler is not None

        state = self.persistence_handler.load_state()
        if state is None:
            logger.info("Saved state not found")
            return

        if self.config.snapshot_compress_state:
            state = zlib.decompress(base64.b64decode(state))

        loaded_drain: Drain = jsonpickle.loads(state, keys=True)

        # json-pickle encoded keys as string by default, so we have to convert those back to int
        # this is only relevant for backwards compatibility when loading a snapshot of drain <= v0.9.1
        # which did not use json-pickle's keys=true
        if len(loaded_drain.id_to_cluster) > 0 and isinstance(next(iter(loaded_drain.id_to_cluster.keys())), str):
            loaded_drain.id_to_cluster = {int(k): v for k, v in list(loaded_drain.id_to_cluster.items())}
            if self.config.drain_max_clusters:
                cache: MutableMapping[int, Optional[LogCluster]] = LRUCache(maxsize=self.config.drain_max_clusters)
                cache.update(loaded_drain.id_to_cluster)
                loaded_drain.id_to_cluster = cache

        self.drain.id_to_cluster = loaded_drain.id_to_cluster
        self.drain.clusters_counter = loaded_drain.clusters_counter
        self.drain.root_node = loaded_drain.root_node

        # Restore the verified rejection audit sheet carried by the snapshot
        # (older snapshots without the attribute simply yield an empty sheet).
        loaded_rejections = getattr(loaded_drain, "rejection_examples", {}) or {}
        self.drain.rejection_examples = {
            int(cluster_id): [str(example) for example in examples]
            for cluster_id, examples in loaded_rejections.items()
        }

        logger.info(f"Restored {len(loaded_drain.clusters)} clusters "
                    f"built from {loaded_drain.get_total_cluster_size()} messages")

    def save_state(self, snapshot_reason: str) -> None:
        assert self.persistence_handler is not None

        state = jsonpickle.dumps(self.drain, keys=True).encode('utf-8')
        if self.config.snapshot_compress_state:
            state = base64.b64encode(zlib.compress(state))

        logger.info(f"Saving state of {len(self.drain.clusters)} clusters "
                    f"with {self.drain.get_total_cluster_size()} messages, {len(state)} bytes, "
                    f"reason: {snapshot_reason}")
        self.persistence_handler.save_state(state)

    def get_snapshot_reason(self, change_type: str, cluster_id: int) -> Optional[str]:
        if change_type != "none":
            return f"{change_type} ({cluster_id})"

        diff_time_sec = time.time() - self.last_save_time
        if diff_time_sec >= self.config.snapshot_interval_minutes * 60:
            return "periodic"

        return None

    def add_log_message(self, log_message: str) -> Mapping[str, Any]:
        result, _report = self._train_log_message(log_message)
        return result

    def add_log_message_with_report(self, log_message: str) -> Tuple[Mapping[str, Any], TrainingReport]:
        """Train one row and return both the legacy result mapping and the
        structured per-candidate rejection-aware ``TrainingReport``."""
        return self._train_log_message(log_message)

    def train_log_message(self, log_message: str) -> Mapping[str, Any]:
        """Alias for :meth:`add_log_message` for callers using train terminology."""
        return self.add_log_message(log_message)

    def train_with_report(self, log_message: str) -> TrainingReport:
        """Train one row and return only the structured ``TrainingReport``."""
        _result, report = self._train_log_message(log_message)
        return report

    def _train_log_message(self, log_message: str) -> Tuple[Mapping[str, Any], TrainingReport]:
        self.profiler.start_section("total")

        self.profiler.start_section("mask")
        masked_content = self.masker.mask(log_message)
        self.profiler.end_section()

        self.profiler.start_section("drain")
        report = self.drain.add_log_message_detailed(
            masked_content, rejection_tokenizer=self._rejection_tokenizer)
        self.profiler.end_section("drain")

        cluster = report.cluster
        report_dict = report.to_dict()

        result: Dict[str, Any] = {
            "change_type": report.change_type,
            "cluster_id": report.cluster_id,
            "cluster_size": report.cluster_size,
            "template_mined": report.template_mined,
            "cluster_count": report.cluster_count,
            # Rejection-aware training report: every old candidate is classified
            # as not_similar / rejection_blocked / accepted (with learned flag).
            "candidates": report_dict["candidates"],
            "candidate_reports": report_dict["candidate_reports"],
            "candidate_summary": report_dict["candidate_summary"],
            "training_report": report_dict,
            "rejection_blocks": report_dict["rejection_blocks"],
            "blocking_rejection_examples": report_dict["blocking_rejection_examples"],
            "blocked_rejection_examples": report_dict["blocked_rejection_examples"],
            "rejected_examples": report_dict["blocking_rejection_examples"],
            "rejection_blocked": bool(report.blocked_candidate_ids),
            "blocked_by_rejection": bool(report.blocked_candidate_ids),
            "blocked_candidate_ids": report_dict["blocked_candidate_ids"],
            "rejection_guard_active": report.rejection_guard_active,
            "selected_cluster_id": report.selected_cluster_id,
        }

        if self.persistence_handler is not None:
            self.profiler.start_section("save_state")
            snapshot_reason = self.get_snapshot_reason(report.change_type, cluster.cluster_id)
            if snapshot_reason:
                self.save_state(snapshot_reason)
                self.last_save_time = time.time()
            self.profiler.end_section()

        self.profiler.end_section("total")
        self.profiler.report(self.config.profiling_report_sec)
        return result, report

    def match(self, log_message: str, full_search_strategy: str = "never") -> Optional[LogCluster]:
        """
        Mask log message and match against an already existing cluster.
        Match shall be perfect (sim_th=1.0).
        New cluster will not be created as a result of this call, nor any cluster modifications.

        :param log_message: log message to match
        :param full_search_strategy: when to perform full cluster search.
            (1) "never" is the fastest, will always perform a tree search [O(log(n)] but might produce
            false negatives (wrong mismatches) on some edge cases;
            (2) "fallback" will perform a linear search [O(n)] among all clusters with the same token count, but only in
            case tree search found no match.
            It should not have false negatives, however tree-search may find a non-optimal match with
            more wildcard parameters than necessary;
            (3) "always" is the slowest. It will select the best match among all known clusters, by always evaluating
            all clusters with the same token count, and selecting the cluster with perfect all token match and least
            count of wildcard matches.
        :return: Matched cluster or None if no match found.
        """

        masked_content = self.masker.mask(log_message)
        matched_cluster = self.drain.match(masked_content, full_search_strategy)
        return matched_cluster

    def get_parameter_list(self, log_template: str, log_message: str) -> Sequence[str]:
        """
        Extract parameters from a log message according to a provided template that was generated
        by calling `add_log_message()`.

        This function is deprecated. Please use extract_parameters instead.

        :param log_template: log template corresponding to the log message
        :param log_message: log message to extract parameters from
        :return: An ordered list of parameter values present in the log message.
        """

        extracted_parameters = self.extract_parameters(log_template, log_message, exact_matching=False)
        if not extracted_parameters:
            return []
        return [parameter.value for parameter in extracted_parameters]

    def extract_parameters(self,
                           log_template: str,
                           log_message: str,
                           exact_matching: bool = True) -> Optional[Sequence[ExtractedParameter]]:
        """
        Extract parameters from a log message according to a provided template that was generated
        by calling `add_log_message()`.

        For most accurate results, it is recommended that
        - Each `MaskingInstruction` has a unique `mask_with` value,
        - No `MaskingInstruction` has a `mask_with` value of `*`,
        - The regex-patterns of `MaskingInstruction` do not use unnamed back-references;
          instead use back-references to named groups e.g. `(?P=some-name)`.

        :param log_template: log template corresponding to the log message
        :param log_message: log message to extract parameters from
        :param exact_matching: whether to apply the correct masking-patterns to match parameters, or try to approximate;
            disabling exact_matching may be faster but may lead to situations in which parameters
            are wrongly identified.
        :return: A ordered list of ExtractedParameter for the log message
            or None if log_message does not correspond to log_template.
        """

        for delimiter in self.config.drain_extra_delimiters:
            log_message = re.sub(delimiter, " ", log_message)

        template_regex, param_group_name_to_mask_name = self._get_template_parameter_extraction_regex(
            log_template, exact_matching)

        # Parameters are represented by specific named groups inside template_regex.
        parameter_match = re.match(template_regex, log_message)

        # log template does not match template
        if not parameter_match:
            return None

        # create list of extracted parameters
        extracted_parameters = []
        for group_name, parameter in parameter_match.groupdict().items():
            if group_name in param_group_name_to_mask_name:
                mask_name = param_group_name_to_mask_name[group_name]
                extracted_parameter = ExtractedParameter(parameter, mask_name)
                extracted_parameters.append(extracted_parameter)

        return extracted_parameters

    @cachedmethod(lambda self: self.parameter_extraction_cache)
    def _get_template_parameter_extraction_regex(self,
                                                 log_template: str,
                                                 exact_matching: bool) -> Tuple[str, Mapping[str, str]]:
        param_group_name_to_mask_name = {}
        param_name_counter = [0]

        def get_next_param_name() -> str:
            param_group_name = f"p_{str(param_name_counter[0])}"
            param_name_counter[0] += 1
            return param_group_name

        # Create a named group with the respective patterns for the given mask-name.
        def create_capture_regex(_mask_name: str) -> str:
            allowed_patterns = []
            if exact_matching:
                # get all possible regex patterns from masking instructions that match this mask name
                masking_instructions = self.masker.instructions_by_mask_name(_mask_name)
                for mi in masking_instructions:
                    # MaskingInstruction may already contain named groups.
                    # We replace group names in those named groups, to avoid conflicts due to duplicate names.
                    if hasattr(mi, 'regex') and hasattr(mi, 'pattern'):
                        mi_groups = mi.regex.groupindex.keys()
                        pattern: str = mi.pattern
                    else:
                        # non regex masking instructions - support only non-exact matching
                        mi_groups = []
                        pattern = ".+?"

                    for group_name in mi_groups:
                        param_group_name = get_next_param_name()

                        def replace_captured_param_name(param_pattern: str) -> str:
                            _search_str = param_pattern.format(group_name)
                            _replace_str = param_pattern.format(param_group_name)
                            return pattern.replace(_search_str, _replace_str)

                        pattern = replace_captured_param_name("(?P={}")
                        pattern = replace_captured_param_name("(?P<{}>")

                    # support unnamed back-references in masks (simple cases only)
                    pattern = re.sub(r"\\(?!0)\d{1,2}", r"(?:.+?)", pattern)
                    allowed_patterns.append(pattern)

            if not exact_matching or _mask_name == "*":
                allowed_patterns.append(r".+?")

            # Give each capture group a unique name to avoid conflicts.
            param_group_name = get_next_param_name()
            param_group_name_to_mask_name[param_group_name] = _mask_name
            joined_patterns = "|".join(allowed_patterns)
            capture_regex = f"(?P<{param_group_name}>{joined_patterns})"
            return capture_regex

        # For every mask in the template, replace it with a named group of all
        # possible masking-patterns it could represent (in order).
        mask_names = set(self.masker.mask_names)

        # the Drain catch-all mask
        mask_names.add("*")

        escaped_prefix = re.escape(self.masker.mask_prefix)
        escaped_suffix = re.escape(self.masker.mask_suffix)
        template_regex = re.escape(log_template)

        # replace each mask name with a proper regex that captures it
        for mask_name in mask_names:
            search_str = escaped_prefix + re.escape(mask_name) + escaped_suffix
            while True:
                rep_str = create_capture_regex(mask_name)
                # Replace one-by-one to get a new param group name for each replacement.
                template_regex_new = template_regex.replace(search_str, rep_str, 1)
                # Break when all replaces for this mask are done.
                if template_regex_new == template_regex:
                    break
                template_regex = template_regex_new

        # match also messages with multiple spaces or other whitespace chars between tokens
        template_regex = re.sub(r"\\ ", r"\\s+", template_regex)
        template_regex = f"^{template_regex}$"
        return template_regex, param_group_name_to_mask_name
