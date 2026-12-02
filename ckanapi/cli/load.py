"""
implementation of load cli command
"""

import sys
import gzip
import json
import copy
import requests
from datetime import datetime
import re
from urllib.parse import urlparse

from ckanapi.common import REQUEST_TIMEOUT
from ckanapi.errors import (CKANAPIError, NotFound, NotAuthorized,
    ValidationError, SearchIndexError)
from ckanapi.cli import workers
from ckanapi.cli.utils import completion_stats, compact_json, quiet_int_pipe


def load_things(ckan, thing, arguments,
        worker_pool=None, stdin=None, stdout=None, stderr=None):
    """
    create and update datasets, groups, orgs and users

    The parent process creates a pool of worker processes and hands
    out json lines to each worker as they finish a task. Status of
    last record completed and records being processed is displayed
    on stderr.
    """
    if worker_pool is None:
        worker_pool = workers.worker_pool
    if stdin is None:
        stdin = getattr(sys.stdin, 'buffer', sys.stdin)
    if stdout is None:
        stdout = getattr(sys.__stdout__, 'buffer', sys.__stdout__)
    if stderr is None:
        stderr = getattr(sys.stderr, 'buffer', sys.stderr)

    if arguments['--worker']:
        return load_things_worker(ckan, thing, arguments)

    if _is_migration(thing, arguments):
        return load_datasets_with_migration(
            ckan, arguments, stdin=stdin, stdout=stdout, stderr=stderr)

    log = None
    if arguments['--log']:
        log = open(arguments['--log'], 'ab')

    jsonl_input = stdin
    if arguments['--input']:
        jsonl_input = open(arguments['--input'], 'rb')
    if arguments['--gzip']:
        jsonl_input = gzip.GzipFile(fileobj=jsonl_input)

    def line_reader():
        """
        handle start-record and max-records options
        """
        start_record = int(arguments['--start-record'])
        max_records = arguments['--max-records']
        if max_records is not None:
            max_records = int(max_records)
        for num, line in enumerate(jsonl_input, 1): # records start from 1
            if num < start_record:
                continue
            if max_records is not None and num >= start_record + max_records:
                break
            yield num, line

    cmd = _worker_command_line(thing, arguments)
    processes = int(arguments['--processes'])
    if hasattr(ckan, 'parallel_limit'):
        # add your sites to CKANAPI_MY_SITES instead of removing
        processes = min(processes, ckan.parallel_limit)
    stats = completion_stats(processes)
    pool = worker_pool(cmd, processes, line_reader())

    failures = 0
    with quiet_int_pipe() as errors:
        for job_ids, finished, result in pool:
            if not result:
                # child exited with traceback
                return 1
            timestamp, action, error, response = json.loads(
                result.decode('utf-8'))
            if error:
                failures += 1

            if not arguments['--quiet']:
                stderr.write(('%s %s %s %s %s %s\n' % (
                    finished,
                    job_ids,
                    next(stats),
                    action,
                    error,
                    compact_json(response).decode('utf-8') if response else ''
                    )).encode('utf-8'))

            if log:
                log.write(compact_json([
                    timestamp,
                    finished,
                    action,
                    error,
                    response,
                    ]) + b'\n')
                log.flush()
    if 'pipe' in errors:
        return 1
    if 'interrupt' in errors:
        return 2
    if failures:
        return 3


