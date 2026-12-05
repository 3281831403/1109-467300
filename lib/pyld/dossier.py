"""Compiled dossiers over named-graph JSON-LD archives.

A dossier merges several entry documents (``roots``) that describe the same
archive into one booklet. A shared entity is written out in full exactly once:
an expansion permit names the root, property path and named graph in which the
full description is allowed to live. Every other entry only keeps an ``@id``
reference to that unique full node.

Permits are themselves JSON-LD records kept in a dedicated approval named
graph. The compiler expands the archive with :func:`pyld.jsonld.expand`,
indexes every named graph separately, resolves each permit against the graph
and path it names, and only then anchors the full node. Root processing order
never decides an anchor: legality comes from the approval graph, so swapping
the requested roots does not move or drop the unique full description.
"""

from copy import deepcopy

from . import jsonld

VOCAB = 'https://example.test/museum#'
APPROVAL_GRAPH = 'https://example.test/graph/approval'

PERMIT_TYPE = VOCAB + 'ExpansionPermit'
PERMIT_ROOT = VOCAB + 'root'
PERMIT_ENTITY = VOCAB + 'entity'
PERMIT_PATH = VOCAB + 'path'
PERMIT_GRAPH = VOCAB + 'graph'

DOSSIER_ROOTS = VOCAB + 'dossierRoot'
DOSSIER_ANCHORS = VOCAB + 'anchor'
ANCHOR_GRAPH = VOCAB + 'anchorGraph'
ANCHOR_PATH = VOCAB + 'anchorPath'
ANCHOR_ROOT = VOCAB + 'anchorRoot'
ANCHOR_PERMIT = VOCAB + 'permit'

_KEYWORD_PROPERTIES = {'@id', '@type', '@index', '@reverse', '@included'}


class DossierError(ValueError):
    """Raised when a reachable entity has no usable expansion path.

    The booklet is never emitted in that case: an anchor-less booklet would
    silently turn a permitted full description into an unresolved reference.
    ``details`` keeps the originating root, the relation that reached the
    entity and every permit that was considered together with the reason it
    could not be resolved.
    """

    def __init__(self, message, details):
        super().__init__(message)
        self.details = details


def _first_value(node, property_):
    """Return the first scalar value of an expanded property, or None."""
    for item in node.get(property_, []):
        if '@value' in item:
            return item['@value']
        if '@id' in item:
            return item['@id']
    return None


def _path_values(node, property_):
    """Return a property path, accepting a single IRI or an expanded @list."""
    values = node.get(property_, [])
    if not values:
        return []
    first = values[0]
    if '@list' in first:
        return [
            item['@id'] if '@id' in item else item.get('@value')
            for item in first['@list']
        ]
    if '@id' in first:
        return [first['@id']]
    if '@value' in first:
        return [first['@value']]
    return []


def _iter_edges(node):
    """Yield ``(property, target_node)`` object edges of an expanded node."""
    for property_, values in node.items():
        if property_.startswith('@'):
            continue
        for item in values:
            if isinstance(item, dict) and '@value' not in item:
                yield property_, item


def _merge_nodes(first, second):
    """Merge two expanded nodes sharing an @id, without mutating inputs."""
    merged = dict(first)
    for key, values in second.items():
        if key == '@id':
            continue
        if key not in merged:
            merged[key] = deepcopy(values)
            continue
        combined = list(merged[key])
        for value in values:
            if value not in combined:
                combined.append(value)
        merged[key] = combined
    return merged


def _index_graph(graph_node):
    """Index every identified node contained in one named graph.

    Returns ``(index, members)``: ``index`` merges every node carrying an
    ``@id`` (top-level subjects and nested references alike), while
    ``members`` keeps only the ids of top-level ``@graph`` entries. A bare
    ``@id`` leaf inside another node's property is not a graph member, so
    permit IRI values never masquerade as subjects of the approval graph.
    """
    index = {}
    members = []

    def add(node, is_member):
        if not isinstance(node, dict):
            return
        node_id = node.get('@id')
        if node_id is not None:
            if node_id in index:
                index[node_id] = _merge_nodes(index[node_id], node)
            else:
                index[node_id] = node
            if is_member and node_id not in members:
                members.append(node_id)
        for _, target in _iter_edges(node):
            add(target, False)

    for node in graph_node.get('@graph', []):
        add(node, True)
    return index, members