def load_things_worker(ckan, thing, arguments,
        stdin=None, stdout=None):
    """
    a process that accepts lines of json on stdin which is parsed and
    passed to the {thing}_create/update actions.  it produces lines of json
    which are the responses from each action call.
    """
    if stdin is None:
        stdin = getattr(sys.stdin, 'buffer', sys.stdin)
        # hack so that pdb can be used in extension/ckan
        # code called by this worker
        try:
            sys.stdin = open('/dev/tty', 'rb')
        except IOError:
            pass
    if stdout is None:
        stdout = getattr(sys.__stdout__, 'buffer', sys.__stdout__)
        # hack so that "print debugging" can work in extension/ckan
        # code called by this worker
        sys.stdout = sys.stderr

    thing_show, thing_create, thing_update = {
        'datasets': (
            'package_show', 'package_create', 'package_update'),
        'groups': (
            'group_show', 'group_create', 'group_update'),
        'organizations': (
            'organization_show', 'organization_create', 'organization_update'),
        'users': (
            'user_show', 'user_create', 'user_update'),
        'related':(
            'related_show','related_create','related_update'),
        }[thing]

    def reply(action, error, response):
        """
        format messages to be sent back to parent process
        """
        stdout.write(compact_json([
            datetime.now().isoformat(),
            action,
            error,
            response]) + b'\n')
        stdout.flush()

    for line in iter(stdin.readline, b''):
        try:
            obj = json.loads(line.decode('utf-8'))
        except UnicodeDecodeError as e:
            obj = None
            reply('read', 'UnicodeDecodeError', str(e))
            continue

        requests_kwargs = None
        if arguments['--insecure']:
            requests_kwargs = {'verify': False}

        if obj is not None:
            existing = None
            if not arguments['--create-only']:
                # use either id or name to locate existing records
                name = obj.get('id')
                if name:
                    try:
                        existing = ckan.call_action(thing_show,
                            {'id': name,
                             'include_datasets': False,
                             'include_password_hash': True,
                             'include_users': True,
                            },
                            requests_kwargs=requests_kwargs)
                    except NotFound:
                        pass
                    except NotAuthorized as e:
                        reply('show', 'NotAuthorized', str(e))
                        continue
                name = obj.get('name')
                if not existing and name:
                    try:
                        existing = ckan.call_action(thing_show, {'id': name},
                                                    requests_kwargs=requests_kwargs)
                    except NotFound:
                        pass
                    except NotAuthorized as e:
                        reply('show', 'NotAuthorized', str(e))
                        continue

                if existing:
                    _copy_from_existing_for_update(obj, existing, thing)

                # FIXME: compare and reply when 'unchanged'?

            if not existing and arguments['--update-only']:
                reply('show', 'NotFound', [obj.get('id'), obj.get('name')])
                continue

            act = 'update' if existing else 'create'
            try:
                api_token_list = obj.pop('api_token_list', None)  # do not send api_token_list to user actions
                # do not send resource_views & datastore_fields to package actions
                resource_views = {}
                datastore_fields = {}
                if thing == 'datasets' and obj.get('resources'):
                    for r in obj['resources']:
                        # NOTE: will only work with existing Resource IDs in the input,
                        #       documented in the command help.
                        if arguments['--resource-views']:
                            resource_views[r['id']] = r.pop('resource_views', [])
                        if arguments['--datastore-fields']:
                            datastore_fields[r['id']] = r.pop('datastore_fields', [])
                if existing:
                    r = ckan.call_action(thing_update, obj,
                                         requests_kwargs=requests_kwargs)
                else:
                    r = ckan.call_action(thing_create, obj,
                                         requests_kwargs=requests_kwargs)
                if thing == 'datasets' and 'resources' in obj:
                    # NOTE: order is important as Resource uploads may be dependant on DS Fields (XLoader/DataPusher),
                    #       and Resource Views may be dependant on DS and Upload.
                    if arguments['--datastore-fields'] and datastore_fields:  # check if it is needed to update datastore resource fields when creating/updating packages
                        created_tables, skipped_tables = _load_datastore_resource_fields(ckan, datastore_fields, arguments)
                    if arguments['--upload-resources']:  # check if it is needed to upload resources when creating/updating packages
                        _upload_resources(ckan, obj, arguments)
                    if arguments['--resource-views'] and resource_views:  # check if it is needed to create resource views when creating/updating packages
                        created_views, updated_views, skipped_views = _load_resource_views(ckan, resource_views, arguments)
                if thing in ['groups','organizations'] and 'image_display_url' in obj:  # load images for groups and organizations
                    if arguments['--upload-logo']:
                        users = obj['users']
                        obj = _upload_logo(ckan,obj)
                        obj.pop('image_upload')
                        obj['users'] = users
                        ckan.call_action(thing_update, obj,
                                         requests_kwargs=requests_kwargs)
                if thing == 'users' and arguments['--api-tokens'] and api_token_list:  # check if it is needed to create user api tokens when creating/updating users
                    created_tokens = _load_user_api_tokens(ckan, api_token_list, arguments)
            except ValidationError as e:
                reply(act, 'ValidationError', e.error_dict)
            except SearchIndexError as e:
                reply(act, 'SearchIndexError', str(e))
            except NotAuthorized as e:
                reply(act, 'NotAuthorized', str(e))
            except NotFound:
                reply(act, 'NotFound', obj)
            else:
                log_obj = {'id': r.get('id'), 'name': r.get('name')}
                if thing == 'users' and arguments['--api-tokens'] and api_token_list and created_tokens:
                    log_obj['created_tokens'] = created_tokens
                if thing == 'datasets' and arguments['--resource-views'] and resource_views:
                    if created_views:
                        log_obj['created_resource_views'] = created_views
                    if updated_views:
                        log_obj['updated_resource_views'] = updated_views
                    if skipped_views:
                        log_obj['skipped_resource_views'] = skipped_views
                if thing == 'datasets' and arguments['--datastore-fields'] and datastore_fields:
                    if created_tables:
                        log_obj['created_datastore_tables'] = created_tables
                    if skipped_tables:
                        log_obj['skipped_datastore_tables'] = skipped_tables
                reply(act, None, log_obj)

def _worker_command_line(thing, arguments):
    """
    Create a worker command line suitable for Popen with only the
    options the worker process requires
    """
    def a(name):
        "options with values"
        return [name, arguments[name]] * (arguments[name] is not None)
    def b(name):
        "boolean options"
        return [name] * bool(arguments[name])
    return (
        ['ckanapi', 'load', thing, '--worker']
        + a('--config')
        + a('--ckan-user')
        + a('--remote')
        + a('--apikey')
        + b('--create-only')
        + b('--update-only')
        + b('--upload-resources')
        + b('--upload-logo')
        + b('--api-tokens')
        + b('--datastore-fields')
        + b('--resource-views')
        )


def _copy_from_existing_for_update(obj, existing, thing):
    """
    modifies obj dict in place, copying values from existing.

    the id is alwasys copied from existing to make sure update updates
    the correct object.

    users lists for groups and orgs are maintained if not present in obj
    """
    if 'id' in existing:
        obj['id'] = existing['id']

    if thing in ('organizations', 'groups'):
        if 'users' not in obj and 'users' in existing:
            obj['users'] = existing['users']


def _upload_resources(ckan, obj, arguments):
    resources = obj['resources']
    requests_kwargs = None
    if arguments['--insecure']:
        requests_kwargs = {'verify': False}
    for resource in resources:
        if resource.get('url_type') != 'upload':
            continue

        f = requests.get(resource['url'], stream=True, timeout=REQUEST_TIMEOUT)
        name = resource['url'].rsplit('/',1)[-1]
        ckan.call_action('resource_patch',
            {'id':resource['id']},
            files={'upload':(name, f.raw)},
            requests_kwargs=requests_kwargs)


def _load_resource_views(ckan, resource_views, arguments):
    """
    Loads resource views
    """
    created = []
    updated = []
    skipped = []
    requests_kwargs = None
    if arguments['--insecure']:
        requests_kwargs = {'verify': False}
    for rid, views in resource_views.items():
        for view in views:
            existing = None
            view['resource_id'] = rid
            if not arguments['--create-only']:
                if view.get('id'):
                    try:
                        existing = ckan.call_action('resource_view_show',
                            {'id': view['id']},
                            requests_kwargs=requests_kwargs)
                    except NotFound:
                        pass

                if existing:
                    _copy_from_existing_for_update(view, existing, 'resource_view')

            if not existing and arguments['--update-only']:
                skipped.append(view.get('id', view.get('view_type')))
                continue

            if existing:
                # exceptions handled in load_things_worker
                ckan.call_action('resource_view_update', view,
                                requests_kwargs=requests_kwargs)
                updated.append(view.get('id', view.get('view_type')))
            else:
                # exceptions handled in load_things_worker
                ckan.call_action('resource_view_create', view,
                                requests_kwargs=requests_kwargs)
                created.append(view.get('id', view.get('view_type')))

    return created, updated, skipped


def _load_datastore_resource_fields(ckan, datastore_fields, arguments):
    """
    Load datastore tables for Resources
    """
    created = []
    skipped = []
    requests_kwargs = None
    if arguments['--insecure']:
        requests_kwargs = {'verify': False}
    for rid, ds_fields in datastore_fields.items():
        if not ds_fields:
            continue
        existing = None
        try:
            existing = ckan.call_action('datastore_search',
                {'resource_id': rid, 'limit': 0},
                requests_kwargs=requests_kwargs)
        except NotFound:
            pass

        try:
            ckan.call_action(
                'datastore_create',
                {
                    'resource_id': rid,
                    'fields': ds_fields,
                    'force': True
                },
                requests_kwargs=requests_kwargs)
            created.append(rid)
        except ValidationError as e:
            if not existing:
                # exceptions handled in load_things_worker
                # raise normal exception for non-existing tables
                raise e
            skipped.append('%s: %s' % (rid, e))

    return created, skipped


_MIGRATION_OPTIONS = (
    '--resource-id-map', '--resource-map', '--id-map',
    '--resource-id-mapping', '--old-resource-ids',
)

_MAP_KEYS = ('resource_id_map', 'resource_map', 'old_resource_ids',
             'resource_id_mapping', 'id_map', 'old_resource_id_map')