class DossierCompiler:
    """Compile one dossier from an expanded named-graph archive."""

    def __init__(self, expanded, options=None):
        options = options or {}
        self.approval_graph = options.get('approvalGraph', APPROVAL_GRAPH)
        self.graphs = {}
        self.members = {}
        self._index_named_graphs(expanded)
        self.permits = self._read_permits()

    def _index_named_graphs(self, expanded):
        for entry in expanded:
            if '@graph' not in entry:
                continue
            graph_id = entry.get('@id', '@default')
            index, members = _index_graph(entry)
            self.graphs[graph_id] = index
            self.members[graph_id] = members

    def _read_permits(self):
        approval = self.graphs.get(self.approval_graph, {})
        permit_ids = self.members.get(self.approval_graph, ())
        permits = []
        for node_id in permit_ids:
            node = approval[node_id]
            if PERMIT_TYPE not in node.get('@type', []):
                continue
            permits.append({
                'id': node.get('@id'),
                'root': _first_value(node, PERMIT_ROOT),
                'entity': _first_value(node, PERMIT_ENTITY),
                'path': _path_values(node, PERMIT_PATH),
                'graph': _first_value(node, PERMIT_GRAPH),
            })
        return permits

    def _adjacency(self, graph_id):
        """Build ``{node_id: {property: [target_id]}}`` for one graph."""
        adjacency = {}
        for node_id, node in self.graphs.get(graph_id, {}).items():
            edges = {}
            for property_, target in _iter_edges(node):
                target_id = target.get('@id')
                if target_id is not None:
                    edges.setdefault(property_, []).append(target_id)
            adjacency[node_id] = edges
        return adjacency

    def _resolve_permit(self, permit):
        """Walk the permit path in its named graph; return the anchor node.

        A permit is only usable when its graph exists, its root is present and
        the approved property chain reaches the approved entity. The reached
        node is the only legal location of the full description.
        """
        graph_id = permit['graph']
        graph = self.graphs.get(graph_id)
        if graph is None:
            return None, 'named graph is not part of the archive'
        if permit['root'] not in graph:
            return None, 'root is not present in the named graph'
        adjacency = self._adjacency(graph_id)
        current = {permit['root']}
        for hop in permit['path']:
            next_nodes = set()
            for node_id in current:
                next_nodes.update(adjacency.get(node_id, {}).get(hop, []))
            current = next_nodes
            if not current:
                return None, f'path step {hop!r} cannot be resolved'
        if permit['entity'] not in current:
            return None, 'path does not reach the approved entity'
        if permit['entity'] not in graph:
            return None, 'entity is not present in the named graph'
        return graph[permit['entity']], None

    def _collect_relations(self, roots):
        """Return the physical edges reachable from the roots.

        A statement is identified by its named graph and
        ``(source, property, target)``; the same statement is never reported
        twice. ``roots`` records every entry root from which the statement is
        reachable, so provenance survives even when two roots meet at the same
        entity.
        """
        relations = {}
        for root in roots:
            seen = set()
            pending = [root]
            while pending:
                source = pending.pop()
                if source in seen:
                    continue
                seen.add(source)
                for graph_id, graph in self.graphs.items():
                    node = graph.get(source)
                    if node is None:
                        continue
                    for property_, target in _iter_edges(node):
                        target_id = target.get('@id')
                        if target_id is None:
                            continue
                        key = (graph_id, source, property_, target_id)
                        if key not in relations:
                            relations[key] = {
                                'graph': graph_id,
                                'source': source,
                                'property': property_,
                                'target': target_id,
                                'roots': set(),
                            }
                        relations[key]['roots'].add(root)
                        if target_id not in seen:
                            pending.append(target_id)
        return list(relations.values())

    def _member_graph_of(self, node_id):
        """Return a graph where the node is a top-level member, else any
        graph whose index contains it."""
        for graph_id, members in self.members.items():
            if node_id in members:
                return graph_id
        for graph_id, graph in self.graphs.items():
            if node_id in graph:
                return graph_id
        return None

    def _anchor_entities(self, roots, relations):
        """Choose one legal anchor per reachable non-root entity.

        Entities the approval graph never licenses for expansion stay
        reference-only: no permit means no full description may enter the
        booklet. An entity that does carry permits, where none can be resolved
        against an actual graph path, blocks compilation instead.
        """
        reachable = {r['target'] for r in relations}
        reachable -= set(roots)
        anchors = {}
        reference_only = set()
        blocked = []
        for entity in sorted(reachable):
            candidates = [p for p in self.permits if p['entity'] == entity]
            if not candidates:
                reference_only.add(entity)
                continue
            usable = []
            stuck = []
            for permit in candidates:
                _, reason = self._resolve_permit(permit)
                if reason is None:
                    usable.append(permit)
                else:
                    stuck.append({**permit, 'reason': reason})
            if not usable:
                edges = [
                    {
                        'graph': r['graph'],
                        'source': r['source'],
                        'property': r['property'],
                        'target': r['target'],
                        'roots': sorted(r['roots']),
                    }
                    for r in relations
                    if r['target'] == entity and r['roots']
                ]
                blocked.append({
                    'entity': entity,
                    'relations': edges,
                    'permits': stuck,
                })
                continue
            # Approval-graph document order decides, never root order.
            anchors[entity] = usable[0]
        if blocked:
            raise DossierError(
                'reachable entity has no usable expansion path',
                {'blocked': blocked},
            )
        return anchors, reference_only

    def _merge_relations(self, node_id, literal_source_graph,
                         include_literals=True):
        """Build the emitted node.

        Anchored nodes keep the literals of their anchor-graph instance and
        merge object relations from every graph instance of the same @id as
        @id-only references. Reference-only nodes drop every literal: without
        an expansion permit, description fields must not enter the booklet.
        """
        source = self.graphs[literal_source_graph][node_id]
        emitted = {'@id': node_id}
        if '@type' in source:
            emitted['@type'] = list(source['@type'])
        for property_, values in source.items():
            if property_ in _KEYWORD_PROPERTIES:
                continue
            rendered = []
            for item in values:
                if isinstance(item, dict) and '@value' in item:
                    if include_literals:
                        rendered.append(deepcopy(item))
                elif isinstance(item, dict) and '@id' in item:
                    rendered.append({'@id': item['@id']})
                elif isinstance(item, dict):
                    if include_literals:
                        rendered.append(deepcopy(item))
                elif include_literals:
                    rendered.append(item)
            if rendered:
                emitted[property_] = rendered
        seen_edges = {
            (prop, ref['@id'])
            for prop, values in emitted.items()
            if not prop.startswith('@')
            for ref in values
            if isinstance(ref, dict) and '@id' in ref
        }
        for graph_id, graph in self.graphs.items():
            if graph_id == literal_source_graph or node_id not in graph:
                continue
            for property_, target in _iter_edges(graph[node_id]):
                target_id = target.get('@id')
                if target_id is None or (property_, target_id) in seen_edges:
                    continue
                emitted.setdefault(property_, []).append({'@id': target_id})
                seen_edges.add((property_, target_id))
        return emitted

    def compile(self, roots):
        roots = list(dict.fromkeys(roots))
        relations = self._collect_relations(roots)
        anchors, reference_only = self._anchor_entities(roots, relations)

        graph = []
        for root in roots:
            anchor_graph = self._member_graph_of(root)
            if anchor_graph is None:
                raise DossierError(
                    'root is not present in any named graph',
                    {'root': root},
                )
            graph.append(self._merge_relations(root, anchor_graph))
        for entity, permit in anchors.items():
            graph.append(self._merge_relations(entity, permit['graph']))
        for entity in sorted(reference_only):
            source_graph = self._member_graph_of(entity)
            graph.append(
                self._merge_relations(
                    entity, source_graph, include_literals=False
                )
            )

        anchor_records = [
            {
                '@id': entity,
                ANCHOR_ROOT: [{'@id': permit['root']}],
                ANCHOR_GRAPH: [{'@id': permit['graph']}],
                ANCHOR_PATH: [{'@list': [{'@id': hop} for hop in permit['path']]}],
                ANCHOR_PERMIT: [{'@id': permit['id']}],
            }
            for entity, permit in sorted(anchors.items())
        ]
        dossier = {
            '@context': {'@vocab': VOCAB},
            '@type': VOCAB + 'Dossier',
            DOSSIER_ROOTS: [{'@id': root} for root in roots],
            DOSSIER_ANCHORS: anchor_records,
            '@graph': graph,
        }
        locators = {
            entity: {
                'root': permit['root'],
                'graph': permit['graph'],
                'path': list(permit['path']),
                'permit': permit['id'],
            }
            for entity, permit in sorted(anchors.items())
        }
        serialized_relations = [
            {
                'graph': r['graph'],
                'source': r['source'],
                'property': r['property'],
                'target': r['target'],
                'roots': sorted(r['roots']),
            }
            for r in relations
        ]
        return {
            'dossier': dossier,
            'anchors': locators,
            'relations': serialized_relations,
        }


def compile_dossier(document, roots, options=None):
    """Compile a dossier for the given roots.

    :param document: a compact JSON-LD archive document, or an already
      expanded document (a list of expanded nodes).
    :param roots: the entry-root ``@id`` values, in booklet order. The set of
      legal roots is not changed by this function; only their order may vary.
    :param options: expansion options (e.g. ``documentLoader``, ``base``) and
      ``approvalGraph`` to override the approval named-graph IRI.
    :return: a dict with the JSON-LD ``dossier``, the ``anchors`` locator map
      and the preserved ``relations`` with their source named graphs.
    :raises DossierError: if a reachable entity has no usable expansion path.
    """
    options = dict(options or {})
    approval_graph = options.pop('approvalGraph', APPROVAL_GRAPH)
    if isinstance(document, list):
        expanded = document
    else:
        expanded = jsonld.expand(document, options)
    compiler = DossierCompiler(
        expanded, {'approvalGraph': approval_graph}
    )
    return compiler.compile(roots)