def load_datasets_with_migration(ckan, arguments, stdin=None, stdout=None,
        stderr=None):
    """
    Load datasets in two phases when a source->target resource id map is
    supplied.

    Phase 1 creates/updates every dataset and its Datastore tables with the
    mapped target resource ids.  Phase 2 installs resource views after all
    Datastore tables are queryable, waiting on joins whose target resource
    or column cannot be confirmed yet.

    The migration entry implies datastore fields and resource views are part
    of the payload; the old dataset entry point is left untouched.
    """
    if stdin is None:
        stdin = getattr(sys.stdin, 'buffer', sys.stdin)
    if stdout is None:
        stdout = getattr(sys.__stdout__, 'buffer', sys.__stdout__)
    if stderr is None:
        stderr = getattr(sys.stderr, 'buffer', sys.stderr)

    arguments = dict(arguments)
    arguments['--datastore-fields'] = True
    arguments['--resource-views'] = True

    requests_kwargs = {'verify': False} if arguments.get('--insecure') else None
    mapping_source = _mapping_source(arguments)
    resource_map = _load_resource_id_map(mapping_source)

    pending = []
    results = []
    failures = 0

    for num, obj in _read_migration_input(arguments, stdin):
        record_map = _record_resource_map(obj)
        record_map = _merge_maps(resource_map, record_map)
        loaded = _load_dataset_for_migration(
            ckan, obj, record_map, arguments, requests_kwargs)
        resource_map.update(record_map)

        result = {'num': num, 'action': loaded['action'],
                  'error': loaded['error'], 'response': loaded['response']}
        results.append(result)
        for key in ('created_datastore_tables', 'skipped_datastore_tables'):
            if loaded.get(key):
                result[key] = loaded[key]
        if loaded['error']:
            failures += 1
        if loaded['views']:
            pending.append({'num': num,
                            'dataset_id': loaded['dataset_id'],
                            'dataset_name': loaded['dataset_name'],
                            'views': loaded['views'],
                            'error': loaded['error']})

    # Views are installed only after every dataset and its Datastore table
    # has been loaded, so a view may depend on a dataset later in the input.
    for entry in pending:
        result = next(r for r in results if r['num'] == entry['num'])
        if entry['error'] or not entry['dataset_id']:
            skipped = []
            for own_old_id, view in entry['views']:
                skipped.append(_view_skip(view, 'dataset_not_loaded',
                    'dataset %s could not be loaded, so its views were not '
                    'installed' % (entry['dataset_name'] or '')))
            result['skipped_resource_views'] = skipped
            failures += len(skipped)
            continue

        views = [{'view': view, 'own_resource_id': own_old_id}
                 for own_old_id, view in entry['views']]
        created, updated, skipped = _install_migrated_views(
            ckan, views, resource_map, arguments, requests_kwargs)
        if created:
            result['created_resource_views'] = created
        if updated:
            result['updated_resource_views'] = updated
        if skipped:
            result['skipped_resource_views'] = skipped
            failures += len(skipped)

    for result in results:
        response = result['response']
        for key in ('created_resource_views', 'updated_resource_views',
                    'skipped_resource_views', 'created_datastore_tables',
                    'skipped_datastore_tables'):
            if key in result:
                if response is None:
                    response = {}
                    result['response'] = response
                if isinstance(response, dict):
                    response[key] = result[key]
        stdout.write(compact_json([
            datetime.now().isoformat(), result['action'], result['error'],
            result['response']]) + b'\n')
        stdout.flush()
        if not arguments.get('--quiet'):
            stderr.write(('%s %s %s\n' % (
                result['num'], result['action'], result['error'] or '')
                ).encode('utf-8'))

    if failures:
        return 3


def _mapping_source(arguments):
    for name in _MIGRATION_OPTIONS:
        if name in arguments and arguments[name] is not None:
            return arguments[name]
    return None


def _is_migration(thing, arguments):
    return thing == 'datasets' and _mapping_source(arguments) is not None


def _read_migration_input(arguments, stdin):
    """
    Yield (record number, parsed object) for the selected input records.
    """
    jsonl_input = stdin
    if arguments.get('--input'):
        jsonl_input = open(arguments['--input'], 'rb')
    if arguments.get('--gzip'):
        jsonl_input = gzip.GzipFile(fileobj=jsonl_input)

    start_record = int(arguments.get('--start-record') or 1)
    max_records = arguments.get('--max-records')
    if max_records is not None:
        max_records = int(max_records)

    try:
        for num, line in enumerate(jsonl_input, 1):
            if num < start_record:
                continue
            if max_records is not None and num >= start_record + max_records:
                break
            if not line.strip():
                continue
            yield num, json.loads(line.decode('utf-8'))
    finally:
        if isinstance(jsonl_input, gzip.GzipFile):
            jsonl_input.close()
        elif jsonl_input is not stdin:
            jsonl_input.close()


def _load_resource_id_map(source):
    """
    Normalize a source-resource-id -> target mapping.

    Accepted shapes:
      {"old-id": "new-id"}
      {"old-id": {"resource_id": "new-id", "package_id": "dataset"}}
      {"resources": [{"old": "old-id", "new": "new-id"}, ...]}
      [{"old": "old-id", "new": "new-id"}, ...]
    A mapped target may be a resource id, or a dataset name/id when the
    target resource does not exist yet.
    """
    if source is None:
        return {}
    if isinstance(source, dict):
        data = source
    elif isinstance(source, str) and source.lstrip().startswith(('{', '[')):
        data = json.loads(source)
    else:
        with open(source, 'rb') as f:
            data = json.load(f)

    if isinstance(data, list):
        entries = data
    elif isinstance(data, dict):
        nested = data.get('resources')
        if isinstance(nested, dict):
            entries = list(nested.items())
        elif isinstance(nested, list):
            entries = nested
        else:
            entries = list(data.items())
    else:
        raise ValueError('resource id map must be a JSON object or list')

    resource_map = {}
    for entry in entries:
        if isinstance(entry, (tuple, list)) and len(entry) == 2:
            _add_resource_map_entry(resource_map, entry[0], entry[1])
        elif isinstance(entry, dict):
            old = _first(entry, ('old', 'source', 'from', 'source_id',
                                 'old_id', 'old_resource_id'))
            if old:
                _add_resource_map_entry(resource_map, old, entry)
    return resource_map


def _first(mapping, keys):
    for key in keys:
        value = mapping.get(key)
        if value:
            return value
    return None


def _add_resource_map_entry(resource_map, old, value):
    info = {'resource_id': None, 'package_id': None, 'unknown': False}
    if isinstance(value, str):
        info['resource_id'] = value
    elif isinstance(value, dict):
        if value.get('unknown') or value.get('missing'):
            info['unknown'] = True
        target = _first(value, ('resource_id', 'new_resource_id',
                                'target_resource_id', 'id', 'new',
                                'target'))
        package = _first(value, ('package_id', 'dataset_id', 'package',
                                 'dataset', 'name'))
        if target and target == old:
            target = None
        if target:
            info['resource_id'] = target
        elif package:
            info['package_id'] = package
    if old != info['resource_id']:
        resource_map[old] = info


def _record_resource_map(obj):
    for key in _MAP_KEYS:
        if key in obj:
            return _load_resource_id_map(obj[key])
    return {}


def _merge_maps(base, extra):
    merged = dict(base)
    for key, value in extra.items():
        if key in merged:
            current = dict(merged[key])
            current.update({k: v for k, v in value.items() if v})
            merged[key] = current
        else:
            merged[key] = value
    return merged


def _strip_migration_keys(obj):
    for key in _MAP_KEYS:
        obj.pop(key, None)
    return obj


def _target_resource_id(resource_map, old_id):
    info = resource_map.get(old_id)
    if not info:
        return None
    return info.get('resource_id')


def _prepare_resources_for_migration(resources, resource_map):
    """
    Return (prepared resources, old ids).  Mapped resources use the target
    id; new resources omit the source id so the target allocates one.
    """
    prepared = []
    old_ids = []
    for resource in resources:
        resource = copy.deepcopy(resource)
        old_id = resource.get('id')
        old_ids.append(old_id)
        target_id = _target_resource_id(resource_map, old_id)
        if target_id:
            resource['id'] = target_id
        elif old_id:
            resource.pop('id', None)
        prepared.append(resource)
    return prepared, old_ids


def _reconcile_resource_ids(old_ids, prepared, returned, resource_map):
    """
    Resolve old resource id -> target id after a package call.

    Mapped resources use the supplied mapping.  For new resources the
    target-assigned ids are taken from the returned dataset, normally in
    the same order as the input.  Only a unique url/name/format match is
    used as a fallback; an ambiguous match stays unresolved so views that
    depend on it are reported instead of guessed.
    """
    resolved = {}
    for old_id in old_ids:
        target_id = _target_resource_id(resource_map, old_id)
        if target_id:
            resolved[old_id] = target_id

    returned = [r for r in (returned or []) if isinstance(r, dict)]
    used = set()
    if len(returned) == len(old_ids):
        for i, old_id in enumerate(old_ids):
            if not old_id or old_id in resolved:
                continue
            target_id = returned[i].get('id')
            if target_id and target_id not in used:
                resolved[old_id] = target_id
                used.add(i)

    for i, old_id in enumerate(old_ids):
        if not old_id or old_id in resolved or i in used:
            continue
        source = prepared[i]
        matches = [j for j, res in enumerate(returned)
                   if j not in used and all(
                       (res.get(k) or '') == (source.get(k) or '')
                       for k in ('url', 'name', 'format'))]
        if len(matches) == 1:
            target_id = returned[matches[0]].get('id')
            if target_id:
                resolved[old_id] = target_id
                used.add(matches[0])
    return resolved


def _view_configs(view):
    """
    Yield the explicitly declared config dictionaries of a resource view.

    The config may be a nested dictionary, a JSON object string, or the
    top-level view dictionary itself when it carries explicit join keys.
    """
    found = False
    for key in ('view_config', 'config', 'options', 'settings', 'state'):
        value = view.get(key)
        if isinstance(value, str):
            try:
                value = json.loads(value)
            except ValueError:
                continue
            view[key] = value
        if isinstance(value, dict):
            found = True
            yield value
    if not found and _first_key(view, ('join', 'join_resource',
                                       'join_resource_id')):
        yield view


def _view_join_specs(view):
    """
    Yield (join dict, resource key, column keys) for explicit `join` entries.

    Recognized forms are `{"join": {"resource_id": ..., "column": ...}}`
    and the equivalent `join_resource` / `join_column` keys.  Only these
    named fields are treated as having a migration meaning.
    """
    for config in _view_configs(view):
        join = config.get('join')
        if isinstance(join, dict):
            joins = [join]
        elif isinstance(join, list):
            joins = [j for j in join if isinstance(j, dict)]
        else:
            joins = []
        for spec in joins:
            resource_key = _first_key(spec, ('resource_id', 'resource',
                                             'resourceId', 'resource_name'))
            column_keys = [k for k in ('column', 'column_name', 'columns',
                                       'field', 'fields', 'field_name')
                           if k in spec]
            if resource_key or column_keys:
                yield spec, resource_key, column_keys

        resource_key = _first_key(config, ('join_resource', 'join_resource_id',
                                           'joinResourceId'))
        if resource_key:
            column_keys = [k for k in ('join_column', 'join_column_name',
                                       'join_fields')
                           if k in config]
            yield config, resource_key, column_keys


def _first_key(mapping, keys):
    for key in keys:
        if key in mapping:
            return key
    return None


def _join_columns(join, column_keys):
    columns = []
    for key in column_keys:
        value = join.get(key)
        if isinstance(value, str):
            columns.append(value)
        elif isinstance(value, list):
            columns.extend(v for v in value if isinstance(v, str))
        elif isinstance(value, dict):
            source = _first(value, ('source', 'from', 'left', 'field'))
            target = _first(value, ('target', 'to', 'right', 'join'))
            columns.extend(c for c in (source, target) if c)
    return columns


def _remap_view_config(view, resource_map):
    """
    Rewrite only explicitly declared resource ids in a view config.
    Column names are validated but never changed.  Config values stored as
    a JSON string are rewritten through their parsed dict and serialized
    back.
    """
    for key in ('view_config', 'config', 'options', 'settings', 'state'):
        value = view.get(key)
        if isinstance(value, str):
            try:
                parsed = json.loads(value)
            except ValueError:
                continue
            if isinstance(parsed, dict):
                _remap_config_dict(parsed, resource_map)
                view[key] = json.dumps(parsed)

    _remap_config_dict(view, resource_map)
    for config in _view_configs(view):
        _remap_config_dict(config, resource_map)
    return view


def _remap_config_dict(config, resource_map):
    for key in ('resource_id', 'resourceId', 'resource'):
        if key in config:
            target_id = _target_resource_id(resource_map, config[key])
            if target_id:
                config[key] = target_id
    for join, resource_key, _columns in _view_join_specs(config):
        if resource_key:
            target_id = _target_resource_id(resource_map, join.get(resource_key))
            if target_id:
                join[resource_key] = target_id


def _view_dependencies(view):
    """
    Return [(old resource id, columns)] for explicitly declared joins.
    """
    dependencies = []
    for join, resource_key, column_keys in _view_join_specs(view):
        if resource_key:
            old_id = join.get(resource_key)
            if old_id:
                dependencies.append((old_id, _join_columns(join, column_keys)))
    return dependencies


def _datastore_fields(ckan, target_id, requests_kwargs):
    """
    Return (set of Datastore field names, error) for a target resource.
    A NotFound means there is no Datastore table yet.
    """
    try:
        result = ckan.call_action('datastore_search',
            {'resource_id': target_id, 'limit': 0},
            requests_kwargs=requests_kwargs)
    except NotFound:
        return None, 'NotFound'
    except (CKANAPIError, NotAuthorized, ValidationError) as e:
        return None, str(e)
    fields = result.get('fields') or []
    return set(f.get('id') for f in fields if f.get('id')), None


def _dependency_status(ckan, view, resource_map, requests_kwargs):
    """
    Return (missing, reason) where reason is None when all declared join
    targets and columns are confirmable.
    """
    for old_id, columns in _view_dependencies(view):
        info = resource_map.get(old_id)
        target_id = info.get('resource_id') if info else None
        if not target_id:
            return ({'side': 'resource', 'resource': old_id,
                     'package_id': info.get('package_id') if info else None},
                    'missing_resource')
        fields, search_error = _datastore_fields(ckan, target_id,
                                                 requests_kwargs)
        if fields is None:
            return ({'side': 'datastore', 'resource': old_id,
                     'target_resource_id': target_id,
                     'error': search_error},
                    'missing_datastore')
        missing = [c for c in columns if c not in fields]
        if missing:
            return ({'side': 'column', 'resource': old_id,
                     'target_resource_id': target_id,
                     'column': missing[0], 'columns': missing},
                    'missing_column')
    return None, None


def _view_skip(view, reason, message=None, missing=None):
    skip = {
        'view': view.get('id') or view.get('title') or view.get('view_type'),
        'reason': reason,
    }
    if missing:
        skip['missing'] = missing
    if message:
        skip['message'] = message
    return skip


def _missing_message(missing, reason):
    resource = (missing or {}).get('resource')
    target = (missing or {}).get('target_resource_id')
    where = ('source resource %s (target %s)' % (resource, target)
             if target else 'resource %s' % resource)
    if reason == 'missing_resource':
        package = (missing or {}).get('package_id')
        extra = (' (mapped to dataset %s)' % package) if package else ''
        return ('join target resource %s is neither in this load nor in the '
                'supplied resource id map%s' % (resource, extra))
    if reason == 'missing_datastore':
        return ('join target %s has no queryable Datastore table%s' % (
            where, ': ' + missing['error'] if missing.get('error') else ''))
    if reason == 'missing_column':
        columns = (missing or {}).get('columns') or [
            (missing or {}).get('column')]
        return ('join target %s lacks Datastore column(s): %s'
                % (where, ', '.join(c for c in columns if c)))
    return 'resource view dependencies could not be confirmed'


def _load_dataset_for_migration(ckan, obj, resource_map, arguments,
        requests_kwargs):
    """
    Create/update one dataset and its Datastore tables.

    Returns a dict with action, error, response, views (as
    [(old resource id, view)]), dataset_id, dataset_name and the optional
    created_datastore_tables / skipped_datastore_tables.
    """
    obj = _strip_migration_keys(copy.deepcopy(obj))
    views = []
    datastore_fields = {}
    resources = []
    old_ids = []

    def result(action, error, response, dataset_id=None, dataset_name=None,
               extra=None):
        value = {'action': action, 'error': error, 'response': response,
                 'views': views, 'dataset_id': dataset_id,
                 'dataset_name': dataset_name}
        if extra:
            value.update(extra)
        return value

    if obj.get('resources'):
        for resource in obj['resources']:
            resource = copy.deepcopy(resource)
            res_views = resource.pop('resource_views', []) \
                if arguments.get('--resource-views') else []
            ds_fields = resource.pop('datastore_fields', []) \
                if arguments.get('--datastore-fields') else []
            old_id = resource.get('id')
            resources.append(resource)
            old_ids.append(old_id)
            views.extend((old_id, view) for view in res_views)
            if ds_fields and old_id:
                datastore_fields[old_id] = ds_fields
        prepared, old_ids = _prepare_resources_for_migration(resources,
                                                             resource_map)
        obj['resources'] = prepared
    else:
        prepared = []

    existing = None
    if not arguments.get('--create-only'):
        for name in (obj.get('id'), obj.get('name')):
            if existing or not name:
                continue
            try:
                existing = ckan.call_action('package_show', {
                    'id': name, 'include_datasets': False,
                    'include_password_hash': True, 'include_users': True},
                    requests_kwargs=requests_kwargs)
            except NotFound:
                pass
            except NotAuthorized as e:
                return result('show', 'NotAuthorized', str(e))
        if existing:
            _copy_from_existing_for_update(obj, existing, 'datasets')
            _keep_unmapped_existing_resources(obj, existing, resource_map)

    if not existing and arguments.get('--update-only'):
        return result('show', 'NotFound', [obj.get('id'), obj.get('name')])

    action = 'update' if existing else 'create'
    try:
        response = ckan.call_action(
            'package_update' if existing else 'package_create', obj,
            requests_kwargs=requests_kwargs)
    except ValidationError as e:
        return result(action, 'ValidationError', e.error_dict)
    except (SearchIndexError, NotAuthorized) as e:
        return result(action, type(e).__name__, str(e))
    except NotFound:
        return result(action, 'NotFound', obj)

    target_map = _reconcile_resource_ids(old_ids, prepared,
                                         response.get('resources'),
                                         resource_map)
    for old_id, target_id in target_map.items():
        info = resource_map.setdefault(old_id, {'package_id': None})
        info['resource_id'] = target_id

    extra = {}
    if arguments.get('--datastore-fields') and datastore_fields:
        mapped = {target_map[old]: fields
                  for old, fields in datastore_fields.items()
                  if old in target_map}
        if mapped:
            try:
                created, skipped = _load_datastore_resource_fields(
                    ckan, mapped, arguments)
            except (ValidationError, SearchIndexError, NotAuthorized,
                    NotFound) as e:
                extra['skipped_datastore_tables'] = ['%s: %s' % (
                    target_map.get(old, old), e)
                    for old in datastore_fields if old in target_map]
            else:
                if created:
                    extra['created_datastore_tables'] = created
                if skipped:
                    extra['skipped_datastore_tables'] = skipped

    return result(action, None,
                  {'id': response.get('id'), 'name': response.get('name')},
                  response.get('id'), response.get('name'), extra)


def _keep_unmapped_existing_resources(obj, existing, resource_map):
    """
    Keep resources already on the target that this migration does not
    replace.

    The migration input only carries the mapped/resource payload for this
    batch.  A same-named dataset on the target may also hold unrelated
    resources and their views (for example a dashboard that is not in the
    old-id map); those must survive the package update.
    """
    incoming_ids = set(r.get('id') for r in obj.get('resources') or []
                       if r.get('id'))

    for resource in existing.get('resources') or []:
        rid = resource.get('id')
        if not rid or rid in incoming_ids:
            continue
        obj.setdefault('resources', []).append(copy.deepcopy(resource))


def _install_migrated_views(ckan, pending, resource_map, arguments,
        requests_kwargs):
    """
    Install views once their dependencies are confirmable.  Views that are
    still waiting are retried so a later view can satisfy an earlier join.
    """
    created = []
    updated = []
    skipped = []

    while pending:
        progressed = False
        remaining = []
        for entry in pending:
            view = entry['view']
            own_old_id = entry['own_resource_id']
            own_target_id = resource_map.get(own_old_id, {}).get('resource_id')
            if not own_target_id:
                missing = {'side': 'resource', 'resource': own_old_id}
                entry['missing'] = missing
                entry['reason'] = 'missing_resource'
                remaining.append(entry)
                continue

            missing, reason = _dependency_status(
                ckan, view, resource_map, requests_kwargs)
            if reason:
                entry['missing'] = missing
                entry['reason'] = reason
                remaining.append(entry)
                continue

            target_view = copy.deepcopy(view)
            target_view.pop('resource_views', None)
            target_view.pop('datastore_fields', None)
            target_view['resource_id'] = own_target_id
            _remap_view_config(target_view, resource_map)

            existing = None
            if not arguments.get('--create-only') and target_view.get('id'):
                try:
                    existing = ckan.call_action('resource_view_show',
                        {'id': target_view['id']},
                        requests_kwargs=requests_kwargs)
                except NotFound:
                    pass
                except NotAuthorized as e:
                    skipped.append(_view_skip(target_view, 'NotAuthorized',
                                              str(e)))
                    progressed = True
                    continue
                if existing:
                    _copy_from_existing_for_update(
                        target_view, existing, 'resource_view')

            if not existing and arguments.get('--update-only'):
                skipped.append(_view_skip(target_view, 'NotFound',
                    'no existing resource view matched this id'))
                progressed = True
                continue

            try:
                if existing:
                    ckan.call_action('resource_view_update', target_view,
                                     requests_kwargs=requests_kwargs)
                    updated.append(target_view.get('id'))
                else:
                    ckan.call_action('resource_view_create', target_view,
                                     requests_kwargs=requests_kwargs)
                    created.append(target_view.get('id'))
            except (ValidationError, SearchIndexError, NotFound,
                    NotAuthorized) as e:
                skipped.append(_view_skip(target_view, type(e).__name__,
                                          str(e)))
            progressed = True
        if not progressed:
            break
        pending = remaining

    for entry in pending:
        skipped.append(_view_skip(
            entry['view'], entry.get('reason') or 'missing_resource',
            _missing_message(entry.get('missing'), entry.get('reason')),
            entry.get('missing')))
    return created, updated, skipped


def _upload_logo(ckan,obj_orig):
    obj = obj_orig.copy()
    for key in obj_orig.keys():
        if isinstance(obj[key],(dict,list)):
            obj.pop(key)                            #dict/list objects can't be encoded
    if urlparse(obj['image_url']).netloc:                  # logo is an external link
        obj['clear_upload'] = True
        obj['image_upload'] = obj['image_url']
    else:
        f = requests.get(obj['image_display_url'], stream=True, timeout=REQUEST_TIMEOUT)
        name,ext = obj['image_url'].rsplit('.',1)  #reformulate image_url for new site
        new_name = re.sub('[0-9.-]','',name)
        new_url = new_name+'.'+ext
        obj['image_upload'] = (new_url, f.raw)
    ckan.action.group_update(**obj)
    return obj


def _load_user_api_tokens(ckan, api_token_list, arguments):
    """
    Loads user API Tokens from api_token_list
    """
    requests_kwargs = None
    if arguments['--insecure']:
        requests_kwargs = {'verify': False}
    created_tokens = []
    for token in api_token_list:
        # exceptions handled in load_things_worker
        ckan.call_action(
            'api_token_create',
            {
                'id': token['id'],
                'created_at': token['created_at'],
                'last_access': token['last_access'],
                'name': token['name'],
                'user': token['user_id']
            },
            requests_kwargs=requests_kwargs)
        created_tokens.append(token['name'])
    return created_tokens
